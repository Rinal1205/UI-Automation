"""RunResult v1 and HealingProposal v1: the contracts Phase 3 hands to Phase 4."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

RESULT_SCHEMA_VERSION = "1.0"

TestStatus = Literal["passed", "passed_healed", "failed", "flaky", "skipped", "error"]
HealMethod = Literal["fallback", "rematch", "ai"]
HealStatus = Literal["applied_in_run", "proposed", "accepted", "rejected"]

# exit codes (spec P3-FR-41)
EXIT_OK, EXIT_FAILURES, EXIT_NEEDS_HUMAN, EXIT_CONFIG, EXIT_APP_CHANGED = 0, 1, 2, 3, 4


class StepResult(BaseModel):
    n: int
    action: str
    status: Literal["passed", "failed", "skipped"] = "passed"      # skipped: an earlier step failed, so this one did not run
    duration_s: float = 0.0
    locator_used: str | None = None      # Playwright expression of the locator that matched
    healed: bool = False
    screenshot: str | None = None        # a picture of the page at this step, relative to the results folder


class ErrorInfo(BaseModel):
    type: str                            # assertion | locator:<code> | timeout | navigation | auth | environment | config | unknown
    message: str
    step_n: int | None = None


class Attempt(BaseModel):
    n: int
    status: Literal["passed", "passed_healed", "failed", "error"]
    duration_s: float
    error: ErrorInfo | None = None
    evidence: dict[str, str] = Field(default_factory=dict)   # kind -> path relative to the results folder
    steps: list[StepResult] = Field(default_factory=list)


class TestResult(BaseModel):
    __test__ = False

    case_id: str
    title: str
    priority: str
    tags: list[str] = Field(default_factory=list)
    status: TestStatus
    duration_s: float = 0.0
    attempts: list[Attempt] = Field(default_factory=list)


class Totals(BaseModel):
    passed: int = 0
    passed_healed: int = 0
    failed: int = 0
    flaky: int = 0
    skipped: int = 0
    error: int = 0


class Environment(BaseModel):
    base_url: str | None = None
    origins: list[str] = Field(default_factory=list)
    browser: str = ""
    os: str = ""
    tool_version: str = "0.1.0"
    workers: int = 1


class RunResult(BaseModel):
    schema_version: str = RESULT_SCHEMA_VERSION
    run_id: str
    suite_id: str
    started_at: datetime
    finished_at: datetime | None = None
    duration_s: float = 0.0
    status: Literal["completed", "needs_human_action", "application_changed", "config_error", "interrupted"] = "completed"
    message: str | None = None
    environment: Environment = Field(default_factory=Environment)
    totals: Totals = Field(default_factory=Totals)
    heal_rate: float = 0.0
    tests: list[TestResult] = Field(default_factory=list)


class Heal(BaseModel):
    id: str
    case_id: str
    step_n: int | None = None
    component_key: str                    # key in generated/locators.json
    component_id: str
    old: dict[str, Any]                   # {strategy, value, args}
    new: dict[str, Any]
    method: HealMethod
    score: float | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    status: HealStatus = "applied_in_run"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class HealingProposal(BaseModel):
    schema_version: str = RESULT_SCHEMA_VERSION
    run_id: str
    heals: list[Heal] = Field(default_factory=list)
