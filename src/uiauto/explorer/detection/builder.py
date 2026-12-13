"""Turns a page snapshot into typed components: classify, label, group, hint, ID."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlparse

from uiauto.core.config import ExplorerConfig
from uiauto.core.models import (
    COMPOSITE_TYPES, BBox, Component, ComponentState, ComponentType as T, Detection,
)
from uiauto.explorer.detection.detectors import classify, eff_role
from uiauto.explorer.extraction.dom_snapshot import PageSnapshot

KEEP_ATTRS = {
    "id", "name", "type", "class", "href", "target", "placeholder", "autocomplete", "maxlength",
    "minlength", "pattern", "min", "max", "step", "accept", "multiple", "required", "readonly",
    "disabled", "role", "title", "for", "value", "list", "form", "tabindex",
}


def _attrs(n: dict, test_ids: list[str]) -> dict[str, str]:
    out = {}
    for k, v in n["attrs"].items():
        if k in KEEP_ATTRS or k.startswith("aria-") or k in test_ids or k.startswith("data-test"):
            if k == "value" and n["tag"] == "input" and n.get("type") in ("text", "email", "search", "tel", "url", "number", None):
                continue  # user data, not structure
            if k == "class":
                v = " ".join(v.split()[:6])
            out[k] = v
    return out


def _words_match(text: str | None, words: list[str]) -> bool:
    t = (text or "").lower().strip()
    t = re.sub(r"[^a-z ]+", " ", t)
    t = " ".join(t.split())
    return any(t == w or t.startswith(w + " ") or t.endswith(" " + w) or f" {w} " in f" {t} " for w in words)


def _properties(t: T, n: dict, page_origin: str) -> dict:
    a = n["attrs"]
    p: dict = {}
    if t in (T.TEXT_INPUT, T.DATE_PICKER):
        for k in ("maxlength", "minlength", "pattern", "autocomplete", "min", "max", "step", "inputmode"):
            if a.get(k):
                p[k] = a[k]
        if n.get("type"):
            p["input_type"] = n["type"]
    elif t == T.DROPDOWN:
        if n.get("options") is not None:
            p["options"] = n["options"]
            p["multiple"] = bool(n.get("multiple"))
        else:
            p["options_load_on_open"] = True
            if a.get("aria-controls"):
                p["controls"] = a["aria-controls"]
    elif t in (T.CHECKBOX, T.RADIO, T.SWITCH):
        if n.get("radio_name"):
            p["group_name"] = n["radio_name"]
        if a.get("value"):
            p["value"] = a["value"]
    elif t == T.LINK:
        href = n.get("href") or a.get("href")
        if href:
            p["href"] = href
            u = urlparse(href)
            p["internal"] = (not u.netloc) or f"{u.scheme}://{u.netloc}" == page_origin
            if href.startswith(("javascript:", "#")) or u.fragment and u.path in ("", urlparse(page_origin).path):
                p["in_page"] = True
        if a.get("target") == "_blank":
            p["opens_new_tab"] = True
    elif t == T.BUTTON:
        if n.get("haspopup"):
            p["haspopup"] = n["haspopup"]
        if a.get("aria-controls"):
            p["controls"] = a["aria-controls"]
    elif t == T.TABLE and n.get("table"):
        p.update({k: v for k, v in n["table"].items() if v not in (None, [], "")})
    elif t == T.MODAL:
        p["open"] = bool(n.get("visible"))
        if n.get("heading"):
            p["title"] = n["heading"]
        if a.get("aria-modal"):
            p["aria_modal"] = a["aria-modal"] == "true"
    elif t in (T.TAB, T.TAB_PANEL, T.ACCORDION):
        if a.get("aria-controls"):
            p["controls"] = a["aria-controls"]
    elif t == T.SLIDER:
        for k in ("min", "max", "step", "aria-valuemin", "aria-valuemax", "aria-valuenow"):
            if a.get(k):
                p[k.replace("aria-value", "")] = a[k]
    elif t == T.FILE_UPLOAD:
        if a.get("accept"):
            p["accept"] = a["accept"]
        p["multiple"] = "multiple" in a
    return p


def build_components(snap: PageSnapshot, cfg: ExplorerConfig) -> list[Component]:
    test_ids = cfg.detection.test_id_attributes
    auth = cfg.auth
    page_origin = "{0.scheme}://{0.netloc}".format(urlparse(snap.url))
    comps: list[Component] = []
    by_ref: dict[str, Component] = {}
    sig_count: dict[str, int] = {}
    # password fields per container, to tag login forms
    pw_containers: set[str] = set()
    parents: list[Component | None] = []

    for f, n in snap.all_nodes():
        c = classify(n)
        if c is None:
            continue
        ref = f"{f.index}:{n['idx']}"
        role = eff_role(n)
        name = n.get("ax_name") or n.get("name") or None
        if not name and c.type in (T.CLICKABLE, T.BUTTON, T.LINK, T.TAB, T.MENU_ITEM) and n.get("text"):
            name = n["text"][:80]
        if not name and c.type == T.FORM and n.get("heading"):
            name = n["heading"]                                  # implicit forms are named after their heading
        label = n.get("label")
        label_src = n.get("label_source")
        if not label and n.get("nearby_text"):
            label, label_src = n["nearby_text"], "nearby-text"
        signals = list(c.signals)
        if label_src:
            signals.append(f"label:{label_src}")
        sources = ["dom"] + (["ax"] if n.get("ax_role") or n.get("ax_name") else [])

        # parent = nearest container ancestor that became a component (same frame)
        parent = None
        for cidx in reversed(n.get("containers") or []):
            pc = by_ref.get(f"{f.index}:{cidx}")
            if pc is not None:
                parent = pc
                break

        comp = Component(
            id="",
            type=c.type,
            subtype=c.subtype,
            role=role,
            accessible_name=name,
            label=label,
            placeholder=n.get("placeholder"),
            text=n.get("text") or None if n["tag"] != "select" and c.type not in (T.TABLE, T.FORM, T.NAVIGATION, T.MENU, T.TAB_PANEL, T.MODAL, T.TABS) else None,
            tag=n["tag"],
            attributes=_attrs(n, test_ids),
            state=ComponentState(
                visible=bool(n.get("visible")),
                enabled=not n.get("disabled"),
                required=n.get("required") or None,
                readonly=n.get("readonly") or None,
                checked=n.get("checked"),
                selected=n.get("selected"),
                expanded=n.get("expanded"),
            ),
            properties=_properties(c.type, n, page_origin),
            bbox=BBox(**n["bbox"]) if n.get("visible") else None,
            frame_path=f.path,
            in_shadow_dom=bool(n.get("in_shadow")),
            parent_id=None,
            detection=Detection(sources=sources, confidence=round(c.confidence, 2), detector=c.detector, signals=signals),
            dom_ref=ref,
        )
        if n.get("row_key"):
            comp.properties["row_key"] = n["row_key"]

        # role hints used by sign-in, logout and later test generation
        if c.type in (T.BUTTON, T.LINK, T.MENU_ITEM, T.CLICKABLE) and (
            _words_match(name, auth.logout_words) or _words_match(n.get("text"), auth.logout_words)
        ):
            comp.role_hint = "logout"
        elif c.type == T.BUTTON and (n.get("haspopup") or n.get("expanded") is not None) and (
            _words_match(name, auth.user_menu_words) or any(w in (n["attrs"].get("class") or "").lower() for w in ("avatar", "user-menu", "usermenu", "profile", "account"))
        ):
            comp.role_hint = "user_menu"
        elif c.type == T.TEXT_INPUT and c.subtype == "password":
            comp.role_hint = "password"
            if parent:
                pw_containers.add(parent.dom_ref or "")
        elif c.type == T.TEXT_INPUT and (
            c.subtype == "search" or role == "searchbox" or _words_match(n.get("placeholder"), ["search"]) or _words_match(label, ["search"])
        ):
            comp.role_hint = "search"
        elif c.type == T.TEXT_INPUT and n["attrs"].get("autocomplete") == "username":
            comp.role_hint = "username"

        parents.append(parent)
        comps.append(comp)
        by_ref[ref] = comp

    # Stable IDs: hash of what the component *is*, not where it sits in the DOM.
    for comp, parent in zip(comps, parents):
        tid = next((comp.attributes[a] for a in test_ids if a in comp.attributes), "")
        key = comp.accessible_name or comp.label or comp.placeholder or comp.attributes.get("name") or comp.text or ""
        psig = f"{parent.type.value}:{parent.accessible_name or ''}:{parent.id}" if parent else ""
        sig = f"{comp.type.value}|{comp.role}|{key[:60]}|{tid}|{psig}|{comp.properties.get('row_key', '')}|{'/'.join(comp.frame_path)}"
        ordinal = sig_count.get(sig, 0)
        sig_count[sig] = ordinal + 1
        h = hashlib.sha1(f"{sig}|{ordinal}".encode()).hexdigest()[:10]
        prefix = "grp" if comp.type in COMPOSITE_TYPES else "cmp"
        comp.id = f"{prefix}_{h}"
        if parent:
            comp.parent_id = parent.id
            parent.children.append(comp.id)

    # Login form + submit hints
    for comp, parent in zip(comps, parents):
        if comp.type == T.FORM and comp.dom_ref in pw_containers:
            comp.role_hint = "login_form"
            comp.subtype = comp.subtype or "login"
        if (comp.type == T.TEXT_INPUT and comp.subtype in ("email", "text") and not comp.role_hint
                and parent is not None and parent.dom_ref in pw_containers):
            comp.role_hint = "username"
        if comp.type == T.BUTTON and parent is not None and parent.dom_ref in pw_containers and not comp.role_hint and (
            comp.subtype == "submit" or _words_match(comp.accessible_name, [w.lower() for w in auth.login_words] + ["submit", "continue", "next"])
        ):
            comp.role_hint = "login_submit"
    return comps
