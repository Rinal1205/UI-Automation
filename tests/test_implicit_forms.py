"""Forms without a <form> tag (docs/specs/01-phase1-explorer.md, P1-FR-35)."""
import json
from pathlib import Path

from playwright.async_api import async_playwright

from accuracy import measure
from uiauto.ai.enrich import needs_review
from uiauto.browser.auth import Credentials
from uiauto.core.config import load_config
from uiauto.core.models import PageModel
from uiauto.designer.generate import generate_suite
from uiauto.explorer.navigation.stabilizer import PageStabilizer
from uiauto.explorer.session import ExplorationSession

CFG = Path(__file__).parent / "fixtures" / "test_config.yaml"


async def scan(site, tmp_path, path="/app/implicit.html") -> PageModel:
    cfg = load_config(CFG, output_dir=str(tmp_path / "out"), auth={"sessions_dir": str(tmp_path / "sessions")})
    m = await ExplorationSession(cfg, credentials=Credentials(None, None)).run(site.app(path))
    assert m.status == "completed", m.errors
    run = next(Path(cfg.output_dir).glob("*/*"))
    return PageModel.model_validate_json((run / m.pages[0].file).read_text(encoding="utf-8"))


def by_name(pm, type_, name):
    return next(c for c in pm.components if c.type.value == type_ and name in (c.accessible_name or c.label or ""))


async def test_div_based_forms_are_grouped_and_real_forms_are_untouched(site, tmp_path):
    pm = await scan(site, tmp_path)
    forms = [c for c in pm.components if c.type.value == "form"]
    assert {f.accessible_name for f in forms} == {"Sign up", "Contact", "Real form"}      # the date filters are not a form
    implicit = [f for f in forms if f.subtype == "implicit"]
    native = [f for f in forms if f.subtype != "implicit"]
    assert {f.accessible_name for f in implicit} == {"Sign up", "Contact"}                # named after their headings
    assert [f.accessible_name for f in native] == ["Real form"] and native[0].detection.confidence == 0.95
    assert all(f.detection.confidence == 0.65 and "heuristic" in " ".join(f.detection.signals) for f in implicit)
    assert all(f.locator_status == "resolved" for f in forms)


async def test_fields_and_buttons_become_children_of_the_implicit_form(site, tmp_path):
    pm = await scan(site, tmp_path)
    by_id = {c.id: c for c in pm.components}
    contact = by_name(pm, "form", "Contact")
    kids = [by_id[k] for k in contact.children]
    assert sorted(k.type.value for k in kids) == ["button", "text_input", "text_input"]
    assert {k.parent_id for k in kids} == {contact.id}
    assert next(k for k in kids if k.type.value == "button").accessible_name == "Submit message"
    signup = by_name(pm, "form", "Sign up")
    assert sorted(k.type.value for k in (by_id[i] for i in signup.children)) == ["button", "text_input", "text_input"]
    filters = [c for c in pm.components if c.accessible_name in ("From", "To", "Toggle advanced")]
    assert filters and all(by_id.get(c.parent_id) is None or by_id[c.parent_id].type.value != "form" for c in filters)


async def test_implicit_forms_are_sent_for_review_because_they_are_heuristic(site, tmp_path):
    pm = await scan(site, tmp_path)
    assert needs_review(by_name(pm, "form", "Contact"), 0.7) and not needs_review(by_name(pm, "form", "Real form"), 0.7)
    assert pm.summary.low_confidence >= 2


async def test_the_test_designer_treats_an_implicit_form_like_a_real_one(site, tmp_path):
    pm = await scan(site, tmp_path)
    suite, _ = generate_suite([pm])
    contact = [c for c in suite.cases if c.rule == "form_submit" and "Contact" in c.title]
    assert contact and any(c.title.endswith("submit with valid data") for c in contact)
    assert all(c.review_status == "needs_review" for c in contact if c.title.endswith("submit with valid data"))


async def test_an_existing_page_gets_no_new_forms(site):
    """The dashboard has real forms and loose controls but no div-based form: nothing may be added or lost."""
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
    assert not [c for c in comps if c.subtype == "implicit"], [c.accessible_name for c in comps if c.subtype == "implicit"]
    assert score.accuracy >= 0.95 and score.locator_rate == 1.0


async def test_a_form_whose_fields_shadow_form_properties_still_explores(site, tmp_path):
    """Fields named id / attributes / children make form.id etc. return the <input>; the walker must not crash on them."""
    pm = await scan(site, tmp_path, "/app/clobber.html")
    form = by_name(pm, "form", "")
    assert form.locator_status == "resolved"
    names = {c.accessible_name for c in pm.components}
    assert {"Customer id", "Save account", "Help centre"} <= names
    assert next(c for c in pm.components if c.accessible_name == "Save account").state.enabled
    inputs = [c for c in pm.components if c.type.value == "text_input"]
    assert len(inputs) == 5 and all(c.state.enabled for c in inputs)
