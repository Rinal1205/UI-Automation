"""Show a locator on the real page.

POST /api/runs/{host}/{run_id}/highlight opens the page in a visible Chrome window, finds the element with the
saved locator, scrolls to it and draws a glowing frame around it. The window stays open so the person can press
F12 and inspect the element themselves. Nothing on the site is clicked, typed or submitted.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from uiauto.browser.auth import SessionStore, origin_of
from uiauto.browser.manager import BrowserManager
from uiauto.core.config import ExplorerConfig
from uiauto.core.logging import get_logger
from uiauto.explorer.locators.generator import build
from uiauto.explorer.navigation.stabilizer import PageStabilizer

log = get_logger(__name__)
_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")
MAX_OPEN = 3                  # windows left open at once
OPEN_FOR_S = 30 * 60          # an unattended window closes itself after this long
MAX_MATCHES = 10
HEADLESS = False              # tests set this to True; a person wants to see the window

# runs inside the page. Draws one frame per matching element; returns how many were drawn and how many are visible.
_DRAW_JS = """
(els, text) => {
  let shown = 0, visible = 0;
  for (const el of els.slice(0, __MAX__)) {
    const d = el.ownerDocument, w = d.defaultView;
    if (!d.getElementById('uiauto-hl-style')) {
      const s = d.createElement('style'); s.id = 'uiauto-hl-style';
      s.textContent = '@keyframes uiautoHl{0%,100%{box-shadow:0 0 0 3px rgba(255,45,135,.30),0 0 14px rgba(255,45,135,.55)}50%{box-shadow:0 0 0 9px rgba(255,45,135,.18),0 0 30px rgba(255,45,135,.85)}}';
      (d.head || d.documentElement).appendChild(s);
    }
    if (shown === 0) el.scrollIntoView({block: 'center', inline: 'center'});
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) visible++;
    const box = d.createElement('div');
    box.setAttribute('data-uiauto-highlight', '1');
    box.style.cssText = 'position:absolute;z-index:2147483647;pointer-events:none;box-sizing:border-box;border:3px solid #FF2D87;border-radius:6px;animation:uiautoHl 1.2s ease-in-out infinite;' +
      'left:' + (r.left + w.scrollX - 4) + 'px;top:' + (r.top + w.scrollY - 4) + 'px;width:' + (r.width + 8) + 'px;height:' + (r.height + 8) + 'px';
    const tag = d.createElement('div');
    tag.textContent = text;
    tag.style.cssText = 'position:absolute;left:-3px;bottom:100%;margin-bottom:6px;max-width:560px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;' +
      'background:#FF2D87;color:#fff;font:600 12px/1.4 system-ui,sans-serif;padding:3px 9px;border-radius:6px';
    if (r.top + w.scrollY < 40) { tag.style.bottom = 'auto'; tag.style.top = '100%'; tag.style.margin = '6px 0 0'; }
    box.appendChild(tag);
    d.body.appendChild(box);
    shown++;
  }
  return {shown, visible, total: els.length};
}
""".replace("__MAX__", str(MAX_MATCHES))


class HighlightRequest(BaseModel):
    file: str = Field(..., max_length=300)
    component_id: str = Field(..., max_length=100)
    locator: int = Field(default=0, ge=0, le=20)


async def _show(cfg: ExplorerConfig, url: str, frame_path: list[str], args: dict, label: str,
                report: dict, ready: threading.Event) -> None:
    try:
        async with BrowserManager(cfg.browser, headless=HEADLESS) as bm:
            saved = SessionStore(cfg.auth.sessions_dir).session_for(origin_of(url))
            ctx = await bm.new_context(saved[1] if saved else None)
            page = await ctx.new_page()
            await page.goto(url, wait_until="domcontentloaded")
            await PageStabilizer(cfg.stability).wait(page)
            scope = page
            for sel in frame_path:
                scope = scope.frame_locator(sel)
            loc = build(scope, args)
            try:
                await loc.first.wait_for(state="attached", timeout=8000)
            except Exception:
                pass
            res = await loc.evaluate_all(_DRAW_JS, label)
            report.update(ok=True, **res, landed=page.url)
            ready.set()
            try:
                await page.wait_for_event("close", timeout=OPEN_FOR_S * 1000)
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001 - tell the person why nothing opened
        log.warning("highlight_failed", error=str(exc)[:200])
        report.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
    finally:
        ready.set()


def make_router(out: Path, cfg_factory) -> APIRouter:
    router = APIRouter()
    slots = threading.BoundedSemaphore(MAX_OPEN)

    def _load(host: str, run_id: str, file: str) -> dict:
        if not (_SAFE.match(host) and _SAFE.match(run_id)):
            raise HTTPException(400, "Bad run reference")
        d = (out / host / run_id).resolve()
        p = (d / file).resolve()
        if out not in d.parents or d / "pages" not in p.parents or p.suffix != ".json" or not p.is_file():
            raise HTTPException(404, "Page not found")
        return json.loads(p.read_text(encoding="utf-8"))

    @router.post("/api/runs/{host}/{run_id}/highlight")
    def highlight(host: str, run_id: str, req: HighlightRequest, x_requested_with: str | None = Header(default=None)):
        if not x_requested_with:
            raise HTTPException(403, "Missing X-Requested-With header")
        pm = _load(host, run_id, req.file)
        comp = next((c for c in pm["components"] if c["id"] == req.component_id), None)
        if comp is None:
            raise HTTPException(404, "Component not found")
        locs = comp.get("locators") or []
        if req.locator >= len(locs):
            raise HTTPException(409, "This component has no verified locator to show")
        lc = locs[req.locator]
        url = pm["page"]["url"]
        if not re.match(r"^https?://", url):
            raise HTTPException(409, "The page address is not http or https")
        if not slots.acquire(blocking=False):
            raise HTTPException(429, f"{MAX_OPEN} highlight windows are already open. Close one first.")
        report: dict = {}
        ready = threading.Event()

        def worker() -> None:
            try:
                asyncio.run(_show(cfg_factory(), url, comp.get("frame_path") or [], lc["args"], lc["value"], report, ready))
            finally:
                slots.release()

        threading.Thread(target=worker, daemon=True, name="uiauto-highlight").start()
        if not ready.wait(60):
            return {"ok": False, "error": "The page took too long to open."}
        if not report.get("ok"):
            return {"ok": False, "error": report.get("error", "Chrome could not be opened.")}
        shown, visible = report.get("shown", 0), report.get("visible", 0)
        if shown == 0:
            msg = "The page opened, but this locator found nothing on it now. The page may have changed, or it needs a sign-in."
        elif visible == 0:
            msg = "Found, but it is hidden until something is opened (a menu or a tab), so there is nothing to see yet."
        else:
            msg = f"Highlighted in the Chrome window{'' if shown == 1 else f' ({shown} matches)'}. Press F12 there to inspect it."
        return {"ok": shown > 0 and visible > 0, "found": shown, "visible": visible, "message": msg, "landed": report.get("landed")}

    return router
