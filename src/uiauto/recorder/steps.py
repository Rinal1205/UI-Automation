"""Turn the recorder's Python output into numbered, human-readable steps.

    page.get_by_placeholder("Search").fill("paintbrush")   ->   Step 3: Enter "paintbrush" in "Search" field

Only a fixed set of actions is understood. A statement we cannot convert (a popup, a download, ...) is
reported as a warning and left out, never guessed at. Locator expressions are checked against an allow-list
before they are ever written into a test file.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

ACTIONS = {"click": "click", "dblclick": "click", "fill": "fill", "press": "press", "select_option": "select",
           "check": "check", "uncheck": "uncheck", "hover": "hover"}
LOCATOR_METHODS = {"get_by_role", "get_by_label", "get_by_placeholder", "get_by_text", "get_by_alt_text", "get_by_title",
                   "get_by_test_id", "locator", "nth", "filter", "frame_locator", "and_", "or_"}
LOCATOR_PROPS = {"first", "last", "content_frame"}
_PWD = re.compile(r"pass(word|wd)", re.I)
ENV_PLACEHOLDER = re.compile(r"^\{\{ENV:([A-Z_][A-Z0-9_]*)\}\}$")


@dataclass
class ParsedStep:
    n: int
    action: str                  # goto | click | fill | press | select | check | uncheck | hover
    description: str
    loc: str | None = None       # Playwright locator expression, e.g. page.get_by_label("Email")
    method: str | None = None    # the Playwright method (dblclick is a click)
    value: str | None = None     # what is typed / selected / pressed / opened
    secret: bool = False
    extra: str = ""              # constant keyword arguments, e.g. button="right"
    raw: str = ""                # the original statement, used only to replay it once in memory
    real_value: str | None = None   # secret value as typed; kept in memory for the replay, never written


@dataclass
class Parsed:
    steps: list[ParsedStep] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------------------------------------------
def _const(node: ast.AST):
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None


def safe_expr(node: ast.AST) -> bool:
    """True when a locator argument is a constant, re.compile(constant) or another allowed locator chain."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(safe_expr(e) for e in node.elts)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "re" and node.func.attr == "compile"):
        return all(isinstance(a, (ast.Constant, ast.Attribute)) for a in node.args) and not node.keywords
    return safe_locator(node)


def safe_locator(node: ast.AST) -> bool:
    """page.<allowed chain> with constant arguments only."""
    if isinstance(node, ast.Name):
        return re.fullmatch(r"page\d*", node.id) is not None
    if isinstance(node, ast.Attribute):
        return node.attr in LOCATOR_PROPS and safe_locator(node.value)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return (node.func.attr in LOCATOR_METHODS and safe_locator(node.func.value)
                and all(safe_expr(a) for a in node.args) and all(safe_expr(k.value) for k in node.keywords))
    return False


def is_safe_locator(expr: str) -> bool:
    try:
        return safe_locator(ast.parse(expr, mode="eval").body)
    except SyntaxError:
        return False


def _describe(node: ast.AST) -> str:
    """A short phrase for a locator: 'Search button', '"Email" field', 'text "Sign in"'."""
    parts: list[str] = []
    suffix = ""
    while True:
        if isinstance(node, ast.Attribute):
            suffix = {"first": " (first)", "last": " (last)"}.get(node.attr, "") + suffix
            node = node.value
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            m = node.func.attr
            a = [_const(x) for x in node.args]
            kw = {k.arg: _const(k.value) for k in node.keywords}
            first = a[0] if a else None
            if m == "get_by_role":
                name = kw.get("name")
                parts.append(f'"{name}" {first}' if isinstance(name, str) else str(first))
            elif m in ("get_by_label", "get_by_placeholder"):
                parts.append(f'"{first}" field')
            elif m == "get_by_text":
                parts.append(f'text "{first}"')
            elif m in ("get_by_alt_text", "get_by_title"):
                parts.append(f'"{first}"')
            elif m == "get_by_test_id":
                parts.append(f'element {first}')
            elif m == "locator":
                parts.append(f'element {first}')
            elif m == "nth":
                suffix = f" (#{(first or 0) + 1})" + suffix
            elif m == "frame_locator":
                parts.append(f"frame {first}")
            node = node.func.value
            continue
        break
    parts = [p for p in parts if p]
    # innermost scope last: "Add to cart button in element .card"
    return (" in ".join(parts) if parts else "the page element") + suffix


def parse(raw: str) -> Parsed:
    """Parse the recorder's pytest output into steps."""
    out = Parsed()
    try:
        tree = ast.parse(raw)
    except SyntaxError as e:
        out.warnings.append(f"The recording could not be read: {e.msg}")
        return out
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef)), None)
    if fn is None:
        out.warnings.append("The recording has no test function")
        return out
    for st in fn.body:
        src = ast.get_source_segment(raw, st) or ""
        step = _convert(st, src, raw, len(out.steps) + 1)
        if step is None:
            out.warnings.append(f"Skipped (not supported yet): {src.splitlines()[0][:100]}")
        else:
            out.steps.append(step)
    return out


def _convert(st: ast.stmt, src: str, raw: str, n: int) -> ParsedStep | None:
    if not (isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and isinstance(st.value.func, ast.Attribute)):
        return None
    call, fn = st.value, st.value.func
    args = [_const(a) for a in call.args]
    if isinstance(fn.value, ast.Name) and fn.value.id == "page" and fn.attr == "goto" and args and isinstance(args[0], str):
        return ParsedStep(n, "goto", f"Open {args[0]}", value=args[0], method="goto", raw=src)
    if fn.attr not in ACTIONS or not safe_locator(fn.value):
        return None
    if _root(fn.value) != "page":            # popups and other tabs (page1, page2) are not supported yet
        return None
    loc = ast.get_source_segment(raw, fn.value) or ""
    action = ACTIONS[fn.attr]
    where = _describe(fn.value)
    extra = ", ".join(f"{k.arg}={_const(k.value)!r}" for k in call.keywords if k.arg and isinstance(k.value, ast.Constant))
    step = ParsedStep(n, action, "", loc=loc, method=fn.attr, extra=extra, raw=src)
    first = args[0] if args else None
    if action in ("fill", "press", "select") and not isinstance(first, str):
        return None
    if action == "fill":
        step.value = first
        if _PWD.search(loc):
            step.secret, step.real_value, step.value = True, first, "{{ENV:UIAUTO_PASSWORD}}"
            step.description = f"Enter the password in {where}"
        else:
            step.description = f'Enter "{first}" in {where}'
    elif action == "press":
        step.value, step.description = first, f"Press {first} in {where}"
    elif action == "select":
        step.value, step.description = first, f'Select "{first}" in {where}'
    else:
        verb = {"click": "Double-click on" if fn.attr == "dblclick" else "Click on", "check": "Tick", "uncheck": "Untick", "hover": "Hover over"}[action]
        step.description = f"{verb} {where}"
    return step


def _root(node: ast.AST) -> str | None:
    while True:
        if isinstance(node, ast.Attribute):
            node = node.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            node = node.func.value
        elif isinstance(node, ast.Name):
            return node.id
        else:
            return None
