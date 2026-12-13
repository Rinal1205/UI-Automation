"""Agent status screen: route, nav link, and the read-only board API (src/uiauto/web/agents_api.py)."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from uiauto.web.server import create_app

REPO = Path(__file__).resolve().parents[1]
TRACKER = REPO / "ai" / "harness" / "tools" / "track.py"
needs_tracker = pytest.mark.skipif(not TRACKER.is_file(), reason="the agent harness is not in this folder")


def app_client(work: Path) -> TestClient:
    return TestClient(create_app(work / "out", workdir=work))


def make_workspace(tmp: Path) -> Path:
    shutil.copytree(TRACKER.parent, tmp / "ai/harness/tools", ignore=shutil.ignore_patterns("__pycache__", "test_*", "dashboard.*"))
    (tmp / "ai/harness/agents").mkdir(parents=True)
    (tmp / "ai/harness/agents/planner.md").write_text("# planner\n\n**Job:** plan the work.\n", encoding="utf-8")
    (tmp / "ai/harness/agents/tester.md").write_text("# tester\n\n**Job:** prove it works.\n", encoding="utf-8")
    (tmp / "ai/specs/login").mkdir(parents=True)
    (tmp / "ai/specs/login/tasks.md").write_text(
        '- [ ] T-001 Plan <img src=x onerror="window.__xss=1"> @planner deps:-\n- [ ] T-002 Test it @tester deps:T-001\n', encoding="utf-8")
    return tmp


def track(ws: Path, *args: str) -> None:
    r = subprocess.run([sys.executable, str(ws / "ai/harness/tools/track.py"), "--root", str(ws), *args], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_page_and_nav(tmp_path):
    c = app_client(tmp_path)
    r = c.get("/agents")
    assert r.status_code == 200 and "Agent status" in r.text
    assert r.headers["cache-control"] == "no-cache"
    assert "/static/common.js?v=" in r.text and "/static/app.css?v=" in r.text
    nav = c.get("/static/common.js").text
    assert '["/agents", "Agent status"]' in nav
    for old in ('["/review"', '["/results"', '["/record"'):       # the other screens stay in the bar
        assert old in nav


def test_board_without_a_harness_says_so_and_does_not_fail(tmp_path):
    r = app_client(tmp_path).get("/api/agents/board")
    assert r.status_code == 200
    j = r.json()
    assert j["available"] is False and "tracker" in j["reason"] and j["hint"]


@needs_tracker
def test_board_reports_who_is_doing_what(tmp_path):
    ws = make_workspace(tmp_path)
    track(ws, "claim", "login", "T-001", "--agent", "planner", "--note", "drafting")
    j = app_client(ws).get("/api/agents/board").json()
    assert j["available"] is True
    by = {r["task"]: r for r in j["rows"]}
    assert (by["T-001"]["status"], by["T-001"]["agent"]) == ("in-progress", "planner")
    assert by["T-002"]["status"] == "waiting"
    assert j["agents"]["planner"][0]["task"] == "T-001" and j["agents"]["tester"] == []
    assert j["jobs"]["planner"] == "plan the work."
    assert j["events"][0]["note"] == "drafting"


@needs_tracker
def test_board_updates_as_agents_work(tmp_path):
    ws = make_workspace(tmp_path)
    c = app_client(ws)
    assert c.get("/api/agents/board").json()["rows"][0]["status"] == "todo"
    track(ws, "claim", "login", "T-001", "--agent", "planner")
    track(ws, "done", "login", "T-001", "--agent", "planner")
    assert {r["task"]: r["status"] for r in c.get("/api/agents/board").json()["rows"]}["T-001"] == "done"


@needs_tracker
def test_a_broken_log_gives_a_clear_error_not_a_crash(tmp_path):
    ws = make_workspace(tmp_path)
    (ws / "ai/harness/tools/track.py").write_text("def snapshot(root):\n    raise ValueError('bad log')\ndef agent_names(root):\n    return ['x']\n", encoding="utf-8")
    r = app_client(ws).get("/api/agents/board")
    assert r.status_code == 500 and "Could not read the agent task files" in r.json()["detail"]
    assert app_client(ws).get("/agents").status_code == 200   # the rest of the app is unaffected


@needs_tracker
def test_hostile_task_text_is_returned_as_data_only(tmp_path):
    ws = make_workspace(tmp_path)
    j = app_client(ws).get("/api/agents/board").json()
    assert "<img" in j["rows"][0]["title"]            # stored raw; the page escapes it when drawing
    page = app_client(ws).get("/agents").text
    assert "esc(r.title)" in page and "innerHTML" in page and "onerror" not in page


# ---- controls: move work along, add tasks -----------------------------------------------------------------------------------------
H = {"X-Requested-With": "agent-board"}


@needs_tracker
def test_controls_move_a_task_through_its_life(tmp_path):
    ws = make_workspace(tmp_path)
    c = app_client(ws)
    ev = lambda event, agent="planner", **kw: c.post("/api/agents/event", headers=H, json={"feature": "login", "task": "T-001", "event": event, "agent": agent, **kw})
    assert ev("claim", note="start").status_code == 200
    assert ev("progress", note="half way").status_code == 200
    assert ev("review").status_code == 200
    row = lambda: {r["task"]: r for r in c.get("/api/agents/board").json()["rows"]}["T-001"]
    assert (row()["status"], row()["agent"]) == ("in-review", "planner")
    assert ev("done").status_code == 200 and row()["status"] == "done"
    assert ev("release", note="reopen").status_code == 200 and row()["status"] == "todo"


@needs_tracker
def test_controls_keep_the_trackers_rules(tmp_path):
    ws = make_workspace(tmp_path)
    c = app_client(ws)
    body = lambda **kw: {"feature": "login", "task": "T-001", "event": "claim", "agent": "planner", **kw}
    assert c.post("/api/agents/event", headers=H, json=body()).status_code == 200
    r = c.post("/api/agents/event", headers=H, json=body(agent="tester"))                  # already owned by planner
    assert r.status_code == 409 and "already in progress" in r.json()["detail"]
    assert c.post("/api/agents/event", headers=H, json=body(agent="tester", force=True)).status_code == 200   # explicit take-over
    assert c.post("/api/agents/event", headers=H, json=body(agent="ghost")).status_code == 409
    assert c.post("/api/agents/event", headers=H, json=body(task="T-999")).status_code == 409
    assert c.post("/api/agents/event", headers=H, json=body(event="explode")).status_code == 400


@needs_tracker
def test_dependencies_block_an_early_claim(tmp_path):
    ws = make_workspace(tmp_path)
    r = app_client(ws).post("/api/agents/event", headers=H, json={"feature": "login", "task": "T-002", "event": "claim", "agent": "tester"})
    assert r.status_code == 409 and "waiting on T-001" in r.json()["detail"]


@needs_tracker
def test_writes_need_the_page_header(tmp_path):
    ws = make_workspace(tmp_path)
    c = app_client(ws)
    ev = {"feature": "login", "task": "T-001", "event": "claim", "agent": "planner"}
    assert c.post("/api/agents/event", json=ev).status_code == 403                          # e.g. a form on another site
    assert c.post("/api/agents/event", headers={"X-Requested-With": "XMLHttpRequest"}, json=ev).status_code == 403
    assert c.post("/api/agents/task", json={"feature": "login", "title": "x"}).status_code == 403
    assert not (ws / "ai/progress/events").exists() or not list((ws / "ai/progress/events").glob("*.jsonl"))


@needs_tracker
def test_add_task_appends_to_the_plan(tmp_path):
    ws = make_workspace(tmp_path)
    c = app_client(ws)
    r = c.post("/api/agents/task", headers=H, json={"feature": "login", "title": "Validate password", "role": "tester", "deps": ["T-001"]})
    assert r.status_code == 201 and r.json()["task"] == "T-003"
    assert "- [ ] T-003 Validate password @tester deps:T-001" in (ws / "ai/specs/login/tasks.md").read_text(encoding="utf-8")
    rows = {x["task"]: x for x in c.get("/api/agents/board").json()["rows"]}
    assert rows["T-003"]["planned"] == "tester" and rows["T-003"]["status"] == "waiting"
    # a new feature creates its own plan
    assert c.post("/api/agents/task", headers=H, json={"feature": "billing", "title": "Draft invoice spec"}).json()["task"] == "T-001"
    assert (ws / "ai/specs/billing/tasks.md").read_text(encoding="utf-8").startswith("# Tasks: billing")


@needs_tracker
@pytest.mark.parametrize("payload", [
    {"feature": "../evil", "title": "x"}, {"feature": "a/b", "title": "x"}, {"feature": "..", "title": "x"},
    {"feature": "C:\\x", "title": "x"}, {"feature": ".hidden", "title": "x"},
    {"feature": "login", "title": "sneaky @tester deps:-"}, {"feature": "login", "title": "   "},
    {"feature": "login", "title": "ok", "role": "ghost"}, {"feature": "login", "title": "ok", "deps": ["T-404"]},
])
def test_add_task_refuses_bad_input_and_never_leaves_the_specs_folder(tmp_path, payload):
    ws = make_workspace(tmp_path)
    before = (ws / "ai/specs/login/tasks.md").read_text(encoding="utf-8")
    assert app_client(ws).post("/api/agents/task", headers=H, json=payload).status_code in (400, 422)
    assert (ws / "ai/specs/login/tasks.md").read_text(encoding="utf-8") == before
    assert {p.name for p in (ws / "ai/specs").iterdir()} == {"login"}
    assert not (tmp_path / "evil").exists()


def test_controls_without_a_harness_report_it(tmp_path):
    c = app_client(tmp_path)
    assert c.post("/api/agents/event", headers=H, json={"feature": "a", "task": "T-1", "event": "claim", "agent": "x"}).status_code == 404
    assert c.post("/api/agents/task", headers=H, json={"feature": "a", "title": "t"}).status_code == 404
