"""Recorder: steps, checks, generated Python, running, and the pass/failed it feeds the Results screen."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.fixture_server import FixtureServer
from uiauto.recorder import suite as suite_mod
from uiauto.recorder.checks import Obs, derive_checks, page_key
from uiauto.recorder.record import build_case, default_name, safe_name
from uiauto.recorder.steps import is_safe_locator, parse
from uiauto.web.server import create_app

SHOP = Path(__file__).parent / "fixtures" / "shop"


def raw_flow(base: str) -> str:
    return f'''import re
from playwright.sync_api import Page, expect


def test_example(page: Page) -> None:
    page.goto("{base}/index.html")
    page.get_by_placeholder("Search products").click()
    page.get_by_placeholder("Search products").fill("paintbrush")
    page.get_by_label("Gift wrap").check()
    page.get_by_role("button", name="Search").click()
'''


# ---- parsing ---------------------------------------------------------------------------------------------------
def test_parse_steps_are_readable_and_secrets_are_not_kept():
    raw = '''def test_x(page):
    page.goto("https://shop.example.com/login")
    page.get_by_label("Email").fill("a@b.com")
    page.get_by_label("Password").fill("s3cret!")
    page.get_by_role("button", name="Sign in").click()
    page.locator("#q").press("Enter")
    page.locator("#sel").select_option("b")
    page.get_by_text("Next").dblclick()
    with page.expect_popup() as p:
        page.get_by_text("Help").click()
    page1 = p.value
    page1.get_by_text("x").click()
'''
    p = parse(raw)
    d = [s.description for s in p.steps]
    assert d[0] == "Open https://shop.example.com/login"
    assert d[1] == 'Enter "a@b.com" in "Email" field'
    assert d[2] == "Enter the password in \"Password\" field"
    assert d[3] == 'Click on "Sign in" button'
    assert d[4].startswith("Press Enter in element #q")
    assert d[5] == 'Select "b" in element #sel'
    assert d[6] == 'Double-click on text "Next"'
    pw = p.steps[2]
    assert pw.secret and pw.value == "{{ENV:UIAUTO_PASSWORD}}"           # what gets stored
    assert len(p.steps) == 7 and len(p.warnings) >= 2                    # popup + page1 are reported, not guessed
    assert "s3cret" not in json.dumps([s.description for s in p.steps] + [s.value for s in p.steps])


def test_locator_allow_list():
    assert is_safe_locator('page.get_by_role("button", name="Go").first')
    assert is_safe_locator('page.locator(".a").filter(has_text=re.compile("x")).nth(1)')
    assert not is_safe_locator('page.evaluate("alert(1)")')
    assert not is_safe_locator('__import__("os").system("x")')
    assert not is_safe_locator('page.get_by_label(os.environ["X"])')


def test_names():
    assert safe_name("My Login Flow!") == "my_login_flow"
    assert safe_name("../../x") == "x"
    assert default_name("https://www.flipkart.com/") == "flipkart_flow"


def test_static_checks_without_replay():
    p = parse(raw_flow("http://h"))
    chk = derive_checks(p.steps, [None] * len(p.steps))
    kinds = [(c.kind, c.value) for c in chk]
    assert ("value", "paintbrush") in kinds and ("state", "checked") in kinds and ("url", "http://h/index.html") in kinds
    assert page_key("http://h/a/b?x=1#f") == "http://h/a/b"


def test_derived_checks_follow_the_replay():
    p = parse(raw_flow("http://h"))
    obs = [Obs("http://h/index.html", "Art Shop", "art shop"), None, Obs("http://h/index.html", "Art Shop", "", "paintbrush"),
           None, Obs("http://h/results.html?q=paintbrush", "Results", "showing results for paintbrush")]
    chk = derive_checks(p.steps, obs)
    assert [c.kind for c in chk if c.after == 4] == ["url", "title", "text"]      # the page after Search shows the typed word
    assert next(c for c in chk if c.kind == "text").value == "paintbrush"


# ---- end to end (real browser) ---------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def shop():
    with FixtureServer(SHOP) as s:
        yield s


def test_record_to_run_and_results(tmp_path, shop):
    base = f"http://127.0.0.1:{shop.port}"
    folder = tmp_path / "recorded_tests"
    res = build_case(folder, raw_flow(base), f"{base}/index.html", "search_paintbrush")
    assert res.steps == 5 and res.checks >= 5 and not res.warnings, res.warnings

    suite = suite_mod.load(folder)
    case = suite.cases[0]
    assert case.origin == "human" and case.steps[0].description == f"Open {base}/index.html"
    assert any(s.action == "expect" and s.expect.kind == "text" and s.data.value == "paintbrush" for s in case.steps)
    code = (folder / "test_search_paintbrush.py").read_text(encoding="utf-8")
    compile(code, "t.py", "exec")
    assert "def test_search_paintbrush(page: Page)" in code
    assert "# Step 3: Enter" in code and "to_contain_text('paintbrush'" in code

    client = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    suites = client.get("/api/suites").json()
    assert suites and suites[0]["cases"] == 1
    path = suites[0]["path"]

    # run from the Review screen: passes, and lands in Results
    r = client.post("/api/suite/run-case", json={"path": path, "case_id": "search_paintbrush"})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "passed", run
    assert run["tests"][0]["status"] == "passed"
    projects = client.get("/api/projects").json()
    assert projects and projects[0]["last"]["failed"] == 0
    tests = client.get("/api/project/run/tests", params={"project": run["project"], "run_id": run["run_id"]}).json()
    assert [(t["case_id"], t["status"]) for t in tests] == [("search_paintbrush", "passed")]

    # edit an expected value in the Review screen so the check no longer holds: the next run FAILS, with a reason
    got = client.get("/api/suite", params={"path": path}).json()
    step = next(s for s in got["suite"]["cases"][0]["steps"] if s["action"] == "expect" and s["expect"]["kind"] == "text")
    e = client.patch("/api/suite/case", json={"path": path, "case_id": "search_paintbrush", "if_match": got["etag"],
                                              "step_data": {step["n"]: "pencil"}})
    assert e.status_code == 200, e.text
    r2 = client.post("/api/suite/run-case", json={"path": path, "case_id": "search_paintbrush"}).json()
    assert r2["status"] == "failed" and r2["tests"][0]["status"] == "failed"
    assert r2["tests"][0]["message"]
    tests2 = client.get("/api/project/run/tests", params={"project": r2["project"], "run_id": r2["run_id"]}).json()
    assert tests2[0]["status"] == "failed" and tests2[0]["message"]
    for res, rows_ in ((run, tests), (r2, tests2)):      # a screenshot is kept for passed AND failed tests
        assert res["tests"][0]["screenshot"] and rows_[0]["screenshot"], res
        img = client.get(rows_[0]["screenshot"])
        assert img.status_code == 200 and img.content[1:4] == b"PNG"
    rows = client.get("/api/project/runs", params={"project": r2["project"]}).json()
    assert len(rows) >= 1 and rows[0]["totals"]["failed"] == 1

    # a goto address still cannot be edited
    goto_n = got["suite"]["cases"][0]["steps"][0]["n"]
    got2 = client.get("/api/suite", params={"path": path}).json()
    bad = client.patch("/api/suite/case", json={"path": path, "case_id": "search_paintbrush", "if_match": got2["etag"],
                                                "step_data": {goto_n: "http://evil.example"}})
    assert bad.status_code == 400


def test_recorded_password_never_written(tmp_path):
    raw = '''def test_x(page):
    page.goto("http://127.0.0.1:9/login")
    page.get_by_label("Password").fill("hunter2-secret")
'''
    res = build_case(tmp_path / "rt", raw, "http://127.0.0.1:9/login", "login", add_checks=False)
    blob = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "rt").iterdir() if p.is_file())
    assert "hunter2-secret" not in blob
    assert 'os.environ["UIAUTO_PASSWORD"]' in blob and res.steps == 2


def test_record_api_basics(tmp_path):
    c = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    assert c.post("/api/record", json={"url": "ftp://x.y"}).status_code == 400
    assert c.get("/record").status_code == 200
    assert c.get("/api/recordings").json() == []
    assert c.get("/api/recordings/Bad Name").status_code == 400
    assert c.get("/api/recordings/nope").status_code == 404


def test_exported_script_runs_standalone(tmp_path, shop):
    """The downloaded .py, copied into a fresh folder with nothing from this project, runs under plain pytest-playwright."""
    import io
    import subprocess
    import sys
    import zipfile

    base = f"http://127.0.0.1:{shop.port}"
    work = tmp_path / "work"
    build_case(work / "recorded_tests", raw_flow(base), f"{base}/index.html", "search_paintbrush")
    c = TestClient(create_app(tmp_path / "out", workdir=work))
    r = c.get("/api/recordings/search_paintbrush/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    code = r.text
    assert "from playwright.sync_api import Page, expect" in code and "uiauto" not in code
    fresh = tmp_path / "their_framework"
    fresh.mkdir()
    (fresh / "test_search_paintbrush.py").write_text(code, encoding="utf-8")
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--browser-channel", "chrome"],
                       cwd=fresh, capture_output=True, text=True, timeout=240)
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-500:]

    z = zipfile.ZipFile(io.BytesIO(c.get("/api/recordings.zip").content))
    assert {"test_search_paintbrush.py", "requirements.txt", "pytest.ini", "README.md"} <= set(z.namelist())
    assert c.get("/api/recordings/nope/export").status_code in (400, 404)
