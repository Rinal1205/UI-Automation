"""Runtime used by generated tests: locating elements, healing, step logging (spec P3-FR-02..03, 20..25).

Locating an element, in order:
  1. the primary locator (given `locate_timeout_ms` to appear)
  2. Tier 1: stored fallback locators, in order
  3. Tier 2: re-scan the page with the Phase 1 explorer and re-match the component by similarity
Guard rails (P3-FR-23): never rematch for assertions on text/value/state; never when the page is not the
expected one; never across a type change or a change of meaning; never when two candidates are as good.
Every heal is recorded and the run continues with the healed locator, in memory only. Source files are
not modified (P3-FR-25).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Locator, Page, expect

from uiauto.automator import scoring
from uiauto.automator.config import AutomatorConfig
from uiauto.automator.models import Heal, StepResult
from uiauto.explorer.detection.builder import build_components
from uiauto.explorer.extraction.dom_snapshot import capture
from uiauto.explorer.locators.generator import build as build_locator
from uiauto.explorer.locators.generator import resolve_locators
from uiauto.explorer.navigation.stabilizer import PageStabilizer
from uiauto.explorer.session import url_pattern

NO_REMATCH = {"expect_text", "expect_value", "expect_state", "expect_count"}   # P3-FR-23: assertions are never healed


class LocatorError(AssertionError):
    """The element could not be found (or safely re-found). `code` says why."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ConfigError(Exception):
    """Something the test needs (a credential, a fixture file) is not available."""


@dataclass
class GeneratedData:
    root: Path
    comps: dict[str, dict] = field(default_factory=dict)       # "<page_key>::<component_id>" -> descriptor + locators
    rejected: list[dict] = field(default_factory=list)         # heals a human rejected: {component_key, new_value}

    @classmethod
    def load(cls, root: Path) -> "GeneratedData":
        d = cls(root)
        d.comps = json.loads((root / "locators.json").read_text(encoding="utf-8"))
        rej = root / "healing_rejected.json"
        if rej.is_file():
            d.rejected = json.loads(rej.read_text(encoding="utf-8"))
        return d


@dataclass
class StepLog:
    n: int
    action: str
    t0: float
    locator_used: str | None = None
    healed: bool = False
    status: str = "passed"
    duration_s: float = 0.0


class Runtime:
    def __init__(self, page: Page, data: GeneratedData, cfg: AutomatorConfig, case_id: str, evidence_dir: Path,
                 run_id: str = "", heal: bool | None = None, secrets: list[str] | None = None):
        self.page, self.data, self.cfg, self.case_id = page, data, cfg, case_id
        self.evidence_dir = evidence_dir
        self.run_id = run_id
        self.heal_enabled = cfg.heal.enabled if heal is None else heal
        self.secrets = [s for s in (secrets or []) if s and len(s) >= 4]
        self.steps: list[StepLog] = []
        self.heals: list[Heal] = []
        self.overrides: dict[str, list[dict]] = {}              # component_key -> locators in use after healing
        self.uploaded: set[str] = set()
        self._cur: StepLog | None = None
        self._stab = PageStabilizer(cfg.explorer.stability)
        page.set_default_timeout(cfg.action_timeout_ms)

    # ---- values and urls ---------------------------------------------------------------------------
    def scrub(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "***")
        return text

    def val(self, template: str) -> str:
        """Resolve {{run_id}}, {{creds.default.username|password}}, {{fixtures.sample.<ext>}}."""
        import os

        def sub(m: re.Match) -> str:
            key = m.group(1).strip()
            if key == "run_id":
                return re.sub(r"[^A-Za-z0-9]", "", self.run_id) or "run"
            if key == "creds.default.username":
                v = os.environ.get("UIAUTO_USERNAME")
            elif key == "creds.default.password":
                v = os.environ.get("UIAUTO_PASSWORD")
            elif key.startswith("fixtures.sample."):
                p = self.data.root / "fixtures" / ("sample." + key.rsplit(".", 1)[1])
                v = str(p) if p.is_file() else None
            else:
                raise ConfigError(f"unknown template {{{{{key}}}}}")
            if v is None:
                raise ConfigError(f"{{{{{key}}}}} is not available: set the matching environment variable or fixture")
            return v
        return re.sub(r"\{\{([^}]+)\}\}", sub, template)

    def url(self, u: str) -> str:
        base = self.cfg.base_url
        if not base:
            return u
        p = urlparse(u)
        return base.rstrip("/") + (p.path or "/") + (f"?{p.query}" if p.query else "") + (f"#{p.fragment}" if p.fragment else "")

    # ---- steps -------------------------------------------------------------------------------------------
    @asynccontextmanager
    async def step(self, action: str):
        s = StepLog(n=len(self.steps) + 1, action=action, t0=time.monotonic())
        self.steps.append(s)
        self._cur = s
        try:
            yield s
        except BaseException:
            s.status = "failed"
            raise
        finally:
            s.duration_s = round(time.monotonic() - s.t0, 3)

    def step_results(self) -> list[StepResult]:
        return [StepResult(n=s.n, action=s.action, status=s.status, duration_s=s.duration_s,  # type: ignore[arg-type]
                           locator_used=s.locator_used, healed=s.healed) for s in self.steps]

    # ---- page-level actions -------------------------------------------------------------------------------
    async def goto(self, url: str) -> None:
        async with self.step("goto"):
            await self.page.goto(self.url(url), wait_until="domcontentloaded")
            await self._stab.wait(self.page)

    async def press(self, key: str) -> None:
        async with self.step("press"):
            await self.page.keyboard.press(key)

    async def expect_url(self, value: str, negate: bool = False) -> None:
        async with self.step("expect_url"):
            target = self.url(value)
            if negate:
                await expect(self.page).not_to_have_url(target)
            else:
                await expect(self.page).to_have_url(target)

    async def expect_title(self, value: str) -> None:
        async with self.step("expect_title"):
            await expect(self.page).to_have_title(value)

    # ---- locating and healing ---------------------------------------------------------------------------------
    def _base(self, frame_path: list[str]):
        base: Any = self.page
        for sel in frame_path:
            base = base.frame_locator(sel)
        return base

    async def _count(self, loc: Locator) -> int:
        try:
            return await loc.count()
        except Exception:
            return 0

    async def resolve(self, key: str, action: str, missing_ok: bool = False) -> Locator | None:
        comp = self.data.comps.get(key)
        if comp is None:
            raise LocatorError("component_missing", f"component {key} is not in locators.json")
        cands = self.overrides.get(key) or comp["locators"]
        base = self._base(comp["frame_path"])
        deadline = time.monotonic() + (self.cfg.locate_timeout_ms / 1000 if not missing_ok else 0.5)
        while True:
            loc = build_locator(base, cands[0]["args"])
            if await self._count(loc) == 1:
                self._note(cands[0]["value"], False)
                return loc
            if time.monotonic() >= deadline:
                break
            await self.page.wait_for_timeout(150)
        if missing_ok:
            return None                                          # "should be hidden" and it is gone: that is fine
        if not self.heal_enabled:
            raise LocatorError("component_missing", f"{comp['descriptor'].get('name') or key}: locator matched no unique element")
        for c in cands[1:]:                                      # Tier 1
            loc = build_locator(base, c["args"])
            if await self._count(loc) == 1:
                await self._record(key, action, cands[0], c, "fallback", None, loc)
                self.overrides[key] = [c] + [x for x in cands if x is not c and x is not cands[0]]
                self._note(c["value"], True)
                return loc
        if action in NO_REMATCH:                                 # guard: never heal an assertion on text/value/state
            raise LocatorError("assertion_not_healed", f"{comp['descriptor'].get('name') or key}: not found, and assertions are never healed")
        return await self._rematch(key, action, comp, cands)     # Tier 2

    def _note(self, value: str, healed: bool) -> None:
        if self._cur:
            self._cur.locator_used, self._cur.healed = value, healed or self._cur.healed

    async def _rematch(self, key: str, action: str, comp: dict, cands: list[dict]) -> Locator:
        name = comp["descriptor"].get("name") or key
        if url_pattern(self.page.url) != comp["url_pattern"]:
            raise LocatorError("unexpected_page", f"{name}: expected a page matching {comp['url_pattern']}, got {url_pattern(self.page.url)}")
        ecfg = self.cfg.explorer
        snap = await capture(self.page, ecfg)
        comps = build_components(snap, ecfg)
        await resolve_locators(comps, snap, ecfg)
        by_id = {c.id: c for c in comps}
        ords = scoring.ordinals_for(comps)
        usable = [c for c in comps if c.locator_status == "resolved" and c.locators]
        rejected = {(r["component_key"], r["new_value"]) for r in self.data.rejected}
        usable = [c for c in usable if (key, c.locators[0].value) not in rejected]
        descs = [scoring.describe(c, by_id, ords) for c in usable]
        m = scoring.best_match(comp["descriptor"], descs, self.cfg.heal.min_score, self.cfg.heal.ambiguity_margin)
        if m.index is None:
            raise LocatorError(m.reason or "component_missing", f"{name}: could not be found again ({m.reason}, best score {m.score:.2f})")
        new = usable[m.index]
        new_loc = new.locators[0]
        loc = build_locator(self._base(comp["frame_path"]), new_loc.args)
        if await self._count(loc) != 1:
            raise LocatorError("component_missing", f"{name}: matched component's locator is not unique")
        entry = {"strategy": new_loc.strategy, "args": new_loc.args, "value": new_loc.value}
        await self._record(key, action, cands[0], entry, "rematch", m.score, loc, new_descriptor=descs[m.index])
        self.overrides[key] = [entry] + [{"strategy": l.strategy, "args": l.args, "value": l.value} for l in new.locators[1:]]
        self._note(entry["value"], True)
        return loc

    async def _record(self, key: str, action: str, old: dict, new: dict, method: str, score: float | None,
                      loc: Locator, new_descriptor: dict | None = None) -> None:
        ev: dict[str, Any] = {"action": action}
        try:
            ev["dom_snippet"] = self.scrub((await loc.evaluate("e => e.outerHTML"))[:400])
        except Exception:
            pass
        try:
            self.evidence_dir.mkdir(parents=True, exist_ok=True)
            p = self.evidence_dir / f"heal-{len(self.heals) + 1}.png"
            await loc.screenshot(path=str(p), timeout=2000)
            ev["screenshot"] = p.name
        except Exception:
            pass
        if new_descriptor is not None:
            ev["new_descriptor"] = new_descriptor
        hid = "h_" + hashlib.sha1(f"{self.case_id}|{key}|{new['value']}".encode()).hexdigest()[:8]
        self.heals.append(Heal(
            id=hid, case_id=self.case_id, step_n=self._cur.n if self._cur else None, component_key=key,
            component_id=key.split("::", 1)[-1],
            old={"strategy": old.get("strategy"), "value": old["value"], "args": old["args"]},
            new={"strategy": new.get("strategy"), "value": new["value"], "args": new["args"]},
            method=method, score=score, evidence=ev, status="applied_in_run"))  # type: ignore[arg-type]

    def element(self, key: str) -> "Element":
        return Element(self, key)


class Element:
    """One component on a page. Generated page objects hold these."""

    def __init__(self, rt: Runtime, key: str):
        self.rt, self.key = rt, key

    async def _loc(self, action: str, missing_ok: bool = False) -> Locator | None:
        return await self.rt.resolve(self.key, action, missing_ok)

    async def click(self) -> None:
        async with self.rt.step("click"):
            await (await self._loc("click")).click()

    async def hover(self) -> None:
        async with self.rt.step("hover"):
            await (await self._loc("hover")).hover()

    async def fill(self, value: str) -> None:
        async with self.rt.step("fill"):
            await (await self._loc("fill")).fill(value)

    async def select(self, value: str) -> None:
        async with self.rt.step("select"):
            await (await self._loc("select")).select_option(value)

    async def check(self) -> None:
        async with self.rt.step("check"):
            await (await self._loc("check")).check()

    async def uncheck(self) -> None:
        async with self.rt.step("uncheck"):
            await (await self._loc("uncheck")).uncheck()

    async def press(self, key: str) -> None:
        async with self.rt.step("press"):
            await (await self._loc("press")).press(key)

    async def upload(self, path: str) -> None:
        async with self.rt.step("upload"):
            loc = await self._loc("upload")
            tag = await loc.evaluate("e => e.tagName.toLowerCase() + ':' + (e.type || '')")
            if tag == "input:file":
                await loc.set_input_files(path)
            else:                                                # a button or label that opens the file chooser
                async with self.rt.page.expect_file_chooser() as fc:
                    await loc.click()
                await (await fc.value).set_files(path)
            self.rt.uploaded.add(self.key)

    # ---- assertions (web-first: they wait and retry) ---------------------------------------------------------
    async def expect_visible(self) -> None:
        async with self.rt.step("expect_visible"):
            await expect(await self._loc("expect_visible")).to_be_visible()

    async def expect_hidden(self) -> None:
        async with self.rt.step("expect_hidden"):
            loc = await self._loc("expect_hidden", missing_ok=True)
            if loc is not None:
                await expect(loc).to_be_hidden()

    async def expect_enabled(self) -> None:
        async with self.rt.step("expect_enabled"):
            await expect(await self._loc("expect_enabled")).to_be_enabled()

    async def expect_disabled(self) -> None:
        async with self.rt.step("expect_disabled"):
            await expect(await self._loc("expect_disabled")).to_be_disabled()

    async def expect_text(self, value: str, negate: bool = False) -> None:
        async with self.rt.step("expect_text"):
            e = expect(await self._loc("expect_text"))
            await (e.not_to_have_text(value) if negate else e.to_have_text(value))

    async def expect_value(self, value: str, negate: bool = False) -> None:
        async with self.rt.step("expect_value"):
            e = expect(await self._loc("expect_value"))
            await (e.not_to_have_value(value) if negate else e.to_have_value(value))

    async def expect_count(self, n: int) -> None:
        async with self.rt.step("expect_count"):
            loc = await self._loc("expect_count")
            rows = loc.locator("tbody tr")
            target = rows if await rows.count() else loc.locator("tr")
            await expect(target).to_have_count(int(n))

    async def expect_state(self, state: str) -> None:
        async with self.rt.step("expect_state"):
            loc = await self._loc("expect_state")
            if state in ("checked", "unchecked"):
                await expect(loc).to_be_checked(checked=(state == "checked"))
                return
            if state == "has_file" and self.key in self.rt.uploaded:
                return
            js = _STATE_JS.get(state)
            if js is None:
                raise AssertionError(f"unknown state {state!r}")
            positive_state = state in ("invalid", "expanded", "selected", "has_file")   # what the JS test detects
            deadline = time.monotonic() + 2.0
            while True:
                detected = bool(await loc.evaluate(js))
                ok = detected if positive_state else not detected
                if ok or time.monotonic() > deadline:
                    break
                await self.rt.page.wait_for_timeout(100)
            if not ok:
                raise AssertionError(f"expected state '{state}' but the element is not {state}")


# JS returns True when the element is in the *positive* state of the pair (invalid / expanded / selected / has_file)
_STATE_JS = {
    "invalid": "e => (e.checkValidity ? !e.checkValidity() : false) || e.getAttribute('aria-invalid') === 'true'",
    "valid": "e => (e.checkValidity ? !e.checkValidity() : false) || e.getAttribute('aria-invalid') === 'true'",
    "expanded": "e => e.getAttribute('aria-expanded') === 'true' || (e.tagName === 'DETAILS' && e.open) || (e.tagName === 'SUMMARY' && e.parentElement.open)",
    "collapsed": "e => e.getAttribute('aria-expanded') === 'true' || (e.tagName === 'DETAILS' && e.open) || (e.tagName === 'SUMMARY' && e.parentElement.open)",
    "selected": "e => e.getAttribute('aria-selected') === 'true' || !!e.selected",
    "has_file": "e => !!(e.files && e.files.length)",
}
