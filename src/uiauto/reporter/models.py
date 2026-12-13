"""summary.json v1: the stable, machine-readable result of one run (spec section 4 of Phase 4).

CI systems, notifications and the dashboard read this file. It never contains secrets.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

SUMMARY_SCHEMA_VERSION = "1.0"
Cause = Literal["assertion", "locator", "timeout", "navigation", "auth", "environment", "data", "unknown"]


class RuleResult(BaseModel):
    name: str                         # the rule as written, e.g. "p0_pass_rate == 100"
    expected: str
    actual: float | int | str | None
    passed: bool
    note: str | None = None


class Verdict(BaseModel):
    gate: Literal["pass", "fail", "none"] = "none"
    rules: list[RuleResult] = Field(default_factory=list)
    reason: str | None = None


class Totals(BaseModel):
    total: int = 0
    passed: int = 0
    passed_healed: int = 0
    failed: int = 0
    flaky: int = 0
    skipped: int = 0
    error: int = 0
    quarantined: int = 0


class Rates(BaseModel):
    """Percent, 0-100. None when there is nothing to divide by. Quarantined tests are excluded."""
    pass_rate: float | None = None
    p0_pass_rate: float | None = None
    heal_rate: float | None = None
    flake_rate: float | None = None


class FailureEntry(BaseModel):
    case_id: str
    title: str
    priority: str
    cause: Cause
    step: int | None = None
    message: str
    quarantined: bool = False
    evidence_links: list[str] = Field(default_factory=list)


class CaseRef(BaseModel):
    case_id: str
    title: str


class FlakyEntry(BaseModel):
    case_id: str
    title: str
    score: float
    quarantined: bool = False


class HealingSummary(BaseModel):
    count: int = 0
    by_method: dict[str, int] = Field(default_factory=dict)
    pending_review: int = 0


class CoverageInfo(BaseModel):
    components_total: int
    components_covered: int


class Links(BaseModel):
    report: str | None = None
    evidence_dir: str | None = None


class Summary(BaseModel):
    schema_version: str = SUMMARY_SCHEMA_VERSION
    run_id: str
    suite_id: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    environment: str = ""
    app_version: str | None = None
    run_status: str = "completed"
    incomplete: bool = False
    message: str | None = None
    verdict: Verdict = Field(default_factory=Verdict)
    totals: Totals = Field(default_factory=Totals)
    rates: Rates = Field(default_factory=Rates)
    duration_s: float = 0.0
    failures: list[FailureEntry] = Field(default_factory=list)
    regressions: list[CaseRef] = Field(default_factory=list)
    fixed: list[CaseRef] = Field(default_factory=list)
    flaky: list[FlakyEntry] = Field(default_factory=list)
    healing: HealingSummary = Field(default_factory=HealingSummary)
    coverage: CoverageInfo | None = None
    baseline: bool = False            # True when there is no earlier run to compare with
    links: Links = Field(default_factory=Links)
