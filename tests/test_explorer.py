"""End-to-end tests against the fixture site (fake app + fake two-step IdP)."""
import json
import shutil
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from accuracy import measure
from uiauto.browser.auth import Credentials
from uiauto.core.config import load_config
from uiauto.explorer.navigation.stabilizer import PageStabilizer
from uiauto.explorer.session import ExplorationSession

CFG = Path(__file__).parent / "fixtures" / "test_config.yaml"


@pytest.fixture
def cfg(tmp_path):
    return load_config(CFG, output_dir=str(tmp_path / "out"), auth={"sessions_dir": str(tmp_path / "sessions")})


async def test_accuracy_at_least_95_percent(site):
    cfg = load_config(CFG)
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        ctx = await b.new_context()
        await ctx.add_cookies([{"name": "session", "value": "ok", "url": site.app("/")}])
        page = await ctx.new_page()
        await page.goto(site.app("/app/dashboard.html"))
        await PageStabilizer(cfg.stability).wait(page)
        score, comps = await measure(page, cfg)
        await b.close()
    print(score.report())
    assert score.accuracy >= 0.95, score.report()
    assert score.locator_rate == 1.0
    # late-loading content was waited for
    assert any(c.accessible_name == "Refresh data" for c in comps)


async def test_sign_in_scan_logout_and_session_reuse(site, cfg):
    cfg.auth.verify_logout = True
    m = await ExplorationSession(cfg, credentials=Credentials("ankit@example.com", "correct-horse")).run(site.app("/app/dashboard.html"))
    assert m.status == "completed", m.errors
    assert m.auth.status == "signed_in"
    assert m.auth.logout_found and m.auth.logout_verified
    states = {p.state_id for p in m.pages}
    assert {"login", "authenticated", "user_menu_open"} <= states
    run_dir = Path(cfg.output_dir) / "127-0-0-1-{}".format(site.port) / m.run_id
    page = json.loads((run_dir / [p.file for p in m.pages if p.state_id == "authenticated"][0]).read_text())
    assert page["logout"]["state_id"] == "user_menu_open"
    assert page["summary"]["unresolved_locators"] == 0
    assert "correct-horse" not in json.dumps(page)

    # a second app on the same sign-in works (the fixture's logout is client-side only,
    # so the saved session may still be valid; a real server would force a new sign-in)
    m2 = await ExplorationSession(cfg, credentials=Credentials("ankit@example.com", "correct-horse")).run(site.app("/app/second.html"))
    assert m2.status == "completed" and m2.auth.status in ("signed_in", "session_reused")
    # and now a third run reuses the saved session without credentials
    m3 = await ExplorationSession(cfg, credentials=Credentials(None, None)).run(site.app("/app/dashboard.html"))
    assert m3.status == "completed" and m3.auth.status == "session_reused"


async def test_wrong_password_stops_cleanly(site, cfg):
    m = await ExplorationSession(cfg, credentials=Credentials("ankit@example.com", "nope")).run(site.app("/app/dashboard.html"))
    assert m.status == "needs_sign_in"
    assert "did not progress" in m.errors[0]


async def test_no_credentials_reports_what_to_set(site, cfg):
    m = await ExplorationSession(cfg, credentials=Credentials(None, None)).run(site.app("/app/dashboard.html"))
    assert m.status == "needs_sign_in"
    assert "UIAUTO_USERNAME" in m.errors[0]
