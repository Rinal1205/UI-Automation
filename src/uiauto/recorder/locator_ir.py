"""Recorded Playwright locators as data, so they can be written out in other tools' syntax.

A recorded step stores a Python expression such as

    page.get_by_role("dialog", name="Cart").get_by_role("button", name="Close")
    page.locator("iframe[title='Pay']").content_frame.get_by_role("textbox", name="Card")

`parse_locator` turns it into a `Chain` (only the allow-listed shapes of recorder/steps.py are accepted),
`to_js` writes it as the same Playwright call in JavaScript / TypeScript, and `engine_problems` lists anything the
in-page engine (engine_js.py, used for Selenium and Cypress) cannot do, so an export can say so instead of guessing.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field

JS_METHOD = {
    "get_by_role": "getByRole", "get_by_label": "getByLabel", "get_by_placeholder": "getByPlaceholder",
    "get_by_text": "getByText", "get_by_alt_text": "getByAltText", "get_by_title": "getByTitle",
    "get_by_test_id": "getByTestId", "locator": "locator", "nth": "nth", "filter": "filter",
    "frame_locator": "frameLocator", "and_": "and", "or_": "or",
}
JS_PROP = {"first": "first", "last": "last", "content_frame": "contentFrame"}     # properties in Python, calls in JS
ENGINE_METHODS = {"get_by_role", "get_by_label", "get_by_placeholder", "get_by_text", "get_by_alt_text", "get_by_title",
                  "get_by_test_id", "locator", "nth", "filter", "frame_locator", "first", "last", "content_frame"}
ENGINE_ROLE_OPTS = {"name", "exact", "checked", "disabled", "expanded", "pressed", "selected", "level", "include_hidden"}
_FLAGS = {"IGNORECASE": "i", "I": "i", "DOTALL": "s", "S": "s", "MULTILINE": "m", "M": "m"}
_PY_ONLY_REGEX = re.compile(r"\(\?(?![:=!<])|\(\?<[A-Za-z]|\\[AZ]")        # inline flags, named groups, \A \Z
_PW_ONLY_CSS = re.compile(r"^(role|id|data-testid|internal:)[=:]|>>|:has-text\(|:text\(|:text-is\(|:visible|:nth-match\(")


class Unsupported(ValueError):
    """The locator, or a part of it, cannot be expressed in the requested target."""


@dataclass
class Rx:
    pattern: str
    flags: str = ""


@dataclass
class Call:
    name: str                                   # Playwright (Python) name: get_by_role, nth, first, ...
    args: list = field(default_factory=list)    # str | int | bool | float | None | Rx | Chain
    kw: dict = field(default_factory=dict)
    prop: bool = False                          # first / last / content_frame are properties in Python


@dataclass
class Chain:
    calls: list[Call]


# ---------------------------------------------------------------------------------------------------------------
def _value(node: ast.AST):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_value(e) for e in node.elts]
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "compile"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "re"):
        pattern = _value(node.args[0]) if node.args else None
        if not isinstance(pattern, str):
            raise Unsupported("a regular expression that is not a plain string")
        flags = ""
        for extra in node.args[1:]:
            name = extra.attr if isinstance(extra, ast.Attribute) else None
            if name not in _FLAGS:
                raise Unsupported(f"regular expression flag {ast.unparse(extra)}")
            flags += _FLAGS[name]
        return Rx(pattern, "".join(sorted(set(flags))))
    return _chain(node)


def _chain(node: ast.AST) -> Chain:
    calls: list[Call] = []
    while True:
        if isinstance(node, ast.Name):
            if node.id != "page":
                raise Unsupported(f"locator starts at '{node.id}', not 'page' (popups are not supported)")
            break
        if isinstance(node, ast.Attribute):
            if node.attr not in JS_PROP:
                raise Unsupported(f"property .{node.attr}")
            calls.append(Call(node.attr, prop=True))
            node = node.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr not in JS_METHOD:
                raise Unsupported(f"method .{node.func.attr}()")
            calls.append(Call(node.func.attr, [_value(a) for a in node.args], {k.arg: _value(k.value) for k in node.keywords if k.arg}))
            node = node.func.value
        else:
            raise Unsupported("an unexpected locator shape")
    calls.reverse()
    return Chain(calls)


def parse_locator(expr: str) -> Chain:
    """Parse a recorded locator expression. Raises Unsupported for anything outside the supported shapes."""
    try:
        return _chain(ast.parse(expr, mode="eval").body)
    except SyntaxError as e:
        raise Unsupported(f"not a valid expression: {e.msg}") from e


# ---------------------------------------------------------------------------------------------------------------
def camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(p.capitalize() for p in rest)


def js_literal(v) -> str:
    if isinstance(v, Rx):
        return "/" + v.pattern.replace("/", "\\/") + "/" + v.flags
    if isinstance(v, Chain):
        return to_js(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(js_literal(x) for x in v) + "]"
    if v is None:
        return "null"
    if v is True or v is False:
        return "true" if v else "false"
    return json.dumps(v, ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def to_js(chain: Chain, root: str = "page") -> str:
    """The same locator as Playwright JavaScript / TypeScript."""
    out = root
    for c in chain.calls:
        if c.prop:
            out += f".{JS_PROP[c.name]}()"
            continue
        args = [js_literal(a) for a in c.args]
        if c.kw:
            args.append("{ " + ", ".join(f"{camel(k)}: {js_literal(v)}" for k, v in c.kw.items()) + " }")
        out += f".{JS_METHOD[c.name]}({', '.join(args)})"
    return out


_PY_FLAG = {"i": "re.IGNORECASE", "s": "re.DOTALL", "m": "re.MULTILINE"}


def py_literal(v) -> str:
    if isinstance(v, Rx):
        flags = " | ".join(_PY_FLAG[f] for f in v.flags)
        return f"re.compile({v.pattern!r}{', ' + flags if flags else ''})"
    if isinstance(v, Chain):
        return to_py(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(py_literal(x) for x in v) + "]"
    return repr(v)


def to_py(chain: Chain, root: str = "page") -> str:
    """The locator written again as Playwright Python, from the parsed chain (never from the original text)."""
    out = root
    for c in chain.calls:
        if c.prop:
            out += f".{c.name}"
            continue
        args = [py_literal(a) for a in c.args] + [f"{k}={py_literal(v)}" for k, v in c.kw.items()]
        out += f".{c.name}({', '.join(args)})"
    return out


def engine_problems(chain: Chain) -> list[str]:
    """Why the in-page engine (Selenium and Cypress exports) cannot run this locator. Empty = fine."""
    out: list[str] = []

    def regex_ok(v) -> None:
        if isinstance(v, Rx) and _PY_ONLY_REGEX.search(v.pattern):
            out.append(f"regular expression {v.pattern!r} uses Python-only syntax")

    for c in chain.calls:
        if c.name not in ENGINE_METHODS:
            out.append(f".{c.name}() is only available in Playwright")
            continue
        for v in [*c.args, *c.kw.values()]:
            regex_ok(v)
            if isinstance(v, Chain):
                out.append(f".{c.name}() with a nested locator is only available in Playwright")
        if c.name == "get_by_role":
            extra = set(c.kw) - ENGINE_ROLE_OPTS
            if extra:
                out.append(f"get_by_role option {sorted(extra)[0]} is not supported")
        elif c.name == "filter":
            if set(c.kw) - {"has_text", "has_not_text"}:
                out.append(".filter(has=...) is only available in Playwright")
        elif c.name == "locator":
            if set(c.kw) - {"has_text"}:
                out.append(f"locator option {sorted(set(c.kw) - {'has_text'})[0]} is not supported")
            sel = c.args[0] if c.args else ""
            if isinstance(sel, str) and _PW_ONLY_CSS.search(sel):
                out.append(f"selector {sel!r} uses Playwright-only syntax")
        elif c.name in ("get_by_label", "get_by_placeholder", "get_by_text", "get_by_alt_text", "get_by_title", "get_by_test_id"):
            if set(c.kw) - {"exact"}:
                out.append(f"{c.name} option {sorted(set(c.kw) - {'exact'})[0]} is not supported")
    return out
