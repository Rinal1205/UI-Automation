"""Requirements, the traceability matrix (RTM) and defects of a test suite."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from uiauto.recorder import quality as Q, steps as ST, suite as S
from uiauto.web.server import create_app
from test_review import LiveServer

H = {"X-Requested-With": "t"}


@pytest.fixture()
def client(tmp_path):
    return TestClient(create_app(tmp_path / "out", workdir=tmp_path))


def add(folder: Path, name: str, url: str, link: str) -> str:
    parsed = ST.parse(f'def test_x(page):\n    page.goto("{url}")\n    page.get_by_role("link", name="{link}").click()\n')
    assert not parsed.warnings
    return S.add_case(folder, name, url, parsed.steps, [])


@pytest.fixture()
def suite(client, tmp_path, site):
    url = site.app("/crawl/index.html")
    m = client.post("/api/test-suites", json={"name": "Local", "url": url}, headers=H).json()
    d = tmp_path / "suites" / m["slug"]
    add(d, "opens_a", url, "Page A")           # passes
    add(d, "opens_b", url, "Page B")           # passes
    add(d, "broken", url, "No such link")      # fails
    return {"slug": m["slug"], "dir": d, "url": url, "base": f"/api/test-suites/{m['slug']}"}


def post(client, path, body, method="post"):
    if method == "delete":
        return client.delete(path, headers=H)
    return getattr(client, method)(path, json=body, headers=H)


# ---------------------------------------------------------------- requirements -----------------------------------------
def test_requirements_get_ids_and_are_validated(client, suite):
    b = suite["base"]
    r = post(client, f"{b}/requirements", {"title": "A shopper can open Page A", "priority": "P0"})
    assert r.status_code == 201 and r.json()["id"] == "REQ-001"
    assert post(client, f"{b}/requirements", {"title": "Another"}).json()["id"] == "REQ-002"
    assert client.post(f"{b}/requirements", json={"title": "x"}).status_code == 403                  # guard header
    assert post(client, f"{b}/requirements", {"title": "a shopper can OPEN page a"}).status_code == 400   # duplicate
    assert post(client, f"{b}/requirements", {"title": "x", "priority": "P9"}).status_code == 400
    assert post(client, f"{b}/requirements", {"title": "   "}).status_code in (400, 422)
    assert client.post("/api/test-suites/nope/requirements", json={"title": "x"}, headers=H).status_code == 404
    assert post(client, f"{b}/requirements/REQ-002", {"title": "Renamed", "priority": "P2"}, "patch").json()["priority"] == "P2"
    assert post(client, f"{b}/requirements/REQ-009", {"title": "x"}, "patch").status_code == 404


# ---------------------------------------------------------------- the matrix -------------------------------------------
def test_links_are_saved_on_the_cases_and_drive_the_matrix(client, suite):
    b = suite["base"]
    post(client, f"{b}/requirements", {"title": "Open Page A"})
    post(client, f"{b}/requirements", {"title": "Open Page B"})
    post(client, f"{b}/requirements", {"title": "Nobody tests this"})
    assert post(client, f"{b}/requirements/REQ-001/cases", {"case_ids": ["opens_a", "broken"]}, "put").json() == {"changed": 2}
    assert post(client, f"{b}/requirements/REQ-002/cases", {"case_ids": ["opens_b"]}, "put").json() == {"changed": 1}
    assert post(client, f"{b}/requirements/REQ-001/cases", {"case_ids": ["ghost"]}, "put").status_code == 400
    stored = {c.id: c.trace.requirement_ids for c in S.load(suite["dir"]).cases}              # the same field the Designer uses
    assert stored == {"opens_a": ["REQ-001"], "opens_b": ["REQ-002"], "broken": ["REQ-001"]}
    m = client.get(f"{b}/rtm").json()
    by = {r["id"]: r for r in m["requirements"]}
    assert by["REQ-001"]["status"] == "not_run" and by["REQ-003"]["status"] == "not_covered"
    assert m["summary"]["coverage_pct"] == 67 and m["summary"]["not_covered"] == 1 and m["unlinked_cases"] == []
    # run everything: the requirements take their result from the latest run of their tests
    for cid in ("opens_a", "opens_b", "broken"):
        r = client.post(f"/api/recordings/{cid}/run", params={"suite": suite["slug"]})
        assert r.status_code == 200, r.text
    m = client.get(f"{b}/rtm").json()
    by = {r["id"]: r for r in m["requirements"]}
    assert by["REQ-002"]["status"] == "passed"                                                # all its tests passed
    assert by["REQ-001"]["status"] == "failed"                                                # one of its tests failed
    assert {c["id"]: c["result"] for c in by["REQ-001"]["cases"]} == {"opens_a": "passed", "broken": "failed"}
    assert m["summary"]["passed"] == 1 and m["summary"]["failed"] == 1
    # a requirement is unlinked from everything when it is deleted
    assert post(client, f"{b}/requirements/REQ-001", {}, "delete").json() == {"deleted": 1}
    assert S.load(suite["dir"]).cases[0].trace.requirement_ids == []
    assert {c["id"] for c in client.get(f"{b}/rtm").json()["unlinked_cases"]} == {"opens_a", "broken"}


def test_rtm_csv_is_safe_for_spreadsheets(client, suite):
    b = suite["base"]
    post(client, f"{b}/requirements", {"title": '=HYPERLINK("http://evil.test","click")'})
    post(client, f"{b}/requirements", {"title": "Normal"})
    post(client, f"{b}/requirements/REQ-002/cases", {"case_ids": ["opens_a"]}, "put")
    r = client.get(f"{b}/rtm.csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"] and r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8-sig")
    assert "'=HYPERLINK" in text and ",=HYPERLINK" not in text                                # a formula is shown as text
    assert "REQ-002,Normal,P1,not_run,opens_a" in text and "(no requirement)" in text         # tests with no requirement are listed too


# ---------------------------------------------------------------- defects ----------------------------------------------
def test_a_failed_run_becomes_a_defect_with_its_evidence(client, suite):
    b = suite["base"]
    post(client, f"{b}/requirements", {"title": "Open Page A"})
    post(client, f"{b}/requirements/REQ-001/cases", {"case_ids": ["broken"]}, "put")
    run = client.post("/api/recordings/broken/run", params={"suite": suite["slug"]}).json()
    assert run["status"] == "failed"
    d = post(client, f"{b}/defects", {"title": "Link to Page A is missing", "severity": "critical", "case_id": "broken", "run_id": run["run_id"]}).json()
    assert d["id"] == "DEF-001" and d["status"] == "open" and d["requirement_ids"] == ["REQ-001"]
    assert d["evidence"]["screenshot"].endswith(".png") and d["reason"] and "No such link" in d["error"]
    assert (suite["dir"] / "results" / d["evidence"]["screenshot"]).is_file()
    assert client.get(f"/files/suites/{suite['slug']}/results/{d['evidence']['screenshot']}").status_code == 200
    assert post(client, f"{b}/defects", {"title": "x", "case_id": "ghost"}).status_code == 400
    assert post(client, f"{b}/defects", {"title": "x", "severity": "huge"}).status_code == 400
    assert post(client, f"{b}/defects", {"title": "x", "case_id": "broken", "run_id": "../../x"}).status_code == 400
    assert post(client, f"{b}/defects", {"title": "x", "case_id": "broken", "run_id": ".."}).status_code == 400
    # the requirement now shows the open defect
    rq = client.get(f"{b}/rtm").json()["requirements"][0]
    assert rq["open_defects"] == ["DEF-001"] and rq["status"] == "failed"


def test_defect_life_cycle_is_recorded_and_retests_close_or_reopen_it(client, suite):
    b = suite["base"]
    d = post(client, f"{b}/defects", {"title": "Cannot open Page B", "case_id": "opens_b"}).json()
    did = d["id"]
    assert post(client, f"{b}/defects/{did}", {"status": "banana"}, "patch").status_code == 400
    r = post(client, f"{b}/defects/{did}", {"status": "in_progress", "assignee": "Asha", "note": "looking"}, "patch").json()
    assert r["status"] == "in_progress" and r["assignee"] == "Asha"
    assert [h["event"] for h in r["history"]][1:] == ["Status: open → in_progress", "Assigned to Asha", "Note: looking"]
    # fixed, then the test is run again: it passes, so the defect closes by itself
    post(client, f"{b}/defects/{did}", {"status": "fixed"}, "patch")
    run = client.post("/api/recordings/opens_b/run", params={"suite": suite["slug"]}).json()
    assert run["defect_updates"] == [f"{did} closed"]
    cur = client.get(f"{b}/defects").json()["defects"][0]
    assert cur["status"] == "closed" and "Retest passed" in cur["history"][-1]["event"]
    # a defect on a test that still fails is reopened by the next run
    d2 = post(client, f"{b}/defects", {"title": "Link missing", "case_id": "broken"}).json()
    post(client, f"{b}/defects/{d2['id']}", {"status": "fixed"}, "patch")
    run = client.post("/api/recordings/broken/run", params={"suite": suite["slug"]}).json()
    assert run["defect_updates"] == [f"{d2['id']} reopened"]
    assert next(x for x in client.get(f"{b}/defects").json()["defects"] if x["id"] == d2["id"])["status"] == "reopened"
    assert post(client, f"{b}/defects/{did}", {}, "delete").json() == {"deleted": 1}
    assert [x["id"] for x in client.get(f"{b}/defects").json()["defects"]] == [d2["id"]]


def test_apply_results_only_touches_fixed_defects_of_cases_that_ran(tmp_path):
    f = tmp_path
    for t, c in (("a", "c1"), ("b", "c2"), ("c", "c3"), ("d", "c4")):
        Q._write(f, Q.DEF_FILE, "defects", Q._read(f, Q.DEF_FILE, "defects") + [
            {"id": f"DEF-00{len(Q._read(f, Q.DEF_FILE, 'defects')) + 1}", "title": t, "severity": "major", "status": "fixed", "case_id": c, "history": [], "created_at": "", "updated_at": ""}])
    ds = Q._read(f, Q.DEF_FILE, "defects")
    ds[3]["status"] = "open"
    Q._write(f, Q.DEF_FILE, "defects", ds)
    notes = Q.apply_results(f, "r1", {"c1": "passed", "c2": "failed", "c4": "passed"})            # c3 did not run; c4's defect is not "fixed"
    assert notes == ["DEF-001 closed", "DEF-002 reopened"]
    assert [d["status"] for d in Q._read(f, Q.DEF_FILE, "defects")] == ["closed", "reopened", "fixed", "open"]


def test_defects_csv_and_unknown_suites(client, suite):
    b = suite["base"]
    post(client, f"{b}/defects", {"title": "+SUM(1+1)", "case_id": "opens_a"})
    text = client.get(f"{b}/defects.csv").content.decode("utf-8-sig")
    assert "DEF-001,'+SUM(1+1),major,open,opens_a" in text
    assert client.get("/api/test-suites/nope/defects").status_code == 404
    assert client.get("/api/test-suites/..%2f/defects").status_code in (400, 404)


# ---------------------------------------------------------------- the screen ------------------------------------------
async def test_quality_screen_end_to_end(client, suite, tmp_path):
    errs = []
    app = create_app(tmp_path / "out", workdir=tmp_path)
    with LiveServer(app) as srv:
        base = f"http://127.0.0.1:{srv.port}"
        async with async_playwright() as p:
            b = await p.chromium.launch(channel="chrome")
            pg = await (await b.new_context(viewport={"width": 1440, "height": 1000})).new_page()
            # Chrome itself reports an interrupted page-transition animation when we jump between screens fast: not our code
            pg.on("pageerror", lambda e: errs.append(str(e)) if "ViewTransition" not in str(e) else None)
            pg.on("dialog", lambda d: d.accept())
            await pg.goto(base + "/quality?suite=" + suite["slug"])
            await pg.wait_for_selector("#addreq")
            await pg.click("#addreq")
            await pg.fill("#rt", "A shopper can open Page A")
            await pg.click("dialog button[type=submit]")
            await pg.wait_for_selector("tr:has-text('REQ-001')")
            await pg.click("[data-link=REQ-001]")                                                # link tests in a dialog
            await pg.check("dialog input[value=opens_a]")
            await pg.click("dialog button[type=submit]")
            await pg.wait_for_selector("td .st:text('Not run')")                                   # the requirement now has a test, not yet run
            assert await pg.locator("td .tc:has-text('opens_a')").count() >= 1
            assert await pg.locator("text=Tests with no requirement (2)").count() == 1            # the gap list
            await pg.select_option("select[data-case=opens_b]", "REQ-001")                        # link from the gap list
            await pg.wait_for_selector("text=Tests with no requirement (1)")

            await pg.click(".tabs3 button[data-t=defects]")                                      # log a defect
            await pg.click("#newdef")
            await pg.fill("#dt", "Page A does not open")
            await pg.select_option("#dc", "opens_a")
            await pg.click("dialog button[type=submit]")
            await pg.wait_for_selector("dialog h2:has-text('DEF-001')")                          # the new defect opens
            await pg.click("dialog [data-s=in_progress]")
            await pg.wait_for_selector("dialog .ds.in_progress")
            await pg.click("dialog [data-s=fixed]")
            await pg.wait_for_selector("dialog .ds.fixed")
            assert "Run its test again" in await pg.locator("dialog").inner_text()
            await pg.click("dialog #x")
            await pg.wait_for_selector("tr.clk:has-text('DEF-001')")
            await pg.screenshot(path=str(tmp_path / "quality.png"), full_page=True)

            # a failed test offers a one-click way to log it
            r = client.post("/api/recordings/broken/run", params={"suite": suite["slug"]}).json()
            await pg.goto(base + f"/results?project=suites/{suite['slug']}&run={r['run_id']}")
            await pg.wait_for_selector("a:has-text('Log as a defect')")
            await pg.click("a:has-text('Log as a defect')")
            await pg.wait_for_selector("dialog #dt")
            assert await pg.input_value("#dt") == "Test failed: Broken"
            assert await pg.input_value("#dc") == "broken"
            await pg.click("dialog button[type=submit]")
            await pg.wait_for_selector("dialog h2:has-text('DEF-002')")
            assert "Screenshot taken when the test failed" in await pg.locator("dialog .ev img").get_attribute("alt")
            await b.close()
    assert not errs, errs
    ds = Q.defects(suite["dir"])
    assert [d["id"] for d in ds] == ["DEF-001", "DEF-002"] and ds[1]["evidence"]["screenshot"] and ds[1]["requirement_ids"] == []
