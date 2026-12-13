"""Rule-based detectors: one per component type.

Each detector looks at one raw DOM node (from the walker, joined with the
accessibility tree) and may return a Classification with a confidence score.
The registry runs every detector and keeps the most confident answer. New types
are added by writing a class and decorating it with @register - the pipeline
does not change.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from uiauto.core.models import ComponentType as T

Node = dict


@dataclass
class Classification:
    type: T
    confidence: float
    subtype: str | None = None
    detector: str = ""
    signals: list[str] = field(default_factory=list)


class Detector:
    name = "Detector"

    def detect(self, n: Node) -> Classification | None:  # pragma: no cover - interface
        raise NotImplementedError

    def hit(self, t: T, conf: float, subtype: str | None = None, *signals: str) -> Classification:
        return Classification(t, conf, subtype, self.name, list(signals))


REGISTRY: list[Detector] = []


def register(cls: type[Detector]) -> type[Detector]:
    REGISTRY.append(cls())
    return cls


def eff_role(n: Node) -> str | None:
    """Explicit ARIA role wins, then the browser's accessibility role, then the HTML implicit role."""
    return n.get("role") or n.get("ax_role") or n.get("implicit_role")


def _cls(n: Node) -> str:
    return (n["attrs"].get("class") or "").lower()


DATE_HINT = re.compile(r"\b(date|dob|birth|from|to|start|end)\b|dd[/.-]mm|mm[/.-]dd|yyyy", re.I)
TEXT_TYPES = {"text", "email", "password", "search", "tel", "url", "number"}
DATE_TYPES = {"date", "datetime-local", "month", "week", "time"}


@register
class TextInputDetector(Detector):
    name = "TextInputDetector"

    def detect(self, n):
        tag, typ, role = n["tag"], n.get("type"), eff_role(n)
        if n.get("role") in ("combobox", "listbox"):
            return None
        if tag == "textarea":
            return self.hit(T.TEXT_INPUT, 0.97, "textarea", "tag=textarea")
        if tag == "input" and typ in TEXT_TYPES:
            if n["attrs"].get("list"):
                return None  # datalist -> dropdown/autocomplete
            sub = "number" if typ == "number" else typ
            return self.hit(T.TEXT_INPUT, 0.97, sub, f"input[type={typ}]")
        if role in ("textbox", "searchbox") and tag not in ("input", "textarea"):
            return self.hit(T.TEXT_INPUT, 0.85, "custom", f"role={role}")
        if role == "spinbutton" and tag != "input":
            return self.hit(T.TEXT_INPUT, 0.85, "number", "role=spinbutton")
        if n.get("interactive_reason") == "contenteditable":
            return self.hit(T.TEXT_INPUT, 0.82, "rich_text", "contenteditable")
        return None


@register
class DatePickerDetector(Detector):
    name = "DatePickerDetector"

    def detect(self, n):
        typ = n.get("type")
        if n["tag"] == "input" and typ in DATE_TYPES:
            return self.hit(T.DATE_PICKER, 0.97, typ, f"input[type={typ}]")
        if n["tag"] == "input" and typ in ("text", None):
            hint = " ".join(filter(None, [n.get("placeholder"), n["attrs"].get("name"), n.get("label"), _cls(n)]))
            if DATE_HINT.search(hint) and re.search(r"date|dd|yyyy|dob", hint, re.I):
                return self.hit(T.DATE_PICKER, 0.98, "custom", "text input with date hints")
        return None


@register
class ButtonDetector(Detector):
    name = "ButtonDetector"

    def detect(self, n):
        tag, typ, role = n["tag"], n.get("type"), n.get("role")
        if role and role not in ("button",):
            return None
        sub = "icon_only" if n.get("icon_only") and not n.get("text") else None
        if n.get("haspopup") in ("menu", "true") and not sub:
            sub = "menu_trigger"
        if tag == "button":
            return self.hit(T.BUTTON, 0.97, sub or (n["attrs"].get("type") or ("submit" if n.get("in_form") else "button")), "tag=button")
        if tag == "input" and typ in ("submit", "button", "reset", "image"):
            return self.hit(T.BUTTON, 0.97, sub or typ, f"input[type={typ}]")
        if role == "button":
            if n.get("haspopup") == "listbox":
                return None
            return self.hit(T.BUTTON, 0.9, sub or "aria", "role=button")
        return None


@register
class AccordionDetector(Detector):
    name = "AccordionDetector"

    def detect(self, n):
        if n["tag"] == "summary":
            return self.hit(T.ACCORDION, 0.95, "details", "tag=summary")
        if eff_role(n) == "button" and n.get("expanded") is not None and n["attrs"].get("aria-controls") and not n.get("haspopup"):
            return self.hit(T.ACCORDION, 0.98, "disclosure", "button with aria-expanded + aria-controls")
        return None


@register
class DropdownDetector(Detector):
    name = "DropdownDetector"

    def detect(self, n):
        tag, role = n["tag"], n.get("role")
        if tag == "select":
            return self.hit(T.DROPDOWN, 0.97, "multi_select" if n.get("multiple") else "native", "tag=select")
        if tag == "input" and n["attrs"].get("list"):
            return self.hit(T.DROPDOWN, 0.93, "autocomplete", "input with datalist")
        if role == "combobox":
            return self.hit(T.DROPDOWN, 0.9, "autocomplete" if tag == "input" else "custom", "role=combobox")
        if role == "listbox":
            return self.hit(T.DROPDOWN, 0.86, "listbox", "role=listbox")
        if n.get("haspopup") == "listbox":
            return self.hit(T.DROPDOWN, 0.9, "custom", "aria-haspopup=listbox")
        return None


@register
class CheckRadioDetector(Detector):
    name = "CheckRadioDetector"

    def detect(self, n):
        tag, typ, role = n["tag"], n.get("type"), n.get("role")
        if role == "switch":
            return self.hit(T.SWITCH, 0.95 if tag == "input" else 0.9, None, "role=switch")
        if tag == "input" and typ == "checkbox":
            return self.hit(T.CHECKBOX, 0.97, None, "input[type=checkbox]")
        if tag == "input" and typ == "radio":
            return self.hit(T.RADIO, 0.97, None, "input[type=radio]")
        if role == "checkbox":
            return self.hit(T.CHECKBOX, 0.9, "aria", "role=checkbox")
        if role == "radio":
            return self.hit(T.RADIO, 0.9, "aria", "role=radio")
        return None


@register
class LinkDetector(Detector):
    name = "LinkDetector"

    def detect(self, n):
        role = eff_role(n)
        if n["tag"] in ("a", "area") and n["attrs"].get("href") is not None and not n.get("role"):
            return self.hit(T.LINK, 0.95, "icon_only" if n.get("icon_only") and not n.get("text") else None, "a[href]")
        if role == "link":
            return self.hit(T.LINK, 0.88, "aria", "role=link")
        return None


@register
class MiscControlDetector(Detector):
    name = "MiscControlDetector"

    def detect(self, n):
        tag, typ, role = n["tag"], n.get("type"), n.get("role")
        if tag == "input" and typ == "range" or role == "slider":
            return self.hit(T.SLIDER, 0.95, None, "range/slider")
        if tag == "input" and typ == "file":
            return self.hit(T.FILE_UPLOAD, 0.97, None, "input[type=file]")
        if tag == "input" and typ == "color":
            return self.hit(T.TEXT_INPUT, 0.9, "color", "input[type=color]")
        if role == "tab":
            return self.hit(T.TAB, 0.95, None, "role=tab")
        if role in ("menuitem", "menuitemcheckbox", "menuitemradio"):
            return self.hit(T.MENU_ITEM, 0.93, role.replace("menuitem", "") or None, f"role={role}")
        if role == "option":
            return self.hit(T.OPTION, 0.9, None, "role=option")
        if role == "treeitem":
            return self.hit(T.MENU_ITEM, 0.85, "tree", "role=treeitem")
        return None


@register
class ContainerDetector(Detector):
    name = "ContainerDetector"

    def detect(self, n):
        k = n.get("container_kind")
        if not k:
            return None
        if n["attrs"].get("role") in ("presentation", "none"):
            return None
        if k == "implicit_form":
            # a heuristic, so it stays below the AI-review threshold (0.7) and a person or the model can confirm it
            return self.hit(T.FORM, 0.65, "implicit", "heuristic: container with 2+ fields and a submit-like button, no <form> tag")
        if k == "form" or k == "search":
            return self.hit(T.FORM, 0.95, "search" if k == "search" or n["attrs"].get("role") == "search" else None, f"container={k}")
        if k in ("table", "grid", "treegrid"):
            t = n.get("table") or {}
            if k == "table" and not t.get("headers") and t.get("rows", 0) <= 1:
                return self.hit(T.TABLE, 0.6, "layout?", "table without headers")
            return self.hit(T.TABLE, 0.95, None if k == "table" else k, f"container={k}")
        if k in ("nav", "navigation"):
            return self.hit(T.NAVIGATION, 0.95, None, f"container={k}")
        if k in ("menu", "menubar"):
            return self.hit(T.MENU, 0.93, k, f"role={k}")
        if k in ("dialog", "alertdialog"):
            return self.hit(T.MODAL, 0.95, "alert" if k == "alertdialog" else None, f"container={k}")
        if k == "overlay":
            return self.hit(T.MODAL, 0.6, "overlay", "fixed full-screen layer with controls")
        if k == "tablist":
            return self.hit(T.TABS, 0.95, None, "role=tablist")
        if k == "tabpanel":
            return self.hit(T.TAB_PANEL, 0.9, None, "role=tabpanel")
        if k == "radiogroup":
            return self.hit(T.RADIO_GROUP, 0.93, None, "role=radiogroup")
        return None


_CLASS_HINTS: list[tuple[str, T]] = [
    (r"\b(btn|button)\b|[-_](btn|button)\b|\bbtn[-_]", T.BUTTON),
    (r"dropdown|select|picker", T.DROPDOWN),
    (r"checkbox|check-box", T.CHECKBOX),
    (r"toggle|switch", T.SWITCH),
    (r"\btab\b|[-_]tab\b|\btab[-_]", T.TAB),
    (r"\blink\b|[-_]link\b", T.LINK),
    (r"card|tile|item|row", T.CLICKABLE),
]


@register
class ClickableFallbackDetector(Detector):
    """Elements that look clickable (pointer cursor, onclick, tabindex) but have no role.

    These get low confidence on purpose: they are the ones the AI layer will review.
    """

    name = "ClickableFallbackDetector"

    def detect(self, n):
        reason = n.get("interactive_reason")
        if reason not in ("pointer-cursor", "onclick", "tabindex") or n.get("role"):
            return None
        cls = _cls(n) + " " + (n["attrs"].get("id") or "").lower()
        for pattern, t in _CLASS_HINTS:
            if re.search(pattern, cls):
                conf = 0.65 if t is not T.CLICKABLE else 0.5
                return self.hit(t, conf, "custom", f"{reason} + class hint", f"class~{pattern}")
        conf = 0.55 if reason == "pointer-cursor" and n["attrs"].get("tabindex") else 0.5
        return self.hit(T.CLICKABLE, conf, "custom", reason)


def classify(n: Node, detectors: list[Detector] | None = None) -> Classification | None:
    best: Classification | None = None
    for d in detectors or REGISTRY:
        try:
            c = d.detect(n)
        except Exception:  # a broken plugin must not stop the run
            c = None
        if c and (best is None or c.confidence > best.confidence):
            best = c
    return best


LinkHook = Callable[[Node], None]
