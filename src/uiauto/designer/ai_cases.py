"""AI-proposed test cases (spec P2-FR-10..15).

The LLM sees a text summary of the page structure (no images) and may propose extra end-to-end and
business-rule cases. Hard limits, enforced here and not by the prompt:
  * steps may only reference component ids that exist on the page; a case with an unknown id is discarded
  * the model cannot supply selectors, URLs or credentials: steps carry component ids and plain values
  * cases that duplicate an existing case (same targets and action sequence) are dropped
  * every AI case is origin="ai" and review_status="pending"; it never runs until a person approves it
"""
from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field

from uiauto.ai.client import AIUnavailable, LLMClient, wrap_untrusted
from uiauto.core.models import PageModel
from uiauto.designer.config import DesignerConfig
from uiauto.designer.models import (
    AINote, Expect, PageState, Precondition, Step, StepData, TargetRef, TestCase, Trace,
)
from uiauto.designer.rules import Ctx, nm

MAX_AI_CASES_PER_PAGE = 10

SYSTEM = (
    "You design UI test cases for one web page. You get a list of the page's components with ids. "
    "Propose up to 10 additional cases that a rule-based generator would miss: end-to-end scenarios across "
    "several components, business-rule validations, and realistic data combinations. "
    "Rules: every step that touches a component MUST use a component_id from the list. Never invent ids, "
    "selectors, URLs or credentials. Use only these actions: click, fill, select, check, uncheck, press, hover, "
    "wait_for, expect. For expect steps set expect_kind (visible, hidden, text, value, state, enabled, disabled, count) "
    "and expect_value. Use synthetic data only (example.com emails, made-up names). Do not propose destructive actions."
)


class _Step(BaseModel):
    action: Literal["click", "fill", "select", "check", "uncheck", "press", "hover", "wait_for", "expect"]
    component_id: str | None = None
    value: str | None = None
    expect_kind: Literal["visible", "hidden", "text", "value", "state", "enabled", "disabled", "count"] | None = None
    expect_value: str | None = None
    description: str = ""


class _Case(BaseModel):
    title: str
    type: Literal["functional", "negative", "boundary", "e2e"] = "e2e"
    priority: Literal["P0", "P1", "P2", "P3"] = "P2"
    steps: list[_Step] = Field(default_factory=list)
    expected_result: str = ""


class _Reply(BaseModel):
    cases: list[_Case] = Field(default_factory=list)


def _page_summary(ctx: Ctx) -> list[dict]:
    out = []
    for c in ctx.pm.components:
        if c.locator_status != "resolved":
            continue
        row = {"id": c.id, "type": c.type.value, "subtype": c.subtype, "name": nm(c), "required": c.state.required,
               "visible": c.state.visible, "role_hint": c.role_hint}
        if c.type.value == "dropdown" and c.properties.get("options"):
            row["options"] = [o["text"] for o in c.properties["options"]][:10]
        for k in ("maxlength", "min", "max", "pattern", "input_type"):
            if c.properties.get(k):
                row[k] = c.properties[k]
        out.append({k: v for k, v in row.items() if v not in (None, "")})
    return out


def _signature(targets: list[str], actions: list[str]) -> str:
    return json.dumps([sorted(set(targets)), actions])


def propose_cases(pm: PageModel, existing: list[TestCase], cfg: DesignerConfig, client: LLMClient) -> tuple[list[TestCase], dict]:
    """Returns (new cases, stats). Never raises on LLM failure: returns no cases and records the reason."""
    ctx = Ctx(pm, cfg)
    stats = {"model": client.model, "proposed": 0, "kept": 0, "discarded_unknown_id": 0,
             "discarded_duplicate": 0, "discarded_invalid": 0, "skipped": None}
    intent = cfg.intents.get(pm.page.state_id) or cfg.intents.get(pm.page.url_pattern) or ""
    user = (f"Page: {pm.page.title!r} ({pm.page.url_pattern}), state: {pm.page.state_id}\n"
            f"Intent from the owner (may be empty): {intent}\n"
            f"Components:\n" + wrap_untrusted(json.dumps(_page_summary(ctx), ensure_ascii=False)))
    try:
        reply = client.complete_json(SYSTEM, user, _Reply)
    except AIUnavailable as exc:
        stats["skipped"] = str(exc)[:160]
        return [], stats

    seen = {_signature(c.targets, [s.action for s in c.steps]) for c in existing}
    pg = pm.page
    out: list[TestCase] = []
    for raw in reply.cases[:MAX_AI_CASES_PER_PAGE]:
        stats["proposed"] += 1
        ids = [s.component_id for s in raw.steps if s.component_id]
        if any(i not in ctx.by_id or ctx.by_id[i].locator_status != "resolved" for i in ids):
            stats["discarded_unknown_id"] += 1
            continue
        if not raw.steps or not raw.title.strip() or any(s.action == "expect" and not s.expect_kind for s in raw.steps):
            stats["discarded_invalid"] += 1
            continue
        if any(s.action != "wait_for" and s.action != "press" and not s.component_id for s in raw.steps):
            stats["discarded_invalid"] += 1
            continue
        targets = list(dict.fromkeys(ids))
        sig = _signature(targets, [s.action for s in raw.steps])
        if sig in seen:
            stats["discarded_duplicate"] += 1
            continue
        seen.add(sig)
        steps = [Step(n=1, action="goto", description=f"Open {pg.url_pattern}", data=StepData(value=pg.url))]
        destructive = False
        for s in raw.steps:
            comp = ctx.by_id.get(s.component_id or "")
            if s.action == "click" and comp is not None and ctx.is_destructive(comp):
                destructive = True
            steps.append(Step(
                n=len(steps) + 1, action=s.action, description=s.description or f"{s.action} {nm(comp) if comp else ''}".strip(),
                target=TargetRef(component_id=comp.id, role_hint=comp.role_hint) if comp else None,
                data=StepData(value=s.value) if s.value is not None else None,
                expect=Expect(kind=s.expect_kind, value=s.expect_value) if s.action == "expect" and s.expect_kind else None))
        cid = "tc_" + hashlib.sha1(f"ai|{sig}|{raw.title}".encode()).hexdigest()[:10]
        pre = [Precondition(kind="page", value=pg.url_pattern)]
        if pg.state_id in ("authenticated", "user_menu_open"):
            pre.insert(0, Precondition(kind="authenticated"))
        out.append(TestCase(
            id=cid, title=raw.title.strip()[:120], type=raw.type, priority=raw.priority, origin="ai", rule=None,
            review_status="needs_review" if destructive else "pending", safety="destructive" if destructive else "safe",
            enabled=not destructive, tags=["ai"], preconditions=pre,
            page_state=PageState(url=pg.url, url_pattern=pg.url_pattern, state_id=pg.state_id),
            targets=targets, steps=steps, expected_result=raw.expected_result or raw.title,
            trace=Trace(components=targets), ai=AINote(model=client.model)))
        stats["kept"] += 1
    return out, stats
