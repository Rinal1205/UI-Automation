"""Designer configuration (designer.yaml). Every key is optional."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from uiauto.core.config import AIConfig


class DesignerConfig(BaseModel):
    seed: int = 1
    max_cases_per_component: int = 6            # P2-NFR-02: keeps the suite reviewable
    disabled_rules: list[str] = Field(default_factory=list)
    destructive_words: list[str] = Field(default_factory=lambda: [
        "delete", "remove", "erase", "destroy", "deactivate", "close account", "pay", "purchase", "buy now",
        "place order", "submit order", "confirm order", "send", "transfer", "terminate", "cancel subscription",
    ])
    ai: AIConfig = Field(default_factory=AIConfig)
    intents: dict[str, str] = Field(default_factory=dict)    # state_id or url_pattern -> free-text intent for AI generation


def load_designer_config(path: str | Path | None = None, **overrides: Any) -> DesignerConfig:
    data: dict[str, Any] = {}
    if path:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    data.update(overrides)
    return DesignerConfig.model_validate(data)
