"""Why a test failed: possible reasons on the Results screen (src/uiauto/reporter/diagnose.py and its callers).

The messages below are real Playwright failures, trimmed, so the rules are checked against what the tool actually reports.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from test_review import LiveServer
from uiauto.automator.models import HealingProposal
from uiauto.recorder.runs import junit_to_result
from uiauto.reporter import diagnose as D
from uiauto.reporter.build import build_report
from uiauto.reporter.history import SQLiteHistory
from uiauto.web.server import create_app

CALL_NOT_FOUND = '''playwright._impl._errors.TimeoutError: Locator.click: Timeout 30000ms exceeded.
Call log:
  - waiting for get_by_role("button", name="Submit order")'''
CALL_DISABLED = '''playwright._impl._errors.TimeoutError: Locator.click: Timeout 3000ms exceeded.
Call log:
  - waiting for get_by_role("button", name="Disabled one")
    - locator resolved to <button disabled>Disabled one</button>
  - attempting click action
    2 × waiting for element to be visible, enabled and stable
      - element is not enabled'''
CALL_COVERED = '''playwright._impl._errors.TimeoutError: Locator.click: Timeout 3000ms exceeded.
Call log:
  - waiting for get_by_role("button", name="Covered")
    - locator resolved to <button id="covered">Covered</button>
  - attempting click action
      - <div id="ov">overlay</div> intercepts pointer events'''
CALL_HIDDEN = '''playwright._impl._errors.TimeoutError: Locator.click: Timeout 3000ms exceeded.
Call log:
  - waiting for get_by_role("button", name="Menu")
    - locator resolved to <button>Menu</button>
      - element is not visible'''
STRICT = '''playwright._impl._errors.Error: Locator.click: Error: strict mode violation: get_by_role("button", name="Twin") resolved to 2 elements:
    1) <button>Twin</button> aka get_by_role("button", name="Twin").first'''
URL = '''AssertionError: Page URL expected to be 're.compile('^http://127\\\\.0\\\\.0\\\\.1:1/other')'
Actual value: http://127.0.0.1:55611/
Call log:
  - Expect "to_have_url" with timeout 5000ms'''
VALUE = '''AssertionError: Locator expected to have Value 'Bob'
Actual value: Alice
Call log:
  - Expect "to_have_value" get_by_label("Name") with timeout 5000ms'''
DNS = '''playwright._impl._errors.Error: Page.goto: net::ERR_NAME_NOT_RESOLVED at http://no-such-host.invalid/
Call log:
  - navigating to "http://no-such-host.invalid/", waiting until "load"'''
REFUSED = "playwright._impl._errors.Error: Page.goto: net::ERR_CONNECTION_REFUSED at http://localhost:9/"
GOTO_SLOW = '''playwright._impl._errors.TimeoutError: Page.goto: Timeout 30000ms exceeded.
Call log:
  - navigating to "https://slow.example/", waiting until "load"'''
CLOSED = "playwright._impl._errors.TargetClosedError: Target page, context or browser has been closed"
ENVVAR = "KeyError: 'UIAUTO_PASSWORD'"
NOBROWSER = "playwright._impl._errors.Error: BrowserType.launch: Executable doesn't exist at C:\\x\\chrome.exe\nRun: playwright install"


@pytest.mark.parametrize("text,headline,category,top", [
    (CALL_NOT_FOUND, 'Could not find the "Submit order" button', "locator", "The page has changed"),
    (CALL_DISABLED, 'The "Disabled one" button is disabled', "assertion", "earlier step was skipped"),
    (CALL_COVERED, "something is covering it", "assertion", "pop-up, cookie banner"),
    (CALL_HIDDEN, "is hidden", "assertion", "collapsed menu"),
    (STRICT, '2 elements match the "Twin" button', "locator", "more than one matching element"),
    (URL, "page address is not what the test expected", "assertion", "redirected"),
    (VALUE, "field does not hold the expected value", "assertion", "formatted, masked"),
    (DNS, "address could not be found", "navigation", "misspelled"),
    (REFUSED, "Nothing is listening", "navigation", "not running"),
    (GOTO_SLOW, "page took too long to load", "timeout", "slow"),
    (CLOSED, "closed before the test finished", "environment", "closed by hand"),
    (ENVVAR, "UIAUTO_PASSWORD is not set", "auth", "never saved in the test file"),
    (NOBROWSER, "browser needed to run the test is not installed", "environment", "playwright install"),
])
def test_real_failures_get_the_right_explanation(text, headline, category, top):
    d = D.diagnose("unknown", text.splitlines()[0], text)
    assert headline in d["headline"], d["headline"]
    assert d["category"] == category
    first = d["reasons"][0]
    assert first["likelihood"] == "most likely" and top in " ".join([first["reason"], *first["tries"]]), first
    assert 1 <= len(d["reasons"]) <= 5 and all(r["tries"] is not None for r in d["reasons"])


def test_facts_carry_expected_actual_and_cover_blocker():
    v = {f["label"]: f["value"] for f in D.diagnose("assertion", "", VALUE)["facts"]}
    assert v["Expected"] == "Bob" and v["Actual"] == "Alice"
    u = {f["label"]: f["value"] for f in D.diagnose("assertion", "", URL)["facts"]}
    assert u["Expected"] == "http://127.0.0.1:1/other" and u["Actual"] == "http://127.0.0.1:55611/"      # readable, not a regex
    c = {f["label"]: f["value"] for f in D.diagnose("assertion", "", CALL_COVERED)["facts"]}
    assert 'id="ov"' in c["Covered by"]


def test_the_last_locator_in_a_chain_is_the_one_described():
    assert D.describe('get_by_role("dialog", name="Your cart").get_by_role("button", name="Close")') == 'the "Close" button'
    assert D.describe('get_by_text("Hi").get_by_role("button", name="Go")') == 'the "Go" button'
    assert D.describe('get_by_label("Email")') == 'the "Email" field'
    assert D.describe('locator("#x")') == "the element '#x'"


def test_a_frame_that_is_not_found_is_called_out():
    t = 'playwright._impl._errors.TimeoutError: Locator.click: Timeout 3000ms exceeded.\nCall log:\n  - waiting for locator("iframe[title=\\"zzz\\"]").content_frame.get_by_role("button", name="Inner")'
    assert "embedded frame" in D.diagnose("locator", "", t)["headline"]


@pytest.mark.parametrize("code,expect", [("component_missing", "not found any more"), ("assertion_not_healed", "never repaired"),
                                          ("meaning_changed", "different now"), ("ambiguous_match", "equally like")])
def test_automator_failures_are_explained(code, expect):
    msgs = {"component_missing": "Save: locator matched no unique element", "assertion_not_healed": "Total: not found, and assertions are never healed",
            "meaning_changed": "Save: could not be found again (meaning_changed, best score 0.4)", "ambiguous_match": "Edit: could not be found again (ambiguous_match, best score 0.9)"}
    d = D.diagnose("locator", msgs[code])
    assert expect in d["headline"] + " " + " ".join(r["reason"] for r in d["reasons"])


@pytest.mark.parametrize("cause", ["locator", "assertion", "timeout", "navigation", "auth", "environment", "data", "unknown", "something-new"])
def test_an_unrecognised_error_still_gets_helpful_advice(cause):
    d = D.diagnose(cause, "weird message nobody planned for")
    assert d["headline"] and d["reasons"] and d["reasons"][0]["tries"]


@pytest.mark.parametrize("text,kind", [(CALL_NOT_FOUND, "locator:component_missing"), (CALL_DISABLED, "action"), (CALL_COVERED, "action"),
                                       (STRICT, "locator:ambiguous_match"), (URL, "assertion"), (VALUE, "assertion"), (DNS, "navigation"),
                                       (GOTO_SLOW, "timeout"), (CLOSED, "environment"), (ENVVAR, "config"), ("AssertionError: boom", "assertion")])
def test_failures_are_filed_under_the_right_cause(text, kind):
    assert D.error_type(text) == kind


# ---- secrets never reach a saved log ---------------------------------------------------------------------------------
def test_redact_removes_environment_dumps_and_secret_values():
    env = {"MY_API_TOKEN": "tok-abcdef-123456", "UIAUTO_PASSWORD": "Sup3r-secret!", "LANG": "en_US.UTF-8", "FLAG_ENABLED": "true"}
    text = "self = environ({'MY_API_TOKEN': 'tok-abcdef-123456', 'LANG': 'x'})\nfill('Sup3r-secret!') and tok-abcdef-123456\nflag true\x1b[31mred\x1b[0m"
    out = D.redact(text, env)
    assert "tok-abcdef-123456" not in out and "Sup3r-secret!" not in out and "environ(" not in out
    assert "flag true" in out and "\x1b" not in out                              # harmless values and plain words survive


# ---- a failed recorded run: the log, the step, the type ------------------------------------------------------------------
JUNIT = '''<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" tests="2" failures="1">
<testcase classname="test_flow" name="test_flow[chromium]" time="31.2"><failure message="playwright._impl._errors.TimeoutError: Locator.click: Timeout 30000ms exceeded.
Call log:
  - waiting for get_by_role(&quot;button&quot;, name=&quot;Submit order&quot;)">page = &lt;Page url='http://app.test/'&gt;

    def test_flow(page: Page) -&gt; None:
        # Step 1: Open http://app.test/
        page.goto("http://app.test/")
        # Step 2: Enter "Alice" in "Name" field
        page.get_by_label("Name").fill("Alice")
        # Step 3: Click on "Submit order" button
&gt;       page.get_by_role("button", name="Submit order").click()

test_flow.py:6:
_ _ _ _ _
self = environ({'MY_API_TOKEN': 'tok-abcdef-123456', 'PATH': 'C:\\\\x'})
E       playwright._impl._errors.TimeoutError: Locator.click: Timeout 30000ms exceeded.
E       Call log:
E         - waiting for get_by_role("button", name="Submit order")
E         - token tok-abcdef-123456 was used
</failure></testcase>
<testcase classname="test_flow" name="test_ok[chromium]" time="1.0"/></testsuite></testsuites>'''
TEST_FILE = '''def test_flow(page):
    # Step 1: Open http://app.test/
    page.goto("http://app.test/")
    # Step 2: Enter "Alice" in "Name" field
    page.get_by_label("Name").fill("Alice")
    # Step 3: Click on "Submit order" button
    page.get_by_role("button", name="Submit order").click()
'''
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000a49444154789c6300010000050001d1d5ddca0000000049454e44ae426082")


def seed(tmp: Path, monkeypatch) -> Path:
    """A project holding one failed run, produced by the same functions a real recorded run uses."""
    monkeypatch.setenv("MY_API_TOKEN", "tok-abcdef-123456")
    proj = tmp / "proj"
    results, run_id = proj / "results", "2026-12-09T10-00-00"
    ev = results / "evidence" / run_id / "test-flow-py-test-flow-chromium"
    ev.mkdir(parents=True)
    (ev / "test-failed-1.png").write_bytes(PNG)
    (proj / "test_flow.py").write_text(TEST_FILE, encoding="utf-8")
    (proj / "j.xml").write_text(JUNIT, encoding="utf-8")
    started = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    rr = junit_to_result(proj / "j.xml", results, {"test_flow": ("flow", "P1", []), "test_ok": ("ok", "P2", [])}, run_id, started, "http://app.test", "chrome", tests_dir=proj)
    for t in rr.tests:
        t.title = t.case_id.title()
    (results / "run_result.json").write_text(rr.model_dump_json(indent=2), encoding="utf-8")
    (results / "healing.json").write_text(HealingProposal(run_id=run_id).model_dump_json(), encoding="utf-8")
    h = SQLiteHistory(proj / "history.sqlite")
    try:
        build_report(results, proj / "reports", h)
    finally:
        h.close()
    return proj


def test_a_failed_run_keeps_a_safe_log_the_step_and_a_precise_type(tmp_path, monkeypatch):
    proj = seed(tmp_path, monkeypatch)
    rr = json.loads((proj / "results" / "run_result.json").read_text(encoding="utf-8"))
    t = next(x for x in rr["tests"] if x["case_id"] == "flow")
    err, ev = t["attempts"][-1]["error"], t["attempts"][-1]["evidence"]
    assert err["type"] == "locator:component_missing" and err["step_n"] == 3
    assert "tok-abcdef-123456" not in err["message"]
    log = (proj / "results" / ev["log"]).read_text(encoding="utf-8")
    assert 'Failed at: Step 3: Click on "Submit order" button' in log
    assert 'Statement: page.get_by_role("button", name="Submit order").click()' in log
    assert "Call log:" in log and 'waiting for get_by_role("button", name="Submit order")' in log
    assert "tok-abcdef-123456" not in log and "environ(" not in log and "C:\\x" not in log          # no secret, no environment dump
    assert ev["screenshot"].endswith("test-failed-1.png")
    assert next(x for x in rr["tests"] if x["case_id"] == "ok")["status"] == "passed"


@pytest.fixture
def client(tmp_path, monkeypatch):
    proj = seed(tmp_path, monkeypatch)
    return TestClient(create_app(tmp_path / "out", workdir=tmp_path)), proj


def test_the_results_api_returns_reasons_for_failures_only(client):
    c, _ = client
    rows = {r["case_id"]: r for r in c.get("/api/project/cases", params={"project": "proj"}).json()}
    f, ok = rows["flow"], rows["ok"]
    assert "diagnosis" not in ok and "detail" not in ok
    d = f["diagnosis"]
    assert 'Could not find the "Submit order" button' in d["headline"] and d["failed_at"] == 'Step 3: Click on "Submit order" button'
    assert d["reasons"][0]["likelihood"] == "most likely"
    assert f["links"]["screenshot"].startswith("/files/proj/results/evidence/") and f["links"]["log"].endswith("failure.log")
    assert "tok-abcdef-123456" not in json.dumps(f)
    assert c.get(f["links"]["log"]).status_code == 200 and "Failed at: Step 3" in c.get(f["links"]["log"]).text
    assert c.get(f["links"]["screenshot"]).status_code == 200


def test_the_run_view_has_the_same_reasons(client):
    c, proj = client
    run_id = c.get("/api/project/runs", params={"project": "proj"}).json()[0]["run_id"]
    rows = {r["case_id"]: r for r in c.get("/api/project/run/tests", params={"project": "proj", "run_id": run_id}).json()}
    assert rows["flow"]["diagnosis"]["category"] == "locator" and rows["flow"]["detail"].startswith("Test: flow")
    assert "diagnosis" not in rows["ok"]


def test_the_html_report_gives_the_possible_reason(client):
    c, proj = client
    run_id = c.get("/api/project/runs", params={"project": "proj"}).json()[0]["run_id"]
    page = (proj / "reports" / run_id / "index.html").read_text(encoding="utf-8")
    assert "Possible reason:" in page and "Could not find the" in page and "tok-abcdef-123456" not in page


def test_a_log_outside_the_evidence_folder_is_never_read(client, tmp_path):
    c, proj = client
    run_id = c.get("/api/project/runs", params={"project": "proj"}).json()[0]["run_id"]
    sj = proj / "reports" / run_id / "summary.json"
    s = json.loads(sj.read_text(encoding="utf-8"))
    (proj / "results" / "secret.log").write_text("TOP SECRET", encoding="utf-8")
    s["failures"][0]["evidence_links"] = ["evidence/../failure.log", "evidence/../secret.log"]
    (proj / "results" / "failure.log").write_text("TOP SECRET", encoding="utf-8")
    sj.write_text(json.dumps(s), encoding="utf-8")
    rows = c.get("/api/project/cases", params={"project": "proj"}).json()
    assert "TOP SECRET" not in json.dumps(rows)


def test_the_screens_use_the_shared_panel(client):
    c, _ = client
    assert "function whyPanel" in c.get("/static/common.js").text
    assert "whyRow" in c.get("/results").text and "whyPanel" in c.get("/record").text


async def test_the_panel_in_a_browser_escapes_hostile_text(tmp_path, monkeypatch):
    proj = seed(tmp_path, monkeypatch)
    log = next((proj / "results" / "evidence").rglob("failure.log"))
    log.write_text(log.read_text(encoding="utf-8") + '\n<img src=x onerror="window.__xss=1"><script>window.__xss=2</script>\n', encoding="utf-8")
    with LiveServer(create_app(tmp_path / "out", workdir=tmp_path)) as srv:
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chrome")
            page = await b.new_page()
            await page.goto(f"http://127.0.0.1:{srv.port}/results")
            await page.wait_for_selector("tr.whyrow")
            panel = page.locator(".why").first
            text = await panel.inner_text()
            assert 'Could not find the "Submit order" button' in text and "most likely" in text and "Suggestions read from the error" in text
            await panel.locator("details summary").click()
            assert "<script>window.__xss=2</script>" in await panel.locator("details pre").inner_text()      # shown as text
            assert await page.evaluate("window.__xss") is None and await page.locator(".why img[src='x']").count() == 0
            assert await page.locator("details.whyd[open]").count() == 1
            await b.close()
