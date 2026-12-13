"""Automator configuration (automator.yaml). Every key is optional."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from uiauto.core.config import ExplorerConfig, _deep_merge


class HealConfig(BaseModel):
    enabled: bool = True
    min_score: float = 0.85             # P3-FR-21
    ambiguity_margin: float = 0.03      # two candidates this close = ambiguous, do not heal
    max_heals_per_run: int = 10         # P3-FR-27
    max_rate: float = 0.20              # share of tests that needed a heal


class AutomatorConfig(BaseModel):
    base_url: str | None = None         # replaces the origin of every URL in the suite
    allowed_origins: list[str] = Field(default_factory=list)       # empty = only the suite's own origins
    non_production_origins: list[str] = Field(default_factory=list)  # destructive cases may run only here
    workers: int = 1
    retries: int = 0
    action_timeout_ms: int = 10_000
    test_timeout_s: int = 60
    locate_timeout_ms: int = 3_000      # how long the primary locator gets before fallbacks are tried
    trace: Literal["failure", "always", "never"] = "failure"
    stale_after_days: int = 30
    heal: HealConfig = Field(default_factory=HealConfig)
    explorer: ExplorerConfig = Field(default_factory=ExplorerConfig)   # browser, auth and scan settings


def load_automator_config(path: str | Path | None = None, **overrides: Any) -> AutomatorConfig:
    data: dict[str, Any] = AutomatorConfig().model_dump()
    if path:
        data = _deep_merge(data, yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {})
    if overrides:
        data = _deep_merge(data, {k: v for k, v in overrides.items() if v is not None})
    return AutomatorConfig.model_validate(data)
