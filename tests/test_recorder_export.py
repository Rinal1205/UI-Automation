"""Recorded tests exported as Playwright, Selenium and Cypress code (src/uiauto/recorder/export.py)."""
import ast
import io
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from uiauto.recorder import export as E
from uiauto.recorder import steps as ST
from uiauto.recorder import suite as S
from uiauto.recorder.checks import Check
from uiauto.recorder.engine_js import ENGINE_JS
from uiauto.recorder.locator_ir import Chain, Rx, engine_problems, parse_locator, to_js, to_py, Unsupported
from uiauto.web.server import create_app

URL = "http://app.test"
RAW = '''
def test_flow(page):
    page.goto("http://app.test/login")
    page.get_by_label("Email").fill("a@b.co")
    page.get_by_label("Password").fill("Sup3r-secret!")
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.get_by_role("dialog", name="Your cart").get_by_role("button", name="Close").click()
    page.locator("iframe[title=\\"Pay\\"]").content_frame.get_by_role("textbox", name="Card").fill("4242")
    page.get_by_role("row", name=re.compile(r"^Bo", re.I)).get_by_role("button", name="Edit").nth(1).click()
    page.get_by_label("Terms").check()
    page.get_by_role("combobox", name="Country").select_option("no")
    page.get_by_role("searchbox", name="Search").press("Enter")
    page.get_by_text("Welcome").hover()
    page.get_by_role("link", name="Next").click(button="right")
'''
def CHECKS(n: int) -> list[Check]:
    out = [Check(0, "url", "http://app.test/login", "address"), Check(0, "title", "Sign in", "title"), Check(n - 1, "text", "Welcome back", "text")]
    if n > 7:                                       # the full flow: step 1 types the email, step 7 ticks the terms box
        out += [Check(1, "value", "a@b.co", "email", locator_of=1), Check(7, "state", "checked", "terms", locator_of=7)]
    return out


def make_case(tmp: Path, raw: str = RAW, name: str = "flow", url: str = URL + "/login"):
    parsed = ST.parse(raw)
    assert not parsed.warnings, parsed.warnings
    S.add_case(tmp, name, url, parsed.steps, CHECKS(len(parsed.steps)))
    suite, locs = S.load(tmp), S.load_locs(tmp)
    return suite, locs, suite.cases[0]


@pytest.fixture
def rec(tmp_path):
    return make_case(tmp_path)


def hover_only(warnings: list[str], target: str) -> bool:
    """The sample flow hovers once. Only Cypress cannot do a real hover, so only it may warn, and only about that."""
    if target == "cypress-js":
        return len(warnings) == 1 and "no real hover" in warnings[0]
    return warnings == []


# ---- locator model ----------------------------------------------------------------------------------------------
def test_locator_is_written_in_javascript_and_python():
    c = parse_locator('page.get_by_role("row", name=re.compile(r"^Bo/x", re.I)).get_by_role("button", name="Edit", exact=True).nth(1)')
    assert to_js(c) == 'page.getByRole("row", { name: /^Bo\\/x/i }).getByRole("button", { name: "Edit", exact: true }).nth(1)'
    assert to_py(c) == "page.get_by_role('row', name=re.compile('^Bo/x', re.IGNORECASE)).get_by_role('button', name='Edit', exact=True).nth(1)"
    f = parse_locator('page.locator("iframe#x").content_frame.get_by_text("Hi").last')
    assert to_js(f) == 'page.locator("iframe#x").contentFrame().getByText("Hi").last()'


@pytest.mark.parametrize("expr", ["os.system('x')", "page.evaluate('1')", "page1.get_by_text('x')", "page.get_by_text(foo)", "page.__class__"])
def test_unsafe_or_unknown_locators_are_refused(expr):
    with pytest.raises(Unsupported):
        parse_locator(expr)


def test_what_the_engine_cannot_do_is_reported_not_guessed():
    assert engine_problems(parse_locator('page.get_by_role("button", name="Save")')) == []
    assert engine_problems(parse_locator('page.get_by_role("button").and_(page.get_by_text("x"))'))
    assert engine_problems(parse_locator('page.locator("li").filter(has=page.get_by_text("x"))'))
    assert engine_problems(parse_locator('page.locator("div:has-text(\\"x\\")")'))
    assert engine_problems(parse_locator('page.get_by_text(re.compile("(?P<a>x)"))'))


# ---- every target produces valid code ---------------------------------------------------------------------------
@pytest.mark.parametrize("target", list(E.TARGETS))
def test_every_target_is_syntactically_valid(rec, tmp_path, target):
    suite, locs, case = rec
    ex = E.export_case(case, locs[case.id], target)
    assert ex.filename == E.TARGETS[target].filename(case.id)
    assert hover_only(ex.warnings, target)
    f = tmp_path / ex.filename
    f.write_text(ex.code, encoding="utf-8")
    if f.suffix == ".py":
        ast.parse(ex.code)
    elif f.suffix == ".js" and shutil.which("node"):
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("target", list(E.TARGETS))
def test_address_and_password_come_from_the_environment(rec, target):
    suite, locs, case = rec
    code = E.export_case(case, locs[case.id], target).code
    assert "Sup3r-secret!" not in code
    assert "UIAUTO_PASSWORD" in code
    assert "BASE_URL" in code
    # the recorded address appears only as the default, never inside a goto/visit/get call
    for line in code.splitlines():
        if re.search(r"\b(goto|visit|driver\.get)\(", line):
            assert "BASE_URL" in line, line


def test_playwright_python_keeps_its_default_and_is_portable_only_when_asked(rec):
    suite, locs, case = rec
    plain = S.render_case(case, locs[case.id])
    assert 'page.goto("http://app.test/login")' in plain.replace("'", '"') and "BASE_URL" not in plain      # the saved file is unchanged
    assert "BASE_URL" in S.render_case(case, locs[case.id], portable=True)


def test_iframes_options_and_actions_are_carried_across(rec):
    suite, locs, case = rec
    ts = E.export_case(case, locs[case.id], "playwright-ts").code
    assert 'page.locator("iframe[title=\\"Pay\\"]").contentFrame().getByRole("textbox", { name: "Card" }).fill("4242")' in ts
    assert '.click({ button: "right" })' in ts and ".nth(1).click()" in ts and "selectOption" in ts and ".hover()" in ts
    sel = E.export_case(case, locs[case.id], "selenium-python").code
    assert ".content_frame.get_by_role('textbox', name='Card')" in sel and "button='right'" in sel
    cy = E.export_case(case, locs[case.id], "cypress-js").code
    assert ".rightclick()" in cy and ".select(\"no\")" in cy and "trigger('mouseover')" in cy and "{enter}" in cy
    assert any("hover" in w for w in E.export_case(case, locs[case.id], "cypress-js").warnings)


def test_a_locator_that_cannot_be_translated_fails_loudly_in_selenium_and_cypress_but_not_in_playwright(tmp_path):
    # The recorder never produces .and_(), so build the case directly to see how each target reacts to it.
    parsed_steps = [ST.ParsedStep(1, "goto", "Open http://app.test/", value="http://app.test/", method="goto"),
                    ST.ParsedStep(2, "click", "Click on go", loc='page.get_by_role("button").and_(page.get_by_text("Go"))', method="click")]
    S.add_case(tmp_path, "and_case", "http://app.test/", parsed_steps, [])
    suite, locs = S.load(tmp_path), S.load_locs(tmp_path)
    case = suite.cases[0]
    assert E.export_case(case, locs[case.id], "playwright-ts").warnings == []
    assert ".and(" in E.export_case(case, locs[case.id], "playwright-ts").code
    for t in ("selenium-python", "selenium-js", "cypress-js"):
        ex = E.export_case(case, locs[case.id], t)
        assert any("only available in Playwright" in w for w in ex.warnings), t
        assert "needs manual work" in ex.code


@pytest.mark.parametrize("target", list(E.TARGETS))
def test_hostile_text_never_becomes_code(tmp_path, target):
    # typed text with a newline, an indented statement, comment and template-literal syntax, a Unicode line separator and a backslash
    evil_value = "x\\n    import os; os.system('boom')\\n*/ process.exit(1) /*`${boom}`\\u2028 and a backslash \\\\ end"
    raw = f'def test_x(page):\n    page.goto("http://app.test/a")\n    page.get_by_label("Note").fill("{evil_value}")\n    page.get_by_role("button", name="Go").click()\n'
    suite, locs, case = make_case(tmp_path, raw, name="hostile", url='http://app.test/a"""b\nimport os')
    ex = E.export_case(case, locs[case.id], target)
    f = tmp_path / ex.filename
    f.write_text(ex.code, encoding="utf-8")
    if f.suffix == ".py":
        tree = ast.parse(ex.code)
        assert "system" not in {getattr(n.func, "attr", getattr(n.func, "id", "")) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    elif f.suffix == ".js" and shutil.which("node"):
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    # the hostile words may appear only inside a comment or inside the string being typed, never as a statement of their own
    for line in ex.code.splitlines():
        if "os.system" in line or "process.exit" in line:
            assert line.lstrip().startswith(("#", "//")) or "fill(" in line or ".type(" in line, line      # a string being typed
    assert " " not in ex.code


# ---- the in-page engine finds what Playwright finds ---------------------------------------------------------------
def calls_of(chain: Chain) -> list:
    names = {"get_by_role": "role", "get_by_label": "label", "get_by_placeholder": "placeholder", "get_by_text": "text",
             "get_by_alt_text": "altText", "get_by_title": "title", "get_by_test_id": "testId", "locator": "css"}
    camel = {"include_hidden": "includeHidden", "has_text": "hasText", "has_not_text": "hasNotText"}
    plain = lambda v: {"re": v.pattern, "f": v.flags} if isinstance(v, Rx) else v
    return [{"m": names.get(c.name, c.name), "a": [plain(a) for a in c.args], "k": {camel.get(k, k): plain(v) for k, v in c.kw.items()}} for c in chain.calls]


LOCATORS = [
    'page.get_by_role("link", name="Billing")', 'page.get_by_role("textbox", name="First name")', 'page.get_by_role("textbox", name="Email")',
    'page.get_by_role("textbox", name="Bio")', 'page.get_by_role("searchbox", name="Search settings")', 'page.get_by_role("combobox", name="Country")',
    'page.get_by_role("checkbox", name="Email me updates")', 'page.get_by_role("checkbox", name="Accept terms")', 'page.get_by_role("switch", name="Dark mode")',
    'page.get_by_role("radio", name="Free")', 'page.get_by_role("radio", name="Yearly")', 'page.get_by_role("slider", name="Volume")',
    'page.get_by_role("button", name="Save changes")', 'page.get_by_role("button", name="Reset")', 'page.get_by_role("button", name="Close dialog")',
    'page.get_by_role("button", name="Toggle navigation")', 'page.get_by_role("button", name="Add member")', 'page.get_by_role("button", name="Cancel", exact=True)',
    'page.get_by_role("button", name=re.compile(r"^disabled", re.I))', 'page.get_by_role("row", name="Ann").get_by_role("button", name="Edit")',
    'page.get_by_role("button", name="Edit").nth(1)', 'page.get_by_role("button", name="Remove").last', 'page.get_by_role("tab", name="API")',
    'page.get_by_role("menuitem", name="Archive")', 'page.get_by_role("heading", name="Profile")', 'page.get_by_role("heading", name="Profile", level=2)',
    'page.get_by_role("checkbox", name="Select Bo")', 'page.get_by_label("Email", exact=True)', 'page.get_by_label("Accept terms")',
    'page.get_by_placeholder("Search settings")', 'page.get_by_text("How do I reset my password?")', 'page.get_by_text("Guides content")',
    'page.get_by_text("Open the changelog")', 'page.get_by_text("Save changes")', 'page.get_by_title("Help")', 'page.get_by_test_id("go")',
    'page.get_by_alt_text("logo")', 'page.locator("#fn")', 'page.locator("table tbody tr").nth(1)',
    'page.locator("tr").filter(has_text="Bo").get_by_role("button", name="Remove")', 'page.locator("xpath=//h1")', 'page.locator("text=Billing")',
    'page.get_by_role("button", name="Inside shadow")', 'page.get_by_role("button", name="Hidden one")', 'page.get_by_role("link", name="Billing", exact=True)',
    'page.get_by_role("link", name="billing")',
]


async def test_the_engine_picks_the_same_elements_as_playwright():
    html = (Path(__file__).parent / "fixtures" / "export" / "engine.html").read_text(encoding="utf-8")
    wrong = []
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        page = await b.new_page()
        await page.set_content(html)
        for expr in LOCATORS:
            loc = eval(expr, {"page": page, "re": re})                                     # noqa: S307 - fixed list above
            n_pw = await loc.count()
            handles = await page.evaluate_handle("([src, calls]) => new Function('return (' + src + ')')()(document, calls)",
                                                 [ENGINE_JS.strip(), calls_of(parse_locator(expr))])
            n_en = await handles.evaluate("a => a.length")
            same = n_pw == n_en == 0
            if n_pw and n_en:
                first_pw = await loc.first.element_handle()
                same = await first_pw.evaluate("(a, b) => a === b", await handles.evaluate_handle("a => a[0]"))
            if not (same and n_pw == n_en):
                wrong.append(f"{expr}: playwright={n_pw} engine={n_en} same={same}")
        await b.close()
    assert not wrong, "\n".join(wrong)


# ---- the web API ------------------------------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path):
    work = tmp_path / "work"
    make_case(work / "recorded_tests")
    return TestClient(create_app(work / "out", workdir=work))


def test_targets_are_listed(client):
    rows = client.get("/api/export/targets").json()
    assert {r["tool"] for r in rows} == {"Playwright", "Selenium", "Cypress"}
    assert [r["key"] for r in rows] == list(E.TARGETS)
    assert all(r["install"] and r["run"] for r in rows)


@pytest.mark.parametrize("target", list(E.TARGETS))
def test_code_endpoint_serves_each_target(client, target):
    r = client.get("/api/recordings/flow/code", params={"target": target}).json()
    assert r["target"] == target and r["file"].endswith(E.TARGETS[target].filename("flow")[-8:]) and r["code"].count("\n") > 20
    assert hover_only(r["warnings"], target) and r["install"] and all("{id}" not in x for x in r["run"])


def test_code_endpoint_rejects_unknown_targets_and_bad_names(client):
    assert client.get("/api/recordings/flow/code", params={"target": "robot"}).status_code == 400
    assert client.get("/api/recordings/flow/export", params={"target": "../x"}).status_code == 400
    assert client.get("/api/recordings/nope/code").status_code == 404
    assert client.get("/api/recordings/..%2Fx/code").status_code in (400, 404)
    assert client.get("/api/recordings.zip", params={"target": "robot"}).status_code == 400


@pytest.mark.parametrize("target", list(E.TARGETS))
def test_download_has_the_right_file_name(client, target):
    r = client.get("/api/recordings/flow/export", params={"target": target})
    assert r.status_code == 200
    assert f'filename="{E.TARGETS[target].filename("flow")}"' in r.headers["content-disposition"]


def test_the_original_downloads_are_unchanged(client):
    r = client.get("/api/recordings/flow/export")
    assert 'filename="test_flow.py"' in r.headers["content-disposition"] and "BASE_URL" not in r.text
    z = zipfile.ZipFile(io.BytesIO(client.get("/api/recordings.zip").content))
    assert set(z.namelist()) == {"test_flow.py", "requirements.txt", "pytest.ini", "README.md"}


@pytest.mark.parametrize("target,expect", [
    ("playwright-ts", {"tests/flow.spec.ts", "package.json", "playwright.config.ts", "README.md"}),
    ("playwright-js", {"tests/flow.spec.js", "package.json", "playwright.config.js", "README.md"}),
    ("selenium-python", {"test_flow.py", "requirements.txt", "pytest.ini", "README.md"}),
    ("selenium-js", {"tests/flow.test.js", "package.json", "README.md"}),
    ("cypress-js", {"cypress/e2e/flow.cy.js", "package.json", "cypress.config.js", "README.md"}),
    ("playwright-python", {"test_flow.py", "requirements.txt", "pytest.ini", "README.md"}),
])
def test_bundles_are_ready_to_run(client, target, expect):
    z = zipfile.ZipFile(io.BytesIO(client.get("/api/recordings.zip", params={"target": target}).content))
    assert set(z.namelist()) == expect
    readme = z.read("README.md").decode()
    assert E.TARGETS[target].label in readme and "BASE_URL" in readme
    if "package.json" in expect:
        import json
        json.loads(z.read("package.json"))


def test_the_screen_offers_all_three_tools():
    page = TestClient(create_app("out")).get("/record").text
    assert "data-open" in page and "/api/export/targets" in page and "codeView" in page
