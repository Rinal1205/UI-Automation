"""Run recorded cases with pytest and record pass/failed in the same results store as every other run.

pytest writes junit.xml; we turn it into a RunResult v1 (the contract the Reporter reads), then build the
report and history entry. So a recorded run shows up on the Results screen with pass/failed per test, trends,
and an HTML report, exactly like an automated run.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from uiauto.automator.models import Attempt, Environment, ErrorInfo, HealingProposal, RunResult, StepResult, TestResult, Totals
from uiauto.core.runid import local_run_id
from uiauto.recorder import gherkin, stepmeta
from uiauto.recorder import suite as suite_mod
from uiauto.reporter import diagnose
from uiauto.reporter.analysis import classify
from uiauto.reporter.build import build_report
from uiauto.reporter.history import SQLiteHistory

RUN_LOCK = threading.Lock()
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_NORM = re.compile(r"[^a-z0-9]")


class RunBusy(Exception):
    """Another run is in progress."""


def _first_line(msg: str) -> str:
    msg = diagnose.redact(msg or "").strip()
    lines = [x for x in msg.splitlines() if x.strip()]
    # keep the useful part of Playwright's expect() failures: the "Expected / Actual" lines
    keep = [x.strip() for x in lines if x.strip().startswith(("Locator:", "Expected", "Actual", "Error:", "Timeout"))]
    return (" · ".join(lines[:1] + keep[:3]))[:500] if lines else "Test failed"


def _error_type(msg: str) -> str:
    return diagnose.error_type(msg)


_STEP_COMMENT = re.compile(r"^\s*#\s*(Step\s+(\d+)|Check):\s*(.*)$")


def _failed_step(tests_dir: Path | None, fn: str, traceback: str) -> tuple[str | None, int | None]:
    """Which recorded step failed: ("Step 7: Click on "Save" button", 7). Read from the comment above the failing line."""
    if tests_dir is None:
        return None, None
    m = re.search(rf"{re.escape(fn)}\.py:(\d+):", traceback)
    f = tests_dir / f"{fn}.py"
    if not (m and f.is_file()):
        return None, None
    lines = f.read_text(encoding="utf-8").splitlines()
    for i in range(min(int(m.group(1)), len(lines)) - 1, -1, -1):
        c = _STEP_COMMENT.match(lines[i])
        if c:
            label = c.group(1) if c.group(1) == "Check" else c.group(1).replace("  ", " ")
            return f"{label}: {c.group(3).strip()}"[:240], int(c.group(2)) if c.group(2) else None
    return None, None


def _failure_log(results: Path, run_id: str, fn: str, title: str, failed_at: str | None, traceback: str, message: str) -> str | None:
    """Save the useful part of a failure beside the screenshot: the error lines, the failing statement and the step.

    Deliberately not the whole traceback: pytest prints local variables there, and for a missing environment variable that
    is the entire process environment. Secret values are removed from whatever is kept."""
    lines = [l for l in (traceback or "").splitlines()]
    statement = next((l.lstrip("> ").strip() for l in lines if l.startswith(">")), "")
    err: list[str] = []
    for l in lines:
        if l.startswith("E ") or l == "E":
            t = l[8:] if l.startswith("E       ") else l[2:]
            if not err or err[-1] != t:
                err.append(t.rstrip())
    body = "\n".join(err).strip() or _ANSI.sub("", message or "").strip()
    if not body:
        return None
    text = diagnose.redact("\n".join([f"Test: {title}", *([f"Failed at: {failed_at}"] if failed_at else []),
                                      *([f"Statement: {statement}"] if statement else []), "", "Error:", body]))[:diagnose.MAX_LOG]
    base = results / "evidence" / run_id
    want = _NORM.sub("", fn.lower())
    d = next((x for x in base.iterdir() if x.is_dir() and want in _NORM.sub("", x.name.lower())), None) if base.is_dir() else None
    d = d or base / fn
    d.mkdir(parents=True, exist_ok=True)
    (d / "failure.log").write_text(text, encoding="utf-8")
    return (d / "failure.log").relative_to(results).as_posix()


def _evidence(results: Path, run_id: str, fn: str) -> dict[str, str]:
    out: dict[str, str] = {}
    base = results / "evidence" / run_id
    if not base.is_dir():
        return out
    want = _NORM.sub("", fn.lower())
    for d in base.iterdir():
        if d.is_dir() and want in _NORM.sub("", d.name.lower()):
            for f, kind in (("test-failed-1.png", "screenshot"), ("test-finished-1.png", "screenshot"), ("trace.zip", "trace")):
                if (d / f).is_file():
                    out[kind] = (d / f).relative_to(results).as_posix()
    return out


def steps_for(folder: Path, case, locs: dict, results: Path, run_id: str, status: str, failed_k: int | None,
              failed_at: str | None) -> list[StepResult]:
    """The steps of one recorded case as the report shows them: a Gherkin sentence, pass / fail / not run, and a picture.

    Steps before the failing one passed; the failing one failed; the rest did not run. The picture is the one taken while
    the test was recorded (the element framed), copied beside this run's evidence so the report keeps it."""
    meta = stepmeta.get(folder, case.id)
    out: list[StepResult] = []
    failed = status in ("failed", "error")
    hit = False                                           # becomes True at the failing line; everything after it did not run
    for l in gherkin.lines(case, locs, meta):
        is_check = l["kind"] == "check"
        if failed and not hit:
            if is_check:
                desc = next((x.description for x in case.steps if x.n == l["n"]), "") or ""
                hit = failed_k is None and bool(failed_at) and failed_at.startswith("Check:") and failed_at[6:].strip() == desc.strip()
            else:
                hit = failed_k is not None and l["k"] == failed_k
        if failed and _after(out):
            st = "skipped"
        elif failed and hit:
            st = "failed"
        else:
            st = "passed"
        shot = None
        src = None if is_check else stepmeta.shot_file(folder, case.id, str(l["n"]))
        if src is not None:
            dst = results / "evidence" / run_id / "recorded-steps" / case.id / f"s{l['n']}.jpg"
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                shot = dst.relative_to(results).as_posix()
            except OSError:
                shot = None
        out.append(StepResult(n=len(out) + 1, action=("Then " if is_check else "") + l["text"], status=st, screenshot=shot))  # type: ignore[arg-type]
    if failed and not any(x.status == "failed" for x in out) and out:
        # the failing line could not be found (an unnumbered check, or a changed file): do not guess, show every step as it ran
        for x in out:
            x.status = "passed"
    return out


def _after(done: list[StepResult]) -> bool:
    """True once a step already failed in `done`: what comes next did not run."""
    return any(x.status == "failed" for x in done)


def junit_to_result(junit: Path, results: Path, cases: dict[str, tuple[str, str, list[str]]], run_id: str,
                    started: datetime, base_url: str | None, browser: str, tests_dir: Path | None = None,
                    steps_of=None) -> RunResult:
    """cases: test function name -> (case id, priority, tags). `tests_dir` holds the test files, so a failure can be tied to its step.

    `steps_of(case id, status, failed step number, failed-at text)` returns the StepResult list for a test, if given."""
    root = ET.parse(junit).getroot()
    tests: list[TestResult] = []
    for tc in root.iter("testcase"):
        fn = tc.get("name", "").split("[")[0]
        cid, prio, tags = cases.get(fn, (fn.removeprefix("test_"), "P2", []))
        dur = float(tc.get("time") or 0)
        fail = tc.find("failure")
        err = tc.find("error")
        skipped = tc.find("skipped")
        extra: dict[str, str] = {}
        step_label: str | None = None
        if skipped is not None:
            status, attempt_status, info = "skipped", None, None
        elif fail is not None or err is not None:
            node = fail if fail is not None else err
            trace = diagnose.redact(node.text or "")
            msg = _first_line((node.get("message") or "") + "\n" + trace)
            failed_at, step_k = _failed_step(tests_dir, fn, trace)
            step_label = failed_at
            log = _failure_log(results, run_id, fn, cid, failed_at, trace, node.get("message") or "")
            if log:
                extra["log"] = log
            status = "failed" if fail is not None else "error"
            full = "\n".join(l[8:] if l.startswith("E       ") else l[2:] for l in trace.splitlines() if l.startswith("E ")) or msg
            attempt_status, info = status, ErrorInfo(type=_error_type(full), message=msg, step_n=step_k)
        else:
            status, attempt_status, info = "passed", "passed", None
        attempts = []
        if attempt_status:
            steps = steps_of(cid, status, info.step_n if info else None, step_label) if steps_of else []
            attempts = [Attempt(n=1, status=attempt_status, duration_s=dur, error=info,
                                evidence={**_evidence(results, run_id, fn), **extra}, steps=steps)]
        tests.append(TestResult(case_id=cid, title=cid, priority=prio, tags=tags, status=status,
                                duration_s=dur, attempts=attempts))
    t = Totals()
    for r in tests:
        setattr(t, r.status, getattr(t, r.status) + 1)
    finished = datetime.now(timezone.utc)
    return RunResult(run_id=run_id, suite_id=suite_mod.SUITE_ID, started_at=started, finished_at=finished,
                     duration_s=round((finished - started).total_seconds(), 2), status="completed",
                     environment=Environment(base_url=base_url, origins=[base_url] if base_url else [], browser=browser),
                     totals=t, tests=tests)


def _why(results: Path, t: TestResult) -> dict:
    """For a failed test: the possible reasons and the saved error text. Empty for tests that did not fail."""
    if t.status not in ("failed", "error") or not t.attempts or t.attempts[-1].error is None:
        return {}
    cause, _, message = classify(t)
    log = t.attempts[-1].evidence.get("log")
    detail = (results / log).read_text(encoding="utf-8")[:diagnose.MAX_LOG] if log and (results / log).is_file() else ""
    return {"diagnosis": diagnose.diagnose(cause, message, detail), "detail": detail}


def run_cases(folder: Path, case_ids: list[str] | None = None, headed: bool = False, channel: str = "chrome",
              timeout: int = 600) -> dict:
    """Run recorded cases (all enabled, approved ones when `case_ids` is None). Returns a summary for the screens."""
    if not RUN_LOCK.acquire(blocking=False):
        raise RunBusy("A test run is already in progress. Wait for it to finish.")
    try:
        suite = suite_mod.load(folder)
        locs = suite_mod.load_locs(folder)
        chosen = [c for c in suite.cases if (c.id in case_ids if case_ids else (c.enabled and c.review_status == "approved"))]
        if not chosen:
            raise ValueError("No cases to run. Approve at least one case, or pick one explicitly.")
        for c in chosen:
            suite_mod.write_case_file(folder, c, locs.get(c.id, {}))      # always run what the suite currently says
        started = datetime.now(timezone.utc)
        run_id = local_run_id(started)
        results = folder / "results"
        (results / "evidence" / run_id).mkdir(parents=True, exist_ok=True)
        junit = results / "junit.xml"
        junit.unlink(missing_ok=True)
        cmd = [sys.executable, "-m", "pytest", *[f"test_{c.id}.py" for c in chosen], "-q", "--rootdir", str(folder),
               "--browser-channel", channel, "--junitxml", str(junit), "--output", str(results / "evidence" / run_id),
               "--screenshot", "on", "--tracing", "retain-on-failure"]
        if headed:
            cmd += ["--headed", "--slowmo", "300"]
        try:
            p = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError("The run took too long and was stopped.")
        if not junit.is_file():
            raise RuntimeError("pytest produced no result file: " + _ANSI.sub("", (p.stdout or "") + (p.stderr or ""))[-400:])
        first_url = next((s.data.value for c in chosen for s in c.steps if s.action == "goto" and s.data and s.data.value), None)
        origin = (lambda u: f"{u.scheme}://{u.netloc}")(urlsplit(first_url)) if first_url else None
        meta = {f"test_{c.id}": (c.id, c.priority, c.tags) for c in chosen}
        by_id = {c.id: c for c in chosen}
        steps_of = lambda cid, st, k, at: steps_for(folder, by_id[cid], locs.get(cid, {}), results, run_id, st, k, at) if cid in by_id else []  # noqa: E731
        rr = junit_to_result(junit, results, meta, run_id, started, origin, f"{channel} (pytest-playwright)", tests_dir=folder, steps_of=steps_of)
        titles = {c.id: c.title for c in chosen}
        for t in rr.tests:
            t.title = titles.get(t.case_id, t.case_id)
        (results / "run_result.json").write_text(rr.model_dump_json(indent=2), encoding="utf-8")
        (results / "healing.json").write_text(HealingProposal(run_id=run_id).model_dump_json(indent=2), encoding="utf-8")
        h = SQLiteHistory(folder / "history.sqlite")
        try:
            build_report(results, folder / "reports", h)
        finally:
            h.close()
        try:                                      # retest: a defect marked fixed is closed or reopened by this run
            from uiauto.recorder import quality
            retests = quality.apply_results(folder, run_id, {t.case_id: t.status for t in rr.tests})
        except Exception:  # noqa: BLE001 - never lose a finished run because of its defect log
            retests = []
        return {"run_id": run_id, "defect_updates": retests, "status": "failed" if (rr.totals.failed + rr.totals.error) else "passed",
                "totals": json.loads(rr.totals.model_dump_json()),
                "tests": [{"case_id": t.case_id, "title": t.title, "status": t.status, "duration_s": round(t.duration_s, 2),
                           "message": (t.attempts[-1].error.message if t.attempts and t.attempts[-1].error else None),
                           "screenshot": (t.attempts[-1].evidence.get("screenshot") if t.attempts else None),
                           **_why(results, t)}
                          for t in rr.tests]}
    finally:
        RUN_LOCK.release()
