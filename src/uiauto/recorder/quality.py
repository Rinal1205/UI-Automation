"""Requirements, the traceability matrix (RTM) and defects of one test suite.

Files in the suite folder:
  requirements.json   what the application must do: REQ-001, a title, a priority
  defects.json        problems found by failed tests: DEF-001, severity, status, evidence, history
The link between a requirement and a test case is the case's own `trace.requirement_ids` in test_suite.json, so the
Review screen, the Designer and the RTM all see the same links.

The matrix is read, never typed: a requirement's result comes from the latest run of the cases linked to it.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from uiauto.recorder import suite as suite_mod
from uiauto.web import files

REQ_FILE = "requirements.json"
DEF_FILE = "defects.json"
PRIORITIES = ("P0", "P1", "P2", "P3")
SEVERITIES = ("critical", "major", "minor", "trivial")
STATUSES = ("open", "in_progress", "fixed", "closed", "reopened", "rejected")
OPEN_STATUSES = ("open", "in_progress", "reopened")
MAX_REQS = 500
MAX_DEFECTS = 2000
_REQ_ID = re.compile(r"^REQ-\d{1,5}$")
_DEF_ID = re.compile(r"^DEF-\d{1,5}$")
_NORM = re.compile(r"[^a-z0-9]")


class QualityError(ValueError):
    """A problem the person can fix: shown to them as is."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean(s: object, limit: int) -> str:
    return "".join(ch for ch in str(s if s is not None else "").strip() if ch.isprintable() or ch in "\n\t")[:limit]


def _read(folder: Path, name: str, key: str) -> list[dict]:
    p = folder / name
    try:
        return list(json.loads(p.read_text(encoding="utf-8")).get(key, [])) if p.is_file() else []
    except (OSError, ValueError):
        return []


def _write(folder: Path, name: str, key: str, rows: list[dict]) -> None:
    files.write_atomic(folder / name, json.dumps({key: rows}, indent=2))


def _next_id(rows: list[dict], prefix: str) -> str:
    n = max([int(r["id"].split("-")[1]) for r in rows if re.match(rf"^{prefix}-\d+$", r.get("id", ""))] or [0]) + 1
    return f"{prefix}-{n:03d}"


# ---------------------------------------------------------------- requirements -----------------------------------------
def requirements(folder: Path) -> list[dict]:
    return _read(folder, REQ_FILE, "requirements")


def add_requirement(folder: Path, title: str, description: str = "", priority: str = "P1") -> dict:
    title = " ".join(_clean(title, 200).split())
    if not title:
        raise QualityError("Give the requirement a title.")
    if priority not in PRIORITIES:
        raise QualityError("Priority must be P0, P1, P2 or P3.")
    with suite_mod.LOCK:
        rows = requirements(folder)
        if len(rows) >= MAX_REQS:
            raise QualityError(f"A suite can hold at most {MAX_REQS} requirements.")
        if any(r["title"].lower() == title.lower() for r in rows):
            raise QualityError("There is already a requirement with this title.")
        r = {"id": _next_id(rows, "REQ"), "title": title, "description": _clean(description, 2000), "priority": priority, "created_at": _now()}
        _write(folder, REQ_FILE, "requirements", rows + [r])
    return r


def update_requirement(folder: Path, rid: str, **changes) -> dict:
    with suite_mod.LOCK:
        rows = requirements(folder)
        r = next((x for x in rows if x["id"] == rid), None)
        if r is None:
            raise LookupError("Requirement not found")
        if changes.get("title") is not None:
            t = " ".join(_clean(changes["title"], 200).split())
            if not t:
                raise QualityError("Give the requirement a title.")
            if any(x["title"].lower() == t.lower() and x["id"] != rid for x in rows):
                raise QualityError("There is already a requirement with this title.")
            r["title"] = t
        if changes.get("description") is not None:
            r["description"] = _clean(changes["description"], 2000)
        if changes.get("priority") is not None:
            if changes["priority"] not in PRIORITIES:
                raise QualityError("Priority must be P0, P1, P2 or P3.")
            r["priority"] = changes["priority"]
        _write(folder, REQ_FILE, "requirements", rows)
    return r


def delete_requirement(folder: Path, rid: str) -> None:
    """Remove a requirement and every link to it. Cases and defects are kept."""
    with suite_mod.LOCK:
        rows = requirements(folder)
        if not any(r["id"] == rid for r in rows):
            raise LookupError("Requirement not found")
        _write(folder, REQ_FILE, "requirements", [r for r in rows if r["id"] != rid])
        _edit_links(folder, lambda case: [x for x in case.trace.requirement_ids if x != rid])
        ds = defects(folder)
        for d in ds:
            d["requirement_ids"] = [x for x in d.get("requirement_ids", []) if x != rid]
        if ds:
            _write(folder, DEF_FILE, "defects", ds)


def delete_all_requirements(folder: Path) -> int:
    """Remove every requirement and every link to one. Cases and defects are kept."""
    with suite_mod.LOCK:
        rows = requirements(folder)
        if rows:
            _write(folder, REQ_FILE, "requirements", [])
            _edit_links(folder, lambda case: [])
            ds = defects(folder)
            for d in ds:
                d["requirement_ids"] = []
            if ds:
                _write(folder, DEF_FILE, "defects", ds)
        return len(rows)


def delete_all_defects(folder: Path) -> int:
    with suite_mod.LOCK:
        rows = defects(folder)
        if rows:
            _write(folder, DEF_FILE, "defects", [])
        return len(rows)


# ---------------------------------------------------------------- links ------------------------------------------------
def _edit_links(folder: Path, fn, only: set[str] | None = None) -> int:
    """Rewrite `trace.requirement_ids` of the cases (all, or just `only`) with fn(case) -> new list. Returns cases changed."""
    suite = suite_mod.load(folder)
    n = 0
    for c in suite.cases:
        if only is not None and c.id not in only:
            continue
        new = fn(c)
        if new != c.trace.requirement_ids:
            c.trace.requirement_ids = new
            n += 1
    if n:
        files.write_atomic(folder / suite_mod.SUITE_FILE, suite.model_dump_json(indent=2, exclude_none=True))
    return n


def set_requirement_cases(folder: Path, rid: str, case_ids: list[str]) -> int:
    """Make exactly these cases the ones that cover the requirement."""
    with suite_mod.LOCK:
        if not any(r["id"] == rid for r in requirements(folder)):
            raise LookupError("Requirement not found")
        known = {c.id for c in suite_mod.load(folder).cases}
        want = set(case_ids)
        if want - known:
            raise QualityError("Some of those tests are not in this suite.")
        return _edit_links(folder, lambda c: sorted({*c.trace.requirement_ids, rid} if c.id in want else set(c.trace.requirement_ids) - {rid}))


def set_case_requirements(folder: Path, case_id: str, req_ids: list[str]) -> None:
    """Make exactly these requirements the ones a case covers."""
    with suite_mod.LOCK:
        known = {r["id"] for r in requirements(folder)}
        if set(req_ids) - known:
            raise QualityError("Some of those requirements do not exist in this suite.")
        if not any(c.id == case_id for c in suite_mod.load(folder).cases):
            raise LookupError("Test not found")
        _edit_links(folder, lambda c: sorted(set(req_ids)), only={case_id})


# ---------------------------------------------------------------- the matrix -------------------------------------------
def latest_results(folder: Path) -> dict[str, dict]:
    """case id -> {status, run_id, at}: the newest result of every case that has been run in this suite."""
    db = folder / "history.sqlite"
    if not db.is_file():
        return {}
    from uiauto.reporter.history import SQLiteHistory
    h = SQLiteHistory(db)
    try:
        rows = h.case_overview()
        started = h.started_times()
    except Exception:  # noqa: BLE001 - an unreadable history means "no results yet", not an error page
        return {}
    finally:
        h.close()
    out = {}
    for r in rows:
        st = r["status"]
        out[r["case_id"]] = {"status": "passed" if st in ("passed", "passed_healed") else "failed" if st in ("failed", "error") else st,
                             "run_id": r["run_id"], "at": started.get(r["run_id"])}
    return out


def rtm(folder: Path) -> dict:
    """Requirements x test cases, with each requirement's result and the defects against it."""
    suite = suite_mod.load(folder)
    reqs = requirements(folder)
    res = latest_results(folder)
    ds = defects(folder)
    by_case = {c.id: c for c in suite.cases}

    def case_row(c) -> dict:
        r = res.get(c.id)
        return {"id": c.id, "title": c.title, "type": c.type, "review_status": c.review_status, "enabled": c.enabled,
                "result": r["status"] if r else "not_run", "run_id": r["run_id"] if r else None, "at": r["at"] if r else None}

    rows = []
    for rq in reqs:
        cases = [case_row(c) for c in suite.cases if rq["id"] in c.trace.requirement_ids]
        results = {c["result"] for c in cases}
        status = ("not_covered" if not cases else "failed" if "failed" in results else "passed" if results == {"passed"} else "not_run")
        cids = {c["id"] for c in cases}
        open_defects = [d["id"] for d in ds if d["status"] in OPEN_STATUSES and (rq["id"] in d.get("requirement_ids", []) or d.get("case_id") in cids)]
        rows.append({**rq, "cases": cases, "status": status, "open_defects": open_defects})
    linked = {c["id"] for r in rows for c in r["cases"]}
    unlinked = [case_row(c) for c in suite.cases if c.id not in linked]
    count = lambda s: sum(r["status"] == s for r in rows)
    return {"requirements": rows, "unlinked_cases": unlinked,
            "all_cases": [{"id": c.id, "title": c.title} for c in suite.cases],
            "summary": {"requirements": len(rows), "passed": count("passed"), "failed": count("failed"), "not_run": count("not_run"),
                        "not_covered": count("not_covered"), "cases": len(by_case), "cases_without_requirement": len(unlinked),
                        "coverage_pct": round(100 * (len(rows) - count("not_covered")) / len(rows)) if rows else 0,
                        "open_defects": sum(d["status"] in OPEN_STATUSES for d in ds)}}


# ---------------------------------------------------------------- defects ----------------------------------------------
def defects(folder: Path) -> list[dict]:
    return _read(folder, DEF_FILE, "defects")


def _case_reqs(folder: Path, case_id: str | None) -> list[str]:
    c = next((c for c in suite_mod.load(folder).cases if c.id == case_id), None) if case_id else None
    return list(c.trace.requirement_ids) if c else []


def collect_evidence(folder: Path, run_id: str, case_id: str) -> dict:
    """What the run saved for a failed case: the error text, the screenshot and the trace (paths relative to results/)."""
    results = folder / "results"
    base = results / "evidence" / run_id
    out: dict = {}
    if not base.is_dir():
        return out
    want = _NORM.sub("", f"test_{case_id}".lower())
    d = next((x for x in sorted(base.iterdir()) if x.is_dir() and want in _NORM.sub("", x.name.lower())), None)
    if d is None:
        return out
    for f, kind in (("test-failed-1.png", "screenshot"), ("test-finished-1.png", "screenshot"), ("trace.zip", "trace"), ("failure.log", "log")):
        if (d / f).is_file() and kind not in out:
            out[kind] = (d / f).relative_to(results).as_posix()
    if "log" in out:
        out["error"] = (results / out["log"]).read_text(encoding="utf-8", errors="replace")[:3000]
    return out


def add_defect(folder: Path, title: str, severity: str = "major", description: str = "", case_id: str | None = None,
               run_id: str | None = None, steps: str = "", expected: str = "", actual: str = "", assignee: str = "") -> dict:
    title = " ".join(_clean(title, 200).split())
    if not title:
        raise QualityError("Give the defect a title.")
    if severity not in SEVERITIES:
        raise QualityError("Severity must be critical, major, minor or trivial.")
    if case_id and not any(c.id == case_id for c in suite_mod.load(folder).cases):
        raise QualityError("That test is not in this suite.")
    if run_id and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$", run_id):
        raise QualityError("Bad run id.")
    with suite_mod.LOCK:
        rows = defects(folder)
        if len(rows) >= MAX_DEFECTS:
            raise QualityError(f"A suite can hold at most {MAX_DEFECTS} defects.")
        ev, diag = {}, None
        if case_id and run_id:
            ev = collect_evidence(folder, run_id, case_id)
            if ev.get("error"):
                try:
                    from uiauto.reporter import diagnose
                    first = next((l for l in ev["error"].splitlines() if l.strip() and not l.startswith(("Test:", "Failed at:", "Statement:", "Error:"))), "")
                    diag = diagnose.diagnose(diagnose.error_type(ev["error"]), first, ev["error"])
                except Exception:  # noqa: BLE001
                    diag = None
        d = {"id": _next_id(rows, "DEF"), "title": title, "severity": severity, "status": "open", "description": _clean(description, 4000),
             "steps": _clean(steps, 4000), "expected": _clean(expected, 1000), "actual": _clean(actual, 1000), "assignee": _clean(assignee, 80),
             "case_id": case_id, "run_id": run_id, "requirement_ids": _case_reqs(folder, case_id),
             "evidence": {k: v for k, v in ev.items() if k != "error"}, "error": ev.get("error", ""),
             "reason": (diag or {}).get("headline", ""), "failed_at": (diag or {}).get("failed_at", ""),
             "created_at": _now(), "updated_at": _now(),
             "history": [{"at": _now(), "event": "Logged" + (f" from the failed run {run_id}" if run_id else "")}]}
        _write(folder, DEF_FILE, "defects", rows + [d])
    return d


def update_defect(folder: Path, did: str, *, status: str | None = None, severity: str | None = None, title: str | None = None,
                  description: str | None = None, assignee: str | None = None, note: str | None = None) -> dict:
    with suite_mod.LOCK:
        rows = defects(folder)
        d = next((x for x in rows if x["id"] == did), None)
        if d is None:
            raise LookupError("Defect not found")
        events = []
        if status is not None and status != d["status"]:
            if status not in STATUSES:
                raise QualityError("Status must be one of: " + ", ".join(STATUSES))
            events.append(f"Status: {d['status']} → {status}")
            d["status"] = status
        if severity is not None and severity != d["severity"]:
            if severity not in SEVERITIES:
                raise QualityError("Severity must be critical, major, minor or trivial.")
            events.append(f"Severity: {d['severity']} → {severity}")
            d["severity"] = severity
        if title is not None:
            t = " ".join(_clean(title, 200).split())
            if not t:
                raise QualityError("Give the defect a title.")
            d["title"] = t
        if description is not None:
            d["description"] = _clean(description, 4000)
        if assignee is not None and _clean(assignee, 80) != d.get("assignee", ""):
            d["assignee"] = _clean(assignee, 80)
            events.append(f"Assigned to {d['assignee'] or 'nobody'}")
        if note and note.strip():
            events.append("Note: " + _clean(note, 1000))
        for e in events:
            d["history"].append({"at": _now(), "event": e})
        d["updated_at"] = _now()
        _write(folder, DEF_FILE, "defects", rows)
    return d


def delete_defect(folder: Path, did: str) -> None:
    with suite_mod.LOCK:
        rows = defects(folder)
        if not any(x["id"] == did for x in rows):
            raise LookupError("Defect not found")
        _write(folder, DEF_FILE, "defects", [x for x in rows if x["id"] != did])


def apply_results(folder: Path, run_id: str, statuses: dict[str, str]) -> list[str]:
    """After a run: retest the defects of the cases that ran. A defect marked `fixed` is closed when its case passes and
    reopened when it fails again. Nothing else changes by itself. Returns what happened, one line each."""
    notes: list[str] = []
    if not (folder / DEF_FILE).is_file():
        return notes
    with suite_mod.LOCK:
        rows = defects(folder)
        for d in rows:
            st = statuses.get(d.get("case_id") or "")
            if d["status"] != "fixed" or st is None:
                continue
            if st in ("passed", "passed_healed"):
                d["status"] = "closed"
                d["history"].append({"at": _now(), "event": f"Retest passed in run {run_id}: closed"})
                notes.append(f"{d['id']} closed")
            elif st in ("failed", "error"):
                d["status"] = "reopened"
                d["history"].append({"at": _now(), "event": f"Retest failed in run {run_id}: reopened"})
                notes.append(f"{d['id']} reopened")
            else:
                continue
            d["updated_at"] = _now()
        if notes:
            _write(folder, DEF_FILE, "defects", rows)
    return notes
