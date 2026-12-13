"""Design rules: one function per rule, registered with @rule (spec P2-FR-02).

A rule receives a `Ctx` (one page model) and returns test cases. Rules are pure: no I/O, no clock,
no randomness except the seeded generators in data.py. Add a rule by writing a function with
@rule("name"). Nothing else needs editing.
"""
from __future__ import annotations

import hashlib
import re
from typing import Callable

from uiauto.core.models import Component, ComponentType as T, PageModel
from uiauto.designer import data
from uiauto.designer.config import DesignerConfig
from uiauto.designer.models import (
    Expect, PageState, Precondition, Step, StepData, TargetRef, TestCase, Trace,
)

RuleFn = Callable[["Ctx"], list[TestCase]]
RULES: dict[str, RuleFn] = {}


def rule(name: str) -> Callable[[RuleFn], RuleFn]:
    def deco(fn: RuleFn) -> RuleFn:
        RULES[name] = fn
        return fn
    return deco


def nm(c: Component) -> str:
    return (c.label or c.accessible_name or c.placeholder or c.text or c.id)[:60]


class Ctx:
    def __init__(self, pm: PageModel, cfg: DesignerConfig):
        self.pm, self.cfg = pm, cfg
        self.by_id = {c.id: c for c in pm.components}
        self._destructive = re.compile(r"\b(" + "|".join(re.escape(w) for w in cfg.destructive_words) + r")\b", re.I)

    def testable(self, c: Component) -> bool:
        return c.locator_status == "resolved" and c.state.visible and c.state.enabled

    def kids(self, c: Component, *types: T, deep: bool = True) -> list[Component]:
        out: list[Component] = []
        for cid in c.children:
            k = self.by_id.get(cid)
            if k is None:
                continue
            if not types or k.type in types:
                out.append(k)
            if deep:
                out += self.kids(k, *types)
        return out

    def is_destructive(self, c: Component) -> bool:
        return bool(self._destructive.search(" ".join(filter(None, [c.accessible_name, c.label, c.text]))))

    def in_login_form(self, c: Component) -> bool:
        p = self.by_id.get(c.parent_id or "")
        return bool(p and p.role_hint == "login_form")


class Case:
    """Fluent builder so each rule reads like the test it describes."""

    def __init__(self, ctx: Ctx, rule_name: str, variant: str, title: str, type_: str, priority: str):
        self.ctx, self.rule, self.variant = ctx, rule_name, variant
        self.title, self.type, self.priority = title, type_, priority
        self.steps: list[Step] = []
        self.targets: list[str] = []
        self.destructive = False
        self.review: str | None = None
        self.tags: list[str] = []
        self.description: str | None = None
        self.goto()

    def _add(self, action: str, desc: str, c: Component | None = None, value: str | None = None,
             profile: str | None = None, expect: Expect | None = None) -> "Case":
        if c is not None:
            if c.id not in self.targets:
                self.targets.append(c.id)
            if action == "click" and self.ctx.is_destructive(c):
                self.destructive = True
        self.steps.append(Step(
            n=len(self.steps) + 1, action=action, description=desc,  # type: ignore[arg-type]
            target=TargetRef(component_id=c.id, role_hint=c.role_hint) if c is not None else None,
            data=StepData(value=value, from_profile=profile) if (value is not None or profile) else None,
            expect=expect))
        return self

    def goto(self) -> "Case":
        return self._add("goto", f"Open {self.ctx.pm.page.url_pattern}", value=self.ctx.pm.page.url)

    def click(self, c: Component, desc: str | None = None) -> "Case":
        return self._add("click", desc or f"Click '{nm(c)}'", c)

    def fill(self, c: Component, value: str, desc: str, profile: str | None = None) -> "Case":
        return self._add("fill", desc, c, value=value, profile=profile)

    def select(self, c: Component, value: str, desc: str) -> "Case":
        return self._add("select", desc, c, value=value)

    def check(self, c: Component, on: bool = True) -> "Case":
        return self._add("check" if on else "uncheck", f"{'Check' if on else 'Uncheck'} '{nm(c)}'", c)

    def press(self, key: str, c: Component | None = None) -> "Case":
        return self._add("press", f"Press {key}", c, value=key)

    def upload(self, c: Component, fixture: str, desc: str) -> "Case":
        return self._add("upload", desc, c, value=fixture)

    def expect(self, kind: str, desc: str, c: Component | None = None, value: str | None = None, negate: bool = False) -> "Case":
        return self._add("expect", desc, c, expect=Expect(kind=kind, value=value, negate=negate))  # type: ignore[arg-type]

    def build(self, expected_result: str) -> TestCase:
        pg = self.ctx.pm.page
        key = f"{self.rule}|{','.join(sorted(self.targets))}|{self.variant}"
        if not self.targets:                       # page-level case: scope the id to the page
            key += f"|{pg.url_pattern}"
        cid = "tc_" + hashlib.sha1(key.encode()).hexdigest()[:10]
        status, enabled, safety = (self.review or "approved"), True, "safe"
        if self.destructive:
            status, enabled, safety = "needs_review", False, "destructive"
        pre = [Precondition(kind="page", value=pg.url_pattern)]
        if pg.state_id in ("authenticated", "user_menu_open"):
            pre.insert(0, Precondition(kind="authenticated"))
        return TestCase(
            id=cid, title=self.title, description=self.description, type=self.type, priority=self.priority,  # type: ignore[arg-type]
            origin="rule", rule=self.rule, review_status=status, safety=safety, enabled=enabled,  # type: ignore[arg-type]
            tags=sorted(set(self.tags + [self.rule])), preconditions=pre,
            page_state=PageState(url=pg.url, url_pattern=pg.url_pattern, state_id=pg.state_id),
            targets=list(self.targets), steps=self.steps, expected_result=expected_result,
            trace=Trace(components=list(self.targets)))


def _value_kind(c: Component) -> str:
    return "text" if c.subtype == "rich_text" else "value"


# --------------------------------------------------------------------------------------------------
@rule("smoke_load")
def smoke_load(ctx: Ctx) -> list[TestCase]:
    pg = ctx.pm.page
    # page-level case: the id must include the page, or pages sharing a navigation bar would collapse into one case
    c = Case(ctx, "smoke_load", f"load|{pg.url_pattern}|{pg.state_id}", f"Page loads: {pg.title or pg.url_pattern}", "smoke", "P0")
    if pg.title:
        c.expect("title", f"Title is '{pg.title}'", value=pg.title)
    landmarks = [x for x in ctx.pm.components
                 if x.type in (T.NAVIGATION, T.FORM, T.TABLE) and ctx.testable(x)][:3]
    for x in landmarks:
        c.expect("visible", f"'{nm(x)}' ({x.type.value}) is visible", x)
    return [c.build("The page loads and its main landmarks are visible.")]


@rule("text_input")
def text_input(ctx: Ctx) -> list[TestCase]:
    seed, out = ctx.cfg.seed, []
    for c in ctx.pm.components:
        if (c.type != T.TEXT_INPUT or not ctx.testable(c) or ctx.in_login_form(c)
                or c.role_hint in ("search", "password", "username")):
            continue
        k = data.input_kind(c)
        good = data.valid_value(c, seed)
        a = Case(ctx, "text_input", "valid", f"'{nm(c)}' accepts a valid value", "functional", "P1")
        a.fill(c, good, f"Fill '{nm(c)}' with a valid {k} value", profile=k)
        if "{{" not in good:
            a.expect(_value_kind(c), f"'{nm(c)}' shows the entered value", c, value=good)
        else:
            a.expect("state", f"'{nm(c)}' is valid", c, value="valid")
        out.append(a.build(f"'{nm(c)}' accepts the value."))

        bad = data.invalid_value(c)
        if bad:
            b = Case(ctx, "text_input", "invalid_format", f"'{nm(c)}' rejects an invalid format", "negative", "P1")
            b.fill(c, bad[0], f"Fill '{nm(c)}' with {bad[1]}")
            b.expect("state", f"'{nm(c)}' is invalid", c, value="invalid")
            out.append(b.build(f"'{nm(c)}' is flagged invalid ({bad[1]})."))

        mx = data._num(c.properties.get("maxlength"))
        if mx and mx >= 1 and k not in ("number", "date"):
            n = int(mx)
            e = Case(ctx, "text_input", "max_exact", f"'{nm(c)}' accepts exactly {n} characters", "boundary", "P2")
            e.fill(c, data.of_length(n), f"Fill '{nm(c)}' with {n} characters")
            e.expect("value", f"All {n} characters are kept", c, value=data.of_length(n))
            out.append(e.build(f"All {n} characters are accepted."))
            o = Case(ctx, "text_input", "max_over", f"'{nm(c)}' limits input to {n} characters", "boundary", "P2")
            o.fill(c, data.of_length(n + 1), f"Fill '{nm(c)}' with {n + 1} characters")
            o.expect("value", f"Only the first {n} characters are kept", c, value=data.of_length(n))
            out.append(o.build(f"Input is limited to {n} characters (the browser drops the extra one)."))

        if k == "number":
            for val, why, ok in data.boundary_numbers(c):
                n_ = Case(ctx, "text_input", f"num_{val}", f"'{nm(c)}' {'accepts' if ok else 'rejects'} {why}",
                          "boundary", "P2")
                n_.fill(c, val, f"Fill '{nm(c)}' with {val} ({why})")
                n_.expect("state", f"'{nm(c)}' is {'valid' if ok else 'invalid'}", c, value="valid" if ok else "invalid")
                out.append(n_.build(f"{val} is {'accepted' if ok else 'rejected'}."))
    return out


def _fillable(ctx: Ctx, form: Component) -> list[Component]:
    return [k for k in ctx.kids(form, T.TEXT_INPUT, T.DATE_PICKER, T.DROPDOWN, T.CHECKBOX)
            if ctx.testable(k) and (k.type != T.DROPDOWN or k.subtype == "native")
            and (k.type != T.CHECKBOX or k.state.required) and k.role_hint != "password"]


def _fill_valid(ctx: Ctx, case: Case, k: Component, skip: str | None = None) -> None:
    if k.id == skip:
        return
    if k.type == T.CHECKBOX:
        case.check(k)
    elif k.type == T.DROPDOWN:
        opts = [o for o in k.properties.get("options", []) if o.get("value")]
        if opts:
            case.select(k, opts[0]["value"], f"Select '{opts[0]['text']}' in '{nm(k)}'")
    else:
        v = data.valid_value(k, ctx.cfg.seed)
        case.fill(k, v, f"Fill '{nm(k)}' with a valid value", profile=data.input_kind(k))


@rule("form_submit")
def form_submit(ctx: Ctx) -> list[TestCase]:
    out = []
    for form in ctx.pm.components:
        if form.type != T.FORM or form.role_hint == "login_form" or not ctx.testable(form):
            continue
        buttons = [b for b in ctx.kids(form, T.BUTTON) if ctx.testable(b) and b.subtype != "reset"]
        submit = next((b for b in buttons if b.subtype == "submit"), buttons[0] if buttons else None)
        fields = _fillable(ctx, form)
        if not submit or not fields:
            continue
        required = [k for k in fields if k.state.required]
        v = Case(ctx, "form_submit", "valid", f"'{nm(form)}': submit with valid data", "functional", "P1")
        for k in fields:
            _fill_valid(ctx, v, k)
        v.click(submit)
        v.expect("url", "Outcome of a successful submit", value=ctx.pm.page.url, negate=False)
        v.review = "needs_review"      # what a submit does is application-specific and may change data
        v.description = "Submitting creates or changes data. A person should confirm the expected outcome."
        out.append(v.build("The form is accepted. Replace the expectation with the application's real success outcome."))
        for miss in required:
            m = Case(ctx, "form_submit", f"missing_{miss.id}", f"'{nm(form)}': '{nm(miss)}' is required", "negative", "P1")
            for k in fields:
                _fill_valid(ctx, m, k, skip=miss.id)
            m.click(submit)
            m.expect("state", f"'{nm(miss)}' is flagged invalid", miss, value="invalid")
            out.append(m.build(f"Submitting without '{nm(miss)}' is blocked and the field is flagged."))
        if required:
            e = Case(ctx, "form_submit", "all_empty", f"'{nm(form)}': empty submit is blocked", "negative", "P1")
            e.click(submit)
            e.expect("state", f"'{nm(required[0])}' is flagged invalid", required[0], value="invalid")
            out.append(e.build("An empty submit is blocked and required fields are flagged."))
    return out


@rule("login")
def login(ctx: Ctx) -> list[TestCase]:
    out = []
    for form in ctx.pm.components:
        if form.role_hint != "login_form":
            continue
        kids = ctx.kids(form)
        user = next((k for k in kids if k.role_hint == "username" and ctx.testable(k)), None)
        pw = next((k for k in kids if k.role_hint == "password" and ctx.testable(k)), None)
        sub = next((k for k in kids if k.role_hint == "login_submit" and ctx.testable(k)), None)
        if not (user and pw and sub):
            continue
        a = Case(ctx, "login", "valid", "Login succeeds with valid credentials", "functional", "P0")
        a.fill(user, "{{creds.default.username}}", "Enter the test username")
        a.fill(pw, "{{creds.default.password}}", "Enter the test password")
        a.click(sub)
        a.expect("url", "Leaves the sign-in page", value=ctx.pm.page.url, negate=True)
        out.append(a.build("The user is signed in and leaves the sign-in page."))
        b = Case(ctx, "login", "wrong_password", "Login fails with a wrong password", "negative", "P1")
        b.fill(user, "{{creds.default.username}}", "Enter the test username")
        b.fill(pw, "Wrong-Passw0rd!", "Enter a wrong password")
        b.click(sub)
        b.expect("url", "Stays on the sign-in page", value=ctx.pm.page.url)
        b.review = "needs_review"      # repeated failures can lock a real account
        b.description = "Repeated failed sign-ins can lock the test account. Run deliberately."
        out.append(b.build("Sign-in is refused and the user stays on the sign-in page."))
        c = Case(ctx, "login", "empty", "Login is blocked when fields are empty", "negative", "P1")
        c.click(sub)
        c.expect("url", "Stays on the sign-in page", value=ctx.pm.page.url)
        out.append(c.build("Nothing is submitted; the user stays on the sign-in page."))
    return out


@rule("dropdown_options")
def dropdown_options(ctx: Ctx) -> list[TestCase]:
    out = []
    for c in ctx.pm.components:
        if c.type == T.DROPDOWN and c.subtype == "native" and ctx.testable(c):
            opts = [o for o in c.properties.get("options", []) if o.get("value")][:8]
            if not opts:
                continue
            k = Case(ctx, "dropdown_options", "options", f"'{nm(c)}': every option can be selected", "functional", "P2")
            for o in opts:
                k.select(c, o["value"], f"Select '{o['text']}'")
                k.expect("value", f"'{nm(c)}' shows '{o['text']}'", c, value=o["value"])
            out.append(k.build("Each option can be selected and is reflected in the control."))
    groups: dict[tuple[str, str], list[Component]] = {}
    for c in ctx.pm.components:
        if c.type == T.RADIO and ctx.testable(c):
            groups.setdefault((c.properties.get("group_name", ""), c.parent_id or ""), []).append(c)
    for (g, _), radios in groups.items():
        k = Case(ctx, "dropdown_options", f"radio_{g}", f"Radio group '{g or 'unnamed'}': each choice is selectable",
                 "functional", "P2")
        for r in radios[:8]:
            k.check(r)
            k.expect("state", f"'{nm(r)}' is checked", r, value="checked")
        out.append(k.build("Each choice can be selected and shows as checked."))
    return out


@rule("toggle")
def toggle(ctx: Ctx) -> list[TestCase]:
    out = []
    for c in ctx.pm.components:
        if c.type in (T.CHECKBOX, T.SWITCH) and ctx.testable(c):
            k = Case(ctx, "toggle", "on_off", f"'{nm(c)}' can be turned on and off", "functional", "P2")
            k.check(c, True).expect("state", f"'{nm(c)}' is checked", c, value="checked")
            k.check(c, False).expect("state", f"'{nm(c)}' is unchecked", c, value="unchecked")
            out.append(k.build("The control follows each click."))
    return out


@rule("tabs_navigation")
def tabs_navigation(ctx: Ctx) -> list[TestCase]:
    out = []
    panels = {p.attributes.get("id"): p for p in ctx.pm.components if p.type == T.TAB_PANEL and p.attributes.get("id")}
    for tabs in ctx.pm.components:
        if tabs.type != T.TABS or not ctx.testable(tabs):
            continue
        items = [t for t in ctx.kids(tabs, T.TAB) if ctx.testable(t)]
        if len(items) < 2:
            continue
        k = Case(ctx, "tabs_navigation", "each_tab", f"Tabs '{nm(tabs)}': each tab shows its panel", "functional", "P2")
        for t in items:
            k.click(t)
            panel = panels.get(t.properties.get("controls", ""))
            if panel is not None and panel.locator_status == "resolved":
                k.expect("visible", f"Panel for '{nm(t)}' is visible", panel)
            else:
                k.expect("state", f"'{nm(t)}' is selected", t, value="selected")
        out.append(k.build("Selecting a tab shows its panel."))
    return out


@rule("accordion")
def accordion(ctx: Ctx) -> list[TestCase]:
    out = []
    for c in ctx.pm.components:
        if c.type == T.ACCORDION and ctx.testable(c):
            k = Case(ctx, "accordion", "toggle", f"'{nm(c)}' expands and collapses", "functional", "P2")
            k.click(c).expect("state", f"'{nm(c)}' is expanded", c, value="expanded")
            k.click(c).expect("state", f"'{nm(c)}' is collapsed", c, value="collapsed")
            out.append(k.build("The section opens on the first click and closes on the second."))
    return out


def _opener(ctx: Ctx, modal: Component) -> Component | None:
    """The control that opens a dialog: an explicit aria-controls match, else a button named after it.
    Links are never used: a link named like the dialog usually navigates to another page."""
    mid, title = modal.attributes.get("id"), (modal.properties.get("title") or modal.accessible_name or "").lower()
    buttons = [b for b in ctx.pm.components if b.type == T.BUTTON and ctx.testable(b)]
    if mid:
        for b in buttons:
            if b.properties.get("controls") == mid:
                return b
    if title:
        for b in buttons:
            if title in (b.accessible_name or "").lower():
                return b
    return None


@rule("modal")
def modal(ctx: Ctx) -> list[TestCase]:
    out = []
    for m in ctx.pm.components:
        if m.type != T.MODAL or m.locator_status != "resolved":
            continue
        op = _opener(ctx, m)
        if op is None:
            continue
        a = Case(ctx, "modal", "esc", f"Dialog '{nm(m)}' opens and closes with Escape", "functional", "P2")
        a.click(op).expect("visible", f"'{nm(m)}' is visible", m)
        a.press("Escape").expect("hidden", f"'{nm(m)}' is hidden", m)
        if m.tag != "dialog":     # only a native <dialog> is guaranteed to close on Escape; custom ones often do not
            a.review = "needs_review"
            a.description = "Custom dialogs do not always close on Escape. Approve this only if the application should."
        out.append(a.build("The dialog opens, and Escape closes it."))
        closer = next((b for b in ctx.kids(m, T.BUTTON) if re.search(r"close|cancel|×|✕", nm(b), re.I)), None)
        if closer is not None:
            b = Case(ctx, "modal", "close_button", f"Dialog '{nm(m)}' closes with its close button", "functional", "P2")
            b.click(op).expect("visible", f"'{nm(m)}' is visible", m)
            b.click(closer).expect("hidden", f"'{nm(m)}' is hidden", m)
            out.append(b.build("The close button closes the dialog."))
    return out


@rule("table_basic")
def table_basic(ctx: Ctx) -> list[TestCase]:
    out = []
    for t in ctx.pm.components:
        if t.type != T.TABLE or not ctx.testable(t):
            continue
        k = Case(ctx, "table_basic", "basic", f"Table '{nm(t)}' shows its data", "functional", "P2")
        k.expect("visible", f"'{nm(t)}' is visible", t)
        if t.properties.get("rows") is not None:
            k.expect("count", f"Row count is {t.properties['rows']} (as captured)", t, value=str(t.properties["rows"]))
            k.description = "The row count comes from the page at design time and may need updating."
        seen: set[str] = set()
        for b in ctx.kids(t, T.BUTTON, T.LINK):
            if ctx.testable(b) and nm(b) not in seen and len(seen) < 5:
                seen.add(nm(b))
                k.expect("visible", f"Row action '{nm(b)}' is available", b)
        out.append(k.build("The table is visible with the expected rows and row actions."))
    return out


@rule("navigation_links")
def navigation_links(ctx: Ctx) -> list[TestCase]:
    out, seen = [], set()
    for c in ctx.pm.components:
        if (c.type != T.LINK or not ctx.testable(c) or not c.properties.get("internal")
                or c.properties.get("in_page") or c.role_hint == "logout"):
            continue
        href = c.properties.get("href")
        if not href or href in seen or href.rstrip("/") == ctx.pm.page.url.rstrip("/"):
            continue
        seen.add(href)
        if len(seen) > 10:
            break
        k = Case(ctx, "navigation_links", f"to_{href}", f"Link '{nm(c)}' opens its page", "navigation", "P2")
        k.click(c).expect("url", f"URL is {href}", value=href)
        out.append(k.build("The link opens its target page without an error."))
    return out


@rule("search")
def search(ctx: Ctx) -> list[TestCase]:
    out = []
    for c in ctx.pm.components:
        if c.role_hint == "search" and ctx.testable(c):
            k = Case(ctx, "search", "term", f"Search '{nm(c)}' accepts a query", "functional", "P1")
            k.fill(c, "test", f"Type 'test' into '{nm(c)}'").press("Enter", c)
            k.expect("visible", f"'{nm(c)}' is still usable", c)
            k.review = "needs_review"
            k.description = "Search results are application-specific. A person should add the expected result."
            out.append(k.build("The search runs without error. Add the application's expected results."))
    return out


@rule("file_upload")
def file_upload(ctx: Ctx) -> list[TestCase]:
    out = []
    for c in ctx.pm.components:
        if c.type != T.FILE_UPLOAD or not ctx.testable(c):
            continue
        accept = c.properties.get("accept", "")
        ext = "png" if accept.startswith("image") else (accept.split(",")[0].lstrip(".") if accept else "txt")
        a = Case(ctx, "file_upload", "allowed", f"'{nm(c)}' accepts an allowed file", "functional", "P2")
        a.upload(c, "{{fixtures.sample." + ext + "}}", f"Upload a sample .{ext} file")
        a.expect("state", f"'{nm(c)}' has a file", c, value="has_file")
        out.append(a.build("The file is accepted."))
    return out


@rule("destructive_actions")
def destructive_actions(ctx: Ctx) -> list[TestCase]:
    """Delete/pay/send style controls are never run by default (P2-FR-04). They are listed as disabled
    cases so a reviewer can see them and switch one on deliberately (against a test environment)."""
    out = []
    for c in ctx.pm.components:
        if (c.type in (T.BUTTON, T.LINK) and c.locator_status == "resolved" and ctx.is_destructive(c)
                and c.role_hint != "logout"):
            k = Case(ctx, "destructive_actions", "click", f"'{nm(c)}' performs its action", "functional", "P3")
            k.click(c)
            k.description = "Destructive or irreversible. Disabled by default. Enable only against a disposable test environment."
            out.append(k.build("The action completes. Define the expected outcome before enabling."))
    return out


@rule("logout")
def logout(ctx: Ctx) -> list[TestCase]:
    lg = ctx.pm.logout
    if not lg or ctx.pm.page.state_id == "login":
        return []
    target = ctx.by_id.get(lg.get("component_id", ""))
    if target is None or target.locator_status != "resolved":
        return []
    k = Case(ctx, "logout", "logout", "Logout returns to the sign-in page", "functional", "P0")
    opener = ctx.by_id.get(lg.get("opener_id") or "")
    if opener is not None and opener.locator_status == "resolved":
        k.click(opener)
    k.click(target)
    k.expect("url", "No longer on the signed-in page", value=ctx.pm.page.url, negate=True)
    return [k.build("The session ends and the sign-in page is shown.")]
