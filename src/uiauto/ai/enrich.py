"""Phase 1 AI enrichment (spec P1-FR-50..53).

Reviews components the rules are unsure about (confidence below the threshold, or type "clickable").
It writes only to `component.ai`. It never changes `type`, locators or any rule-derived field.
Only text and DOM-derived attributes are sent, never images (X-L-02).
"""
from __future__ import annotations

import json

from pydantic import BaseModel, Field

from uiauto.ai.client import AIUnavailable, LLMClient, wrap_untrusted
from uiauto.core.config import ExplorerConfig
from uiauto.core.logging import get_logger
from uiauto.core.models import AIAnnotation, Component, ComponentType, PageModel

log = get_logger(__name__)
_TYPES = {t.value for t in ComponentType}
_ATTR_KEYS = ("id", "class", "role", "type", "name", "placeholder", "href", "title", "aria-label", "aria-haspopup",
              "aria-expanded", "aria-controls")

SYSTEM = (
    "Classify web UI components. For each component in the list, decide what kind of control it really is "
    f"(one of: {', '.join(sorted(_TYPES))}), give a short human name, and one short sentence for its purpose. "
    "Return {\"items\": [{\"id\", \"suggested_type\", \"suggested_name\", \"purpose\", \"confidence\" (0-1), \"notes\"}]}. "
    "Use only ids from the list. If unsure, lower the confidence."
)


class _Item(BaseModel):
    id: str
    suggested_type: str | None = None
    suggested_name: str | None = None
    purpose: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    notes: str | None = None


class _Reply(BaseModel):
    items: list[_Item] = Field(default_factory=list)


def needs_review(c: Component, threshold: float) -> bool:
    return c.detection.confidence < threshold or c.type == ComponentType.CLICKABLE


def _summary(c: Component, parent_type: str | None) -> dict:
    return {
        "id": c.id, "current_type": c.type.value, "tag": c.tag, "role": c.role,
        "name": c.accessible_name, "label": c.label, "text": (c.text or "")[:80],
        "attributes": {k: v[:80] for k, v in c.attributes.items() if k in _ATTR_KEYS},
        "parent_type": parent_type,
    }


def enrich_page(pm: PageModel, client: LLMClient, cfg: ExplorerConfig) -> dict:
    """Annotate low-confidence components. Never raises: failures are recorded per component."""
    ai = cfg.ai
    by_id = {c.id: c for c in pm.components}
    todo = [c for c in pm.components if needs_review(c, cfg.detection.ai_confidence_threshold)]
    stats = {"model": client.model, "candidates": len(todo), "annotated": 0, "failed": 0, "skipped_by_budget": 0}
    batches = [todo[i:i + ai.max_components_per_call] for i in range(0, len(todo), ai.max_components_per_call)]
    for n, batch in enumerate(batches):
        if n >= ai.max_calls_per_page:
            skipped = sum(len(b) for b in batches[n:])
            stats["skipped_by_budget"] += skipped
            break
        payload = [_summary(c, by_id[c.parent_id].type.value if c.parent_id in by_id else None) for c in batch]
        try:
            reply = client.complete_json(SYSTEM, wrap_untrusted(json.dumps(payload, ensure_ascii=False)), _Reply)
        except AIUnavailable as exc:
            log.warning("ai_enrichment_failed", reason=str(exc)[:160])
            for c in batch:
                c.ai = AIAnnotation(model=client.model, status="ai_failed", notes=str(exc)[:160])
            stats["failed"] += len(batch)
            continue
        answered = {i.id: i for i in reply.items if i.id in {c.id for c in batch}}  # ignore invented ids
        for c in batch:
            item = answered.get(c.id)
            if item is None:
                c.ai = AIAnnotation(model=client.model, status="ai_failed", notes="no answer for this component")
                stats["failed"] += 1
                continue
            st = item.suggested_type if item.suggested_type in _TYPES else None
            c.ai = AIAnnotation(
                model=client.model, status="ok", suggested_type=st, suggested_name=(item.suggested_name or None),
                purpose=item.purpose, confidence=item.confidence, notes=item.notes,
                disagrees=bool(st and st != c.type.value),
            )
            if "ai" not in c.detection.sources:
                c.detection.sources.append("ai")
            stats["annotated"] += 1
    return stats
