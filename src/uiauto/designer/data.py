"""Synthetic, seeded test data (P2-FR-20..23, X-S-05).

Values are made up and never derived from real users. A component's value depends only on
(seed, component id, purpose), so it does not change when other components are added or removed.
Anything that must be unique per run uses a {{run_id}} template resolved in Phase 3.
"""
from __future__ import annotations

import hashlib
import random

from uiauto.core.models import Component

FIRST = ["Asha", "Ravi", "Meera", "Kabir", "Isha", "Dev", "Nina", "Arjun", "Tara", "Omar"]
LAST = ["Test", "Sample", "Demo", "Trial", "Example"]


def _rng(seed: int, comp_id: str, purpose: str) -> random.Random:
    h = hashlib.sha256(f"{seed}|{comp_id}|{purpose}".encode()).digest()
    return random.Random(int.from_bytes(h[:8], "big"))


def _num(s: str | None) -> float | None:
    try:
        return float(s) if s not in (None, "") else None
    except ValueError:
        return None


def input_kind(c: Component) -> str:
    """email | tel | number | url | date | password | name | text | textarea | search"""
    sub = (c.subtype or c.properties.get("input_type") or "text").lower()
    label = " ".join(filter(None, [c.label, c.accessible_name, c.placeholder, c.attributes.get("name")])).lower()
    if sub in ("email", "tel", "number", "url", "date", "password", "search", "textarea"):
        return sub
    if "email" in label:
        return "email"
    if any(w in label for w in ("phone", "mobile")):
        return "tel"
    if any(w in label for w in ("name",)):
        return "name"
    return "text"


def valid_value(c: Component, seed: int) -> str:
    k, r = input_kind(c), _rng(seed, c.id, "valid")
    p = c.properties
    if k == "email":
        return "user+{{run_id}}@example.com"
    if k == "tel":
        return f"+1-555-01{r.randint(0, 99):02d}"
    if k == "url":
        return "https://example.com"
    if k == "password":
        return "Test-Passw0rd!" + str(r.randint(10, 99))
    if k == "number":
        lo, hi = _num(p.get("min")), _num(p.get("max"))
        lo = 0 if lo is None else lo
        hi = lo + 100 if hi is None else hi
        return str(int((lo + hi) // 2))
    if k == "date":
        return "2030-01-15"
    if k == "name":
        return f"{r.choice(FIRST)} {r.choice(LAST)}"
    text = f"{r.choice(FIRST)} sample text"
    mx = _num(p.get("maxlength"))
    return text[: int(mx)] if mx else text


def of_length(n: int) -> str:
    return ("abcdefghij" * (n // 10 + 1))[:n]


def invalid_value(c: Component) -> tuple[str, str] | None:
    """(value, why) that violates the field's declared format, or None if there is nothing to violate."""
    k = input_kind(c)
    if k == "email":
        return "not-an-email", "missing @ and domain"
    if k == "url":
        return "not a url", "not a URL"
    if k == "number":
        return "abc", "not a number"
    if c.properties.get("pattern"):
        return "!!!", f"does not match pattern {c.properties['pattern']}"
    return None


def boundary_numbers(c: Component) -> list[tuple[str, str, bool]]:
    """(value, description, expected_valid) just inside and outside min/max."""
    lo, hi = _num(c.properties.get("min")), _num(c.properties.get("max"))
    out: list[tuple[str, str, bool]] = []
    fmt = lambda v: str(int(v)) if float(v).is_integer() else str(v)  # noqa: E731
    if lo is not None:
        out += [(fmt(lo), f"minimum {fmt(lo)}", True), (fmt(lo - 1), f"below minimum {fmt(lo)}", False)]
    if hi is not None:
        out += [(fmt(hi), f"maximum {fmt(hi)}", True), (fmt(hi + 1), f"above maximum {fmt(hi)}", False)]
    return out
