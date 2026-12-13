"""Case review screen: API rules and the screen itself (docs/specs/02-phase2-test-designer.md, P2-FR-40..42)."""
import json
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from uiauto.core.models import PageModel
from uiauto.designer.generate import generate_suite, merge_reviewed
from uiauto.designer.models import TestSuite
from uiauto.web.server import create_app

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "fixture-run" / "pages"
REL = "designer-out/test_suite.json"


def make_suite() -> tuple[TestSuite, object]:
    pms = [PageModel.model_validate_json(p.read_text(encoding="utf-8")) for p in sorted(SAMPLES.glob("*.json"))]
    return generate_suite(pms)


@pytest.fixture()
def work(tmp_path):
    d = tmp_path / "designer-out"
    d.mkdir()
    suite, cov = make_suite()
    (d / "test_suite.json").write_text(suite.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
    (d / "coverage.json").write_text(cov.model_dump_json(), encoding="utf-8")
    (tmp_path / "secret.json").write_text("{}")
    return tmp_path


@pytest.fixture()
def client(work):
    return TestClient(create_app(work / "out", workdir=work))


def load(client):
    d = client.get("/api/suite", params={"path": REL}).json()
    return d["etag"], d["suite"], d["coverage"]


def disk(work) -> TestSuite:
    return TestSuite.model_validate_json((work / REL).read_text(encoding="utf-8"))


def patch(client, etag, case_id, **kw):
    return client.patch("/api/suite/case", json={"path": REL, "case_id": case_id, "if_match": etag, **kw})


# ---- reading ----------------------------------------------------------------------------------------------
def test_suites_are_found_and_counted(client):
    rows = client.get("/api/suites").json()
    assert len(rows) == 1 and rows[0]["path"] == REL and rows[0]["cases"] > 20 and rows[0]["needs_review"] >= 3


def test_get_suite_includes_etag_and_coverage(client):
    etag, suite, cov = load(client)
    assert len(etag) == 16 and suite["cases"] and cov["summary"]["components_total"] > 0 and cov["uncovered"]


def test_malformed_suite_is_skipped_in_the_list_and_rejected_on_open(client, work):
    bad = work / "other" / "test_suite.json"
    bad.parent.mkdir()
    bad.write_text("{not json")
    assert [r["path"] for r in client.get("/api/suites").json()] == [REL]
    assert client.get("/api/suite", params={"path": "other/test_suite.json"}).status_code == 422


# ---- writing -------------------------------------------------------------------------------------------------
def test_approving_changes_status_only_and_does_not_mark_the_case_edited(client, work):
    etag, suite, _ = load(client)
    c = next(c for c in suite["cases"] if c["review_status"] == "needs_review")
    r = patch(client, etag, c["id"], review_status="approved")
    assert r.status_code == 200 and r.json()["etag"] != etag
    saved = next(x for x in disk(work).cases if x.id == c["id"])
    assert saved.review_status == "approved" and not saved.edited


def test_editing_wording_or_data_marks_the_case_edited_and_survives_regeneration(client, work):   # AC-P2-06
    etag, suite, _ = load(client)
    c = next(c for c in suite["cases"] if c["rule"] == "text_input" and any(s.get("data") for s in c["steps"] if s["action"] == "fill"))
    fill = next(s for s in c["steps"] if s["action"] == "fill")
    r = patch(client, etag, c["id"], title="Human title", expected_result="Human expectation", step_data={fill["n"]: "Edited value"})
    assert r.status_code == 200
    saved = next(x for x in disk(work).cases if x.id == c["id"])
    assert saved.edited and "edited" in saved.tags and saved.title == "Human title"
    assert next(s for s in saved.steps if s.n == fill["n"]).data.value == "Edited value"
    regenerated, _ = make_suite()
    merged, conflicts = merge_reviewed(regenerated, disk(work))
    kept = next(x for x in merged.cases if x.id == c["id"])
    assert kept.title == "Human title" and kept.expected_result == "Human expectation" and not conflicts


def test_a_stale_edit_is_refused_and_changes_nothing(client, work):
    etag, suite, _ = load(client)
    first, second = suite["cases"][0], suite["cases"][1]
    assert patch(client, etag, first["id"], review_status="rejected").status_code == 200       # someone else saves first
    before = (work / REL).read_bytes()
    r = patch(client, etag, second["id"], review_status="rejected")                              # we still hold the old version
    assert r.status_code == 409 and "changed since you loaded" in r.json()["detail"]
    assert (work / REL).read_bytes() == before


def test_destructive_cases_need_an_explicit_confirmation_to_switch_on(client, work):
    etag, suite, _ = load(client)
    d = next(c for c in suite["cases"] if c["safety"] == "destructive")
    assert d["enabled"] is False
    r = patch(client, etag, d["id"], enabled=True)
    assert r.status_code == 400 and "destructive" in r.json()["detail"]
    assert not next(x for x in disk(work).cases if x.id == d["id"]).enabled
    assert patch(client, etag, d["id"], enabled=True, confirm_destructive=True).status_code == 200
    assert next(x for x in disk(work).cases if x.id == d["id"]).enabled


def test_bulk_status_change_never_switches_a_destructive_case_on(client, work):
    etag, suite, _ = load(client)
    ids = [c["id"] for c in suite["cases"][:6]] + [c["id"] for c in suite["cases"] if c["safety"] == "destructive"]
    r = client.post("/api/suite/bulk", json={"path": REL, "case_ids": ids, "review_status": "approved", "if_match": etag})
    assert r.status_code == 200 and r.json()["changed"] > 0
    after = {c.id: c for c in disk(work).cases}
    assert all(after[i].review_status == "approved" for i in ids)
    assert all(not after[c["id"]].enabled for c in suite["cases"] if c["safety"] == "destructive")


def test_invalid_edits_are_rejected(client):
    etag, suite, _ = load(client)
    c = next(c for c in suite["cases"] if c["rule"] == "smoke_load")
    goto = patch(client, etag, c["id"], step_data={1: "https://evil.example/"})                  # step 1 is the page address
    assert goto.status_code == 400 and "cannot be edited" in goto.json()["detail"]
    fill = next(c for c in suite["cases"] if any(s["action"] == "fill" for s in c["steps"]))
    n = next(s["n"] for s in fill["steps"] if s["action"] == "fill")
    assert patch(client, etag, fill["id"], step_data={n: "x" * 501}).status_code == 400
    assert patch(client, etag, c["id"], title="t" * 201).status_code == 422
    assert patch(client, etag, c["id"], review_status="maybe").status_code == 422
    assert patch(client, etag, "tc_nope", review_status="approved").status_code == 404


def test_writes_leave_no_temp_files(client, work):
    etag, suite, _ = load(client)
    patch(client, etag, suite["cases"][0]["id"], review_status="rejected")
    assert not list((work / "designer-out").glob("*.tmp"))


def test_export_downloads_the_suite(client):
    r = client.get("/api/suite/export", params={"path": REL})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"] and r.json()["cases"]


# ---- confinement --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["../secret.json", "../../etc/passwd", "/etc/passwd", "designer-out/coverage.json", "designer-out", "", "a\x00b"])
def test_paths_outside_the_suite_file_are_refused(client, path):
    assert client.get("/api/suite", params={"path": path}).status_code in (400, 404)
    r = client.patch("/api/suite/case", json={"path": path, "case_id": "x", "if_match": "x"})
    assert r.status_code in (400, 404, 422)
    assert client.get("/api/suite/export", params={"path": path}).status_code in (400, 404)


def test_symlink_or_dotdot_cannot_escape_the_work_folder(work, client):
    outside = work.parent / "outside_suite"
    outside.mkdir(exist_ok=True)
    (outside / "test_suite.json").write_text((work / REL).read_text(encoding="utf-8"), encoding="utf-8")
    assert client.get("/api/suite", params={"path": f"../{outside.name}/test_suite.json"}).status_code == 400


def test_pages_and_static_files(client):
    assert client.get("/review").status_code == 200 and "Review cases" in client.get("/review").text
    assert client.get("/static/app.css").status_code == 200 and client.get("/static/common.js").status_code == 200
    assert client.get("/static/review.html").status_code == 404 and client.get("/static/..%2fserver.py").status_code == 404


# ---- the screen, in a real browser ---------------------------------------------------------------------------------------
async def until(check, seconds=8):
    """Wait for what the screen should have written to disk, instead of for a message that may be stale."""
    import asyncio
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        await asyncio.sleep(0.1)
    return False


class LiveServer:
    def __init__(self, app):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("server did not start")

    def __exit__(self, *a):
        self.server.should_exit = True
        self.thread.join(5)


async def test_review_screen_end_to_end(work):
    evil = '<img src=x onerror="window.__xss=1"><script>window.__xss=2</script>'
    p = work / REL
    suite = TestSuite.model_validate_json(p.read_text(encoding="utf-8"))
    suite.cases[0].title = evil
    p.write_text(suite.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")

    with LiveServer(create_app(work / "out", workdir=work)) as srv, __import__("contextlib").ExitStack() as _:
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chrome")
            page = await b.new_page(viewport={"width": 1500, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(f"http://127.0.0.1:{srv.port}/review")
            await page.wait_for_selector("#rows tr[data-id]")
            total = await page.locator("#rows tr[data-id]").count()
            assert total == len(suite.cases)
            assert await page.evaluate("window.__xss") is None                       # hostile titles are shown as text
            assert evil in (await page.locator("#rows").inner_text())

            # filter to cases needing review, approve the first with the button
            await page.select_option("#show", "status:needs_review")
            n_review = await page.locator("#rows tr[data-id]").count()
            assert 0 < n_review < total
            await page.locator("#rows tr[data-id]").first.click()
            case_id = await page.locator("#rows tr.sel").get_attribute("data-id")
            await page.click('[data-st="approved"]')
            assert await until(lambda: next(c for c in disk(work).cases if c.id == case_id).review_status == "approved")
            assert await page.locator("#rows tr[data-id]").count() == n_review - 1     # it left the filtered list

            # edit the title and a data value, save
            await page.select_option("#show", "all")
            await page.locator("#rows tr[data-id]", has_text="accepts a valid value").first.click()
            cid = await page.locator("#rows tr.sel").get_attribute("data-id")
            await page.fill("#title", "Renamed by a reviewer")
            step_input = page.locator("[data-step]").first
            await step_input.fill("Reviewer value")
            assert await page.locator("#save").is_enabled()
            await page.click("#save")
            assert await until(lambda: next(c for c in disk(work).cases if c.id == cid).edited)
            saved = next(c for c in disk(work).cases if c.id == cid)
            assert saved.title == "Renamed by a reviewer"
            assert any(s.data and s.data.value == "Reviewer value" for s in saved.steps)

            # keyboard: j moves down, r rejects
            await page.locator("body").click(position={"x": 5, "y": 5})
            await page.keyboard.press("j")
            nxt = await page.locator("#rows tr.sel").get_attribute("data-id")
            assert nxt != cid
            await page.keyboard.press("r")
            assert await until(lambda: next(c for c in disk(work).cases if c.id == nxt).review_status == "rejected")

            # bulk: select every shown P0 case and approve
            await page.select_option("#show", "prio:P0")
            await page.check("#all")
            n = await page.locator("#rows tr[data-id]").count()
            await page.click("#bulkOk")
            await page.wait_for_function("document.querySelector('#msg').textContent.includes('set to approved')")    # the response, not a stale file
            assert all(c.review_status == "approved" for c in disk(work).cases if c.priority == "P0")
            assert n >= 2

            # someone else saves the file: our next click is refused, with a way to reload
            other = disk(work)
            other.cases[-1].title += " (changed elsewhere)"          # always differs from what the screen last saved
            p.write_text(other.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
            await page.select_option("#show", "all")
            await page.locator("#rows tr[data-id]").nth(1).click()
            await page.click('[data-st="needs_review"]')
            await page.wait_for_selector("#msg .err")
            assert "changed since you loaded" in await page.locator("#msg").inner_text()
            await page.click("#reload")
            await page.wait_for_selector("#rows tr[data-id]")
            assert not errors, errors
            await b.close()


def test_simultaneous_edits_from_the_same_version_have_exactly_one_winner(work):
    """Two reviewers (or two tabs) saving at once must never silently overwrite each other."""
    import concurrent.futures
    import httpx
    with LiveServer(create_app(work / "out", workdir=work)) as srv:
        base = f"http://127.0.0.1:{srv.port}"
        d = httpx.get(f"{base}/api/suite", params={"path": REL}).json()
        etag, ids = d["etag"], [c["id"] for c in d["suite"]["cases"][:12]]

        def go(cid):
            return httpx.patch(f"{base}/api/suite/case", json={"path": REL, "case_id": cid, "if_match": etag, "review_status": "rejected"}).status_code

        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            codes = list(pool.map(go, ids))
    assert sorted(codes) == [200] + [409] * 11
    assert sum(c.review_status == "rejected" for c in disk(work).cases if c.id in ids) == 1     # only the winner's edit landed
