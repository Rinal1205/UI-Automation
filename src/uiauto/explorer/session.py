"""ExplorationSession: runs the Phase 1 pipeline for one app URL.

open URL -> stable -> sign in if needed (email ID + password) -> scan page
-> find logout (opening the user menu once if needed) -> optional logout check
-> save Page Models + manifest.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections import deque
from datetime import datetime, timezone
from urllib.parse import urlparse

from playwright.async_api import Page

from uiauto.ai.client import LLMClient, make_client
from uiauto.ai.enrich import enrich_page
from uiauto.browser.auth import AuthHandler, Credentials, SessionStore, auto_sign_in, host_of, origin_of
from uiauto.browser.manager import BrowserManager
from uiauto.core.config import ExplorerConfig
from uiauto.core.logging import get_logger
from uiauto.core.runid import local_run_id
from uiauto.core.models import (
    AppEdge, AppModel, AppPage, AppSkip, AuthReport, Component, PageEntry, PageInfo, PageModel, RunManifest,
)
from uiauto.explorer.crawler import MAX_SKIPS_RECORDED, candidate_links
from uiauto.explorer.detection.builder import build_components
from uiauto.explorer.extraction.dom_snapshot import capture
from uiauto.explorer.locators.generator import build as build_locator
from uiauto.explorer.locators.generator import resolve_locators
from uiauto.explorer.navigation.stabilizer import PageStabilizer
from uiauto.storage.json_store import JsonStore

log = get_logger(__name__)

_ID_SEG = re.compile(r"^(\d+|[0-9a-f]{8}-[0-9a-f-]{27,}|[0-9a-f]{16,})$", re.I)


def url_pattern(url: str) -> str:
    u = urlparse(url)
    segs = ["{id}" if _ID_SEG.match(s) else s for s in u.path.split("/")]
    return "/".join(segs) or "/"


class ExplorationSession:
    def __init__(self, cfg: ExplorerConfig, headless: bool | None = None, credentials: Credentials | None = None,
                 screenshots: bool = True, ai_client: LLMClient | None = None):
        self.cfg = cfg
        self.ai_client = ai_client if ai_client is not None else make_client(cfg.ai)
        self.ai_stats: dict[str, dict] = {}
        self.headless = cfg.browser.headless if headless is None else headless
        self.creds = credentials or Credentials.from_env()
        self.screenshots = screenshots
        self.stabilizer = PageStabilizer(cfg.stability)
        self.auth = AuthHandler(cfg.auth)
        self.on_progress = None     # optional callable(event: dict): told about each page as it is saved, and about what is queued

    def _tell(self, event: dict) -> None:
        if self.on_progress is not None:
            try:
                self.on_progress(event)
            except Exception:      # a broken listener must never stop an exploration
                log.warning("progress_listener_failed")

    async def scan(self, page: Page, state: str, run_id: str, store: JsonStore) -> PageModel:
        t0 = time.monotonic()
        snap = await capture(page, self.cfg)
        comps = build_components(snap, self.cfg)
        await resolve_locators(comps, snap, self.cfg)
        shot = None
        if self.screenshots:
            p = store.screenshot_path(snap.url, state)
            try:
                await page.screenshot(path=str(p), full_page=True)
                shot = f"screenshots/{p.name}"
            except Exception as exc:
                log.warning("screenshot_failed", error=str(exc)[:120])
        fp_src = url_pattern(snap.url) + "|" + "|".join(sorted(f"{c.type.value}:{c.accessible_name or ''}" for c in comps))
        pm = PageModel(
            run_id=run_id,
            page=PageInfo(url=snap.url, url_pattern=url_pattern(snap.url), title=snap.title, state_id=state,
                          fingerprint="sha1:" + hashlib.sha1(fp_src.encode()).hexdigest()[:16],
                          screenshot=shot, viewport=snap.viewport),
            components=comps,
        )
        if self.ai_client is not None:
            # the HTTP client is synchronous: run it off the event loop
            self.ai_stats[state] = await asyncio.to_thread(enrich_page, pm, self.ai_client, self.cfg)
        pm.summarise(self.cfg.detection.ai_confidence_threshold)
        log.info("page_scanned", state=state, components=pm.summary.total,
                 unresolved=pm.summary.unresolved_locators, seconds=round(time.monotonic() - t0, 1))
        return pm

    async def _find_logout(self, page: Page, pm: PageModel, run_id: str, store: JsonStore) -> tuple[dict | None, PageModel | None]:
        visible = [c for c in pm.components if c.role_hint == "logout" and c.state.visible and c.locator_status == "resolved"]
        if visible:
            return {"component_id": visible[0].id, "state_id": pm.page.state_id, "opener_id": None,
                    "locator": visible[0].locators[0].value}, None
        hidden_logout = [c for c in pm.components if c.role_hint == "logout"]
        openers = [c for c in pm.components if c.role_hint == "user_menu" and c.state.visible and c.locator_status == "resolved"]
        if not openers and hidden_logout:
            # logout exists inside a hidden menu: its nearest visible button ancestor-trigger is unknown;
            # try buttons that open a menu
            openers = [c for c in pm.components if c.properties.get("haspopup") in ("menu", "true") and c.state.visible and c.locator_status == "resolved"]
        for opener in openers[:2]:
            frame = page.main_frame
            try:
                await build_locator(frame, opener.locators[0].args).click(timeout=5000)
                await page.wait_for_timeout(300)
                await self.stabilizer.wait(page)
                menu_pm = await self.scan(page, "user_menu_open", run_id, store)
                lo = [c for c in menu_pm.components if c.role_hint == "logout" and c.state.visible and c.locator_status == "resolved"]
                await self._close_menu(page, opener, lo[0] if lo else None)
                if lo:
                    return {"component_id": lo[0].id, "state_id": "user_menu_open", "opener_id": opener.id,
                            "opener_locator": opener.locators[0].value, "locator": lo[0].locators[0].value}, menu_pm
            except Exception as exc:
                log.warning("user_menu_probe_failed", opener=opener.id, error=str(exc)[:120])
        if hidden_logout:
            c = hidden_logout[0]
            return {"component_id": c.id, "state_id": pm.page.state_id, "opener_id": None,
                    "locator": c.locators[0].value if c.locators else None, "note": "present but hidden"}, None
        return None, None

    async def run(self, url: str) -> RunManifest:
        started = datetime.now(timezone.utc)
        run_id = local_run_id(started)
        store = JsonStore(self.cfg.output_dir, url, run_id)
        sessions = SessionStore(self.cfg.auth.sessions_dir)
        origin, target_host = origin_of(url), host_of(url)
        m = RunManifest(run_id=run_id, target_url=url, app_origin=origin, started_at=started, auth=AuthReport())

        pm_by_file: dict[str, PageModel] = {}

        def add(pm: PageModel) -> None:
            rel = store.save_page(pm)
            pm_by_file[rel] = pm
            m.pages.append(PageEntry(state_id=pm.page.state_id, file=rel, components=pm.summary.total, url=pm.page.url))
            self._tell({"event": "page", "url": pm.page.url, "title": pm.page.title, "components": pm.summary.total, "pages": len(m.pages)})

        try:
            async with BrowserManager(self.cfg.browser, headless=self.headless) as bm:
                m.browser = bm.version
                saved = sessions.session_for(origin)
                ctx = await bm.new_context(saved[1] if saved else None)
                page = await ctx.new_page()
                await page.goto(url, wait_until="domcontentloaded")
                await self.stabilizer.wait(page)

                reason = await self.auth.needs_sign_in(page, target_host)
                signed_in = False
                if reason:
                    m.auth.sso_redirect = reason.split(":", 1)[1] if reason.startswith("idp:") else None
                    if reason == "login_screen":
                        add(await self.scan(page, "login", run_id, store))
                    if self.creds.available:
                        ok, detail = await auto_sign_in(self.auth, page, self.creds, target_host, self.stabilizer.wait)
                    elif not self.headless:
                        ok = await self.auth.wait_for_person(page, target_host)
                        detail = "signed in by a person in the visible window" if ok else "timed out waiting for sign-in"
                    else:
                        ok, detail = False, "sign-in required: set UIAUTO_USERNAME and UIAUTO_PASSWORD"
                    log.info("sign_in_result", ok=ok, detail=detail)
                    if not ok:
                        m.auth.status = "needs_sign_in"
                        m.status = "needs_sign_in"
                        m.errors.append(detail)
                        return m
                    m.auth.sso_redirect = m.auth.sso_redirect or self.auth.last_idp
                    name = m.auth.sso_redirect or target_host
                    await sessions.save(ctx, name, origin)
                    m.auth.session_used = name
                    m.auth.status = "signed_in"
                    signed_in = True
                    if urlparse(page.url).path.rstrip("/") != urlparse(url).path.rstrip("/"):
                        await page.goto(url, wait_until="domcontentloaded")
                        await self.stabilizer.wait(page)
                elif saved:
                    m.auth.session_used = saved[0]
                    m.auth.status = "session_reused"
                    sessions.link(origin, saved[0])

                state = "authenticated" if (signed_in or saved) else "public"
                pm = await self.scan(page, state, run_id, store)
                logout, menu_pm = await self._find_logout(page, pm, run_id, store)
                pm.logout = logout
                m.auth.logout_found = logout is not None
                add(pm)
                if menu_pm is not None:
                    menu_pm.logout = logout
                    add(menu_pm)

                if self.cfg.crawl.max_pages > 1:
                    await self._crawl(page, pm, url, state, run_id, store, m, add, pm_by_file, origin, target_host)
                    if len(m.pages) > 1 and self.cfg.auth.verify_logout:     # go back: the logout control is on the start page
                        await page.goto(url, wait_until="domcontentloaded")
                        await self.stabilizer.wait(page)

                if self.cfg.auth.verify_logout and logout and logout.get("locator"):
                    m.auth.logout_verified = await self._verify_logout(page, logout, pm, menu_pm, target_host)
                m.status = "completed"
        except Exception as exc:
            log.exception("run_failed")
            m.status = "failed"
            m.errors.append(f"{type(exc).__name__}: {exc}"[:500])
        finally:
            m.ai = self.ai_stats or None
            m.finished_at = datetime.now(timezone.utc)
            m.duration_s = round((m.finished_at - started).total_seconds(), 1)
            path = store.save_manifest(m)
            log.info("run_finished", status=m.status, manifest=str(path))
        return m

    async def _crawl(self, page: Page, start_pm: PageModel, url: str, state: str, run_id: str, store: JsonStore,
                     m: RunManifest, add, pm_by_file: dict[str, PageModel], origin: str, host: str) -> None:
        """Breadth-first, read-only crawl over plain links (spec P1-FR-60..62).

        Only GET navigation. Nothing is clicked and no form is submitted. Pages are de-duplicated by URL
        pattern (numbers and ids collapse to {id}, the query string is ignored) and by content fingerprint.
        """
        cc = self.cfg.crawl
        am = AppModel(run_id=run_id, origin=origin, start_url=url, limits={"max_pages": cc.max_pages, "max_depth": cc.max_depth})
        start_pat = url_pattern(start_pm.page.url)
        visited: dict[str, PageModel] = {start_pat: start_pm}
        fingerprints = {start_pm.page.fingerprint}
        alias: dict[str, str] = {}
        edges: list[tuple[str, Component, str, str]] = []
        skipped: list[AppSkip] = []
        depth_of: dict[str, int] = {}
        queued = {start_pat}
        queue: deque[tuple[str, int]] = deque()

        def enqueue(pm: PageModel, depth: int) -> None:
            from_pat = url_pattern(pm.page.url)
            cands, sk = candidate_links(pm, origin, cc, from_pat)
            skipped.extend(sk)
            for cand in cands:
                pat = url_pattern(cand.url)
                edges.append((from_pat, cand.component, cand.url, pat))
                if pat in queued:
                    continue
                if depth + 1 > cc.max_depth:
                    skipped.append(AppSkip(url=cand.url, reason="max_depth", from_url_pattern=from_pat))
                    continue
                queued.add(pat)
                queue.append((cand.url, depth + 1))

        enqueue(start_pm, 0)
        while queue:
            link, depth = queue.popleft()
            link_pat = url_pattern(link)
            if len(visited) >= cc.max_pages:
                skipped.append(AppSkip(url=link, reason="max_pages"))
                continue
            self._tell({"event": "visiting", "url": link, "queued": len(queue), "pages": len(visited)})
            try:
                resp = await page.goto(link, wait_until="domcontentloaded")
                await self.stabilizer.wait(page)
            except Exception as exc:  # noqa: BLE001
                skipped.append(AppSkip(url=link, reason="load_failed"))
                log.warning("crawl_load_failed", url=link, error=str(exc)[:120])
                continue
            if resp is not None and resp.status >= 400:
                skipped.append(AppSkip(url=link, reason=f"http_{resp.status}"))
                continue
            if origin_of(page.url) != origin:
                skipped.append(AppSkip(url=link, reason="redirected_off_origin"))
                continue
            if await self.auth.needs_sign_in(page, host):
                skipped.append(AppSkip(url=link, reason="signed_out"))
                m.errors.append("crawl stopped: the session ended while following links")
                break
            final_pat = url_pattern(page.url)
            if final_pat in visited:
                alias[link_pat] = final_pat
                continue
            pm = await self.scan(page, state, run_id, store)
            if pm.page.fingerprint in fingerprints:
                alias[link_pat] = final_pat
                continue
            alias[link_pat] = final_pat
            fingerprints.add(pm.page.fingerprint)
            visited[final_pat] = pm
            add(pm)
            depth_of[m.pages[-1].file] = depth
            enqueue(pm, depth)

        seen_edges: set[tuple[str, str, str]] = set()
        for from_pat, comp, href, to_pat in edges:
            to = alias.get(to_pat, to_pat)
            key = (from_pat, comp.id, to)
            if to in visited and from_pat in visited and key not in seen_edges:
                seen_edges.add(key)
                am.edges.append(AppEdge(from_url_pattern=from_pat, from_component_id=comp.id,
                                        label=comp.accessible_name or comp.label or comp.text, href=href, to_url_pattern=to))
        for pe in m.pages:
            pm = pm_by_file[pe.file]
            am.pages.append(AppPage(url=pe.url, url_pattern=url_pattern(pe.url), state_id=pe.state_id, file=pe.file,
                                    fingerprint=pm.page.fingerprint, title=pm.page.title, depth=depth_of.get(pe.file, 0),
                                    components=pe.components))
        counts: dict[str, int] = {}
        for s in skipped:
            counts[s.reason] = counts.get(s.reason, 0) + 1
        am.skipped = skipped[:MAX_SKIPS_RECORDED]
        store.save_app_model(am)
        m.app_model = "app_model.json"
        m.crawl = {"visited": len(visited), "skipped": counts}
        log.info("crawl_finished", pages=len(visited), edges=len(am.edges), skipped=sum(counts.values()))

    async def _close_menu(self, page: Page, opener, probe) -> None:
        """Escape first; if the menu is still open, toggle the opener again."""
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(300)
        if probe is not None:
            try:
                if await build_locator(page.main_frame, probe.locators[0].args).is_visible():
                    await build_locator(page.main_frame, opener.locators[0].args).click(timeout=5000)
                    await page.wait_for_timeout(300)
            except Exception:
                pass

    async def _verify_logout(self, page: Page, logout: dict, pm: PageModel, menu_pm: PageModel | None, target_host: str) -> bool:
        try:
            comps = {c.id: c for c in pm.components + (menu_pm.components if menu_pm else [])}
            target = comps[logout["component_id"]]
            if logout.get("opener_id") and not await build_locator(page.main_frame, target.locators[0].args).is_visible():
                await build_locator(page.main_frame, comps[logout["opener_id"]].locators[0].args).click(timeout=5000)
                await self.stabilizer.wait(page)
            await build_locator(page.main_frame, target.locators[0].args).click(timeout=5000)
            await page.wait_for_timeout(500)
            await self.stabilizer.wait(page)
            ok = await self.auth.needs_sign_in(page, target_host) is not None
            log.info("logout_verified", ok=ok, landed=page.url.split("?")[0])
            return ok
        except Exception as exc:
            log.warning("logout_check_failed", error=str(exc)[:160])
            return False
