"""Configuration models.

Everything app-specific lives here (or in a YAML file that overrides these
defaults). The Explorer code itself contains no selectors for any particular
application.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class BrowserConfig(BaseModel):
    channel: str = "chrome"          # Google Chrome; falls back to bundled Chromium if missing
    headless: bool = True
    viewport_width: int = 1440
    viewport_height: int = 900
    navigation_timeout_ms: int = 45_000


class StabilityConfig(BaseModel):
    network_idle_timeout_ms: int = 10_000
    dom_quiet_ms: int = 600           # no DOM mutations for this long = settled
    max_wait_ms: int = 15_000
    loader_selectors: list[str] = Field(default_factory=lambda: [
        "[aria-busy='true']",
        "[role='progressbar']",
        ".spinner", ".loading", ".loader", ".skeleton",
    ])


class AuthConfig(BaseModel):
    sessions_dir: str = ".sessions"
    # Hostnames (or suffixes) that belong to identity providers. A redirect to one of
    # these means "not signed in / session expired".
    idp_domains: list[str] = Field(default_factory=lambda: [
        "login.microsoftonline.com", "login.microsoft.com", "login.live.com",
        "okta.com", "oktapreview.com", "okta-emea.com",
        "accounts.google.com", "auth0.com", "onelogin.com",
        "pingone.com", "pingidentity.com", "duosecurity.com",
        "b2clogin.com", "cloudflareaccess.com",
    ])
    login_timeout_s: int = 300        # how long to wait for a person to finish SSO
    verify_logout: bool = False       # SSO logout usually ends every app's session
    logout_words: list[str] = Field(default_factory=lambda: [
        "log out", "logout", "log off", "logoff", "sign out", "signout", "sign off",
    ])
    user_menu_words: list[str] = Field(default_factory=lambda: [
        "account", "profile", "user", "avatar", "my account", "settings menu",
    ])
    login_words: list[str] = Field(default_factory=lambda: [
        "sign in", "log in", "login", "signin", "continue with", "single sign-on", "sso",
    ])


class DetectionConfig(BaseModel):
    test_id_attributes: list[str] = Field(default_factory=lambda: [
        "data-testid", "data-test-id", "data-test", "data-qa", "data-cy", "data-automation-id",
    ])
    ai_confidence_threshold: float = 0.7  # below this, a component is sent to AI (Phase 1 step 7)
    max_text_length: int = 120


class LocatorConfig(BaseModel):
    max_locators_per_component: int = 4
    validate_locators: bool = True


class AIConfig(BaseModel):
    enabled: bool = False             # self-hosted, OpenAI-compatible endpoint
    base_url: str | None = None       # e.g. http://llm.internal:8000/v1
    model: str | None = None
    api_key_env: str = "UIAUTO_LLM_API_KEY"   # the key is read from this env var, never from YAML
    timeout_s: int = 60
    max_retries: int = 2              # extra attempts when the reply is not valid against the schema
    temperature: float = 0.0
    cache_dir: str = ".ai_cache"      # replies are cached by hash of (model, prompt, schema)
    max_components_per_call: int = 25
    max_calls_per_page: int = 8       # token budget guard


class CrawlConfig(BaseModel):
    """Crawling is read-only: it only follows plain links with GET. It never clicks buttons or submits forms."""
    max_pages: int = 1                # 1 = explore only the given page (the default)
    max_depth: int = 2                # link hops from the start page
    allow: list[str] = Field(default_factory=list)   # regexes on path+query; empty = every same-origin page
    deny: list[str] = Field(default_factory=list)    # regexes on path+query; checked first
    # Links whose text or address contains one of these words are never followed (they may log out or change data)
    deny_words: list[str] = Field(default_factory=lambda: [
        "log out", "logout", "log off", "logoff", "sign out", "signout", "delete", "remove", "destroy",
        "unsubscribe", "cancel subscription", "cancel account", "close account", "deactivate",
    ])
    skip_extensions: list[str] = Field(default_factory=lambda: [
        ".pdf", ".zip", ".gz", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".csv", ".xls", ".xlsx", ".doc", ".docx", ".mp4", ".mp3", ".exe", ".dmg",
    ])


class ExplorerConfig(BaseModel):
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    stability: StabilityConfig = Field(default_factory=StabilityConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    detection: DetectionConfig = Field(default_factory=DetectionConfig)
    locators: LocatorConfig = Field(default_factory=LocatorConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    crawl: CrawlConfig = Field(default_factory=CrawlConfig)
    output_dir: str = "output"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path | None = None, **overrides: Any) -> ExplorerConfig:
    data: dict[str, Any] = ExplorerConfig().model_dump()
    if path:
        with open(path, encoding="utf-8") as fh:
            data = _deep_merge(data, yaml.safe_load(fh) or {})
    if overrides:
        data = _deep_merge(data, overrides)
    return ExplorerConfig.model_validate(data)
