"""Run history (spec P4-FR-10..15, P4-NFR-05).

`History` is the interface. SQLite is the first implementation. A server database can replace it
without touching the analysis code. Ingesting the same run twice changes nothing.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from uiauto.automator.models import HealingProposal, RunResult


@dataclass
class RunRow:
    run_id: str
    environment: str
    suite_id: str
    started_at: str
    app_version: str | None
    status: str


@dataclass
class CaseRow:
    run_id: str
    case_id: str
    title: str
    priority: str
    status: str
    duration_s: float
    attempts: int
    app_version: str | None
    started_at: str


class History(Protocol):
    def ingest(self, rr: RunResult, heals: HealingProposal, environment: str, app_version: str | None,
               coverage: dict | None = None) -> bool: ...
    def previous_run(self, environment: str, before: str, exclude_run_id: str) -> RunRow | None: ...
    def statuses(self, run_id: str) -> dict[str, str]: ...
    def series(self, environment: str, window: int) -> dict[str, list[CaseRow]]: ...
    def runs(self, environment: str, window: int) -> list[dict]: ...
    def heal_pages(self, environment: str, window: int) -> list[tuple[str, str, int]]: ...
    def quarantined(self, environment: str) -> dict[str, str]: ...
    def quarantine_add(self, environment: str, case_id: str, reason: str) -> None: ...
    def quarantine_remove(self, environment: str, case_id: str) -> None: ...
    def prune(self, keep_runs: int) -> list[str]: ...
    def delete_run(self, run_id: str) -> int: ...


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
  run_id TEXT NOT NULL, environment TEXT NOT NULL, suite_id TEXT, started_at TEXT NOT NULL, finished_at TEXT,
  app_version TEXT, status TEXT, duration_s REAL, heal_rate REAL, totals TEXT, coverage TEXT,
  PRIMARY KEY (run_id, environment));
CREATE TABLE IF NOT EXISTS results(
  run_id TEXT NOT NULL, environment TEXT NOT NULL, case_id TEXT NOT NULL, title TEXT, priority TEXT, status TEXT,
  duration_s REAL, attempts INTEGER,
  PRIMARY KEY (run_id, environment, case_id));
CREATE TABLE IF NOT EXISTS heals(
  run_id TEXT NOT NULL, environment TEXT NOT NULL, heal_id TEXT NOT NULL, case_id TEXT, page_key TEXT, method TEXT,
  PRIMARY KEY (run_id, environment, heal_id));
CREATE TABLE IF NOT EXISTS quarantine(
  environment TEXT NOT NULL, case_id TEXT NOT NULL, reason TEXT, added_at TEXT,
  PRIMARY KEY (environment, case_id));
"""


class SQLiteHistory:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # -- writing ---------------------------------------------------------------------------------------
    def ingest(self, rr: RunResult, heals: HealingProposal, environment: str, app_version: str | None,
               coverage: dict | None = None) -> bool:
        """Store a run. Returns False when this run was already there (nothing is duplicated)."""
        existing = self.db.execute("SELECT 1 FROM runs WHERE run_id=? AND environment=?", (rr.run_id, environment)).fetchone()
        # share of tests that needed a repair, from the heals themselves (the same measure the report uses)
        heal_rate = len({h.case_id for h in heals.heals}) / len(rr.tests) if rr.tests else 0.0
        with self.db:
            self.db.execute("DELETE FROM results WHERE run_id=? AND environment=?", (rr.run_id, environment))
            self.db.execute("DELETE FROM heals WHERE run_id=? AND environment=?", (rr.run_id, environment))
            self.db.execute(
                "INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (rr.run_id, environment, rr.suite_id, rr.started_at.isoformat(), rr.finished_at.isoformat() if rr.finished_at else None,
                 app_version, rr.status, rr.duration_s, heal_rate, rr.totals.model_dump_json(),
                 json.dumps(coverage) if coverage else None))
            self.db.executemany(
                "INSERT INTO results VALUES (?,?,?,?,?,?,?,?)",
                [(rr.run_id, environment, t.case_id, t.title, t.priority, t.status, t.duration_s, len(t.attempts)) for t in rr.tests])
            self.db.executemany(
                "INSERT INTO heals VALUES (?,?,?,?,?,?)",
                [(rr.run_id, environment, h.id, h.case_id, h.component_key.split("::", 1)[0], h.method) for h in heals.heals])
        return existing is None

    def quarantine_add(self, environment: str, case_id: str, reason: str = "") -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO quarantine VALUES (?,?,?,?)",
                            (environment, case_id, reason, datetime.now(timezone.utc).isoformat()))

    def quarantine_remove(self, environment: str, case_id: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM quarantine WHERE environment=? AND case_id=?", (environment, case_id))

    def delete_run(self, run_id: str) -> int:
        """Forget one run in every environment: its results, heals and the run itself. Returns the rows removed."""
        n = 0
        with self.db:
            for t in ("results", "heals", "runs"):
                n += self.db.execute(f"DELETE FROM {t} WHERE run_id=?", (run_id,)).rowcount
        return n

    def prune(self, keep_runs: int) -> list[str]:
        """Keep the newest `keep_runs` runs per environment. Returns the ids removed."""
        gone: list[str] = []
        for env in [r["environment"] for r in self.db.execute("SELECT DISTINCT environment FROM runs")]:
            old = [r["run_id"] for r in self.db.execute(
                "SELECT run_id FROM runs WHERE environment=? ORDER BY started_at DESC LIMIT -1 OFFSET ?", (env, keep_runs))]
            with self.db:
                for rid in old:
                    for t in ("results", "heals", "runs"):
                        self.db.execute(f"DELETE FROM {t} WHERE run_id=? AND environment=?", (rid, env))
            gone += old
        return gone

    # -- reading ---------------------------------------------------------------------------------------
    def previous_run(self, environment: str, before: str, exclude_run_id: str) -> RunRow | None:
        r = self.db.execute(
            "SELECT run_id, environment, suite_id, started_at, app_version, status FROM runs "
            "WHERE environment=? AND started_at<? AND run_id<>? AND status='completed' ORDER BY started_at DESC LIMIT 1",
            (environment, before, exclude_run_id)).fetchone()
        return RunRow(**dict(r)) if r else None

    def statuses(self, run_id: str) -> dict[str, str]:
        return {r["case_id"]: r["status"] for r in self.db.execute("SELECT case_id, status FROM results WHERE run_id=?", (run_id,))}

    def _window_runs(self, environment: str, window: int) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM runs WHERE environment=? AND status='completed' ORDER BY started_at DESC LIMIT ?",
                               (environment, window)).fetchall()

    def series(self, environment: str, window: int) -> dict[str, list[CaseRow]]:
        """Results per case over the last `window` completed runs, oldest first."""
        out: dict[str, list[CaseRow]] = {}
        for run in reversed(self._window_runs(environment, window)):
            for r in self.db.execute("SELECT * FROM results WHERE run_id=? AND environment=?", (run["run_id"], environment)):
                out.setdefault(r["case_id"], []).append(CaseRow(
                    run["run_id"], r["case_id"], r["title"], r["priority"], r["status"], r["duration_s"], r["attempts"],
                    run["app_version"], run["started_at"]))
        return out

    def runs(self, environment: str, window: int) -> list[dict]:
        rows = []
        for run in reversed(self._window_runs(environment, window)):
            totals = json.loads(run["totals"] or "{}")
            executed = sum(totals.get(k, 0) for k in ("passed", "passed_healed", "failed", "flaky", "error"))
            ok = sum(totals.get(k, 0) for k in ("passed", "passed_healed", "flaky"))
            cov = json.loads(run["coverage"]) if run["coverage"] else None
            rows.append({"run_id": run["run_id"], "started_at": run["started_at"], "app_version": run["app_version"],
                         "pass_rate": round(100 * ok / executed, 1) if executed else None,
                         "heal_rate": round(100 * (run["heal_rate"] or 0), 1), "duration_s": run["duration_s"],
                         "totals": totals, "coverage": cov})
        return rows

    def heal_pages(self, environment: str, window: int) -> list[tuple[str, str, int]]:
        """(page_key, run_id, heal count) over the window, oldest run first."""
        ids = [r["run_id"] for r in reversed(self._window_runs(environment, window))]
        out = []
        for rid in ids:
            for r in self.db.execute("SELECT page_key, COUNT(*) AS n FROM heals WHERE run_id=? AND environment=? GROUP BY page_key",
                                     (rid, environment)):
                out.append((r["page_key"], rid, r["n"]))
        return out

    def results(self, run_id: str) -> list[dict]:
        """Every test of one run with its status (passed, failed, ...)."""
        return [dict(r) for r in self.db.execute(
            "SELECT case_id, title, priority, status, duration_s, attempts FROM results WHERE run_id=? ORDER BY case_id", (run_id,))]

    def run_tests(self) -> dict[str, list[dict]]:
        """run id -> the tests in that run (case id, title, status), so a run can be shown by what it tested."""
        out: dict[str, list[dict]] = {}
        for r in self.db.execute("SELECT run_id, case_id, title, status FROM results ORDER BY case_id"):
            out.setdefault(r["run_id"], []).append({"case_id": r["case_id"], "title": r["title"] or r["case_id"], "status": r["status"]})
        return out

    def case_overview(self) -> list[dict]:
        """One row per test case: its latest result, and how many runs it has passed out of all it was in."""
        rows = self.db.execute(
            "SELECT r.case_id, r.title, r.priority, r.status, r.duration_s, r.run_id, r.environment, u.started_at "
            "FROM results r JOIN runs u ON u.run_id=r.run_id AND u.environment=r.environment "
            "ORDER BY u.started_at DESC, r.case_id").fetchall()
        seen: dict[str, dict] = {}
        for r in rows:                                   # newest first, so the first row of a case is its latest
            c = seen.get(r["case_id"])
            if c is None:
                c = seen[r["case_id"]] = {**dict(r), "title": r["title"] or r["case_id"], "runs": 0, "passed": 0}
            c["runs"] += 1
            c["passed"] += r["status"] in ("passed", "passed_healed")
        return list(seen.values())

    def started_times(self) -> dict[str, str]:
        """run id -> exact start time (UTC, ISO 8601), so screens show the real time and not a guess from the id."""
        return {r["run_id"]: r["started_at"] for r in self.db.execute("SELECT run_id, started_at FROM runs ORDER BY started_at")}

    def environments(self) -> list[str]:
        """Environments that have runs, most recently used first."""
        return [r["environment"] for r in self.db.execute(
            "SELECT environment, MAX(started_at) AS m FROM runs GROUP BY environment ORDER BY m DESC")]

    def quarantined(self, environment: str) -> dict[str, str]:
        return {r["case_id"]: r["reason"] or "" for r in self.db.execute("SELECT * FROM quarantine WHERE environment=?", (environment,))}


def prune_evidence(results_dir: Path, older_than_days: int, now: float | None = None) -> int:
    """Delete evidence folders older than N days (summaries stay). Returns folders removed."""
    ev = results_dir / "evidence"
    if not ev.is_dir():
        return 0
    cutoff = (now or time.time()) - older_than_days * 86400
    n = 0
    for d in ev.iterdir():
        if d.is_dir() and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n
