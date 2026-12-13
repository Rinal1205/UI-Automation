"""Browser lifecycle: Google Chrome via Playwright, with a fallback to bundled Chromium."""
from __future__ import annotations

from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from uiauto.core.config import BrowserConfig
from uiauto.core.logging import get_logger

log = get_logger(__name__)


class BrowserManager:
    def __init__(self, cfg: BrowserConfig, headless: bool | None = None):
        self.cfg = cfg
        self.headless = cfg.headless if headless is None else headless
        self._pw: Playwright | None = None
        self.browser: Browser | None = None

    async def __aenter__(self) -> "BrowserManager":
        self._pw = await async_playwright().start()
        try:
            self.browser = await self._pw.chromium.launch(channel=self.cfg.channel or None, headless=self.headless)
        except Exception as exc:  # Chrome not installed -> bundled Chromium
            log.warning("chrome_channel_unavailable_fallback_chromium", channel=self.cfg.channel, error=str(exc)[:200])
            self.browser = await self._pw.chromium.launch(headless=self.headless)
        log.info("browser_started", version=self.browser.version, headless=self.headless)
        return self

    async def __aexit__(self, *exc) -> None:
        if self.browser:
            await self.browser.close()
        if self._pw:
            await self._pw.stop()

    @property
    def version(self) -> str:
        return f"{self.cfg.channel or 'chromium'} {self.browser.version if self.browser else ''}".strip()

    async def new_context(self, storage_state: Path | None = None) -> BrowserContext:
        assert self.browser
        ctx = await self.browser.new_context(
            viewport={"width": self.cfg.viewport_width, "height": self.cfg.viewport_height},
            storage_state=str(storage_state) if storage_state and storage_state.exists() else None,
            ignore_https_errors=True,
        )
        ctx.set_default_navigation_timeout(self.cfg.navigation_timeout_ms)
        ctx.set_default_timeout(10_000)
        return ctx
