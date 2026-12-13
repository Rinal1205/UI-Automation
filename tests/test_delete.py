"""Deleting: runs on Results, cases on Review, tests on Record, requirements and defects on Quality."""
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from test_results import make_project
from test_review import LiveServer, REL, make_suite, until
from uiauto.designer.models import TestSuite
from uiauto.recorder import quality as Q, steps as ST, suite as S
from uiauto.reporter.history import SQLiteHistory
from uiauto.web.server import create_app

H = {"X-Requested-With": "t"}
R1, R2, R3 = "2026-01-01T12-00-00", "2026-01-01T12-10-00", "2026-01-01T12-20-00"


@pytest.fixture()
def work(tmp_path):
    make_project(tmp_path)
    return tmp_path


@pytest.fixture()
def client(work):
    return TestClient(create_app(work / "out", workdir=work))


def run_ids(client):
    return [r["run_id"] for r in client.get("/api/project/runs", params={"project": "proj"}).json()]


# ---------------------------------------------------------------- Results: runs ----------------------------------------
def test_delete_one_run_removes_its_report_evidence_and_history(client, work):
    proj = work / "proj"
    (proj / "results" / "evidence" / R2).mkdir(parents=True)
    (proj / "results" / "evidence" / R2 / "shot.png").write_bytes(b"x")
    assert sorted(run_ids(client)) == [R1, R2, R3]
    assert client.delete("/api/project/run", params={"project": "proj", "run_id": R2}).status_code == 403
    assert client.delete("/api/project/run", params={"project": "proj", "run_id": R2}, headers=H).json() == {"deleted": 1, "kept_evidence_for": []}
    assert sorted(run_ids(client)) == [R1, R3]
    assert not (proj / "reports" / R2).exists() and not (proj / "results" / "evidence" / R2).exists()
    h = SQLiteHistory(proj / "history.sqlite")
    try:
        assert R2 not in h.started_times() and h.results(R2) == [] and h.results(R1) and h.results(R3)
    finally:
        h.close()
    assert (proj / "reports" / R1).is_dir() and (proj / "reports" / R3).is_dir()               # the others are untouched
    assert client.delete("/api/project/run", params={"project": "proj", "run_id": R2}, headers=H).status_code == 404
    for bad in ("..", "../x", "a/b"):
        assert client.delete("/api/project/run", params={"project": "proj", "run_id": bad}, headers=H).status_code in (400, 404)
    assert client.delete("/api/project/run", params={"project": "../x", "run_id": R1}, headers=H).status_code in (400, 404)


def test_deleting_the_latest_run_removes_the_latest_result_files(client, work):
    res = work / "proj" / "results"
    assert json.loads((res / "run_result.json").read_text())["run_id"] == R3
    client.delete("/api/project/run", params={"project": "proj", "run_id": R1}, headers=H)       # not the latest: kept
    assert (res / "run_result.json").is_file()
    client.delete("/api/project/run", params={"project": "proj", "run_id": R3}, headers=H)
    assert not (res / "run_result.json").exists() and not (res / "healing.json").exists()
    assert run_ids(client) == [R2]


def test_evidence_that_a_defect_uses_is_kept(client, work):
    proj = work / "proj"
    ev = proj / "results" / "evidence" / R2 / "t"
    ev.mkdir(parents=True)
    (ev / "test-failed-1.png").write_bytes(b"x")
    Q._write(proj, Q.DEF_FILE, "defects", [{"id": "DEF-001", "title": "x", "severity": "major", "status": "open", "run_id": R2, "history": [],
                                            "created_at": "", "updated_at": "", "evidence": {"screenshot": f"evidence/{R2}/t/test-failed-1.png"}}])
    r = client.delete("/api/project/run", params={"project": "proj", "run_id": R2}, headers=H).json()
    assert r["kept_evidence_for"] == ["DEF-001"] and (ev / "test-failed-1.png").is_file()
    assert R2 not in run_ids(client)                                                           # the run itself is gone


def test_delete_all_runs_needs_confirmation(client, work):
    proj = work / "proj"
    assert client.delete("/api/project/runs", params={"project": "proj"}, headers=H).status_code == 400
    assert client.delete("/api/project/runs", params={"project": "proj", "confirm": "all"}).status_code == 403
    assert len(run_ids(client)) == 3
    assert client.delete("/api/project/runs", params={"project": "proj", "confirm": "all"}, headers=H).json()["deleted"] == 3
    assert not list((proj / "reports").glob("*/summary.json")) and not (proj / "results" / "run_result.json").exists()
    assert client.get("/api/projects").json() == []                                            # nothing left to show
    assert (proj / "generated" / "locators.json").is_file()                                    # the project's other files stay


# ---------------------------------------------------------------- Review: cases ----------------------------------------
@pytest.fixture()
def review_work(tmp_path):
    d = tmp_path / "designer-out"
    d.mkdir()
    suite, _ = make_suite()
    (d / "test_suite.json").write_text(suite.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
    return tmp_path


def test_delete_cases_from_a_designed_suite(review_work):
    c = TestClient(create_app(review_work / "out", workdir=review_work))
    d = c.get("/api/suite", params={"path": REL}).json()
    ids = [x["id"] for x in d["suite"]["cases"]]
    body = {"path": REL, "case_ids": ids[:2], "if_match": d["etag"]}
    assert c.post("/api/suite/delete-cases", json=body).status_code == 403
    assert c.post("/api/suite/delete-cases", json={**body, "if_match": "stale"}, headers=H).status_code == 409
    r = c.post("/api/suite/delete-cases", json=body, headers=H).json()
    assert r["deleted"] == 2
    d2 = c.get("/api/suite", params={"path": REL}).json()
    assert [x["id"] for x in d2["suite"]["cases"]] == ids[2:] and d2["etag"] == r["etag"]
    assert c.post("/api/suite/delete-cases", json={**body, "if_match": r["etag"]}, headers=H).status_code == 404      # already gone


def test_delete_recorded_cases_removes_their_files(tmp_path):
    c = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    m = c.post("/api/test-suites", json={"name": "Shop", "url": "https://shop.example.com"}, headers=H).json()
    folder = tmp_path / "suites" / m["slug"]
    for n in ("one", "two"):
        p = ST.parse('def test_x(page):\n    page.goto("https://shop.example.com")\n    page.get_by_role("link", name="Home").click()\n')
        S.add_case(folder, n, "https://shop.example.com", p.steps, [])
    rel = f"suites/{m['slug']}/test_suite.json"
    etag = c.get("/api/suite", params={"path": rel}).json()["etag"]
    assert c.post("/api/suite/delete-cases", json={"path": rel, "case_ids": ["one"], "if_match": etag}, headers=H).json()["deleted"] == 1
    assert not (folder / "test_one.py").exists() and (folder / "test_two.py").is_file()
    assert "one" not in json.loads((folder / "recorded_locators.json").read_text()) and [x.id for x in S.load(folder).cases] == ["two"]


# ---------------------------------------------------------------- Record and Quality: delete everything -----------------
def test_delete_all_tests_of_a_suite_keeps_its_runs(tmp_path):
    c = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    a = c.post("/api/test-suites", json={"name": "A", "url": "https://a.example.com"}, headers=H).json()
    b = c.post("/api/test-suites", json={"name": "B", "url": "https://b.example.com"}, headers=H).json()
    for sl, site in ((a, "https://a.example.com"), (b, "https://b.example.com")):
        for n in ("x", "y"):
            p = ST.parse(f'def test_x(page):\n    page.goto("{site}")\n    page.get_by_role("link", name="Home").click()\n')
            S.add_case(tmp_path / "suites" / sl["slug"], n, site, p.steps, [])
    (tmp_path / "suites" / "a" / "history.sqlite").write_bytes(b"")                               # a stand-in for run history
    assert c.delete("/api/recordings", params={"suite": "a", "confirm": "all"}).status_code == 403
    assert c.delete("/api/recordings", params={"suite": "a"}, headers=H).status_code == 400
    assert c.delete("/api/recordings", params={"suite": "a", "confirm": "all"}, headers=H).json() == {"deleted": 2}
    assert c.get("/api/recordings", params={"suite": "a"}).json() == [] and len(c.get("/api/recordings", params={"suite": "b"}).json()) == 2
    assert not list((tmp_path / "suites" / "a").glob("test_*.py")) and (tmp_path / "suites" / "a" / "history.sqlite").exists()
    assert c.delete("/api/recordings", params={"suite": "a", "confirm": "all"}, headers=H).json() == {"deleted": 0}


def test_delete_all_requirements_and_defects(tmp_path):
    c = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    m = c.post("/api/test-suites", json={"name": "Shop", "url": "https://shop.example.com"}, headers=H).json()
    folder, b = tmp_path / "suites" / m["slug"], f"/api/test-suites/{m['slug']}"
    p = ST.parse('def test_x(page):\n    page.goto("https://shop.example.com")\n    page.get_by_role("link", name="Home").click()\n')
    S.add_case(folder, "flow", "https://shop.example.com", p.steps, [])
    for t in ("R one", "R two"):
        c.post(f"{b}/requirements", json={"title": t}, headers=H)
    c.put(f"{b}/requirements/REQ-001/cases", json={"case_ids": ["flow"]}, headers=H)
    c.post(f"{b}/defects", json={"title": "d1", "case_id": "flow"}, headers=H)
    c.post(f"{b}/defects", json={"title": "d2"}, headers=H)
    assert c.delete(f"{b}/requirements?confirm=all").status_code == 403
    assert c.delete(f"{b}/requirements", headers=H).status_code == 400
    assert c.delete(f"{b}/requirements?confirm=all", headers=H).json() == {"deleted": 2}
    assert S.load(folder).cases[0].trace.requirement_ids == [] and Q.requirements(folder) == []
    assert all(d["requirement_ids"] == [] for d in Q.defects(folder)) and len(Q.defects(folder)) == 2    # defects stay
    assert c.delete(f"{b}/defects?confirm=all", headers=H).json() == {"deleted": 2}
    assert Q.defects(folder) == [] and [x.id for x in S.load(folder).cases] == ["flow"]              # the test stays


# ---------------------------------------------------------------- the screens ------------------------------------------
async def test_results_and_review_delete_buttons(work, tmp_path_factory):
    # Results
    errs = []
    with LiveServer(create_app(work / "out", workdir=work)) as srv:
        async with async_playwright() as p:
            b = await p.chromium.launch(channel="chrome")
            pg = await (await b.new_context(viewport={"width": 1440, "height": 1100})).new_page()
            pg.on("pageerror", lambda e: errs.append(str(e)))
            msgs = []

            async def on_dialog(d):
                msgs.append(d.message)
                await d.accept() if len(msgs) != 1 else await d.dismiss()
            pg.on("dialog", lambda d: __import__("asyncio").ensure_future(on_dialog(d)))
            await pg.goto(f"http://127.0.0.1:{srv.port}/results?project=proj&run={R2}")
            await pg.wait_for_selector("#delrun")
            assert await pg.locator("#runlist tbody tr[data-id]").count() == 3
            await pg.click("#delrun")                                                                    # first confirm: cancel
            await pg.wait_for_timeout(400)
            assert "Delete the run" in msgs[0] and await pg.locator("#runlist tbody tr[data-id]").count() == 3
            await pg.click("#delrun")                                                                    # second: accept
            await pg.wait_for_function("document.querySelectorAll('#runlist tbody tr[data-id]').length === 2", timeout=8000)
            assert not (work / "proj" / "reports" / R2).exists()
            await pg.click("#delruns")
            await pg.wait_for_function("document.body.innerText.includes('No results found')", timeout=8000)
            assert "ALL 2 runs" in msgs[-1] and not list((work / "proj" / "reports").glob("*/summary.json"))
            await b.close()
    assert not errs, errs


async def test_review_delete_buttons(review_work):
    errs = []
    with LiveServer(create_app(review_work / "out", workdir=review_work)) as srv:
        async with async_playwright() as p:
            b = await p.chromium.launch(channel="chrome")
            pg = await (await b.new_context(viewport={"width": 1500, "height": 1000})).new_page()
            pg.on("pageerror", lambda e: errs.append(str(e)))
            texts = []
            pg.on("dialog", lambda d: (texts.append(d.message), __import__("asyncio").ensure_future(d.accept())))
            await pg.goto(f"http://127.0.0.1:{srv.port}/review")
            await pg.wait_for_selector("#rows tr[data-id]")
            n = await pg.locator("#rows tr[data-id]").count()
            assert await pg.locator("#bulkDel").is_disabled()
            await pg.locator("#rows tr[data-id]").nth(1).click()
            gone = await pg.locator("#rows tr.sel").get_attribute("data-id")
            await pg.click("#delcase")                                                                   # delete the open case
            await pg.wait_for_function(f"document.querySelectorAll('#rows tr[data-id]').length === {n - 1}", timeout=8000)
            assert "come back" in texts[0]                                                               # designed suites warn about regeneration
            assert gone not in {c.id for c in TestSuite.model_validate_json((review_work / REL).read_text()).cases}
            for i in (0, 1):                                                                             # tick two, delete them together
                await pg.locator("#rows tr[data-id] input[type=checkbox]").nth(i).check()
            await pg.wait_for_function("document.querySelector('#bulkDel').textContent.includes('Delete 2')")
            await pg.click("#bulkDel")
            await pg.wait_for_function(f"document.querySelectorAll('#rows tr[data-id]').length === {n - 3}", timeout=8000)
            await b.close()
    assert not errs, errs


async def test_record_and_quality_delete_all_buttons(tmp_path):
    c = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    m = c.post("/api/test-suites", json={"name": "Shop", "url": "https://shop.example.com"}, headers=H).json()
    folder, b = tmp_path / "suites" / m["slug"], f"/api/test-suites/{m['slug']}"
    for n in ("one", "two"):
        p = ST.parse('def test_x(page):\n    page.goto("https://shop.example.com")\n    page.get_by_role("link", name="Home").click()\n')
        S.add_case(folder, n, "https://shop.example.com", p.steps, [])
    c.post(f"{b}/requirements", json={"title": "R one"}, headers=H)
    c.post(f"{b}/defects", json={"title": "d1"}, headers=H)
    errs, texts = [], []
    with LiveServer(create_app(tmp_path / "out", workdir=tmp_path)) as srv:
        base = f"http://127.0.0.1:{srv.port}"
        async with async_playwright() as p:
            br = await p.chromium.launch(channel="chrome")
            pg = await (await br.new_context(viewport={"width": 1440, "height": 1000})).new_page()
            pg.on("pageerror", lambda e: errs.append(str(e)) if "ViewTransition" not in str(e) else None)
            pg.on("dialog", lambda d: (texts.append(d.message), __import__("asyncio").ensure_future(d.accept())))
            await pg.goto(f"{base}/quality?suite={m['slug']}")
            await pg.wait_for_selector("#delallreq")
            await pg.click("#delallreq")
            await pg.wait_for_selector("text=No requirements yet")
            await pg.click(".tabs3 button[data-t=defects]")
            await pg.click("#delalldef")
            await pg.wait_for_selector("text=No defects yet")
            assert "Delete all 1 requirements" in texts[0] and "Delete all 1 defects" in texts[1]
            await pg.goto(f"{base}/record?suite={m['slug']}")
            await pg.wait_for_selector("#list .item")
            assert await pg.locator("#list .item").count() == 2
            await pg.click("#delalltests")
            await pg.wait_for_function("document.querySelectorAll('#list .item').length === 0", timeout=8000)
            assert await pg.locator("#delalltests").is_hidden()
            assert "Delete all 2 tests in “Shop”" in texts[2]
            await br.close()
    assert not errs, errs
    assert Q.requirements(folder) == [] and Q.defects(folder) == [] and S.load(folder).cases == []
