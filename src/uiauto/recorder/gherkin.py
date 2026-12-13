"""Recorded steps in Gherkin style.

    page.get_by_role("button", name="Login").click()    ->   User clicks the "Login" button on the homepage
    page.get_by_role("radio", name="Male").check()      ->   User selects the "Male" radio button on the "Sign up" page

This is a reading of the saved steps, not a second copy of them: the stored step text, the locators and the generated
test files do not change. The page a step happens on is remembered when the test is recorded (see stepmeta.py).
"""
from __future__ import annotations

import ast
import re
from urllib.parse import urlsplit

from uiauto.recorder.steps import ENV_PLACEHOLDER

ROLE_NOUN = {"button": "button", "link": "link", "radio": "radio button", "checkbox": "checkbox", "combobox": "dropdown",
             "listbox": "dropdown", "textbox": "field", "searchbox": "field", "tab": "tab", "menuitem": "menu item", "option": "option",
             "switch": "toggle", "heading": "heading", "img": "image", "row": "row", "cell": "cell", "slider": "slider"}
HOME_PATHS = {"", "/", "/index.html", "/index.htm", "/index.php", "/home", "/home/", "/default.aspx"}
MAX_TITLE = 40


def page_phrase(url: str | None, title: str | None = "") -> str:
    """'the homepage', 'the "Cart" page' or 'the /checkout page': where a step happens."""
    u = urlsplit(url or "")
    if u.scheme not in ("http", "https"):
        return ""
    if u.path in HOME_PATHS:
        return "the homepage"
    t = " ".join((title or "").split())
    if t and len(t) <= MAX_TITLE and '"' not in t:
        return f'the "{t}" page'
    return f"the {u.path.rstrip('/') or '/'} page"


def _const(n: ast.AST):
    return n.value if isinstance(n, ast.Constant) else None


def target_of(loc: str | None) -> tuple[str, str | None]:
    """(noun, name) of what a locator points at: ('button', 'Login'), ('field', 'Email'), ('element', '.card')."""
    try:
        node: ast.AST = ast.parse(loc or "", mode="eval").body
    except SyntaxError:
        return "element", None
    while True:
        if isinstance(node, ast.Attribute):
            node = node.value
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            m = node.func.attr
            a = [_const(x) for x in node.args]
            kw = {k.arg: _const(k.value) for k in node.keywords}
            first = a[0] if a else None
            if m == "get_by_role":
                name = kw.get("name")
                return ROLE_NOUN.get(str(first), str(first)), name if isinstance(name, str) else None
            if m in ("get_by_label", "get_by_placeholder"):
                return "field", first if isinstance(first, str) else None
            if m == "get_by_text":
                return "text", first if isinstance(first, str) else None
            if m == "get_by_alt_text":
                return "image", first if isinstance(first, str) else None
            if m in ("get_by_title", "get_by_test_id", "locator"):
                return "element", first if isinstance(first, str) else None
            node = node.func.value            # nth, filter, frame_locator ...: look at what they wrap
            continue
        return "element", None


def _the(noun: str, name: str | None) -> str:
    if noun == "text":
        return f'the text "{name}"' if name else "the text"
    return f'the "{name}" {noun}' if name else f"the {noun}"


def step_line(action: str, loc: str | None, method: str | None, value: str | None, page: str | None = None) -> str:
    """One recorded action as a sentence about the user. `page` is a page_phrase, appended as 'on ...'."""
    if action == "goto":
        ph = page_phrase(value)
        return f"User opens {ph or value or 'the page'}"
    noun, name = target_of(loc)
    secret = bool(value and ENV_PLACEHOLDER.match(value))
    if action == "click":
        verb = "double-clicks" if method == "dblclick" else "clicks"
        s = f"{verb} {_the(noun, name)}"
    elif action == "fill":
        field = _the("field", name) if noun in ("field", "dropdown") or name else "the field"
        s = f"enters the password in {field}" if secret else f'enters "{value}" in {field}'
    elif action == "select":
        s = f'selects "{value}" from {_the("dropdown", name)}'
    elif action in ("check", "uncheck"):
        kind = noun if noun in ("radio button", "checkbox", "toggle") else "checkbox"     # a label does not say which; the action does
        if action == "uncheck":
            s = f"unticks {_the(kind, name)}"
        else:
            s = f"selects {_the(kind, name)}" if kind == "radio button" else f"ticks {_the(kind, name)}"
    elif action == "press":
        s = f"presses {value}" + (f" in {_the('field', name)}" if name else "")
    elif action == "hover":
        s = f"hovers over {_the(noun, name)}"
    else:
        s = f"{action} {_the(noun, name)}"
    return f"User {s}" + (f" on {page}" if page else "")


def check_line(kind: str | None, value: str | None) -> str:
    """A recorded check as a Then-sentence."""
    v = value or ""
    return {"url": f'the page address is "{v}"', "title": f'the page title is "{v}"', "value": f'the field holds "{v}"',
            "text": f'the page shows "{v}"', "state": "the box is ticked" if v == "checked" else "the box is not ticked",
            "visible": f'"{v}" is visible', "hidden": f'"{v}" is not visible'}.get(kind or "", f'the check "{kind}" holds')


def lines(case, locs: dict, meta: dict) -> list[dict]:
    """The steps and checks of a recorded case, in order, as Gherkin-style lines.

    [{"n": step number in the case, "kind": "step" | "check", "text": ..., "k": 1-based number among the steps (None for a check)}]"""
    out, k = [], 0
    for s in case.steps:
        v = s.data.value if s.data else None
        if s.action == "expect":
            out.append({"n": s.n, "kind": "check", "k": None, "text": check_line(s.expect.kind if s.expect else None, s.expect.value if s.expect else v)})
            continue
        k += 1
        e = locs.get(str(s.n), {})
        page = (meta.get(str(s.n)) or {}).get("page") or None
        out.append({"n": s.n, "kind": "step", "k": k, "text": step_line(s.action, e.get("loc"), e.get("method"), v, page)})
    return out


def feature(case, locs: dict, meta: dict) -> str:
    """The whole case as a Gherkin feature file: Given the first page, When the actions, Then the checks."""
    body, phase = [], "start"
    for l in lines(case, locs, meta):
        if l["kind"] == "check":
            kw = "And" if phase == "then" else "Then"
            phase = "then"
        elif phase == "start" and l["text"].startswith("User opens"):
            kw, phase = "Given", "given"
        elif phase in ("start", "given", "then"):
            kw, phase = "When", "when"
        else:
            kw = "And"
        body.append(f"    {kw} {l['text']}")
    title = re.sub(r"[\r\n]+", " ", case.title).strip()
    return f"Feature: {title}\n\n  Scenario: {title}\n" + "\n".join(body) + "\n"
