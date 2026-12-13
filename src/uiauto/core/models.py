"""Page Model schema (v1).

This is the contract between Phase 1 (Explorer) and Phases 2-4. Changes that
remove or rename fields must bump SCHEMA_VERSION.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

SCHEMA_VERSION = "1.1"   # 1.1: AIAnnotation.status / .disagrees, RunManifest.ai (all optional)


class ComponentType(str, Enum):
    TEXT_INPUT = "text_input"
    BUTTON = "button"
    DROPDOWN = "dropdown"
    CHECKBOX = "checkbox"
    RADIO = "radio"
    SWITCH = "switch"
    LINK = "link"
    SLIDER = "slider"
    FILE_UPLOAD = "file_upload"
    DATE_PICKER = "date_picker"
    ACCORDION = "accordion"
    TAB = "tab"
    MENU_ITEM = "menu_item"
    OPTION = "option"
    # composites
    FORM = "form"
    TABLE = "table"
    NAVIGATION = "navigation"
    MENU = "menu"
    MODAL = "modal"
    TABS = "tabs"
    TAB_PANEL = "tab_panel"
    RADIO_GROUP = "radio_group"
    # fallback for clickable things the rules can't name (goes to AI when enabled)
    CLICKABLE = "clickable"


COMPOSITE_TYPES = {
    ComponentType.FORM, ComponentType.TABLE, ComponentType.NAVIGATION, ComponentType.MENU,
    ComponentType.MODAL, ComponentType.TABS, ComponentType.TAB_PANEL, ComponentType.RADIO_GROUP,
}


class BBox(BaseModel):
    x: float
    y: float
    width: float
    height: float


class ComponentState(BaseModel):
    visible: bool = True
    enabled: bool = True
    required: bool | None = None
    readonly: bool | None = None
    checked: bool | None = None
    selected: bool | None = None
    expanded: bool | None = None


class Locator(BaseModel):
    strategy: str                 # test_id | role | label | placeholder | text | id | name | css | nth
    value: str                    # Playwright Python expression, ready to paste
    args: dict[str, Any] = Field(default_factory=dict)  # machine-readable form used to rebuild it
    unique: bool = False
    stability: float = 0.0
    primary: bool = False


class Detection(BaseModel):
    sources: list[str] = Field(default_factory=list)   # dom | ax | ai
    confidence: float = 0.0
    detector: str = ""
    signals: list[str] = Field(default_factory=list)   # why it was classified this way


class AIAnnotation(BaseModel):
    model: str
    status: str = "ok"                # ok | ai_failed
    disagrees: bool = False           # suggested_type differs from the rule-based type: a reviewer should look
    suggested_type: str | None = None
    suggested_name: str | None = None
    purpose: str | None = None
    confidence: float | None = None
    notes: str | None = None


class Component(BaseModel):
    id: str
    type: ComponentType
    subtype: str | None = None
    role: str | None = None
    role_hint: str | None = None          # e.g. "logout", "login_submit", "user_menu"
    accessible_name: str | None = None
    label: str | None = None
    placeholder: str | None = None
    text: str | None = None
    tag: str
    attributes: dict[str, str] = Field(default_factory=dict)
    state: ComponentState = Field(default_factory=ComponentState)
    properties: dict[str, Any] = Field(default_factory=dict)  # type-specific: options, headers, href...
    bbox: BBox | None = None
    frame_path: list[str] = Field(default_factory=list)   # iframe selectors from the top document
    in_shadow_dom: bool = False
    parent_id: str | None = None
    children: list[str] = Field(default_factory=list)
    locators: list[Locator] = Field(default_factory=list)
    locator_status: str = "unresolved"   # resolved | unresolved
    detection: Detection = Field(default_factory=Detection)
    ai: AIAnnotation | None = None
    dom_ref: str | None = None           # internal "<frame>:<node>" reference for this run only


class PageInfo(BaseModel):
    url: str
    url_pattern: str
    title: str
    state_id: str                 # login | authenticated | public | user_menu_open ...
    fingerprint: str
    screenshot: str | None = None
    captured_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    viewport: dict[str, int] = Field(default_factory=dict)


class Summary(BaseModel):
    total: int = 0
    by_type: dict[str, int] = Field(default_factory=dict)
    unresolved_locators: int = 0
    low_confidence: int = 0


class PageModel(BaseModel):
    schema_version: str = SCHEMA_VERSION
    run_id: str
    page: PageInfo
    summary: Summary = Field(default_factory=Summary)
    logout: dict[str, Any] | None = None    # where the logout control is, if found
    components: list[Component] = Field(default_factory=list)

    def summarise(self, threshold: float) -> None:
        by_type: dict[str, int] = {}
        for c in self.components:
            by_type[c.type.value] = by_type.get(c.type.value, 0) + 1
        self.summary = Summary(
            total=len(self.components),
            by_type=dict(sorted(by_type.items())),
            unresolved_locators=sum(1 for c in self.components if c.locator_status != "resolved"),
            low_confidence=sum(1 for c in self.components if c.detection.confidence < threshold),
        )


class AuthReport(BaseModel):
    session_used: str | None = None       # name of the saved SSO session that was loaded
    sso_redirect: str | None = None       # IdP host we were sent to, if any
    signed_in_interactively: bool = False
    status: str = "not_required"          # not_required | session_reused | signed_in | needs_sign_in
    logout_found: bool = False
    logout_verified: bool | None = None


class PageEntry(BaseModel):
    state_id: str
    file: str
    components: int
    url: str


APP_SCHEMA_VERSION = "1.0"


class AppPage(BaseModel):
    url: str
    url_pattern: str
    state_id: str
    file: str                     # PageModel file, relative to the run folder
    fingerprint: str
    title: str
    depth: int = 0                # link hops from the start page
    components: int = 0


class AppEdge(BaseModel):
    """A link on one page that leads to another page."""
    from_url_pattern: str
    from_component_id: str
    label: str | None = None
    href: str
    to_url_pattern: str


class AppSkip(BaseModel):
    url: str
    reason: str                   # external | not_http | destructive | file_download | denied | not_allowed | max_depth | max_pages | http_<n> | load_failed | signed_out | redirected_off_origin
    from_url_pattern: str | None = None


class AppModel(BaseModel):
    """Contract for Phase 2 when a run explored more than one page (spec P1-FR-62)."""
    schema_version: str = APP_SCHEMA_VERSION
    run_id: str
    origin: str
    start_url: str
    limits: dict[str, int] = Field(default_factory=dict)
    pages: list[AppPage] = Field(default_factory=list)
    edges: list[AppEdge] = Field(default_factory=list)
    skipped: list[AppSkip] = Field(default_factory=list)


class RunManifest(BaseModel):
    schema_version: str = SCHEMA_VERSION
    run_id: str
    target_url: str
    app_origin: str
    browser: str = ""
    started_at: datetime
    finished_at: datetime | None = None
    duration_s: float | None = None
    auth: AuthReport = Field(default_factory=AuthReport)
    pages: list[PageEntry] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    ai: dict[str, Any] | None = None      # enrichment stats per state, when AI ran
    app_model: str | None = None          # file name of app_model.json when more than one page was explored
    crawl: dict[str, Any] | None = None   # {visited, skipped: {reason: count}}
    status: str = "running"               # running | completed | needs_sign_in | failed
