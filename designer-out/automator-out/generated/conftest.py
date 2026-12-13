# generated: false
"""Lets you run the generated tests with plain `pytest generated/` (the automator runner does not need this).
Set UIAUTO_BASE_URL to point the tests at another environment."""
import os
from pathlib import Path

import pytest_asyncio
from playwright.async_api import async_playwright

from uiauto.automator.config import AutomatorConfig
from uiauto.automator.runtime import GeneratedData, Runtime

ROOT = Path(__file__).parent


@pytest_asyncio.fixture
async def ui(request, tmp_path):
    cfg = AutomatorConfig(base_url=os.environ.get("UIAUTO_BASE_URL") or None)
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome")
        ctx = await browser.new_context()
        page = await ctx.new_page()
        yield Runtime(page, GeneratedData.load(ROOT), cfg, request.node.name, tmp_path / "evidence",
                      secrets=[os.environ.get("UIAUTO_PASSWORD", "")])
        await browser.close()
