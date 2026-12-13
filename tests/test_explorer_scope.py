"""Exploring a whole site from the web screen, and showing where each element is.

Covers: which links a "stay under this folder" crawl may follow, boxes of elements inside iframes (they must be
in page coordinates so they can be drawn on the screenshot), live progress of a crawl, the "Show on live page"
highlight, and the Explorer screen itself driven in a real browser.
"""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from uiauto.browser.auth import Credentials
from uiauto.core.config import load_config
from uiauto.core.models import PageModel
from uiauto.explorer.session import ExplorationSession
from uiauto.web import highlight_api
from uiauto.web.server import create_app, scope_pattern
from fixture_server import FixtureServer
from test_review import LiveServer

FRAMES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def frames_site():
    with FixtureServer(FRAMES) as s:
        yield s


def cfg_for(tmp_path, **crawl):
    (tmp_path / "cfg.yaml").write_text(f"output_dir: {json.dumps(str(tmp_path / 'out'))}\nauth:\n  sessions_dir: {json.dumps(str(tmp_path / 'sessions'))}\n", encoding="utf-8")
    return tmp_path / "cfg.yaml"


# ---------------------------------------------------------------- scope ----------------------------------------------
@pytest.mark.parametrize("url,inside,outside", [
    ("https://x.test/shop/", ["/shop/cart", "/shop", "/shop?x=1", "/shop/a/b"], ["/shopping", "/blog", "/"]),
    ("https://x.test/docs/index.html", ["/docs/guide.html"], ["/doc", "/other"]),
    ("https://x.test/crawl/index.html", ["/crawl/a.html"], ["/app/dashboard.html"]),
])
def test_stay_under_keeps_to_the_folder_of_the_given_page(url, inside, outside):
    rx = re.compile(scope_pattern(url))
    assert all(rx.search(p) for p in inside) and not any(rx.search(p) for p in outside)


def test_a_site_root_has_no_limit():
    assert scope_pattern("https://x.test/") == "" and scope_pattern("https://x.test") == ""


def test_api_limits():
    c = TestClient(create_app(Path(".")))
    for bad in ({"max_pages": 0}, {"max_pages": 301}, {"max_depth": 0}, {"max_depth": 13}):
        assert c.post("/api/runs", json={"url": "http://127.0.0.1:1/", **bad}).status_code == 422


# ---------------------------------------------------------------- boxes in page coordinates ----------------------------
async def test_boxes_of_elements_in_iframes_match_the_real_page(frames_site, tmp_path):
    cfg = load_config(cfg_for(tmp_path))
    m = await ExplorationSession(cfg, credentials=Credentials(None, None)).run(frames_site.app("/frames/index.html"))
    assert m.status == "completed", m.errors
    run = next((tmp_path / "out").glob("*/*"))
    pm = PageModel.model_validate_json((run / m.pages[0].file).read_text(encoding="utf-8"))
    by_name = {c.accessible_name: c for c in pm.components if c.accessible_name}
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        page = await (await b.new_context(viewport={"width": 1440, "height": 900})).new_page()
        await page.goto(frames_site.app("/frames/index.html"))
        truth = {
            "Inner button": await page.frame_locator("iframe").get_by_role("button", name="Inner button").bounding_box(),
            "Top field": await page.get_by_label("Top field").bounding_box(),
        }
        # a page-level element lower than the first screen: the box is measured from the top of the page, not the window
        await page.get_by_role("button", name="Bottom button").scroll_into_view_if_needed()
        sy = await page.evaluate("scrollY")
        bb = await page.get_by_role("button", name="Bottom button").bounding_box()
        truth["Bottom button"] = {"x": bb["x"], "y": bb["y"] + sy, "width": bb["width"], "height": bb["height"]}
        await b.close()
    for name, want in truth.items():
        got = by_name[name].bbox
        assert got is not None, name
        assert abs(got.x - want["x"]) <= 2 and abs(got.y - want["y"]) <= 2, (name, got, want)
        assert abs(got.width - want["width"]) <= 2 and abs(got.height - want["height"]) <= 2, (name, got, want)
    assert by_name["Inner button"].frame_path, "the iframe is recorded"


# ---------------------------------------------------------------- the screen, in a browser --------------------------------
async def test_explorer_screen_follows_links_and_shows_where_each_element_is(site, tmp_path, monkeypatch):
    monkeypatch.setattr(highlight_api, "HEADLESS", True)
    monkeypatch.setattr(highlight_api, "OPEN_FOR_S", 4)
    app = create_app(tmp_path / "out", config_path=cfg_for(tmp_path), workdir=tmp_path)
    errs: list[str] = []
    with LiveServer(app) as srv:
        base = f"http://127.0.0.1:{srv.port}"
        async with async_playwright() as p:
            b = await p.chromium.launch(channel="chrome")
            ctx = await b.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
            pg = await ctx.new_page()
            pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.goto(base + "/")

            # the form offers the whole site by default
            assert await pg.locator("#scope").input_value() == "site"
            assert await pg.locator("#crawlopts").is_visible()
            await pg.fill("#url", site.app("/crawl/index.html"))
            await pg.click("#go")
            await pg.wait_for_selector("#found li", timeout=60000)               # pages appear while it runs
            await pg.wait_for_selector("#pagesel", timeout=120000)               # then the finished run opens
            assert "6 pages explored" in await pg.locator(".pagepick b").inner_text()
            options = await pg.locator("#pagesel option").all_inner_texts()
            assert any("/crawl/a.html" in o for o in options) and any("/crawl/items/1/" in o or "/crawl/items/2/" in o for o in options)
            assert not any("logout" in o or "delete" in o for o in options)
            assert "not followed" in await pg.locator(".pagepick").inner_text()

            # pick another page, then an element on it
            await pg.select_option("#pagesel", index=1)
            await pg.wait_for_selector("#rows tr")
            await pg.locator("#rows tr").first.click()
            await pg.wait_for_selector(".locate .hlbox")
            await pg.wait_for_timeout(300)
            inner = await pg.evaluate("""() => { const b = document.querySelector('.locate'), f = b.querySelector('.hlbox');
                const r = b.getBoundingClientRect(), q = f.getBoundingClientRect();
                return {inside: q.left >= r.left - 6 && q.right <= r.right + 6 && q.top >= r.top - 6 && q.bottom <= r.bottom + 6, w: q.width}; }""")
            assert inner["inside"] and inner["w"] > 8, inner

            # the viewer: the frame is where the element is on the screenshot (compare with the saved box)
            await pg.click("#enlarge")
            await pg.wait_for_selector("#viewer .hlbox.on")
            await pg.wait_for_timeout(300)
            v = await pg.evaluate("""() => { const img = document.querySelector('#viewer img'), f = document.querySelector('#viewer .hlbox.on'),
                r = img.getBoundingClientRect(), q = f.getBoundingClientRect();
                return {x: (q.left - r.left) / r.width * img.naturalWidth, y: (q.top - r.top) / r.height * img.naturalHeight, nw: img.naturalWidth}; }""")
            comp_box = await pg.evaluate("() => { const c = state.page.components.find(c => c.id === state.sel); return c.bbox; }")
            assert abs(v["x"] - comp_box["x"]) < 3 and abs(v["y"] - comp_box["y"]) < 3, (v, comp_box)
            assert await pg.locator("#viewer .vo").count() >= 1                  # the other elements are outlined too
            await pg.click("#vclose")

            # download the highlighted view
            async with pg.expect_download() as d:
                await pg.click("#dlshot")
            dl = await d.value
            assert dl.suggested_filename.endswith("-highlighted.png")
            assert Path(await dl.path()).read_bytes()[:4] == b"\x89PNG"

            # the real page: Chrome opens it and frames the element
            btn = pg.locator("[data-live='0']").first
            await btn.click()
            await pg.wait_for_selector(".toast", timeout=70000)
            msg = await pg.locator(".toast").last.inner_text()
            assert "Highlighted" in msg, msg
            await b.close()
    assert not errs, errs


def test_live_highlight_finds_the_element_and_draws_the_frame(site, tmp_path, monkeypatch):
    import asyncio
    monkeypatch.setattr(highlight_api, "HEADLESS", True)
    cfg = load_config(cfg_for(tmp_path))
    async def run():
        # one real run of the same function the endpoint uses, then read the page before the window closes
        report: dict = {}
        import threading
        ready = threading.Event()
        monkeypatch.setattr(highlight_api, "OPEN_FOR_S", 6)
        task = asyncio.create_task(highlight_api._show(cfg, site.app("/crawl/index.html"), [], {"kind": "role", "role": "link", "name": "Page A"},
                                                       "page.get_by_role('link', name='Page A')", report, ready))
        for _ in range(100):
            if ready.is_set():
                break
            await asyncio.sleep(0.2)
        await task
        return report

    rep = asyncio.run(run())
    assert rep["ok"] and rep["shown"] == 1 and rep["visible"] == 1, rep


def test_highlight_needs_the_guard_header_and_a_known_component(tmp_path):
    c = TestClient(create_app(tmp_path))
    body = {"file": "pages/x.json", "component_id": "c1"}
    assert c.post("/api/runs/localhost/r1/highlight", json=body).status_code == 403
    assert c.post("/api/runs/localhost/r1/highlight", json=body, headers={"X-Requested-With": "t"}).status_code == 404
    assert c.post("/api/runs/..%2f/r1/highlight", json=body, headers={"X-Requested-With": "t"}).status_code in (400, 404)
