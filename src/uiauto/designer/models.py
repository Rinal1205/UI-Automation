"""TestSuite v1: the contract between Phase 2 (Test Designer) and Phase 3 (Automator).

Steps never contain locators. They point at Phase 1 components by id; Phase 3 resolves the
locator. Actions are a closed vocabulary: adding one is a MINOR bump and needs Phase 3 support.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

SUITE_SCHEMA_VERSION = "1.0"

Action = Literal["goto", "click", "fill", "select", "check", "uncheck", "press", "hover", "upload", "wait_for", "expect"]
ExpectKind = Literal["visible", "hidden", "text", "value", "state", "url", "title", "count", "enabled", "disabled"]
CaseType = Literal["smoke", "functional", "negative", "boundary", "navigation", "e2e"]
Priority = Literal["P0", "P1", "P2", "P3"]
Origin = Literal["rule", "ai", "human"]
ReviewStatus = Literal["pending", "approved", "rejected", "needs_review"]


class TargetRef(BaseModel):
    component_id: str
    role_hint: str | None = None


class StepData(BaseModel):
    value: str | None = None            # literal, or a {{template}} resolved in Phase 3
    from_profile: str | None = None     # e.g. "email"


class Expect(BaseModel):
    kind: ExpectKind
    value: str | None = None
    negate: bool = False


class Step(BaseModel):
    n: int
    action: Action
    target: TargetRef | None = None
    data: StepData | None = None
    expect: Expect | None = None
    description: str


class Precondition(BaseModel):
    kind: Literal["authenticated", "page", "data"]
    value: str | None = None


class PageState(BaseModel):
    url: str
    url_pattern: str
    state_id: str


class Trace(BaseModel):
    components: list[str] = Field(default_factory=list)
    requirement_ids: list[str] = Field(default_factory=list)


class AINote(BaseModel):
    model: str


class TestCase(BaseModel):
    __test__ = False  # not a pytest class

    id: str
    title: str
    description: str | None = None
    type: CaseType
    priority: Priority
    origin: Origin = "rule"
    rule: str | None = None
    review_status: ReviewStatus = "approved"
    safety: Literal["safe", "destructive"] = "safe"
    enabled: bool = True
    edited: bool = False                 # a human changed this case; regeneration must keep the change
    tags: list[str] = Field(default_factory=list)
    preconditions: list[Precondition] = Field(default_factory=list)
    page_state: PageState
    targets: list[str] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)
    expected_result: str
    trace: Trace = Field(default_factory=Trace)
    ai: AINote | None = None


class SourceRef(BaseModel):
    file: str
    sha256: str


class Source(BaseModel):
    page_models: list[SourceRef] = Field(default_factory=list)
    designer_version: str = "0.1.0"
    ai_model: str | None = None


class CoverageSummary(BaseModel):
    components_total: int = 0
    components_covered: int = 0
    cases_total: int = 0
    by_type: dict[str, dict[str, int]] = Field(default_factory=dict)   # type -> {total, covered}


class TestSuite(BaseModel):
    __test__ = False

    schema_version: str = SUITE_SCHEMA_VERSION
    suite_id: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source: Source = Field(default_factory=Source)
    config_hash: str = ""
    seed: int = 0
    cases: list[TestCase] = Field(default_factory=list)
    coverage_summary: CoverageSummary = Field(default_factory=CoverageSummary)
    ai: dict[str, Any] | None = None     # AI stats: proposed / kept / discarded_unknown_id / discarded_duplicate / skipped reason


class UncoveredComponent(BaseModel):
    component_id: str
    type: str
    name: str | None = None
    page_state: str
    reason: Literal["untestable_unresolved_locator", "hidden_or_disabled", "skipped_by_cap", "no_rule", "needs_opener"]


class CoverageReport(BaseModel):
    summary: CoverageSummary
    uncovered: list[UncoveredComponent] = Field(default_factory=list)
    rules_applied: dict[str, int] = Field(default_factory=dict)      # rule -> cases generated
    skipped_by_cap: int = 0
