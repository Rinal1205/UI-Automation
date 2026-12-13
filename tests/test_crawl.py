"""Crawling (docs/specs/01-phase1-explorer.md, P1-FR-60..62; AC-P1-08). Uses the multi-page fixture under /crawl."""
import json
from pathlib import Path

from uiauto.browser.auth import Credentials
from uiauto.core.config import CrawlConfig, load_config
from uiauto.core.models import AppModel, Component, ComponentState, ComponentType as T, Locator, PageInfo, PageModel
from uiauto.explorer.crawler import candidate_links
from uiauto.explorer.session import ExplorationSession

CFG = Path(__file__).parent / "fixtures" / "test_config.yaml"
ORIGIN = "http://app.test"


# ---------------------------------------------------------------- link selection (no browser) -------------
def link(cid, name, href, hint=None, in_page=False):
    props = {"href": href, "internal": True}
    if in_page:
        props["in_page"] = True
    return Component(id=cid, type=T.LINK, accessible_name=name, tag="a", properties=props, role_hint=hint,
                     state=ComponentState(), locators=[Locator(strategy="role", value="x", args={}, unique=True)], locator_status="resolved")


def page(*comps):
    return PageModel(run_id="r", page=PageInfo(url=f"{ORIGIN}/start/", url_pattern="/start/", title="S", state_id="public", fingerprint="f"),
                     components=list(comps))


def reasons(pm, cfg=None):
    ok, sk = candidate_links(pm, ORIGIN, cfg or CrawlConfig(), "/start/")
    return [c.url for c in ok], {s.url: s.reason for s in sk}


def test_only_safe_same_origin_links_are_followed():
    ok, sk = reasons(page(
        link("1", "Reports", "/reports"), link("2", "Log out", "/bye"), link("3", "Account", "/account", hint="logout"),
        link("4", "Danger", "/users/delete/5"), link("5", "Docs", "https://other.example/docs"), link("6", "Mail", "mailto:a@b.c"),
        link("7", "Top", "#top", in_page=True), link("8", "Paper", "/paper.PDF"), link("9", "Reports again", "/reports#x"),
        link("10", "Remove filter", "/filters")))
    assert ok == [f"{ORIGIN}/reports"]                                    # duplicates and fragments collapse
    assert sk[f"{ORIGIN}/bye"] == "destructive" and sk[f"{ORIGIN}/account"] == "destructive"
    assert sk[f"{ORIGIN}/users/delete/5"] == "destructive" and sk[f"{ORIGIN}/filters"] == "destructive"
    assert sk["https://other.example/docs"] == "external" and sk["mailto:a@b.c"] == "not_http"
    assert sk[f"{ORIGIN}/paper.PDF"] == "file_download"
    assert f"{ORIGIN}/start/#top" not in sk                               # same-page anchors are not navigation


def test_deny_is_checked_before_allow():
    pm = page(link("1", "A", "/admin/users"), link("2", "B", "/shop/cart"), link("3", "C", "/shop/admin"))
    ok, sk = reasons(pm, CrawlConfig(allow=[r"^/shop"], deny=[r"admin"]))
    assert ok == [f"{ORIGIN}/shop/cart"]
    assert sk[f"{ORIGIN}/admin/users"] == "denied" and sk[f"{ORIGIN}/shop/admin"] == "denied"


def test_allow_list_leaves_other_pages_out():
    ok, sk = reasons(page(link("1", "A", "/blog/x"), link("2", "B", "/shop/y")), CrawlConfig(allow=[r"^/blog"]))
    assert ok == [f"{ORIGIN}/blog/x"] and sk[f"{ORIGIN}/shop/y"] == "not_allowed"


# ---------------------------------------------------------------- end to end -----------------------------
def crawl_cfg(tmp_path, **crawl):
    return load_config(CFG, output_dir=str(tmp_path / "out"), auth={"sessions_dir": str(tmp_path / "sessions")}, crawl=crawl)


def run_dir(cfg, site, m) -> Path:
    return Path(cfg.output_dir) / f"127-0-0-1-{site.port}" / m.run_id


async def crawl(site, tmp_path, start="/crawl/index.html", creds=None, **crawl_kw):
    cfg = crawl_cfg(tmp_path, **crawl_kw)
    m = await ExplorationSession(cfg, credentials=creds or Credentials(None, None)).run(site.app(start))
    assert m.status == "completed", m.errors
    return cfg, m


def app_model(cfg, site, m) -> AppModel:
    return AppModel.model_validate_json((run_dir(cfg, site, m) / m.app_model).read_text(encoding="utf-8"))


async def test_default_explores_only_the_given_page(site, tmp_path):
    cfg, m = await crawl(site, tmp_path)
    assert len(m.pages) == 1 and m.app_model is None and m.crawl is None


async def test_crawl_follows_links_dedupes_and_stays_read_only(site, tmp_path):        # AC-P1-08
    site.requests.clear()
    cfg, m = await crawl(site, tmp_path, max_pages=10, max_depth=3)
    am = app_model(cfg, site, m)
    patterns = {p.url_pattern for p in am.pages}
    assert patterns == {"/crawl/index.html", "/crawl/a.html", "/crawl/b.html", "/crawl/c.html", "/crawl/d.html", "/crawl/items/{id}/"}
    assert len(am.pages) == len(m.pages) == 6                                              # a.html?x=1 and items/2 are duplicates
    assert {p.depth for p in am.pages if p.url_pattern == "/crawl/d.html"} == {3}
    skipped = {s.reason for s in am.skipped}
    assert {"destructive", "external", "file_download", "not_http"} <= skipped
    assert not any(s.reason == "max_pages" for s in am.skipped)
    touched = {path for _, path, _ in site.requests}
    assert "/crawl/logout.html" not in touched and "/crawl/delete.html" not in touched     # never followed
    assert not any(method != "GET" for method, _, _ in site.requests)                      # nothing was submitted
    for p in am.pages:
        assert (run_dir(cfg, site, m) / p.file).is_file()
    assert m.crawl["visited"] == 6 and m.crawl["skipped"]["destructive"] == 2 and m.app_model == "app_model.json"


async def test_edges_describe_the_navigation_graph(site, tmp_path):
    cfg, m = await crawl(site, tmp_path, max_pages=10, max_depth=3)
    am = app_model(cfg, site, m)
    got = {(e.from_url_pattern, e.to_url_pattern) for e in am.edges}
    assert {("/crawl/index.html", "/crawl/a.html"), ("/crawl/index.html", "/crawl/b.html"), ("/crawl/a.html", "/crawl/c.html"),
            ("/crawl/c.html", "/crawl/d.html"), ("/crawl/c.html", "/crawl/a.html"), ("/crawl/b.html", "/crawl/index.html"),
            ("/crawl/b.html", "/crawl/items/{id}/")} <= got
    assert all(e.from_component_id and e.href.startswith("http") for e in am.edges)
    assert not any("logout" in e.to_url_pattern or "delete" in e.to_url_pattern for e in am.edges)
    assert len({(e.from_url_pattern, e.from_component_id, e.to_url_pattern) for e in am.edges}) == len(am.edges)


async def test_max_depth_limits_how_far_it_goes(site, tmp_path):
    cfg, m = await crawl(site, tmp_path, max_pages=10, max_depth=1)
    am = app_model(cfg, site, m)
    assert {p.url_pattern for p in am.pages} == {"/crawl/index.html", "/crawl/a.html", "/crawl/b.html"}
    assert any(s.reason == "max_depth" for s in am.skipped)


async def test_max_pages_is_a_hard_limit(site, tmp_path):
    cfg, m = await crawl(site, tmp_path, max_pages=3, max_depth=3)
    am = app_model(cfg, site, m)
    assert len(am.pages) == 3 and any(s.reason == "max_pages" for s in am.skipped)


async def test_deny_rules_apply_to_the_crawl(site, tmp_path):
    cfg, m = await crawl(site, tmp_path, max_pages=10, max_depth=3, deny=[r"/crawl/c\.html"])
    am = app_model(cfg, site, m)
    got = {p.url_pattern for p in am.pages}
    assert "/crawl/c.html" not in got and "/crawl/d.html" not in got
    assert any(s.reason == "denied" for s in am.skipped)


async def test_missing_pages_are_skipped_and_logout_check_still_works(site, tmp_path):
    # the dashboard links to pages the fixture does not have: they are skipped with their status, and the
    # logout check still works afterwards (the crawl goes back to the start page first)
    cfg = crawl_cfg(tmp_path, max_pages=6, max_depth=1)
    cfg.auth.verify_logout = True
    m = await ExplorationSession(cfg, credentials=Credentials("ankit@example.com", "correct-horse")).run(site.app("/app/dashboard.html"))
    assert m.status == "completed", m.errors
    am = app_model(cfg, site, m)
    assert any(s.reason == "http_404" for s in am.skipped)
    assert not any("reports.html" in p.url for p in am.pages)
    assert m.auth.logout_found and m.auth.logout_verified is True


async def test_designer_accepts_a_crawled_run(site, tmp_path):
    from uiauto.designer.cli import _load_page_models
    from uiauto.designer.generate import generate_suite
    cfg, m = await crawl(site, tmp_path, max_pages=10, max_depth=3)
    pms, _ = _load_page_models([run_dir(cfg, site, m)])
    suite, _cov = generate_suite(pms)
    smokes = [c for c in suite.cases if c.rule == "smoke_load"]
    assert len(smokes) == 6                                                                # one per crawled page
    links = [c for c in suite.cases if c.rule == "navigation_links"]
    assert len({c.id for c in links}) == len(links)                                        # shared header links generated once


def test_committed_app_model_schema_matches():
    p = Path(__file__).resolve().parents[1] / "schemas" / "app_model.v1.json"
    assert json.loads(p.read_text(encoding="utf-8")) == AppModel.model_json_schema(), "run `explorer schema`"
