"""Run ids are local time; old UTC ids are converted without losing history (and converting twice changes nothing)."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from test_results import make_project
from uiauto.core import migrate as migrate_mod
from uiauto.core.runid import RUN_ID_FORMAT, local_run_id
from uiauto.web.server import create_app

OLD = ["2026-01-01T12-00-00", "2026-01-01T12-10-00", "2026-01-01T12-20-00"]
NEW = ["2026-01-01T17-30-00", "2026-01-01T17-40-00", "2026-01-01T17-50-00"]       # +5:30


def as_ist(monkeypatch):
    """Pretend the machine is on India time, whatever the real timezone is."""
    ist = lambda d: (d.astimezone(timezone.utc) + timedelta(hours=5, minutes=30)).strftime(RUN_ID_FORMAT)   # noqa: E731
    monkeypatch.setattr(migrate_mod, "local_run_id", ist)


def test_a_new_run_id_is_the_local_clock_time():
    t = datetime(2026, 12, 7, 16, 34, 18, tzinfo=timezone.utc)
    assert local_run_id(t) == t.astimezone().strftime("%Y-%m-%dT%H-%M-%S")


def test_old_runs_are_converted_everywhere_and_converting_twice_changes_nothing(tmp_path, monkeypatch):
    proj = make_project(tmp_path)
    as_ist(monkeypatch)

    dry = migrate_mod.migrate(tmp_path, dry_run=True)
    assert {c["old"] for c in dry if c["kind"] == "report run"} == set(OLD)
    assert sorted(p.name for p in (proj / "reports").iterdir() if p.is_dir()) == OLD      # a dry run writes nothing
    assert not (tmp_path / "run-id-migration.json").exists()

    done = migrate_mod.migrate(tmp_path)
    assert {(c["old"], c["new"]) for c in done if c["kind"] == "report run"} == set(zip(OLD, NEW))
    assert sorted(p.name for p in (proj / "reports").iterdir() if p.is_dir()) == NEW
    for old, new in zip(OLD, NEW):
        s = json.loads((proj / "reports" / new / "summary.json").read_text(encoding="utf-8"))
        assert s["run_id"] == new
        assert old not in (proj / "reports" / new / "index.html").read_text(encoding="utf-8")
    assert json.loads((proj / "results" / "run_result.json").read_text(encoding="utf-8"))["run_id"] == NEW[-1]
    db = sqlite3.connect(proj / "history.sqlite")
    for t in ("runs", "results"):
        assert {r[0] for r in db.execute(f"SELECT run_id FROM {t}")} == set(NEW)
    db.close()
    assert (proj / "history.sqlite.before-local-ids").is_file()
    assert len(json.loads((tmp_path / "run-id-migration.json").read_text(encoding="utf-8"))) == len(done)

    assert migrate_mod.migrate(tmp_path) == []                       # the second run finds nothing to do

    client = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    runs = client.get("/api/project/runs", params={"project": "proj"}).json()
    assert [r["run_id"] for r in runs] == NEW[::-1]
    assert all(r["started_at"] for r in runs)                         # the screen shows the stored start time
    assert client.get("/api/project/run/tests", params={"project": "proj", "run_id": NEW[0]}).status_code == 200


def test_a_new_id_that_equals_another_runs_old_id_does_not_collide(tmp_path, monkeypatch):
    as_ist(monkeypatch)
    site = tmp_path / "out" / "example-com"
    # run A started 10:00 UTC -> 15:30 local, which is exactly run B's old id; B started 15:30 UTC -> 21:00 local
    for rid, started in (("2026-01-01T10-00-00", "2026-01-01T10:00:00Z"), ("2026-01-01T15-30-00", "2026-01-01T15:30:00Z")):
        (site / rid / "pages").mkdir(parents=True)
        (site / rid / "manifest.json").write_text(json.dumps({"run_id": rid, "started_at": started}), encoding="utf-8")
        (site / rid / "pages" / "home.json").write_text(json.dumps({"run_id": rid}), encoding="utf-8")
    migrate_mod.migrate(tmp_path)
    assert sorted(p.name for p in site.iterdir()) == ["2026-01-01T15-30-00", "2026-01-01T21-00-00"]
    a = json.loads((site / "2026-01-01T15-30-00" / "manifest.json").read_text(encoding="utf-8"))
    b = json.loads((site / "2026-01-01T21-00-00" / "manifest.json").read_text(encoding="utf-8"))
    assert (a["run_id"], a["started_at"]) == ("2026-01-01T15-30-00", "2026-01-01T10:00:00Z")      # A kept its own contents
    assert (b["run_id"], b["started_at"]) == ("2026-01-01T21-00-00", "2026-01-01T15:30:00Z")
    assert json.loads((site / "2026-01-01T21-00-00" / "pages" / "home.json").read_text(encoding="utf-8"))["run_id"] == "2026-01-01T21-00-00"
    assert migrate_mod.migrate(tmp_path) == []
