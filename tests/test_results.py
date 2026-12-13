"""Results screen: API rules and the screen itself (docs/specs/04-phase4-reporter.md, P4-FR-40..42)."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from test_reporter import heal, run, tcase
from test_review import LiveServer, until
from uiauto.automator.models import HealingProposal
from uiauto.reporter import gate
from uiauto.reporter.build import build_report
from uiauto.reporter.history import SQLiteHistory
from uiauto.web.server import create_app

ENV = "http://app.test"
EVIL = '<img src=x onerror="window.__xss=1"><script>window.__xss=2</script>'


def write_results(proj: Path, rr, heals=None):
    d = proj / "results"
    d.mkdir(parents=True, exist_ok=True)
    (d / "run_result.json").write_text(rr.model_dump_json(indent=2), encoding="utf-8")
    (d / "healing.json").write_text(HealingProposal(run_id=rr.run_id, heals=heals or []).model_dump_json(), encoding="utf-8")


def make_project(tmp: Path, hostile=False) -> Path:
    proj = tmp / "proj"
    proj.mkdir()
    h = SQLiteHistory(proj / "history.sqlite")
    pol = gate.GatePolicy(rules=["p0_pass_rate == 100"])
    title = EVIL if hostile else "Flaky case"
    specs = [
        (0, "v1", [tcase("a", "passed", "P0"), tcase("b", "passed"), tcase("c", "passed", title=title)]),
        (10, "v2", [tcase("a", "failed", "P0", err=("assertion", "Expected x")), tcase("b", "passed"), tcase("c", "passed", title=title)]),
        (20, "v2", [tcase("a", "passed", "P0"), tcase("b", "passed_healed"), tcase("c", "flaky", title=title)]),
    ]
    for i, (minutes, version, tests) in enumerate(specs):
        rr = run(f"2026-01-01T12-{minutes:02d}-00", tests, minutes=minutes)
        write_results(proj, rr, [heal("b")] if i == 2 else [])
        build_report(proj / "results", proj / "reports", h, policy=pol, app_version=version)
    h.close()
    (proj / "generated").mkdir()
    (proj / "generated" / "locators.json").write_text(json.dumps({
        "app_p_authenticated::cmp_1": {"descriptor": {"type": "button", "name": "Save"},
                                       "locators": [{"strategy": "test_id", "args": {}, "value": "page.get_by_test_id('a')"}]}}), encoding="utf-8")
    return proj


@pytest.fixture()
def work(tmp_path):
    make_project(tmp_path)
    return tmp_path


@pytest.fixture()
def client(work):
    return TestClient(create_app(work / "out", workdir=work))


# ---- projects and runs ------------------------------------------------------------------------------------------
def test_projects_and_runs_are_listed_newest_first(client):
    projects = client.get("/api/projects").json()
    assert [p["path"] for p in projects] == ["proj"] and projects[0]["runs"] == 3 and projects[0]["has_history"]
    runs = client.get("/api/project/runs", params={"project": "proj"}).json()
    assert [r["run_id"] for r in runs] == ["2026-01-01T12-20-00", "2026-01-01T12-10-00", "2026-01-01T12-00-00"]
    assert runs[1]["gate"] == "fail" and [x["case_id"] for x in runs[1]["regressions"]] == ["a"] and runs[1]["rates"]["p0_pass_rate"] == 0.0
    assert runs[0]["gate"] == "pass" and runs[0]["healing"]["count"] == 1 and runs[0]["report"].startswith("/files/proj/reports/")


def test_trends_cover_the_window_and_environments(client):
    t = client.get("/api/project/trends", params={"project": "proj", "window": 30}).json()
    assert t["environments"] == [ENV] and t["environment"] == ENV
    assert [r["pass_rate"] for r in t["trends"]["runs"]] == [100.0, 66.7, 100.0]
    assert [r["heal_rate"] for r in t["trends"]["runs"]] == [0.0, 0.0, 33.3]          # computed from the recorded heals: 1 of 3 tests
    assert client.get("/api/project/trends", params={"project": "proj", "environment": "http://nope"}).json()["environment"] == ENV   # unknown env falls back


def test_a_project_without_history_has_no_trends(tmp_path):
    proj = tmp_path / "p"
    write_results(proj, run("r1", [tcase("a", "passed")]))
    c = TestClient(create_app(tmp_path / "o", workdir=tmp_path))
    assert c.get("/api/projects").json()[0]["path"] == "p"
    t = c.get("/api/project/trends", params={"project": "p"}).json()
    assert t["trends"] is None and t["environments"] == []
    assert c.get("/api/project/flaky", params={"project": "p", "environment": ENV}).json() == []


# ---- flaky and quarantine -------------------------------------------------------------------------------------------
def test_flaky_tests_can_be_quarantined_and_released(client, work):
    rows = client.get("/api/project/flaky", params={"project": "proj", "environment": ENV}).json()
    assert {r["case_id"] for r in rows} >= {"a", "c"} and all(not r["quarantined"] for r in rows)
    r = client.post("/api/project/quarantine", json={"project": "proj", "environment": ENV, "case_id": "a", "quarantine": True, "reason": "timing"})
    assert r.status_code == 200
    h = SQLiteHistory(work / "proj" / "history.sqlite")
    assert h.quarantined(ENV) == {"a": "timing"}
    row = next(x for x in client.get("/api/project/flaky", params={"project": "proj", "environment": ENV}).json() if x["case_id"] == "a")
    assert row["quarantined"] and row["reason"] == "timing"
    client.post("/api/project/quarantine", json={"project": "proj", "environment": ENV, "case_id": "a", "quarantine": False})
    assert h.quarantined(ENV) == {}


@pytest.mark.parametrize("bad", ["a b", "x;drop", "", "../etc", "x" * 200])
def test_quarantine_rejects_odd_case_ids(client, bad):
    assert client.post("/api/project/quarantine", json={"project": "proj", "environment": ENV, "case_id": bad, "quarantine": True}).status_code in (400, 422)


# ---- heal review: same code path as the command line ------------------------------------------------------------------------
def test_heals_are_listed_with_their_evidence(client):
    d = client.get("/api/project/heals", params={"project": "proj"}).json()
    assert d["can_apply"] and len(d["heals"]) == 1
    h = d["heals"][0]
    assert h["status"] == "applied_in_run" and h["title"] == "Case b" and h["new"].startswith("page.get_by_role")


def test_accepting_a_heal_updates_the_locators_like_the_cli_does(client, work):
    r = client.post("/api/project/heals/h_b/accept", json={"project": "proj"})
    assert r.status_code == 200 and r.json()["status"] == "accepted" and "get_by_role" in r.json()["diff"]
    loc = json.loads((work / "proj" / "generated" / "locators.json").read_text())["app_p_authenticated::cmp_1"]["locators"]
    assert loc[0]["value"].startswith("page.get_by_role('button'") and len(loc) == 1       # healed locator first; the broken one is gone
    assert client.get("/api/project/heals", params={"project": "proj"}).json()["heals"][0]["status"] == "accepted"


def test_rejecting_a_heal_is_remembered(client, work):
    assert client.post("/api/project/heals/h_b/reject", json={"project": "proj"}).json()["status"] == "rejected"
    rej = json.loads((work / "proj" / "generated" / "healing_rejected.json").read_text())
    assert rej[0]["component_key"] == "app_p_authenticated::cmp_1" and rej[0]["heal_id"] == "h_b"


def test_heal_errors(client, work):
    assert client.post("/api/project/heals/h_nope/accept", json={"project": "proj"}).status_code == 404
    assert client.post("/api/project/heals/bad id!/accept", json={"project": "proj"}).status_code in (400, 404, 422)
    (work / "proj" / "generated" / "locators.json").unlink()
    r = client.post("/api/project/heals/h_b/accept", json={"project": "proj"})
    assert r.status_code == 409 and "generated" in r.json()["detail"]
    assert client.get("/api/project/heals", params={"project": "proj"}).json()["can_apply"] is False


# ---- files: reports and evidence only ----------------------------------------------------------------------------------------
def test_reports_are_served_with_a_strict_policy(client):
    run_id = "2026-01-01T12-20-00"
    r = client.get(f"/files/proj/reports/{run_id}/index.html")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "sandbox" in csp and r.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/files/proj/reports/{run_id}/summary.json").status_code == 200
    assert client.get(f"/files/proj/reports/{run_id}/badges/status.svg").headers["content-security-policy"].startswith("default-src 'none'")


@pytest.mark.parametrize("path", [
    "proj/results/run_result.json", "proj/results/healing.json", "proj/history.sqlite", "proj/generated/locators.json",
    "proj/reports/../results/run_result.json", "proj/reports/2026-01-01T12-20-00/../../history.sqlite", "../outside.html",
    "proj/reports/2026-01-01T12-20-00/index.html/../../../../history.sqlite", "proj\\reports\\x\\index.html", "proj/results/evidence/../run_result.json",
    "proj/results/evidence/x.html", "proj/reports/x/evil.js", "etc/passwd", ""])
def test_nothing_else_can_be_fetched(client, path):
    assert client.get(f"/files/{path}").status_code in (404, 405)


def test_evidence_files_are_served_by_extension(client, work):
    ev = work / "proj" / "results" / "evidence" / "a" / "attempt-1"
    ev.mkdir(parents=True)
    (ev / "screenshot.png").write_bytes(b"\x89PNG fake")
    (ev / "trace.zip").write_bytes(b"PK fake")
    (ev / "notes.txt").write_text("x")
    assert client.get("/files/proj/results/evidence/a/attempt-1/screenshot.png").headers["content-type"] == "image/png"
    assert client.get("/files/proj/results/evidence/a/attempt-1/trace.zip").status_code == 200
    assert client.get("/files/proj/results/evidence/a/attempt-1/notes.txt").status_code == 404


@pytest.mark.parametrize("project", ["../x", "/etc", "nope", "", "proj/../..", "a\x00b"])
def test_projects_outside_the_work_folder_are_refused(client, project):
    for url in ("/api/project/runs", "/api/project/trends", "/api/project/heals"):
        assert client.get(url, params={"project": project}).status_code in (400, 404, 422)


def test_results_page_and_nav(client):
    r = client.get("/results")
    assert r.status_code == 200 and "Results" in r.text
    # every screen, Explore included, builds its top bar from the shared script
    assert '/static/common.js' in client.get("/").text and 'nav("/")' in client.get("/").text
    nav = client.get("/static/common.js").text
    assert '["/review"' in nav and '["/results"' in nav and '["/record"' in nav


# ---- the screen, in a real browser ----------------------------------------------------------------------------------------------
async def test_results_screen_end_to_end(tmp_path):
    make_project(tmp_path, hostile=True)
    work = tmp_path
    with LiveServer(create_app(work / "out", workdir=work)) as srv:
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chrome")
            page = await b.new_page(viewport={"width": 1400, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(f"http://127.0.0.1:{srv.port}/results")

            # the first view is every test case with its latest result; a hostile title is shown as text
            await page.wait_for_selector("#caselist tbody tr")
            assert await page.locator("#caselist tbody tr").count() == 3
            first = await page.locator("#caselist").inner_text()
            assert "Passed" in first and "Flaky" in first and EVIL in first
            assert await page.evaluate("window.__xss") is None

            # the Show filter splits passed from failed; the Environment and Runs-shown selectors are gone
            assert await page.locator("#env").count() == 0 and await page.locator("#win").count() == 0
            assert [o.strip() for o in await page.locator("#show option").all_inner_texts()] == ["All (3)", "Passed (2)", "Failed (0)", "Flaky (1)"]
            await page.select_option("#show", "passed")
            assert await page.locator("#caselist tbody tr[data-run]").count() == 2
            await page.select_option("#show", "failed")
            assert "No failed test cases" in await page.locator("#caselist").inner_text()
            await page.select_option("#show", "all")
            assert await page.locator("#caselist tbody tr[data-run]").count() == 3

            # runs: newest first, with the report in a sandboxed frame
            await page.click('#tabs [data-t="runs"]')
            await page.wait_for_selector("#runlist tbody tr")
            assert await page.locator("#runlist tbody tr").count() == 3
            assert "gate passed" in await page.locator("#runlist tbody tr").first.inner_text()
            assert await page.get_attribute("iframe.report", "sandbox") == ""
            frame = page.frame_locator("iframe.report")
            await frame.locator("h1").wait_for()
            assert await frame.locator("h1").inner_text() == "Test report"
            await page.select_option("#show", "failed")                                        # only the run in which a test failed
            assert await page.locator("#runlist tbody tr[data-id]").count() == 1
            await page.select_option("#show", "all")
            await page.locator("#runlist tbody tr").nth(1).click()
            assert "gate failed" in await page.locator("#runlist tbody tr.sel").inner_text()
            assert "failed: p0_pass_rate == 100" in await page.locator("#content").inner_text()

            # trends: four charts with the guidance's anatomy
            await page.click('#tabs [data-t="trends"]')
            await page.wait_for_selector("#c1 svg")
            assert await page.locator("#content svg").count() == 3                             # coverage has no data: an empty state, not an empty chart
            assert "100%" in await page.locator("#c1 svg").text_content()                       # axis reaches the labelled values
            assert await page.locator("#c1 svg path.line").count() == 1
            assert await page.locator("#c1 svg .endlabel").text_content() == "100%"             # the last value is labelled, and only that one
            box = await page.locator("#c1 svg rect[fill=transparent]").bounding_box()
            await page.mouse.move(box["x"] + 2, box["y"] + box["height"] / 2)                 # hover near the first run: crosshair snaps to it
            await page.wait_for_selector("#c1 .tt", state="visible")
            assert "100%" in await page.locator("#c1 .tt").inner_text()
            await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)  # the middle run had 66.7%
            assert "66.7%" in await page.locator("#c1 .tt").inner_text()
            await page.locator("#c2 svg").focus()                                             # keyboard reaches the same readout
            await page.keyboard.press("ArrowLeft")
            assert await page.locator("#c2 .tt").is_visible()
            await page.click("#c1 button.sm")                                                 # table view carries every value
            assert "66.7%" in await page.locator("#c1 .tbl").inner_text()
            assert "No coverage data" in await page.locator("#c4").inner_text()               # honest empty state

            # flaky: hostile title is shown as text; quarantine writes to history
            await page.click('#tabs [data-t="flaky"]')
            await page.wait_for_selector("[data-q]")
            assert EVIL in await page.locator("#content").inner_text()
            assert await page.evaluate("window.__xss") is None
            await page.locator('[data-q="a"]').click()
            assert await until(lambda: SQLiteHistory(work / "proj" / "history.sqlite").quarantined(ENV).get("a") is not None)
            await page.wait_for_selector('[data-q="a"][data-on="0"]')

            # heals: accept through the screen changes the generated tests
            await page.click('#tabs [data-t="heals"]')
            await page.wait_for_selector("[data-h]")
            await page.click('[data-h="h_b"][data-a="accept"]')
            assert await until(lambda: "get_by_role" in (work / "proj" / "generated" / "locators.json").read_text())
            await page.wait_for_selector("#content pre")
            assert not errors, errors
            await b.close()


async def test_empty_results_folder_explains_what_to_do(tmp_path):
    with LiveServer(create_app(tmp_path / "out", workdir=tmp_path)) as srv:
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chrome")
            page = await b.new_page()
            await page.goto(f"http://127.0.0.1:{srv.port}/results")
            await page.wait_for_selector("#content .empty")
            assert "uiauto run" in await page.locator("#content").inner_text()
            await b.close()


def test_report_start_time_is_in_local_time_not_utc():
    """A person compares the report with their own clock, so the start time is printed in the machine's timezone."""
    from datetime import datetime, timezone
    from uiauto.reporter.render import local_stamp
    from uiauto.web.results_api import localize_report
    start = datetime(2026, 12, 7, 16, 34, 18, tzinfo=timezone.utc)
    want = start.astimezone().isoformat(sep=" ", timespec="seconds")
    assert local_stamp(start) == want and "T" not in want
    old = '<div class="mute">run_1 · 30.0s · 2026-12-07T16:34:18+00:00</div>'     # a report written before the fix
    out = localize_report(old)
    assert want in out and "T16:34:18" not in out
    assert localize_report("<p>no stamp here</p>") == "<p>no stamp here</p>"


def test_cases_endpoint_gives_each_test_its_latest_result_and_runs_name_their_tests(client):
    cases = client.get("/api/project/cases", params={"project": "proj"}).json()
    by = {c["case_id"]: c for c in cases}
    assert set(by) == {"a", "b", "c"}
    assert by["a"]["status"] == "passed" and by["a"]["runs"] == 3 and by["a"]["passed"] == 2      # it failed once, in the middle run
    assert by["b"]["status"] == "passed_healed" and by["c"]["status"] == "flaky"
    assert all(c["run_id"] == "2026-01-01T12-20-00" and c["started_at"] for c in cases)           # latest run for all three
    runs = client.get("/api/project/runs", params={"project": "proj"}).json()
    assert [t["case_id"] for t in runs[0]["tests"]] == ["a", "b", "c"] and runs[0]["totals"]["total"] == 3


def test_a_failing_test_is_listed_before_passing_ones(tmp_path):
    proj = make_project(tmp_path)
    h = SQLiteHistory(proj / "history.sqlite")
    rr = run("2026-01-01T12-30-00", [tcase("a", "failed", "P0", err=("assertion", "Expected x")), tcase("b", "passed"), tcase("c", "passed")], minutes=30)
    write_results(proj, rr)
    build_report(proj / "results", proj / "reports", h, policy=gate.GatePolicy(rules=[]), app_version="v3")
    h.close()
    cases = TestClient(create_app(tmp_path / "out", workdir=tmp_path)).get("/api/project/cases", params={"project": "proj"}).json()
    assert [c["case_id"] for c in cases][0] == "a" and cases[0]["status"] == "failed" and cases[0]["message"] == "Expected x"
    assert {c["status"] for c in cases[1:]} <= {"passed", "passed_healed"}
