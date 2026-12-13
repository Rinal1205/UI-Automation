"""Recorded steps in Gherkin style, with a screenshot of each step."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from fixture_server import FixtureServer
from test_review import LiveServer
from uiauto.recorder import gherkin as G, stepmeta, steps as ST, suite as S
from uiauto.recorder.record import build_case
from uiauto.web.server import create_app

SHOP = Path(__file__).parent / "fixtures" / "shop"
H = {"X-Requested-With": "t"}


@pytest.fixture(scope="module")
def shop():
    with FixtureServer(SHOP) as s:
        yield s


def raw_flow(base: str) -> str:
    return f'''def test_example(page):
    page.goto("{base}/index.html")
    page.get_by_placeholder("Search products").click()
    page.get_by_placeholder("Search products").fill("paintbrush")
    page.get_by_label("Gift wrap").check()
    page.get_by_role("button", name="Search").click()
'''


# ---------------------------------------------------------------- the sentences ----------------------------------------
@pytest.mark.parametrize("action,loc,method,value,page,want", [
    ("click", 'page.get_by_role("button", name="Login")', "click", None, "the homepage", 'User clicks the "Login" button on the homepage'),
    ("click", 'page.get_by_role("link", name="Cart")', "click", None, 'the "Cart" page', 'User clicks the "Cart" link on the "Cart" page'),
    ("click", 'page.get_by_role("link", name="Cart").first', "click", None, None, 'User clicks the "Cart" link'),
    ("click", 'page.get_by_role("button", name="Pay")', "dblclick", None, None, 'User double-clicks the "Pay" button'),
    ("check", 'page.get_by_role("radio", name="Male")', "check", None, "the homepage", 'User selects the "Male" radio button on the homepage'),
    ("check", 'page.get_by_role("checkbox", name="Remember me")', "check", None, None, 'User ticks the "Remember me" checkbox'),
    ("check", 'page.get_by_label("Gift wrap")', "check", None, None, 'User ticks the "Gift wrap" checkbox'),
    ("uncheck", 'page.get_by_role("checkbox", name="News")', "uncheck", None, None, 'User unticks the "News" checkbox'),
    ("fill", 'page.get_by_label("Email")', "fill", "a@b.com", "the homepage", 'User enters "a@b.com" in the "Email" field on the homepage'),
    ("fill", 'page.get_by_role("combobox", name="Search")', "fill", "ink", None, 'User enters "ink" in the "Search" field'),
    ("fill", 'page.get_by_label("Password")', "fill", "{{ENV:UIAUTO_PASSWORD}}", None, 'User enters the password in the "Password" field'),
    ("select", 'page.get_by_label("Country")', "select_option", "India", None, 'User selects "India" from the "Country" dropdown'),
    ("press", 'page.get_by_placeholder("Search")', "press", "Enter", None, 'User presses Enter in the "Search" field'),
    ("hover", 'page.get_by_role("menuitem", name="Shop")', "hover", None, None, 'User hovers over the "Shop" menu item'),
    ("click", 'page.get_by_text("Sign in")', "click", None, None, 'User clicks the text "Sign in"'),
    ("click", 'page.locator(".card").get_by_role("button", name="Add").nth(2)', "click", None, None, 'User clicks the "Add" button'),
    ("click", 'page.locator("#go")', "click", None, None, 'User clicks the "#go" element'),
    ("click", 'page.frame_locator("iframe").get_by_role("button", name="OK")', "click", None, None, 'User clicks the "OK" button'),
    ("click", 'page.get_by_role("button")', "click", None, None, "User clicks the button"),
    ("goto", None, "goto", "https://shop.example.com/", None, "User opens the homepage"),
    ("goto", None, "goto", "https://shop.example.com/cart/view", None, "User opens the /cart/view page"),
])
def test_step_sentences(action, loc, method, value, page, want):
    assert G.step_line(action, loc, method, value, page) == want


def test_a_hostile_or_broken_locator_never_breaks_a_sentence():
    for loc in (None, "", "page.", "((", "__import__('os')", 'page.get_by_role(os.environ["X"])'):
        assert G.step_line("click", loc, "click", None).startswith("User clicks the")


@pytest.mark.parametrize("url,title,want", [
    ("https://x.test/", "Whatever", "the homepage"), ("https://x.test/index.html", "", "the homepage"),
    ("https://x.test/cart", "Cart", 'the "Cart" page'), ("https://x.test/cart/", "", "the /cart page"),
    ("https://x.test/a/b", "A very long title that goes on and on and on and on", "the /a/b page"),
    ("https://x.test/p", 'He said "hi"', "the /p page"), ("about:blank", "", ""), ("", "", "")])
def test_page_names(url, title, want):
    assert G.page_phrase(url, title) == want


def test_check_sentences():
    assert G.check_line("url", "https://x.test/a") == 'the page address is "https://x.test/a"'
    assert G.check_line("title", "Shop") == 'the page title is "Shop"'
    assert G.check_line("value", "paint") == 'the field holds "paint"'
    assert G.check_line("text", "paint") == 'the page shows "paint"'
    assert G.check_line("state", "checked") == "the box is ticked" and G.check_line("state", "unchecked") == "the box is not ticked"
    assert "weird" in G.check_line("weird", "x")


# ---------------------------------------------------------------- recorded for real ------------------------------------
def test_recording_saves_a_framed_screenshot_of_each_step(tmp_path, shop):
    base = f"http://127.0.0.1:{shop.port}"
    folder = tmp_path / "recorded_tests"
    res = build_case(folder, raw_flow(base), f"{base}/index.html", "search_paintbrush")
    assert res.steps == 5 and not res.warnings, res.warnings
    case = S.load(folder).cases[0]
    locs, meta = S.load_locs(folder)["search_paintbrush"], stepmeta.get(folder, "search_paintbrush")
    ls = G.lines(case, locs, meta)
    steps = [l["text"] for l in ls if l["kind"] == "step"]
    assert steps == ["User opens the homepage",
                     'User clicks the "Search products" field on the homepage',
                     'User enters "paintbrush" in the "Search products" field on the homepage',
                     'User ticks the "Gift wrap" checkbox on the homepage',
                     'User clicks the "Search" button on the homepage']
    assert [l["k"] for l in ls if l["kind"] == "step"] == [1, 2, 3, 4, 5]
    assert any(l["kind"] == "check" for l in ls)
    # a screenshot per step, a real JPEG, kept in the suite folder
    for l in ls:
        if l["kind"] == "step":
            f = stepmeta.shot_file(folder, "search_paintbrush", str(l["n"]))
            assert f is not None and f.read_bytes()[:2] == b"\xff\xd8", l
    assert stepmeta.shot_file(folder, "search_paintbrush", "999") is None
    assert (folder / "step_meta.json").is_file()
    # the stored step text, which the test file and the failure reports rely on, is unchanged
    acts = [x for x in case.steps if x.action != "expect"]
    assert acts[1].description == 'Click on "Search products" field'
    assert "# Step 2: Click on" in (folder / "test_search_paintbrush.py").read_text(encoding="utf-8")


def test_without_a_replay_there_are_sentences_but_no_screenshots(tmp_path):
    folder = tmp_path / "recorded_tests"
    res = build_case(folder, raw_flow("http://127.0.0.1:9"), "http://127.0.0.1:9/index.html", "no_replay", add_checks=False)
    case = S.load(folder).cases[0]
    ls = G.lines(case, S.load_locs(folder)["no_replay"], stepmeta.get(folder, "no_replay"))
    assert [l["text"] for l in ls if l["kind"] == "step"][1] == 'User clicks the "Search products" field on the homepage'
    assert stepmeta.get(folder, "no_replay").get("2", {}).get("shot") is None and not (folder / "steps").exists()


def test_the_feature_file(tmp_path, shop):
    base = f"http://127.0.0.1:{shop.port}"
    folder = tmp_path / "recorded_tests"
    build_case(folder, raw_flow(base), f"{base}/index.html", "search_paintbrush")
    case = S.load(folder).cases[0]
    text = G.feature(case, S.load_locs(folder)["search_paintbrush"], stepmeta.get(folder, "search_paintbrush"))
    lines = text.replace(base, "BASE").splitlines()
    assert lines[:3] == ["Feature: Search paintbrush", "", "  Scenario: Search paintbrush"]
    assert [l.strip() for l in lines[3:]] == [
        "Given User opens the homepage",
        'Then the page address is "BASE/index.html"',
        'And the page title is "Art Shop"',
        'When User clicks the "Search products" field on the homepage',
        'And User enters "paintbrush" in the "Search products" field on the homepage',
        'Then the field holds "paintbrush"',
        'When User ticks the "Gift wrap" checkbox on the homepage',
        "Then the box is ticked",
        'When User clicks the "Search" button on the homepage',
        'Then the page address is "BASE/results.html"',
        'And the page title is "Results - Art Shop"',
        'And the page shows "paintbrush"']


# ---------------------------------------------------------------- through the API --------------------------------------
@pytest.fixture()
def recorded(tmp_path, shop):
    base = f"http://127.0.0.1:{shop.port}"
    client = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    m = client.post("/api/test-suites", json={"name": "Shop", "url": base}, headers=H).json()
    folder = tmp_path / "suites" / m["slug"]
    build_case(folder, raw_flow(base), f"{base}/index.html", "search_paintbrush")
    return client, tmp_path, folder, m["slug"]


def test_detail_has_sentences_and_screenshot_links(recorded):
    client, _tmp, folder, slug = recorded
    d = client.get("/api/recordings/search_paintbrush", params={"suite": slug}).json()
    steps = [r for r in d["rows"] if not r["check"]]
    assert [r["label"] for r in steps] == ["1.", "2.", "3.", "4.", "5."]
    assert steps[3]["text"] == 'User ticks the "Gift wrap" checkbox on the homepage' and steps[3]["plain"] == 'Tick "Gift wrap" field'
    assert all(r["shot"] and f"suite={slug}" in r["shot"] for r in steps)
    assert all(r["label"] == "Then" and r["shot"] is None for r in d["rows"] if r["check"])
    assert d["feature"].startswith("Feature: Search paintbrush")
    img = client.get(steps[1]["shot"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg" and img.content[:2] == b"\xff\xd8"


def test_screenshot_endpoint_is_scoped_and_safe(recorded):
    client, tmp, folder, slug = recorded
    other = client.post("/api/test-suites", json={"name": "Other", "url": "http://other.test"}, headers=H).json()["slug"]
    n = next(r["n"] for r in client.get("/api/recordings/search_paintbrush", params={"suite": slug}).json()["rows"] if r["shot"])
    assert client.get(f"/api/recordings/search_paintbrush/shot/{n}", params={"suite": slug}).status_code == 200
    assert client.get(f"/api/recordings/search_paintbrush/shot/{n}", params={"suite": other}).status_code == 404       # another suite's test
    assert client.get("/api/recordings/search_paintbrush/shot/99", params={"suite": slug}).status_code == 404
    assert client.get("/api/recordings/search_paintbrush/shot/abc", params={"suite": slug}).status_code == 422
    assert client.get("/api/recordings/..%2f..%2fx/shot/1", params={"suite": slug}).status_code in (400, 404)
    # a doctored meta file cannot point a screenshot outside the case's own folder
    (tmp / "secret.jpg").write_bytes(b"\xff\xd8secret")
    import json
    p = folder / "step_meta.json"
    m = json.loads(p.read_text())
    m["search_paintbrush"][str(n)]["shot"] = "../../../secret.jpg"
    p.write_text(json.dumps(m))
    assert client.get(f"/api/recordings/search_paintbrush/shot/{n}", params={"suite": slug}).status_code == 404


def test_screenshots_follow_a_moved_test_and_go_when_it_is_deleted(recorded, shop):
    client, tmp, folder, slug = recorded
    base = f"http://127.0.0.1:{shop.port}"
    b = client.post("/api/test-suites", json={"name": "Shop two", "url": base}, headers=H).json()["slug"]
    assert client.post(f"/api/recordings/search_paintbrush/move?suite={slug}", json={"to_suite": b}, headers=H).status_code == 200
    d = client.get("/api/recordings/search_paintbrush", params={"suite": b}).json()
    assert all(r["shot"] for r in d["rows"] if not r["check"])
    assert client.get(next(r["shot"] for r in d["rows"] if r["shot"])).status_code == 200
    assert not (folder / "steps" / "search_paintbrush").exists() and "search_paintbrush" not in stepmeta._load(folder)
    assert client.delete("/api/recordings/search_paintbrush", params={"suite": b}).status_code == 200
    assert not (tmp / "suites" / b / "steps" / "search_paintbrush").exists()


def test_tests_recorded_before_this_feature_still_read_as_sentences(tmp_path):
    folder = tmp_path / "recorded_tests"
    p = ST.parse('def test_x(page):\n    page.goto("https://shop.example.com/")\n    page.get_by_role("button", name="Login").click()\n')
    S.add_case(folder, "old_flow", "https://shop.example.com/", p.steps, [])          # no replay trace: no screenshots, as before
    c = TestClient(create_app(tmp_path / "out", workdir=tmp_path))
    d = c.get("/api/recordings/old_flow").json()
    assert [r["text"] for r in d["rows"]] == ["User opens the homepage", 'User clicks the "Login" button on the homepage']
    assert [r["shot"] for r in d["rows"]] == [None, None]


# ---------------------------------------------------------------- the screen -------------------------------------------
async def test_record_screen_shows_gherkin_and_screenshots(recorded):
    client, tmp, folder, slug = recorded
    errs = []
    with LiveServer(create_app(tmp / "out", workdir=tmp)) as srv:
        async with async_playwright() as p:
            b = await p.chromium.launch(channel="chrome")
            pg = await (await b.new_context(viewport={"width": 1440, "height": 1000})).new_page()
            pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.goto(f"http://127.0.0.1:{srv.port}/record?suite={slug}")
            await pg.wait_for_selector("#list .item")
            await pg.locator("#list .item").first.click()
            await pg.wait_for_selector("ol.steps li")
            texts = await pg.locator("ol.steps li:not(.check) span").all_inner_texts()
            assert texts[0] == "User opens the homepage" and texts[1] == 'User clicks the "Search products" field on the homepage'
            assert await pg.locator("ol.steps li:not(.check) b").all_inner_texts() == ["1.", "2.", "3.", "4.", "5."]
            assert "Then" in await pg.locator("ol.steps li.check b").first.inner_text()
            cams = pg.locator("ol.steps li:not(.check) button.shot")
            assert await cams.count() == 5
            await cams.nth(1).click()                                                           # the camera opens the screenshot
            await pg.wait_for_selector("#shotdlg img")
            await pg.wait_for_function("document.querySelector('#shotdlg img').naturalWidth > 0")
            pink = await pg.evaluate("""() => { const i = document.querySelector('#shotdlg img'), c = document.createElement('canvas');
                c.width = i.naturalWidth; c.height = i.naturalHeight; const g = c.getContext('2d'); g.drawImage(i, 0, 0);
                const d = g.getImageData(0, 0, c.width, c.height).data; let n = 0;
                for (let k = 0; k < d.length; k += 4) if (d[k] > 220 && d[k + 1] < 110 && d[k + 2] > 90 && d[k + 2] < 190) n++;
                return n; }""")
            assert pink > 100, pink                                                              # the element is framed in pink
            await pg.click("#shotx")
            await pg.click(".tabs2 button[data-t=gherkin]")
            await pg.wait_for_selector("pre.feature")
            feat = await pg.locator("pre.feature").inner_text()
            assert "Scenario: Search paintbrush" in feat and "Given User opens the homepage" in feat and "Then the page address is" in feat
            async with pg.expect_download() as d:
                await pg.click("#dlg")
            assert (await d.value).suggested_filename == "search_paintbrush.feature"
            await pg.screenshot(path=str(tmp / "gherkin.png"), full_page=True)
            await b.close()
    assert not errs, errs
