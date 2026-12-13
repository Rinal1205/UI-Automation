"""Write a recorded test as Playwright, Selenium or Cypress code that drops into any project.

Every export is one self-contained file that needs only the tool's own runner (pytest, @playwright/test, mocha, Cypress):

* the address comes from the BASE_URL environment variable (the recorded address is the default), so the same file runs
  against test, staging or production;
* a recorded password is read from UIAUTO_PASSWORD, never written into the file;
* locators are the recorded Playwright locators. Playwright exports use them directly. Selenium and Cypress exports carry
  a small in-page engine (engine_js.py) that finds the same elements, so the code reads the same in every tool;
* anything that cannot be translated is not guessed at: the step is written as a line that fails with a clear message,
  and the problem is returned in `warnings`.
"""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from uiauto.designer.models import TestCase, TestSuite
from uiauto.recorder import suite as suite_mod
from uiauto.recorder.engine_js import ENGINE_JS
from uiauto.recorder.locator_ir import Chain, Unsupported, engine_problems, js_literal, parse_locator, to_js, to_py
from uiauto.recorder.steps import ENV_PLACEHOLDER


@dataclass(frozen=True)
class Target:
    key: str
    tool: str            # Playwright | Selenium | Cypress
    language: str
    ext: str             # file name pattern; {id} is the test id
    runner: str          # one line: what runs it
    install: tuple[str, ...]
    run: tuple[str, ...]

    def filename(self, cid: str) -> str:
        return self.ext.format(id=cid)

    @property
    def label(self) -> str:
        return f"{self.tool} · {self.language}"


TARGETS: dict[str, Target] = {t.key: t for t in (
    Target("playwright-python", "Playwright", "Python", "test_{id}.py", "pytest-playwright",
           ("pip install pytest-playwright", "playwright install chromium"), ("pytest test_{id}.py --headed",)),
    Target("playwright-ts", "Playwright", "TypeScript", "{id}.spec.ts", "@playwright/test",
           ("npm init -y", "npm i -D @playwright/test", "npx playwright install chromium"), ("npx playwright test {id}.spec.ts --headed",)),
    Target("playwright-js", "Playwright", "JavaScript", "{id}.spec.js", "@playwright/test",
           ("npm init -y", "npm i -D @playwright/test", "npx playwright install chromium"), ("npx playwright test {id}.spec.js --headed",)),
    Target("selenium-python", "Selenium", "Python", "test_{id}.py", "pytest + selenium 4",
           ("pip install selenium pytest",), ("pytest test_{id}.py", "HEADED=1 pytest test_{id}.py     # watch it run")),
    Target("selenium-js", "Selenium", "JavaScript", "{id}.test.js", "mocha + selenium-webdriver",
           ("npm init -y", "npm i -D selenium-webdriver mocha"), ("npx mocha --timeout 180000 {id}.test.js", "HEADED=1 npx mocha --timeout 180000 {id}.test.js")),
    Target("cypress-js", "Cypress", "JavaScript", "{id}.cy.js", "Cypress 12 or newer",
           ("npm init -y", "npm i -D cypress"), ("npx cypress run --spec cypress/e2e/{id}.cy.js", "npx cypress open     # pick the spec")),
)}


@dataclass
class Exported:
    target: Target
    filename: str
    code: str
    warnings: list[str] = field(default_factory=list)


class ExportError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------------------------
@dataclass
class Op:
    kind: str                   # goto | act | check
    n: int
    label: str                  # "Step 3" or "Check"
    desc: str
    action: str = ""            # click dblclick fill press select_option check uncheck hover
    src: str = ""               # the recorded locator, as written by the recorder
    chain: Chain | None = None
    value: str | None = None
    env: str | None = None      # environment variable that holds the value (a password)
    extra: dict = field(default_factory=dict)
    check: str = ""             # url | title | text | value | state
    problems: list[str] = field(default_factory=list)


@dataclass
class Plan:
    case: TestCase
    ops: list[Op]
    origin: str
    uses_env: bool


def one_line(s: object, limit: int = 160) -> str:
    """Text that is safe inside a code comment or a string used as a label: one line, no control characters."""
    t = " ".join(str(s if s is not None else "").split())
    t = "".join(ch for ch in t if ch.isprintable())
    return t[:limit]


def _extra(text: str) -> dict:
    if not text:
        return {}
    try:
        call = ast.parse(f"f({text})", mode="eval").body
        return {k.arg: ast.literal_eval(k.value) for k in call.keywords if k.arg}      # type: ignore[attr-defined]
    except (SyntaxError, ValueError):
        return {}


def build_plan(case: TestCase, locs: dict) -> Plan:
    ops: list[Op] = []
    k = 0
    origin = ""
    for s in case.steps:
        v = s.data.value if s.data else None
        env = ENV_PLACEHOLDER.match(v or "")
        if s.action == "goto":
            k += 1
            if not origin and v:
                u = urlsplit(v)
                origin = f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else ""
            ops.append(Op("goto", s.n, f"Step {k}", one_line(s.description), value=v))
            continue
        e = locs.get(str(s.n), {})
        if s.action == "expect":
            kind = s.expect.kind if s.expect else ""
            op = Op("check", s.n, "Check", one_line(s.description), check=kind, value=v)
            if kind in ("value", "state"):
                _attach(op, e.get("loc"))
            elif kind not in ("url", "title", "text"):
                op.problems.append(f"the check '{kind}' is not supported")
            ops.append(op)
            continue
        k += 1
        method = e.get("method") or {"select": "select_option"}.get(s.action, s.action)
        op = Op("act", s.n, f"Step {k}", one_line(s.description), action=method, value=None if env else v,
                env=env.group(1) if env else None, extra=_extra(e.get("extra", "")))
        if method not in {"click", "dblclick", "fill", "press", "select_option", "check", "uncheck", "hover"}:
            op.problems.append(f"the action '{method}' is not supported")
        _attach(op, e.get("loc"))
        ops.append(op)
    uses_env = any(o.env for o in ops)
    return Plan(case, ops, origin, uses_env)


def _attach(op: Op, loc: str | None) -> None:
    if not loc:
        op.problems.append("the recording has no locator for this step")
        return
    op.src = loc
    try:
        op.chain = parse_locator(loc)
    except Unsupported as e:
        op.problems.append(f"the locator is not supported ({e})")


def _gather_warnings(plan: Plan, engine: bool, notes: set[str] | None = None) -> list[str]:
    out: list[str] = []
    for o in plan.ops:
        probs = list(o.problems)
        if engine and o.chain is not None and not probs:
            probs += engine_problems(o.chain)
        for p in probs:
            out.append(f"{o.label} ({o.desc}): {p}")
    return out + sorted(notes or [])


# ---------------------------------------------------------------------------------------------------------------
# value and address helpers per language
def _py_str(s: str) -> str:
    return repr(s)


def _js_str(s: str) -> str:
    return js_literal(s).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _url(plan: Plan, v: str, quote, plus: str = " + ") -> str:
    """The address as an expression: BASE_URL + path when it is on the recorded origin, else the full address."""
    if plan.origin and v.startswith(plan.origin):
        rest = v[len(plan.origin):]
        return f"BASE_URL{plus}{quote(rest)}" if rest else "BASE_URL"
    return quote(v)


# ---------------------------------------------------------------------------------------------------------------
# Playwright (Python): the recorder's own renderer, made portable
def _playwright_python(plan: Plan, locs: dict) -> tuple[str, list[str]]:
    try:
        code = suite_mod.render_case(plan.case, locs, portable=True)
    except ValueError as e:
        raise ExportError(str(e)) from e
    return code, _gather_warnings(plan, engine=False)


# ---------------------------------------------------------------------------------------------------------------
# Playwright (TypeScript / JavaScript)
_PW_ACTION = {"click": "click", "dblclick": "dblclick", "fill": "fill", "press": "press", "select_option": "selectOption",
              "check": "check", "uncheck": "uncheck", "hover": "hover"}


def _opts_js(extra: dict) -> str:
    from uiauto.recorder.locator_ir import camel
    return "{ " + ", ".join(f"{camel(k)}: {js_literal(v)}" for k, v in extra.items()) + " }" if extra else ""


def _fail_js(o: Op, why: str) -> str:
    return f"throw new Error({_js_str(f'{o.label} cannot be generated: {why}. Recorded locator: {one_line(o.src)}')});"


def _playwright_js(plan: Plan, ts: bool) -> tuple[str, list[str]]:
    c = plan.case
    sig = (": string", ": string") if ts else ("", "")
    out = [f"// {one_line(c.title)}", f"// {one_line(c.description or '')}",
           "// Standalone Playwright test. Runs in any @playwright/test project:",
           "//   npm i -D @playwright/test && npx playwright install chromium",
           f"//   BASE_URL=https://your-app.example.com npx playwright test {c.id}.spec.{'ts' if ts else 'js'} --headed",
           *(["// Set UIAUTO_PASSWORD first. The password is never stored in this file."] if plan.uses_env else []),
           "import { test, expect } from '@playwright/test';", "",
           f"const BASE_URL = (process.env.BASE_URL ?? {_js_str(plan.origin)}).replace(/\\/$/, '');",
           f"const escapeRegExp = (s{sig[0]}) => s.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\\\$&');"]
    if plan.uses_env:
        out.append(f"const env = (name{sig[1]}){': string' if ts else ''} => {{ const v = process.env[name]; "
                   "if (!v) throw new Error(`Set the ${name} environment variable`); return v; };")
    out += ["", f"test({_js_str(one_line(c.title))}, async ({{ page }}) => {{"]
    for o in plan.ops:
        out.append(f"  // {o.label}: {o.desc}")
        if o.problems:
            out.append("  " + _fail_js(o, o.problems[0]))
            continue
        loc = to_js(o.chain) if o.chain else ""
        if o.kind == "goto":
            out.append(f"  await page.goto({_url(plan, o.value or '', _js_str)});")
        elif o.kind == "check":
            v = o.value or ""
            if o.check == "url":
                out.append(f"  await expect(page).toHaveURL(new RegExp('^' + escapeRegExp({_url(plan, v, _js_str)})));")
            elif o.check == "title":
                out.append(f"  await expect(page).toHaveTitle(new RegExp(escapeRegExp({_js_str(v)})));")
            elif o.check == "text":
                out.append(f"  await expect(page.locator('body')).toContainText({_js_str(v)}, {{ ignoreCase: true }});")
            elif o.check == "value":
                out.append(f"  await expect({loc}).toHaveValue({_js_str(v)});")
            else:
                out.append(f"  await expect({loc}).{'' if v == 'checked' else 'not.'}toBeChecked();")
        else:
            arg = f"env({_js_str(o.env)})" if o.env else (_js_str(o.value or "") if o.action in ("fill", "press", "select_option") else "")
            opts = _opts_js(o.extra)
            args = ", ".join(a for a in (arg, opts) if a)
            out.append(f"  await {loc}.{_PW_ACTION[o.action]}({args});")
    out += ["});", ""]
    return "\n".join(out), _gather_warnings(plan, engine=False)


# ---------------------------------------------------------------------------------------------------------------
# Selenium (Python)
_SEL_PY_HEAD = r'''import os
import re
import time

import pytest
from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException, ElementNotInteractableException, JavascriptException,
    StaleElementReferenceException, WebDriverException,
)
from selenium.webdriver import ActionChains, Keys

BASE_URL = os.environ.get("BASE_URL", __ORIGIN__).rstrip("/")
TIMEOUT = float(os.environ.get("STEP_TIMEOUT", "15"))

# --- locator engine ---------------------------------------------------------------------------------------------
# Finds elements from the recorded Playwright locators (role, text, label, ...) inside the page, so this file needs
# nothing but Selenium. The `page.get_by_...` lines below are the locators exactly as they were recorded.
ENGINE = r"""__ENGINE__"""
RUN_ENGINE = ENGINE + "\nreturn pwFind(document, arguments[0]);"
_NAMES = {"get_by_role": "role", "get_by_label": "label", "get_by_placeholder": "placeholder", "get_by_text": "text",
          "get_by_alt_text": "altText", "get_by_title": "title", "get_by_test_id": "testId", "locator": "css"}
_OPTS = {"include_hidden": "includeHidden", "has_text": "hasText", "has_not_text": "hasNotText"}
_FLAGS = ((re.IGNORECASE, "i"), (re.MULTILINE, "m"), (re.DOTALL, "s"))


def _plain(v):
    if isinstance(v, re.Pattern):
        return {"re": v.pattern, "f": "".join(f for bit, f in _FLAGS if v.flags & bit)}
    return v


class Loc:
    """The Playwright locator API, recorded as data."""

    def __init__(self, segments=None):
        self.segments = segments or [[]]          # a new segment starts inside each iframe

    def _add(self, method, args=(), /, **kw):          # positional-only: a locator option may be called "name"
        segs = [list(s) for s in self.segments]
        segs[-1].append({"m": method, "a": [_plain(a) for a in args], "k": {_OPTS.get(k, k): _plain(v) for k, v in kw.items()}})
        return Loc(segs)

    def get_by_role(self, role, **kw): return self._add("role", [role], **kw)
    def get_by_label(self, text, **kw): return self._add("label", [text], **kw)
    def get_by_placeholder(self, text, **kw): return self._add("placeholder", [text], **kw)
    def get_by_text(self, text, **kw): return self._add("text", [text], **kw)
    def get_by_alt_text(self, text, **kw): return self._add("altText", [text], **kw)
    def get_by_title(self, text, **kw): return self._add("title", [text], **kw)
    def get_by_test_id(self, text): return self._add("testId", [text])
    def locator(self, selector, **kw): return self._add("css", [selector], **kw)
    def nth(self, index): return self._add("nth", [index])
    def filter(self, **kw): return self._add("filter", [], **kw)
    def frame_locator(self, selector): return self.locator(selector).content_frame

    @property
    def first(self): return self._add("first")

    @property
    def last(self): return self._add("last")

    @property
    def content_frame(self): return Loc([*self.segments, []])


page = Loc()

# --- driver and actions -----------------------------------------------------------------------------------------
TRANSIENT = (ElementClickInterceptedException, ElementNotInteractableException, StaleElementReferenceException)
KEYS = {"Enter": Keys.ENTER, "Tab": Keys.TAB, "Escape": Keys.ESCAPE, "Backspace": Keys.BACKSPACE, "Delete": Keys.DELETE,
        "ArrowUp": Keys.ARROW_UP, "ArrowDown": Keys.ARROW_DOWN, "ArrowLeft": Keys.ARROW_LEFT, "ArrowRight": Keys.ARROW_RIGHT,
        "Home": Keys.HOME, "End": Keys.END, "PageUp": Keys.PAGE_UP, "PageDown": Keys.PAGE_DOWN, "Space": " ",
        "Control": Keys.CONTROL, "Shift": Keys.SHIFT, "Alt": Keys.ALT, "Meta": Keys.META}


@pytest.fixture
def driver():
    opts = webdriver.ChromeOptions()
    if os.environ.get("HEADED") != "1":
        opts.add_argument("--headless=new")
    opts.add_argument("--window-size=1440,900")
    d = webdriver.Chrome(options=opts)          # Selenium Manager fetches the matching chromedriver
    yield d
    d.quit()


def _lookup(driver, loc, visible):
    driver.switch_to.default_content()
    last = len(loc.segments) - 1
    for i, calls in enumerate(loc.segments):
        found = driver.execute_script(RUN_ENGINE, calls)
        if i < last:                               # this segment is an <iframe>: step inside it
            if not found:
                return None
            driver.switch_to.frame(found[0])
        else:
            if visible:
                found = [e for e in found if e.is_displayed()]
            return found[0] if found else None


def locate(driver, loc, what, visible=True):
    end, err = time.time() + TIMEOUT, None
    while True:
        try:
            el = _lookup(driver, loc, visible)
            if el is not None:
                return el
        except JavascriptException as e:
            if "Unsupported" in str(e):
                raise AssertionError(f"{what}: {e.msg}") from e
            err = e
        except WebDriverException as e:
            err = e
        if time.time() > end:
            raise AssertionError(f"Element not found within {TIMEOUT:g}s: {what}" + (f" ({type(err).__name__})" if err else ""))
        time.sleep(0.15)


def do(driver, loc, what, action):
    end = time.time() + TIMEOUT
    while True:
        el = locate(driver, loc, what)
        try:
            return action(el)
        except TRANSIENT:
            if time.time() > end:
                raise
            time.sleep(0.2)


def click(driver, loc, what, button="left", force=False, double=False):
    def go(el):
        driver.execute_script("arguments[0].scrollIntoView({block: 'center', inline: 'center'});", el)
        if force:
            driver.execute_script("arguments[0].click();", el)
        elif double:
            ActionChains(driver).double_click(el).perform()
        elif button == "right":
            ActionChains(driver).context_click(el).perform()
        else:
            el.click()
    do(driver, loc, what, go)


def fill(driver, loc, what, value):
    def go(el):
        try:
            el.clear()
        except WebDriverException:
            el.send_keys(Keys.CONTROL, "a", Keys.BACKSPACE)
        el.send_keys(value)
    do(driver, loc, what, go)


def press(driver, loc, what, key):
    do(driver, loc, what, lambda el: el.send_keys(*[KEYS.get(p, p) for p in key.split("+")], Keys.NULL))


def select_option(driver, loc, what, value):
    def go(el):
        for o in el.find_elements("css selector", "option"):
            if value in (o.get_attribute("value"), o.text.strip()):
                o.click()
                return
        raise AssertionError(f"No option '{value}' in {what}")
    do(driver, loc, what, go)


def set_checked(driver, loc, what, wanted):
    def go(el):
        if (el.is_selected() or el.get_attribute("aria-checked") == "true") != wanted:
            el.click()
    do(driver, loc, what, go)


def hover(driver, loc, what):
    do(driver, loc, what, lambda el: ActionChains(driver).move_to_element(el).perform())


def wait_until(check, message):
    end = time.time() + TIMEOUT
    while True:
        try:
            if check():
                return
        except WebDriverException:
            pass
        if time.time() > end:
            raise AssertionError(message)
        time.sleep(0.15)


def body_text(driver):
    driver.switch_to.default_content()
    return driver.find_element("tag name", "body").text


def expect_value(driver, loc, what, value):
    wait_until(lambda: (locate(driver, loc, what).get_attribute("value") or "") == value, f"{what} should hold {value!r}")


def expect_checked(driver, loc, what, wanted):
    wait_until(lambda: (locate(driver, loc, what).is_selected() or locate(driver, loc, what).get_attribute("aria-checked") == "true") == wanted,
               f"{what} should be {'checked' if wanted else 'unchecked'}")
'''


_BANNER = "Plumbing: the locator engine and actions. You normally do not need to read or edit anything below this line."


def _split_helpers(template: str, marker: str) -> tuple[str, str]:
    """(top, plumbing): the test reads first, the helpers it calls sit below it."""
    i = template.index(marker)
    return template[:i].rstrip() + "\n", template[i:]


def _plumbing(comment: str, helpers: str) -> list[str]:
    rule = comment + " " + "=" * 100
    return ["", "", rule, f"{comment} {_BANNER}", rule, "", helpers.rstrip(), ""]


def _py_extra(o: Op, notes: set[str]) -> str:
    out = []
    for k, v in o.extra.items():
        if o.action == "click" and k == "button" and v in ("left", "right"):
            out.append(f"button={v!r}")
        elif o.action in ("click", "dblclick") and k == "force" and isinstance(v, bool):
            out.append(f"force={v}")
        elif k in ("timeout", "delay", "no_wait_after", "trial"):
            continue
        else:
            notes.add(f"{o.label}: the option {k}={v!r} is not applied in Selenium")
    return (", " + ", ".join(out)) if out else ""


def _selenium_python(plan: Plan) -> tuple[str, list[str]]:
    c, notes = plan.case, set()
    head = _SEL_PY_HEAD.replace("__ORIGIN__", _py_str(plan.origin)).replace("__ENGINE__", ENGINE_JS.rstrip())
    top, helpers = _split_helpers(head, "# --- locator engine")
    out = [f"# {one_line(c.title)}", f"# {one_line(c.description or '')}",
           "# Standalone Selenium 4 test for pytest. Needs only:  pip install selenium pytest   (and Google Chrome)",
           f"#   pytest test_{c.id}.py            HEADED=1 shows the browser; BASE_URL=https://staging.example.com changes the target",
           *(["# Set UIAUTO_PASSWORD first. The password is never stored in this file."] if plan.uses_env else []),
           top, "", f"def test_{c.id}(driver):"]
    for o in plan.ops:
        out.append(f"    # {o.label}: {o.desc}")
        if o.problems or (o.chain is not None and engine_problems(o.chain)):
            why = (o.problems or engine_problems(o.chain))[0]
            out.append(f"    raise NotImplementedError({_py_str(f'{o.label} needs manual work: {why}')})")
            continue
        what = _py_str(o.desc)
        loc = to_py(o.chain) if o.chain else ""
        if o.kind == "goto":
            out.append(f"    driver.get({_url(plan, o.value or '', _py_str)})")
        elif o.kind == "check":
            v = o.value or ""
            if o.check == "url":
                out.append(f"    wait_until(lambda: driver.current_url.startswith({_url(plan, v, _py_str)}), \"The address should start with the recorded one\")")
            elif o.check == "title":
                out.append(f"    wait_until(lambda: {_py_str(v)} in driver.title, \"The page title should contain the recorded one\")")
            elif o.check == "text":
                out.append(f"    wait_until(lambda: {_py_str(v.lower())} in body_text(driver).lower(), {_py_str('The page should show: ' + one_line(v, 80))})")
            elif o.check == "value":
                out.append(f"    expect_value(driver, {loc}, {what}, {_py_str(v)})")
            else:
                out.append(f"    expect_checked(driver, {loc}, {what}, {v == 'checked'})")
        else:
            val = f'os.environ["{o.env}"]' if o.env else _py_str(o.value or "")
            if o.action in ("click", "dblclick"):
                out.append(f"    click(driver, {loc}, {what}{', double=True' if o.action == 'dblclick' else ''}{_py_extra(o, notes)})")
            elif o.action == "fill":
                out.append(f"    fill(driver, {loc}, {what}, {val})")
            elif o.action == "press":
                out.append(f"    press(driver, {loc}, {what}, {val})")
            elif o.action == "select_option":
                out.append(f"    select_option(driver, {loc}, {what}, {val})")
            elif o.action in ("check", "uncheck"):
                out.append(f"    set_checked(driver, {loc}, {what}, {o.action == 'check'})")
            else:
                out.append(f"    hover(driver, {loc}, {what})")
    out += _plumbing("#", helpers)
    return "\n".join(out) + "\n", _gather_warnings(plan, engine=True, notes=notes)


# ---------------------------------------------------------------------------------------------------------------
# Selenium (JavaScript, selenium-webdriver + mocha)
_JS_LOC = r'''const ser = (v) => (v instanceof RegExp ? { re: v.source, f: v.flags.replace(/[^ims]/g, '') } : v);

// The Playwright locator API, recorded as data. The `page.getBy...` lines below are the locators as recorded.
class Loc {
  constructor(segments) { this.segments = segments || [[]]; }            // a new segment starts inside each iframe
  _add(m, a, k) {
    const segments = this.segments.map((s) => s.slice());
    segments[segments.length - 1].push({ m, a: a.map(ser), k: Object.fromEntries(Object.entries(k || {}).map(([n, v]) => [n, ser(v)])) });
    return new Loc(segments);
  }
  getByRole(role, o) { return this._add('role', [role], o); }
  getByLabel(t, o) { return this._add('label', [t], o); }
  getByPlaceholder(t, o) { return this._add('placeholder', [t], o); }
  getByText(t, o) { return this._add('text', [t], o); }
  getByAltText(t, o) { return this._add('altText', [t], o); }
  getByTitle(t, o) { return this._add('title', [t], o); }
  getByTestId(t) { return this._add('testId', [t]); }
  locator(sel, o) { return this._add('css', [sel], o); }
  nth(i) { return this._add('nth', [i]); }
  first() { return this._add('first', []); }
  last() { return this._add('last', []); }
  filter(o) { return this._add('filter', [], o); }
  frameLocator(sel) { return this.locator(sel).contentFrame(); }
  contentFrame() { return new Loc([...this.segments, []]); }
}
const page = new Loc();
'''

_SEL_JS_HEAD = r'''const { Builder, Key } = require('selenium-webdriver');
const chrome = require('selenium-webdriver/chrome');

const BASE_URL = (process.env.BASE_URL || __ORIGIN__).replace(/\/$/, '');
const TIMEOUT = Number(process.env.STEP_TIMEOUT || 15) * 1000;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const escapeRegExp = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const env = (name) => { const v = process.env[name]; if (!v) throw new Error(`Set the ${name} environment variable`); return v; };

// --- locator engine: finds elements from the recorded Playwright locators inside the page ----------------------
__ENGINE__
const RUN_ENGINE = 'return (' + pwFind.toString() + ')(document, arguments[0]);';

__LOC__
// --- actions ---------------------------------------------------------------------------------------------------
const KEYS = { Enter: Key.ENTER, Tab: Key.TAB, Escape: Key.ESCAPE, Backspace: Key.BACK_SPACE, Delete: Key.DELETE, ArrowUp: Key.ARROW_UP,
  ArrowDown: Key.ARROW_DOWN, ArrowLeft: Key.ARROW_LEFT, ArrowRight: Key.ARROW_RIGHT, Home: Key.HOME, End: Key.END, PageUp: Key.PAGE_UP,
  PageDown: Key.PAGE_DOWN, Space: ' ', Control: Key.CONTROL, Shift: Key.SHIFT, Alt: Key.ALT, Meta: Key.META };
const TRANSIENT = /stale element|not interactable|intercepted|not clickable|detached/i;

async function lookup(driver, loc, visible) {
  await driver.switchTo().defaultContent();
  for (let i = 0; i < loc.segments.length; i++) {
    let found = await driver.executeScript(RUN_ENGINE, loc.segments[i]);
    if (i < loc.segments.length - 1) {            // this segment is an <iframe>: step inside it
      if (!found.length) return null;
      await driver.switchTo().frame(found[0]);
    } else {
      if (visible) { const shown = []; for (const e of found) if (await e.isDisplayed()) shown.push(e); found = shown; }
      return found[0] || null;
    }
  }
  return null;
}

async function locate(driver, loc, what, visible = true) {
  const end = Date.now() + TIMEOUT;
  let err;
  for (;;) {
    try { const el = await lookup(driver, loc, visible); if (el) return el; }
    catch (e) { if (/Unsupported/.test(e.message)) throw new Error(`${what}: ${e.message}`); err = e; }
    if (Date.now() > end) throw new Error(`Element not found within ${TIMEOUT / 1000}s: ${what}` + (err ? ` (${err.name})` : ''));
    await sleep(150);
  }
}

async function act(driver, loc, what, fn) {
  const end = Date.now() + TIMEOUT;
  for (;;) {
    const el = await locate(driver, loc, what);
    try { return await fn(el); }
    catch (e) { if (!TRANSIENT.test(`${e.name} ${e.message}`) || Date.now() > end) throw e; await sleep(200); }
  }
}

const click = (driver, loc, what, o = {}) => act(driver, loc, what, async (el) => {
  await driver.executeScript("arguments[0].scrollIntoView({block: 'center', inline: 'center'});", el);
  if (o.force) await driver.executeScript('arguments[0].click();', el);
  else if (o.double) await driver.actions().doubleClick(el).perform();
  else if (o.button === 'right') await driver.actions().contextClick(el).perform();
  else await el.click();
});
const fill = (driver, loc, what, value) => act(driver, loc, what, async (el) => {
  try { await el.clear(); } catch (e) { await el.sendKeys(Key.chord(Key.CONTROL, 'a'), Key.BACK_SPACE); }
  await el.sendKeys(value);
});
const press = (driver, loc, what, key) => act(driver, loc, what, (el) => el.sendKeys(...key.split('+').map((p) => KEYS[p] || p), Key.NULL));
const selectOption = (driver, loc, what, value) => act(driver, loc, what, async (el) => {
  for (const o of await el.findElements({ css: 'option' })) {
    if (value === (await o.getAttribute('value')) || value === (await o.getText()).trim()) { await o.click(); return; }
  }
  throw new Error(`No option '${value}' in ${what}`);
});
const isChecked = async (el) => (await el.isSelected()) || (await el.getAttribute('aria-checked')) === 'true';
const setChecked = (driver, loc, what, wanted) => act(driver, loc, what, async (el) => { if ((await isChecked(el)) !== wanted) await el.click(); });
const hover = (driver, loc, what) => act(driver, loc, what, (el) => driver.actions().move({ origin: el }).perform());

async function waitUntil(check, message) {
  const end = Date.now() + TIMEOUT;
  for (;;) {
    try { if (await check()) return; } catch (e) { /* the page may be navigating: try again */ }
    if (Date.now() > end) throw new Error(message);
    await sleep(150);
  }
}
const bodyText = async (driver) => { await driver.switchTo().defaultContent(); return driver.findElement({ css: 'body' }).getText(); };
const expectValue = (driver, loc, what, value) =>
  waitUntil(async () => ((await (await locate(driver, loc, what)).getAttribute('value')) || '') === value, `${what} should hold ${JSON.stringify(value)}`);
const expectChecked = (driver, loc, what, wanted) =>
  waitUntil(async () => (await isChecked(await locate(driver, loc, what))) === wanted, `${what} should be ${wanted ? 'checked' : 'unchecked'}`);
'''


def _js_extra(o: Op, notes: set[str]) -> list[str]:
    out = []
    for k, v in o.extra.items():
        if o.action == "click" and k == "button" and v in ("left", "right"):
            out.append(f"button: {_js_str(v)}")
        elif o.action in ("click", "dblclick") and k == "force" and isinstance(v, bool):
            out.append(f"force: {str(v).lower()}")
        elif k in ("timeout", "delay", "no_wait_after", "trial"):
            continue
        else:
            notes.add(f"{o.label}: the option {k}={v!r} is not applied outside Playwright")
    return out


def _selenium_js(plan: Plan) -> tuple[str, list[str]]:
    c, notes = plan.case, set()
    head = (_SEL_JS_HEAD.replace("__ORIGIN__", _js_str(plan.origin)).replace("__ENGINE__", ENGINE_JS.rstrip())
            .replace("__LOC__", _JS_LOC))
    top, helpers = _split_helpers(head, "// --- locator engine")
    out = [f"// {one_line(c.title)}", f"// {one_line(c.description or '')}",
           "// Standalone Selenium test for mocha. Needs only:  npm i -D selenium-webdriver mocha   (and Google Chrome)",
           f"//   npx mocha --timeout 180000 {c.id}.test.js     HEADED=1 shows the browser; BASE_URL=https://staging.example.com changes the target",
           *(["// Set UIAUTO_PASSWORD first. The password is never stored in this file."] if plan.uses_env else []),
           top, f"describe({_js_str(one_line(c.title))}, function () {{", "  let driver;",
           "  before(async () => {",
           "    const options = new chrome.Options().addArguments('--window-size=1440,900');",
           "    if (process.env.HEADED !== '1') options.addArguments('--headless=new');",
           "    driver = await new Builder().forBrowser('chrome').setChromeOptions(options).build();      // Selenium Manager fetches chromedriver",
           "  });", "  after(async () => { if (driver) await driver.quit(); });", "",
           f"  it({_js_str(c.id)}, async () => {{"]
    for o in plan.ops:
        out.append(f"    // {o.label}: {o.desc}")
        if o.problems or (o.chain is not None and engine_problems(o.chain)):
            why = (o.problems or engine_problems(o.chain))[0]
            out.append("    " + _fail_js(o, why).replace("cannot be generated", "needs manual work"))
            continue
        what, loc = _js_str(o.desc), to_js(o.chain) if o.chain else ""
        if o.kind == "goto":
            out.append(f"    await driver.get({_url(plan, o.value or '', _js_str)});")
        elif o.kind == "check":
            v = o.value or ""
            if o.check == "url":
                out.append(f"    await waitUntil(async () => (await driver.getCurrentUrl()).startsWith({_url(plan, v, _js_str)}), 'The address should start with the recorded one');")
            elif o.check == "title":
                out.append(f"    await waitUntil(async () => (await driver.getTitle()).includes({_js_str(v)}), 'The page title should contain the recorded one');")
            elif o.check == "text":
                out.append(f"    await waitUntil(async () => (await bodyText(driver)).toLowerCase().includes({_js_str(v.lower())}), {_js_str('The page should show: ' + one_line(v, 80))});")
            elif o.check == "value":
                out.append(f"    await expectValue(driver, {loc}, {what}, {_js_str(v)});")
            else:
                out.append(f"    await expectChecked(driver, {loc}, {what}, {str(v == 'checked').lower()});")
        else:
            val = f"env({_js_str(o.env)})" if o.env else _js_str(o.value or "")
            if o.action in ("click", "dblclick"):
                opts = (["double: true"] if o.action == "dblclick" else []) + _js_extra(o, notes)
                out.append(f"    await click(driver, {loc}, {what}{', { ' + ', '.join(opts) + ' }' if opts else ''});")
            elif o.action == "fill":
                out.append(f"    await fill(driver, {loc}, {what}, {val});")
            elif o.action == "press":
                out.append(f"    await press(driver, {loc}, {what}, {val});")
            elif o.action == "select_option":
                out.append(f"    await selectOption(driver, {loc}, {what}, {val});")
            elif o.action in ("check", "uncheck"):
                out.append(f"    await setChecked(driver, {loc}, {what}, {str(o.action == 'check').lower()});")
            else:
                out.append(f"    await hover(driver, {loc}, {what});")
    out += ["  });", "});"]
    out += _plumbing("//", helpers)
    return "\n".join(out), _gather_warnings(plan, engine=True, notes=notes)


# ---------------------------------------------------------------------------------------------------------------
# Cypress
_CY_HEAD = r'''// Cypress 16 replaced Cypress.env() with Cypress.expose() and cy.env(). Older versions only have Cypress.env(). This works on both.
const publicVar = (name) => { try { return typeof Cypress.expose === 'function' ? Cypress.expose(name) : Cypress.env(name); } catch (e) { return undefined; } };
const secret = (name) => (typeof cy.env === 'function' ? cy.env([name]).then((v) => v[name]) : cy.wrap(Cypress.env(name), { log: false }));
const BASE_URL = (Cypress.config('baseUrl') || publicVar('BASE_URL') || __ORIGIN__).replace(/\/$/, '');
const escapeRegExp = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// --- locator engine: finds elements from the recorded Playwright locators inside the page ----------------------
__ENGINE__
__LOC__
const isVisible = (el) => {
  const r = el.getBoundingClientRect();
  const cs = el.ownerDocument.defaultView.getComputedStyle(el);
  return cs.visibility !== 'hidden' && cs.display !== 'none' && (r.width > 0 || r.height > 0);
};

// Resolve a recorded locator. Retries until it matches a visible element, then yields that element.
const find = (loc, what, wantVisible = true) => {
  const resolve = (doc, i) => {
    const els = pwFind(doc, loc.segments[i]);
    if (i === loc.segments.length - 1) return (wantVisible ? els.filter(isVisible) : els)[0] || null;
    const frame = els[0];
    if (!frame) return null;
    if (!frame.contentDocument) throw new Error('Cannot read a cross-origin iframe. Set chromeWebSecurity: false in cypress.config.js (Chromium browsers).');
    return resolve(frame.contentDocument, i + 1);
  };
  return cy.document({ log: false })
    .should((doc) => { expect(resolve(doc, 0), `element for ${what}`).to.not.equal(null); })
    .then((doc) => cy.wrap(resolve(doc, 0), { log: false }));
};
'''

_CY_KEYS = {"Enter": "{enter}", "Escape": "{esc}", "Backspace": "{backspace}", "Delete": "{del}", "ArrowUp": "{uparrow}",
            "ArrowDown": "{downarrow}", "ArrowLeft": "{leftarrow}", "ArrowRight": "{rightarrow}", "Home": "{home}", "End": "{end}",
            "PageUp": "{pageup}", "PageDown": "{pagedown}", "Space": " "}
_CY_MODS = {"Control": "{ctrl}", "Shift": "{shift}", "Alt": "{alt}", "Meta": "{meta}"}


def _cy_keys(key: str) -> str | None:
    out = ""
    for p in key.split("+"):
        if p in _CY_KEYS:
            out += _CY_KEYS[p]
        elif p in _CY_MODS:
            out += _CY_MODS[p]
        elif len(p) == 1:
            out += "{{}" if p == "{" else p
        else:
            return None
    return out


def _cypress(plan: Plan) -> tuple[str, list[str]]:
    c, notes = plan.case, set()
    head = _CY_HEAD.replace("__ORIGIN__", _js_str(plan.origin)).replace("__ENGINE__", ENGINE_JS.rstrip()).replace("__LOC__", _JS_LOC)
    top, helpers = _split_helpers(head, "// --- locator engine")
    out = [f"// {one_line(c.title)}", f"// {one_line(c.description or '')}",
           "// Standalone Cypress 12+ spec. Put it in cypress/e2e/ of any Cypress project (npm i -D cypress).",
           f"//   npx cypress run --spec cypress/e2e/{c.id}.cy.js      BASE_URL: CYPRESS_BASE_URL=https://staging.example.com",
           *(["// Set the password first:  CYPRESS_UIAUTO_PASSWORD=...  It is never stored in this file."] if plan.uses_env else []),
           "/// <reference types=\"cypress\" />", top, f"describe({_js_str(one_line(c.title))}, () => {{", f"  it({_js_str(c.id)}, () => {{"]
    for o in plan.ops:
        out.append(f"    // {o.label}: {o.desc}")
        if o.problems or (o.chain is not None and engine_problems(o.chain)):
            why = (o.problems or engine_problems(o.chain))[0]
            out.append("    " + _fail_js(o, why).replace("cannot be generated", "needs manual work"))
            continue
        what, loc = _js_str(o.desc), to_js(o.chain) if o.chain else ""
        f = f"find({loc}, {what})"
        if o.kind == "goto":
            out.append(f"    cy.visit({_url(plan, o.value or '', _js_str)});")
        elif o.kind == "check":
            v = o.value or ""
            if o.check == "url":
                out.append(f"    cy.url().should('match', new RegExp('^' + escapeRegExp({_url(plan, v, _js_str)})));")
            elif o.check == "title":
                out.append(f"    cy.title().should('include', {_js_str(v)});")
            elif o.check == "text":
                out.append(f"    cy.contains('body', new RegExp(escapeRegExp({_js_str(v)}), 'i')).should('exist');")
            elif o.check == "value":
                out.append(f"    {f}.should('have.value', {_js_str(v)});")
            else:
                out.append(f"    {f}.should('{'be.checked' if v == 'checked' else 'not.be.checked'}');")
        elif o.action in ("click", "dblclick"):
            opts = []
            for k, v in o.extra.items():
                if k == "force" and isinstance(v, bool):
                    opts.append(f"force: {str(v).lower()}")
                elif k == "button" and v in ("left", "right"):
                    continue
                elif k not in ("timeout", "delay", "no_wait_after", "trial"):
                    notes.add(f"{o.label}: the option {k}={v!r} is not applied outside Playwright")
            method = "rightclick" if o.extra.get("button") == "right" else ("dblclick" if o.action == "dblclick" else "click")
            out.append(f"    {f}.{method}({'{ ' + ', '.join(opts) + ' }' if opts else ''});")
        elif o.action == "fill":
            if o.env:
                out.append(f"    secret({_js_str(o.env)}).then((value) => {{ {f}.clear().type(value, {{ log: false, parseSpecialCharsSequences: false }}); }});")
            elif o.value:
                out.append(f"    {f}.clear().type({_js_str(o.value)}, {{ parseSpecialCharsSequences: false }});")
            else:
                out.append(f"    {f}.clear();")
        elif o.action == "press":
            typed = _cy_keys(o.value or "")
            if typed is None:
                notes.add(f"{o.label}: Cypress cannot press '{o.value}'. A keydown event is sent instead and the focus does not move")
                out.append(f"    {f}.trigger('keydown', {{ key: {_js_str(o.value or '')} }});")
            else:
                out.append(f"    {f}.type({_js_str(typed)});")
        elif o.action == "select_option":
            out.append(f"    {f}.select({_js_str(o.value or '')});")
        elif o.action in ("check", "uncheck"):
            out.append(f"    {f}.{o.action}();")
        else:
            notes.add(f"{o.label}: Cypress has no real hover. A mouseover event is sent, which is not the same as moving the pointer")
            out.append(f"    {f}.trigger('mouseover');")
    out += ["  });", "});"]
    out += _plumbing("//", helpers)
    return "\n".join(out), _gather_warnings(plan, engine=True, notes=notes)


# ---------------------------------------------------------------------------------------------------------------
def export_case(case: TestCase, locs: dict, target: str) -> Exported:
    """One recorded case as a single file for `target` (a key of TARGETS)."""
    t = TARGETS.get(target)
    if t is None:
        raise ExportError(f"Unknown target '{target}'. Use one of: {', '.join(TARGETS)}")
    if not suite_mod.valid_id(case.id):
        raise ExportError("Bad test name")
    plan = build_plan(case, locs)
    if target == "playwright-python":
        code, warnings = _playwright_python(plan, locs)
    elif target in ("playwright-ts", "playwright-js"):
        code, warnings = _playwright_js(plan, ts=target == "playwright-ts")
    elif target == "selenium-python":
        code, warnings = _selenium_python(plan)
    elif target == "selenium-js":
        code, warnings = _selenium_js(plan)
    else:
        code, warnings = _cypress(plan)
    return Exported(t, t.filename(case.id), code, warnings)


def _project_files(target: str, ids: list[str]) -> dict[str, str]:
    """Runner configuration so the bundle works on its own: everything except the test files."""
    npm = {"private": True}
    if target == "playwright-python":
        return {"requirements.txt": "pytest-playwright>=0.5\n", "pytest.ini": "[pytest]\naddopts = -p no:cacheprovider\n"}
    if target in ("playwright-ts", "playwright-js"):
        ext = "ts" if target == "playwright-ts" else "js"
        cfg = ("import { defineConfig } from '@playwright/test';\n\nexport default defineConfig({\n  testDir: './tests',\n"
               "  use: { baseURL: process.env.BASE_URL },\n});\n")
        return {"package.json": json.dumps({**npm, "scripts": {"test": "playwright test"}, "devDependencies": {"@playwright/test": "^1.49.0"}}, indent=2) + "\n",
                f"playwright.config.{ext}": cfg}
    if target == "selenium-python":
        return {"requirements.txt": "selenium>=4.20\npytest>=8\n", "pytest.ini": "[pytest]\naddopts = -p no:cacheprovider\n"}
    if target == "selenium-js":
        return {"package.json": json.dumps({**npm, "scripts": {"test": "mocha --timeout 180000 \"tests/*.test.js\""},
                                            "devDependencies": {"mocha": "^10.0.0", "selenium-webdriver": "^4.20.0"}}, indent=2) + "\n"}
    return {"package.json": json.dumps({**npm, "scripts": {"test": "cypress run"}, "devDependencies": {"cypress": "^13.0.0"}}, indent=2) + "\n",
            "cypress.config.js": ("const { defineConfig } = require('cypress');\n\nmodule.exports = defineConfig({\n  e2e: {\n"
                                  "    supportFile: false,\n    specPattern: 'cypress/e2e/**/*.cy.js',\n  },\n"
                                  "  chromeWebSecurity: false,   // only needed when a test works inside a cross-origin iframe\n});\n")}


def _test_dir(target: str) -> str:
    return {"playwright-ts": "tests/", "playwright-js": "tests/", "selenium-js": "tests/", "cypress-js": "cypress/e2e/"}.get(target, "")


def export_bundle(suite: TestSuite, locs: dict, target: str) -> tuple[dict[str, str], list[str]]:
    """Every recorded case for `target` plus the project files and a README. Returns (files, warnings)."""
    t = TARGETS.get(target)
    if t is None:
        raise ExportError(f"Unknown target '{target}'. Use one of: {', '.join(TARGETS)}")
    files: dict[str, str] = {}
    warnings: list[str] = []
    for case in suite.cases:
        ex = export_case(case, locs.get(case.id, {}), target)
        files[_test_dir(target) + ex.filename] = ex.code
        warnings += [f"{case.id}: {w}" for w in ex.warnings]
    files.update(_project_files(target, [c.id for c in suite.cases]))
    secret = {"cypress-js": "CYPRESS_UIAUTO_PASSWORD"}.get(target, "UIAUTO_PASSWORD")
    base = {"cypress-js": "CYPRESS_BASE_URL"}.get(target, "BASE_URL")
    run = {"playwright-python": "pytest --headed", "playwright-ts": "npx playwright test --headed", "playwright-js": "npx playwright test --headed",
           "selenium-python": "pytest", "selenium-js": "npm test", "cypress-js": "npx cypress run"}[target]
    files["README.md"] = "\n".join([
        f"# Recorded tests: {t.label}", "", f"Runner: {t.runner}.", "", "```", *t.install, run, "```", "",
        f"* `{base}` changes the address the tests run against (each file has the recorded address as its default).",
        f"* Tests that sign in read the password from `{secret}`. It is never stored in a file.",
        *(["* `HEADED=1` shows the browser window."] if t.tool == "Selenium" else []),
        *(["", "## Warnings", *[f"* {w}" for w in warnings]] if warnings else []), ""])
    return files, warnings
