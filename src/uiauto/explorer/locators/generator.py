"""Locator generation and validation.

Candidates are built from most to least stable. Each one is executed on the live
page and kept only if it matches exactly one element AND that element is the
very node the walker found (checked through window.__uiauto, no DOM changes).
"""
from __future__ import annotations

from typing import Any

from playwright.async_api import Frame, Locator as PWLocator

from uiauto.core.config import ExplorerConfig
from uiauto.core.logging import get_logger
from uiauto.core.models import Component, ComponentType as T, Locator
from uiauto.explorer.extraction.dom_snapshot import ARIA_ROLES, PageSnapshot

log = get_logger(__name__)

STABILITY = {
    "test_id": 0.98, "role": 0.9, "label": 0.88, "row_scoped": 0.82, "placeholder": 0.8,
    "id": 0.85, "name": 0.78, "text": 0.75, "css": 0.5, "nth": 0.4,
}
PW_ROLES = ARIA_ROLES - {"heading"}
TEXTUAL = {T.BUTTON, T.LINK, T.TAB, T.MENU_ITEM, T.CLICKABLE, T.ACCORDION, T.OPTION}


def _q(s: str) -> str:
    return repr(s)


def _base_expr(frame_path: list[str]) -> str:
    expr = "page"
    for sel in frame_path:
        expr += f".frame_locator({_q(sel)})"
    return expr


def build(frame: Frame, args: dict[str, Any]) -> PWLocator:
    """Rebuild a Playwright locator from the machine-readable args (used again in Phase 3)."""
    k = args["kind"]
    if k == "css":
        loc = frame.locator(args["css"])
    elif k == "role":
        loc = frame.get_by_role(args["role"], name=args["name"], exact=True, include_hidden=args.get("include_hidden", False))
    elif k == "label":
        loc = frame.get_by_label(args["label"], exact=True)
    elif k == "placeholder":
        loc = frame.get_by_placeholder(args["placeholder"], exact=True)
    elif k == "text":
        loc = frame.get_by_text(args["text"], exact=True)
    elif k == "row_scoped":
        loc = frame.get_by_role("row").filter(has_text=args["row_key"]).get_by_role(args["role"], name=args["name"], exact=True)
    else:
        raise ValueError(k)
    if "nth" in args:
        loc = loc.nth(args["nth"])
    return loc


def _candidates(c: Component, node: dict, cfg: ExplorerConfig, base: str) -> list[dict]:
    out: list[dict] = []
    a = node["attrs"]
    for attr in cfg.detection.test_id_attributes:
        if a.get(attr):
            v = a[attr]
            css = f'[{attr}="{v}"]'
            expr = f"{base}.get_by_test_id({_q(v)})" if attr == "data-testid" else f"{base}.locator({_q(css)})"
            out.append({"strategy": "test_id", "args": {"kind": "css", "css": css}, "value": expr})
            break
    role = c.role if c.role in PW_ROLES else None
    hidden = not c.state.visible
    if role and c.accessible_name:
        args = {"kind": "role", "role": role, "name": c.accessible_name}
        if hidden:
            args["include_hidden"] = True
        extra = ", include_hidden=True" if hidden else ""
        out.append({"strategy": "role", "args": args,
                    "value": f"{base}.get_by_role({_q(role)}, name={_q(c.accessible_name)}, exact=True{extra})"})
        if c.properties.get("row_key"):
            rk = c.properties["row_key"]
            out.append({"strategy": "row_scoped", "args": {"kind": "row_scoped", "row_key": rk, "role": role, "name": c.accessible_name},
                        "value": f"{base}.get_by_role('row').filter(has_text={_q(rk)}).get_by_role({_q(role)}, name={_q(c.accessible_name)}, exact=True)"})
    if c.label and node.get("label_source") in ("label-for", "label-wrap", "aria-labelledby", "aria-label") and node["tag"] in ("input", "select", "textarea"):
        out.append({"strategy": "label", "args": {"kind": "label", "label": c.label},
                    "value": f"{base}.get_by_label({_q(c.label)}, exact=True)"})
    if c.placeholder:
        out.append({"strategy": "placeholder", "args": {"kind": "placeholder", "placeholder": c.placeholder},
                    "value": f"{base}.get_by_placeholder({_q(c.placeholder)}, exact=True)"})
    if a.get("id") and node.get("id_generated") is False:
        css = f'{node["tag"]}[id="{a["id"]}"]'
        out.append({"strategy": "id", "args": {"kind": "css", "css": css}, "value": f"{base}.locator({_q(css)})"})
    if a.get("name") and node["tag"] in ("input", "select", "textarea", "button"):
        css = f'{node["tag"]}[name="{a["name"]}"]'
        if node.get("type") in ("radio", "checkbox") and a.get("value"):
            css += f'[value="{a["value"]}"]'
        out.append({"strategy": "name", "args": {"kind": "css", "css": css}, "value": f"{base}.locator({_q(css)})"})
    if c.type in TEXTUAL and c.text and len(c.text) <= 60 and not c.text.endswith("…"):
        out.append({"strategy": "text", "args": {"kind": "text", "text": c.text},
                    "value": f"{base}.get_by_text({_q(c.text)}, exact=True)"})
    if node.get("css_path"):
        out.append({"strategy": "css", "args": {"kind": "css", "css": node["css_path"]},
                    "value": f"{base}.locator({_q(node['css_path'])})"})
    return out


_IS_NODE = "(el, i) => !!window.__uiauto && window.__uiauto.els[i] === el"
_INDEX_OF = "(els, i) => els.indexOf(window.__uiauto.els[i])"


async def resolve_locators(components: list[Component], snap: PageSnapshot, cfg: ExplorerConfig) -> None:
    frames = {f.index: f for f in snap.frames}
    nodes = {f"{f.index}:{n['idx']}": (f, n) for f, n in snap.all_nodes()}
    limit = cfg.locators.max_locators_per_component
    for c in components:
        f, node = nodes[c.dom_ref]  # type: ignore[index]
        base = _base_expr(f.path)
        found: list[Locator] = []
        ambiguous: dict | None = None
        seen: set[str] = set()
        for cand in _candidates(c, node, cfg, base):
            if cand["value"] in seen:
                continue
            seen.add(cand["value"])
            if len(found) >= limit:
                break
            if not cfg.locators.validate_locators:
                found.append(Locator(strategy=cand["strategy"], value=cand["value"], args=cand["args"], stability=STABILITY[cand["strategy"]]))
                continue
            try:
                loc = build(f.frame, cand["args"])
                count = await loc.count()
                if count == 1:
                    ok = await loc.evaluate(_IS_NODE, node["idx"], timeout=2000)
                    if ok:
                        found.append(Locator(strategy=cand["strategy"], value=cand["value"], args=cand["args"],
                                             unique=True, stability=STABILITY[cand["strategy"]]))
                elif count > 1 and ambiguous is None and cand["strategy"] in ("role", "text", "label", "test_id"):
                    ambiguous = cand
            except Exception as exc:
                log.debug("locator_failed", component=c.id, strategy=cand["strategy"], error=str(exc)[:120])
        if not found and ambiguous is not None:
            # last resort: the ambiguous locator plus its position
            try:
                loc = build(f.frame, ambiguous["args"])
                pos = await loc.evaluate_all(_INDEX_OF, node["idx"])
                if pos >= 0:
                    args = {**ambiguous["args"], "nth": pos}
                    nth_loc = build(f.frame, args)
                    if await nth_loc.evaluate(_IS_NODE, node["idx"], timeout=2000):
                        found.append(Locator(strategy="nth", value=f"{ambiguous['value']}.nth({pos})", args=args,
                                             unique=True, stability=STABILITY["nth"]))
            except Exception:
                pass
        found.sort(key=lambda l: l.stability, reverse=True)
        if found:
            found[0].primary = True
            c.locator_status = "resolved"
        c.locators = found
