"""Tests for track.py. Run: python -m pytest ai/harness/tools/test_track.py -p no:cacheprovider"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import track  # noqa: E402

TASKS = """# Tasks: login
- [ ] T-001 Write spec @spec-writer deps:-
- [ ] T-002 Plan it @planner deps:T-001
- [ ] T-010 Build form @implementer deps:T-002
- [x] T-011 Already done upstream @tester deps:-
"""


@pytest.fixture
def ws(tmp_path):
    for a in ("spec-writer", "planner", "implementer", "tester", "reviewer"):
        (tmp_path / "ai/harness/agents").mkdir(parents=True, exist_ok=True)
        (tmp_path / f"ai/harness/agents/{a}.md").write_text(f"# {a}\n", encoding="utf-8")
    (tmp_path / "ai/specs/login").mkdir(parents=True)
    (tmp_path / "ai/specs/login/tasks.md").write_text(TASKS, encoding="utf-8")
    return tmp_path


def run(ws, *args):
    return track.main(["--root", str(ws), *args])


def rows(ws):
    return {r["task"]: r for r in track.build_rows(ws)}


def test_board_initial_state(ws):
    r = rows(ws)
    assert r["T-001"]["status"] == "todo"
    assert r["T-002"]["status"] == "waiting"      # depends on T-001
    assert r["T-011"]["status"] == "done"         # checkbox fallback
    assert list(r) == ["T-001", "T-002", "T-010", "T-011"]  # natural order


def test_lifecycle_and_by_agent(ws):
    assert run(ws, "claim", "login", "T-001", "--agent", "spec-writer", "--note", "go") == 0
    assert rows(ws)["T-001"]["status"] == "in-progress"
    assert rows(ws)["T-001"]["agent"] == "spec-writer"
    assert track.by_agent(ws, list(rows(ws).values()))["spec-writer"][0]["task"] == "T-001"
    assert run(ws, "done", "login", "T-001", "--agent", "spec-writer") == 0
    assert rows(ws)["T-001"]["status"] == "done"
    assert rows(ws)["T-002"]["status"] == "todo"  # dependency now satisfied


def test_second_agent_cannot_take_in_progress_task(ws, capsys):
    run(ws, "claim", "login", "T-001", "--agent", "spec-writer")
    assert run(ws, "claim", "login", "T-001", "--agent", "planner") == 2
    assert "already in progress" in capsys.readouterr().err
    assert run(ws, "claim", "login", "T-001", "--agent", "planner", "--force") == 0


def test_claim_blocked_by_dependencies(ws, capsys):
    assert run(ws, "claim", "login", "T-002", "--agent", "planner") == 2
    assert "waiting on T-001" in capsys.readouterr().err


def test_unknown_agent_task_and_feature_rejected(ws):
    assert run(ws, "claim", "login", "T-001", "--agent", "ghost") == 2
    assert run(ws, "claim", "login", "T-999", "--agent", "planner") == 2
    assert run(ws, "claim", "nope", "T-001", "--agent", "planner") == 2


def test_cannot_log_on_unclaimed_task(ws):
    assert run(ws, "progress", "login", "T-001", "--agent", "spec-writer") == 2


def test_release_clears_owner(ws):
    run(ws, "claim", "login", "T-001", "--agent", "spec-writer")
    run(ws, "release", "login", "T-001", "--agent", "spec-writer", "--note", "stopped")
    r = rows(ws)["T-001"]
    assert (r["status"], r["agent"]) == ("todo", "")


def test_events_are_append_only_one_file_per_agent(ws):
    run(ws, "claim", "login", "T-001", "--agent", "spec-writer")
    run(ws, "progress", "login", "T-001", "--agent", "spec-writer", "--note", "half")
    f = ws / "ai/progress/events/spec-writer.jsonl"
    lines = f.read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["event"] for x in lines] == ["claim", "progress"]
    assert not (ws / "ai/progress/events/planner.jsonl").exists()


def test_check_flags_stale_unclaimed_done_and_garbage(ws):
    ev = ws / "ai/progress/events"
    ev.mkdir(parents=True)
    old = "2020-01-01T00:00:00.000+00:00"
    (ev / "planner.jsonl").write_text(
        json.dumps({"ts": old, "agent": "planner", "feature": "login", "task": "T-001", "event": "claim", "note": ""}) + "\n"
        + json.dumps({"ts": old, "agent": "planner", "feature": "login", "task": "T-010", "event": "done", "note": ""}) + "\n"
        + "not json\n", encoding="utf-8")
    issues = "\n".join(track.check(ws, 24))
    assert "T-001 in progress by planner" in issues
    assert "T-010 marked done but never claimed" in issues
    assert "unreadable" in issues
    assert run(ws, "check") == 1


def test_check_clean(ws):
    assert run(ws, "check") == 0


def test_board_write_creates_status_md(ws):
    run(ws, "claim", "login", "T-001", "--agent", "spec-writer")
    assert run(ws, "board", "--write") == 0
    md = (ws / "ai/progress/STATUS.md").read_text(encoding="utf-8")
    assert "| spec-writer | login/T-001" in md and "| reviewer | idle |" in md


def test_sync_reports_then_applies_and_never_deletes(ws):
    (ws / "ai/harness/rules").mkdir(parents=True)
    (ws / "ai/harness/rules/a.md").write_text("canon", encoding="utf-8")
    (ws / "ai/harness/AGENTS.md").write_text("agents", encoding="utf-8")
    (ws / ".windsurf/rules").mkdir(parents=True)
    (ws / ".windsurf/rules/a.md").write_text("old", encoding="utf-8")
    (ws / ".windsurf/rules/local-only.md").write_text("mine", encoding="utf-8")

    rep = "\n".join(track.sync(ws, apply=False))
    assert "differs  .windsurf/rules/a.md" in rep and "missing  AGENTS.md" in rep and "extra" in rep
    assert (ws / ".windsurf/rules/a.md").read_text(encoding="utf-8") == "old"   # dry run changes nothing
    assert run(ws, "sync") == 1

    track.sync(ws, apply=True)
    assert (ws / ".windsurf/rules/a.md").read_text(encoding="utf-8") == "canon"
    assert (ws / "AGENTS.md").read_text(encoding="utf-8") == "agents"
    assert (ws / ".windsurf/rules/local-only.md").exists()                      # extras untouched
    assert run(ws, "sync") == 0


def test_add_task_assigns_next_id_and_is_readable_by_the_board(ws, capsys):
    assert run(ws, "add-task", "login", "Add lockout", "--role", "implementer", "--deps", "T-002") == 0
    assert "added login/T-012" in capsys.readouterr().out            # existing max is T-011
    line = (ws / "ai/specs/login/tasks.md").read_text(encoding="utf-8").splitlines()[-1]
    assert line == "- [ ] T-012 Add lockout @implementer deps:T-002"
    r = rows(ws)["T-012"]
    assert (r["title"], r["planned"], r["status"]) == ("Add lockout", "implementer", "waiting")


def test_add_task_creates_a_new_feature_plan_and_validates(ws, capsys):
    assert run(ws, "add-task", "billing", "First task") == 0
    assert (ws / "ai/specs/billing/tasks.md").read_text(encoding="utf-8") == "# Tasks: billing\n\n- [ ] T-001 First task deps:-\n"
    for args in (("../x", "t"), ("login", "bad @agent"), ("login", "t", "--role", "ghost"), ("login", "t", "--deps", "T-404"), ("login", " ")):
        assert run(ws, "add-task", *args) == 2
    assert not (ws.parent / "x").exists()
