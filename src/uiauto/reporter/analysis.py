"""Turn a RunResult (plus history) into a Summary (spec P4-FR-02..04, 11..14).

Pure given its inputs: no clock, no network. Classification is rule-based.
"""
from __future__ import annotations

from collections import defaultdict

from uiauto.automator.models import HealingProposal, RunResult, TestResult
from uiauto.reporter.history import CaseRow, History
from uiauto.reporter.models import (
    CaseRef, CoverageInfo, FailureEntry, FlakyEntry, HealingSummary, Rates, Summary, Totals,
)

PASSING = ("passed", "passed_healed", "flaky")
FAILING = ("failed", "error")


def classify(t: TestResult) -> tuple[str, int | None, str]:
    """-> (cause, failing step, message) from the last attempt of a failed test (P4-FR-03)."""
    e = t.attempts[-1].error if t.attempts else None
    if e is None:
        return "unknown", None, "no error recorded"
    kind = e.type
    if kind.startswith("locator"):
        cause = "locator"
    elif kind in ("assertion", "timeout", "navigation", "environment"):
        cause = kind
    elif kind == "action":
        cause = "assertion"                   # the browser refused an action: behaviour differs from the case
    elif kind == "config":
        cause = "auth" if any(w in e.message.lower() for w in ("creds", "password", "username", "sign-in", "sign in")) else "data"
    else:
        cause = "unknown"
    return cause, e.step_n, e.message


def _pct(num: int, den: int) -> float | None:
    return round(100 * num / den, 1) if den else None


def flaky_scores(series: dict[str, list[CaseRow]]) -> dict[str, float]:
    """Flake score per case over the window (P4-FR-12).

    A case is flaky when it has runs reported `flaky`, or both a pass and a fail on the same app version.
    score = (flaky runs + pass/fail flips between consecutive runs) / runs, capped at 1.
    """
    out: dict[str, float] = {}
    for cid, rows in series.items():
        flaky_runs = sum(r.status == "flaky" for r in rows)
        by_ver: dict[str | None, set[bool]] = defaultdict(set)
        for r in rows:
            if r.status in PASSING or r.status in FAILING:
                by_ver[r.app_version].add(r.status in PASSING)
        mixed = any(len(v) == 2 for k, v in by_ver.items() if k is not None)
        seq = [r.status in PASSING for r in rows if r.status in PASSING or r.status in FAILING]
        flips = sum(a != b for a, b in zip(seq, seq[1:]))
        if flaky_runs or mixed:
            out[cid] = round(min(1.0, (flaky_runs + flips) / max(1, len(rows))), 2)
    return out


def summarize(rr: RunResult, heals: HealingProposal, history: History, environment: str, app_version: str | None = None,
              coverage: dict | None = None, window: int = 30) -> Summary:
    q = history.quarantined(environment)
    tests = rr.tests
    active = [t for t in tests if t.case_id not in q]
    incomplete = rr.finished_at is None
    totals = Totals(total=len(tests), quarantined=sum(t.case_id in q for t in tests))
    for t in tests:
        if t.case_id not in q:
            setattr(totals, t.status, getattr(totals, t.status) + 1)
    executed = [t for t in active if t.status != "skipped"]
    ok = [t for t in executed if t.status in PASSING]
    p0 = [t for t in executed if t.priority == "P0"]
    rates = Rates(
        pass_rate=_pct(len(ok), len(executed)),
        p0_pass_rate=_pct(sum(t.status in PASSING for t in p0), len(p0)),
        heal_rate=_pct(sum(any(h.case_id == t.case_id for h in heals.heals) for t in executed), len(executed)),
        flake_rate=_pct(sum(t.status == "flaky" for t in executed), len(executed)))

    failures = []
    for t in tests:
        if t.status in FAILING:
            cause, step, msg = classify(t)
            ev = [v for v in (t.attempts[-1].evidence or {}).values()] if t.attempts else []
            failures.append(FailureEntry(case_id=t.case_id, title=t.title, priority=t.priority, cause=cause, step=step,  # type: ignore[arg-type]
                                         message=msg, quarantined=t.case_id in q, evidence_links=ev))
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    failures.sort(key=lambda f: (f.quarantined, order.get(f.priority, 9), f.case_id))

    prev = history.previous_run(environment, rr.started_at.isoformat(), rr.run_id)
    regressions: list[CaseRef] = []
    fixed: list[CaseRef] = []
    titles = {t.case_id: t.title for t in tests}
    if prev is not None:
        before = history.statuses(prev.run_id)
        for t in tests:
            was = before.get(t.case_id)
            if was in PASSING and t.status in FAILING and t.case_id not in q:
                regressions.append(CaseRef(case_id=t.case_id, title=t.title))
            if was in FAILING and t.status in PASSING:
                fixed.append(CaseRef(case_id=t.case_id, title=t.title))

    scores = flaky_scores(history.series(environment, window))
    flaky = [FlakyEntry(case_id=c, title=titles.get(c, c), score=s, quarantined=c in q)
             for c, s in sorted(scores.items(), key=lambda kv: -kv[1]) if c in titles]

    by_method: dict[str, int] = defaultdict(int)
    for h in heals.heals:
        by_method[h.method] += 1
    healing = HealingSummary(count=len(heals.heals), by_method=dict(by_method),
                             pending_review=sum(h.status in ("applied_in_run", "proposed") for h in heals.heals))

    return Summary(
        run_id=rr.run_id, suite_id=rr.suite_id, environment=environment, app_version=app_version, run_status=rr.status,
        incomplete=incomplete, message=rr.message, totals=totals, rates=rates, duration_s=rr.duration_s,
        failures=failures, regressions=regressions, fixed=fixed, flaky=flaky, healing=healing,
        coverage=CoverageInfo(components_total=coverage["components_total"], components_covered=coverage["components_covered"]) if coverage else None,
        baseline=prev is None)


def trends(history: History, environment: str, window: int = 30) -> dict:
    """Series for the dashboard and trends.json (P4-FR-11, 13, 14)."""
    runs = history.runs(environment, window)
    series = history.series(environment, window)
    durations = {}
    for cid, rows in series.items():
        d = sorted(r.duration_s for r in rows)
        if d:
            durations[cid] = {"mean": round(sum(d) / len(d), 2), "p95": d[min(len(d) - 1, int(0.95 * len(d)))], "runs": len(d),
                              "pass_rate": _pct(sum(r.status in PASSING for r in rows), len(rows))}
    hp = history.heal_pages(environment, window)
    by_page: dict[str, list[int]] = defaultdict(list)
    run_ids = [r["run_id"] for r in runs]
    for page, rid, n in hp:
        by_page[page].append(n)
    drift = []
    for page in by_page:
        per_run = [sum(n for p, r, n in hp if p == page and r == rid) for rid in run_ids]
        half = len(per_run) // 2 or 1
        early, late = per_run[:half], per_run[half:] or per_run
        drift.append({"page": page, "heals": sum(per_run), "recent_avg": round(sum(late) / len(late), 2),
                      "earlier_avg": round(sum(early) / len(early), 2),
                      "rising": sum(late) / len(late) > sum(early) / len(early)})
    drift.sort(key=lambda d: (-d["rising"], -d["heals"]))
    return {"environment": environment, "window": window, "runs": runs, "cases": durations,
            "flaky": [{"case_id": c, "score": s} for c, s in sorted(flaky_scores(series).items(), key=lambda kv: -kv[1])],
            "drift": drift}
