"""Release gate (spec P4-FR-21). Rules are plain text so a policy file is easy to review:

    rules:
      - p0_pass_rate == 100
      - pass_rate >= 95
      - new_failures == 0
      - heal_rate <= 20

Metrics: pass_rate, p0_pass_rate, heal_rate, flake_rate (percent), failed, errors, flaky, skipped,
new_failures (regressions), quarantined. Quarantined tests are excluded from every metric.

The gate fails closed: an incomplete run, or a run that did not finish normally, never passes.
"""
from __future__ import annotations

import operator
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from uiauto.reporter.models import RuleResult, Summary, Verdict

OPS = {"==": operator.eq, "!=": operator.ne, ">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}
RULE = re.compile(r"^\s*([a-z0-9_]+)\s*(==|!=|>=|<=|>|<)\s*(-?[0-9.]+)\s*%?\s*$")


class GatePolicy(BaseModel):
    rules: list[str] = Field(default_factory=lambda: ["p0_pass_rate == 100", "pass_rate >= 95", "new_failures == 0"])
    allow_incomplete: bool = False


class PolicyError(ValueError):
    pass


def load_policy(path: str | Path | None) -> GatePolicy:
    if path is None:
        return GatePolicy()
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    pol = GatePolicy.model_validate(data)
    for r in pol.rules:                                   # fail on a typo now, not at 2 a.m. in CI
        m = RULE.match(r)
        if not m or m.group(1) not in metrics(Summary(run_id="x", suite_id="x")):
            raise PolicyError(f"cannot understand rule {r!r}")
    return pol


def metrics(s: Summary) -> dict[str, float | int | None]:
    return {"pass_rate": s.rates.pass_rate, "p0_pass_rate": s.rates.p0_pass_rate, "heal_rate": s.rates.heal_rate,
            "flake_rate": s.rates.flake_rate, "failed": s.totals.failed, "errors": s.totals.error, "flaky": s.totals.flaky,
            "skipped": s.totals.skipped, "new_failures": len(s.regressions), "quarantined": s.totals.quarantined}


def evaluate(s: Summary, policy: GatePolicy) -> Verdict:
    if (s.incomplete or s.run_status != "completed") and not policy.allow_incomplete:
        why = "the run did not finish" if s.incomplete else f"the run ended as '{s.run_status}'" + (f": {s.message}" if s.message else "")
        return Verdict(gate="fail", reason=f"gate fails closed: {why}",
                       rules=[RuleResult(name="run_completed", expected="completed", actual=s.run_status, passed=False)])
    m = metrics(s)
    results = []
    for r in policy.rules:
        name, op, val = RULE.match(r).groups()            # validated in load_policy
        actual = m[name]
        if actual is None:                                # nothing to measure (e.g. no P0 tests): not a failure
            results.append(RuleResult(name=r, expected=f"{op} {val}", actual=None, passed=True, note="nothing to measure"))
            continue
        results.append(RuleResult(name=r, expected=f"{op} {val}", actual=actual, passed=OPS[op](actual, float(val))))
    ok = all(x.passed for x in results)
    return Verdict(gate="pass" if ok else "fail", rules=results,
                   reason=None if ok else "failed: " + ", ".join(x.name for x in results if not x.passed))
