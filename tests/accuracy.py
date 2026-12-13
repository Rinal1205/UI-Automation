"""Accuracy measurement against fixture pages annotated with data-expect="<type>".

recall    = expected components found with the right type / expected components
precision = detected components that are expected (right type) / detected components
locators  = detected components with at least one verified unique locator / detected
"""
from __future__ import annotations

from dataclasses import dataclass, field

from playwright.async_api import Page

from uiauto.core.config import ExplorerConfig
from uiauto.explorer.detection.builder import build_components
from uiauto.explorer.extraction.dom_snapshot import capture
from uiauto.explorer.locators.generator import resolve_locators

_EXPECTED_JS = """
() => { const out = []; const walk = root => {
  root.querySelectorAll('[data-expect]').forEach(el => out.push({
    expect: el.getAttribute('data-expect'),
    idx: window.__uiauto && window.__uiauto.map.has(el) ? window.__uiauto.map.get(el) : null,
    html: el.outerHTML.slice(0, 90) }));
  root.querySelectorAll('*').forEach(e => e.shadowRoot && walk(e.shadowRoot)); };
  walk(document); return out; }
"""
_ELS_JS = "() => window.__uiauto.els.map(e => ({expect: e.getAttribute('data-expect'), html: e.outerHTML.slice(0, 90)}))"


@dataclass
class Score:
    expected: int = 0
    found_right: int = 0
    detected: int = 0
    detected_right: int = 0
    resolved: int = 0
    misses: list[str] = field(default_factory=list)
    wrong_type: list[str] = field(default_factory=list)
    false_pos: list[str] = field(default_factory=list)

    @property
    def recall(self):
        return self.found_right / self.expected if self.expected else 1.0

    @property
    def precision(self):
        return self.detected_right / self.detected if self.detected else 1.0

    @property
    def locator_rate(self):
        return self.resolved / self.detected if self.detected else 1.0

    @property
    def accuracy(self):
        """F1 of recall and precision - the single number checked against the 95% bar."""
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def report(self) -> str:
        lines = [f"expected={self.expected} detected={self.detected} recall={self.recall:.1%} "
                 f"precision={self.precision:.1%} accuracy(F1)={self.accuracy:.1%} locators={self.locator_rate:.1%}"]
        lines += [f"  MISS   {m}" for m in self.misses]
        lines += [f"  TYPE   {m}" for m in self.wrong_type]
        lines += [f"  EXTRA  {m}" for m in self.false_pos]
        return "\n".join(lines)


async def measure(page: Page, cfg: ExplorerConfig) -> tuple[Score, list]:
    snap = await capture(page, cfg)
    comps = build_components(snap, cfg)
    await resolve_locators(comps, snap, cfg)
    by_ref = {c.dom_ref: c for c in comps}
    s = Score()
    for f in snap.frames:
        expected = await f.frame.evaluate(_EXPECTED_JS)
        els = await f.frame.evaluate(_ELS_JS)
        for e in expected:
            if e["expect"] == "ignore":
                continue
            s.expected += 1
            c = by_ref.get(f"{f.index}:{e['idx']}") if e["idx"] is not None else None
            if c is None:
                s.misses.append(f"{e['expect']:<12} {e['html']}")
            elif c.type.value != e["expect"]:
                s.wrong_type.append(f"{e['expect']:<12} got {c.type.value:<12} {e['html']}")
            else:
                s.found_right += 1
        for c in comps:
            fi, idx = map(int, c.dom_ref.split(":"))
            if fi != f.index:
                continue
            s.detected += 1
            s.resolved += c.locator_status == "resolved"
            exp = els[idx]["expect"]
            if exp == "ignore" or exp == c.type.value:
                s.detected_right += 1
            elif exp is None:
                s.false_pos.append(f"{c.type.value:<12} {els[idx]['html']}")
    return s, comps
