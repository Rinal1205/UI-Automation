"""Waits until a page is stable enough to scan.

Order: DOM content loaded -> network idle (best effort) -> no DOM mutations for a
quiet window -> no visible loaders. Every wait is bounded by max_wait_ms so a
page that never settles (polling, animations) is still scanned.
"""
from __future__ import annotations

import time

from playwright.async_api import Page

from uiauto.core.config import StabilityConfig
from uiauto.core.logging import get_logger

log = get_logger(__name__)

_QUIET_JS = """
([quietMs, maxMs]) => new Promise(resolve => {
  let timer = null; const start = performance.now();
  const done = (why) => { obs.disconnect(); clearTimeout(timer); clearTimeout(cap); resolve(why); };
  const obs = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(() => done('quiet'), quietMs); });
  obs.observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
  timer = setTimeout(() => done('quiet'), quietMs);
  const cap = setTimeout(() => done('max'), maxMs);
})
"""

_LOADERS_JS = """
(sels) => sels.some(s => { try { return [...document.querySelectorAll(s)].some(el => {
  const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
}); } catch (e) { return false; } })
"""


class PageStabilizer:
    def __init__(self, cfg: StabilityConfig):
        self.cfg = cfg

    async def wait(self, page: Page) -> dict:
        t0 = time.monotonic()
        report: dict = {}
        try:
            await page.wait_for_load_state("domcontentloaded")
        except Exception:
            pass
        try:
            await page.wait_for_load_state("networkidle", timeout=self.cfg.network_idle_timeout_ms)
            report["network_idle"] = True
        except Exception:
            report["network_idle"] = False  # long-polling / websockets: carry on
        remaining = max(500, self.cfg.max_wait_ms - int((time.monotonic() - t0) * 1000))
        try:
            report["dom"] = await page.evaluate(_QUIET_JS, [self.cfg.dom_quiet_ms, remaining])
        except Exception as exc:  # navigation during wait
            report["dom"] = f"error: {str(exc)[:80]}"
        deadline = t0 + self.cfg.max_wait_ms / 1000
        loaders = True
        while time.monotonic() < deadline:
            try:
                loaders = await page.evaluate(_LOADERS_JS, self.cfg.loader_selectors)
            except Exception:
                loaders = False
            if not loaders:
                break
            await page.wait_for_timeout(250)
        report["loaders_visible"] = loaders
        report["waited_ms"] = int((time.monotonic() - t0) * 1000)
        log.debug("page_stable", url=page.url, **report)
        return report
