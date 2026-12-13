"""Matching an old component to a new one after the page changed (spec P3-FR-21, P3-FR-23).

Pure functions over plain dicts, so the rules can be tested without a browser.

A candidate is accepted only when ALL of these hold:
  * same component type
  * its name still means the same thing (similarity >= NAME_FLOOR), so Save -> Delete is never healed
  * total score >= min_score
  * it is clearly better than the next candidate (otherwise the match is ambiguous)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from uiauto.core.models import Component

NAME_FLOOR = 0.6
STABLE_ATTRS = ("name", "type", "placeholder", "href", "aria-label", "title", "autocomplete", "for", "role",
                "data-testid", "data-test-id", "data-test", "data-qa", "data-cy", "data-automation-id")
WEIGHTS = {"name": 0.40, "attrs": 0.20, "role": 0.10, "parent": 0.15, "ordinal": 0.10, "subtype": 0.05}


def _norm(s: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).split())


def name_of(d: dict) -> str:
    return _norm(d.get("name") or d.get("label") or d.get("text") or d.get("placeholder"))


def name_similarity(a: str, b: str) -> float:
    if not a and not b:
        return 0.5                                    # nothing to compare: neutral, not a match signal
    if not a or not b:
        return 0.0
    ta, tb = set(a.split()), set(b.split())
    ratio = SequenceMatcher(None, a, b).ratio()
    if ta <= tb or tb <= ta:                          # "save" -> "save changes"
        ratio = max(ratio, 0.85)
    return ratio


def describe(c: Component, by_id: dict[str, Component], ordinals: dict[str, int]) -> dict:
    """The facts used for matching. Stored at generation time and rebuilt from a fresh scan."""
    p = by_id.get(c.parent_id or "")
    return {
        "type": c.type.value, "subtype": c.subtype, "role": c.role,
        "name": c.accessible_name, "label": c.label, "text": (c.text or "")[:80], "placeholder": c.placeholder,
        "attributes": {k: v for k, v in c.attributes.items() if k in STABLE_ATTRS},
        "parent": {"type": p.type.value, "name": p.accessible_name or p.label} if p else None,
        "ordinal": ordinals.get(c.id, 0), "row_key": c.properties.get("row_key"),
    }


def ordinals_for(components: list[Component]) -> dict[str, int]:
    """Position of each component among components of the same type with the same parent."""
    seen: dict[tuple, int] = {}
    out: dict[str, int] = {}
    for c in components:
        k = (c.type.value, c.parent_id or "")
        out[c.id] = seen.get(k, 0)
        seen[k] = out[c.id] + 1
    return out


def _attr_sim(a: dict, b: dict) -> float:
    """Agreement on the attributes both versions have. A dropped attribute is a mild penalty; a changed one counts against."""
    if not a and not b:
        return 1.0                                    # neither has any, so nothing disagrees (same rule as parents)
    shared = set(a) & set(b)
    if not shared:
        return 0.3
    agree = sum(a[k] == b[k] for k in shared) / len(shared)
    return agree * (0.8 + 0.2 * len(shared) / len(set(a) | set(b)))


def score(old: dict, new: dict) -> tuple[float, float]:
    """(total score, name similarity). Caller has already checked the type."""
    ns = name_similarity(name_of(old), name_of(new))
    po, pn = old.get("parent"), new.get("parent")
    if po is None and pn is None:
        parent = 1.0
    elif po is None or pn is None:
        parent = 0.0
    else:
        parent = 0.5 * (po["type"] == pn["type"]) + 0.5 * name_similarity(_norm(po.get("name")), _norm(pn.get("name")))
    ordinal = 1.0 if old.get("ordinal") == new.get("ordinal") else 0.5
    total = (WEIGHTS["name"] * ns + WEIGHTS["attrs"] * _attr_sim(old.get("attributes", {}), new.get("attributes", {}))
             + WEIGHTS["role"] * (old.get("role") == new.get("role")) + WEIGHTS["parent"] * parent
             + WEIGHTS["ordinal"] * ordinal + WEIGHTS["subtype"] * (old.get("subtype") == new.get("subtype")))
    return total, ns


@dataclass
class Match:
    index: int | None          # index into the candidate list
    score: float = 0.0
    reason: str = ""           # empty when matched; else component_missing | ambiguous_match | meaning_changed | type_changed
    runner_up: float = 0.0


def best_match(old: dict, candidates: list[dict], min_score: float = 0.85, margin: float = 0.03) -> Match:
    same_type = [(i, c) for i, c in enumerate(candidates) if c["type"] == old["type"]]
    if not same_type:
        return Match(None, reason="type_changed" if candidates else "component_missing")
    ranked = sorted(((score(old, c), i) for i, c in same_type), key=lambda t: -t[0][0])
    (top, name_sim), idx = ranked[0]
    runner = ranked[1][0][0] if len(ranked) > 1 else 0.0
    old_has_name = bool(name_of(old))
    if old_has_name and name_sim < NAME_FLOOR:
        return Match(None, top, "meaning_changed", runner)
    if top < min_score:
        return Match(None, top, "component_missing", runner)
    if len(ranked) > 1 and top - runner < margin and ranked[1][0][0] >= min_score:
        return Match(None, top, "ambiguous_match", runner)
    return Match(idx, round(top, 3), "", runner)
