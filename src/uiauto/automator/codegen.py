"""Generate readable pytest + Playwright tests from an approved TestSuite (spec P3-FR-01..08).

Output folder:
    conftest.py          fixture so `pytest <folder>` works for humans
    cases.json           what the runner needs to know about each test
    locators.json        page-object data: every component's description and ordered locators
    pages/<page>.py      one page object per page state, one attribute per component
    tests/test_<page>.py one async test per case
    fixtures/sample.*    tiny files used by upload steps

Generation is deterministic (same inputs, same files). Hand-written code between the
`# --- keep: begin ---` and `# --- keep: end ---` markers survives regeneration, and a file whose first
line is `# generated: false` is never overwritten.
"""
from __future__ import annotations

import hashlib
import json
import keyword
import re
from collections import defaultdict
from pathlib import Path

from uiauto.automator import scoring
from uiauto.core.models import PageModel
from uiauto.designer.models import Step, TestCase, TestSuite

TOOL = "0.1.0"
KEEP_BEGIN = "# --- keep: begin (hand-written code here survives regeneration) ---"
KEEP_END = "# --- keep: end ---"
SKIP_MARK = "# generated: false"

_PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cf00000301010018dd8db00000000049454e44ae426082")
_PDF = b"%PDF-1.1\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 72 72]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
FIXTURES = {"png": _PNG, "txt": b"sample file\n", "csv": b"name,value\nsample,1\n", "pdf": _PDF}


class GenerationError(Exception):
    pass


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "home"


def ident(label: str) -> str:
    s = slug(label)[:40]
    if s[0].isdigit():
        s = "c_" + s
    return s + "_" if keyword.iskeyword(s) else s


def class_name(page_key: str) -> str:
    return "".join(w.capitalize() for w in page_key.split("_")) + "Page"


def _write(path: Path, text: str, keep: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    kept = ""
    if path.is_file():
        old = path.read_text(encoding="utf-8")
        if old.startswith(SKIP_MARK):
            return
        if keep and KEEP_BEGIN in old and KEEP_END in old:
            kept = old.split(KEEP_BEGIN, 1)[1].split(KEEP_END, 1)[0]
    if keep:
        text += f"\n\n{KEEP_BEGIN}{kept or chr(10)}{KEEP_END}\n"
    path.write_text(text, encoding="utf-8")


def _step_code(s: Step, el: dict[str, str], page_var: str) -> str:
    t = el.get(s.target.component_id) if s.target else None
    ref = f"{page_var}.{t}" if t else None
    v = repr(s.data.value) if s.data and s.data.value is not None else None
    a = s.action
    if a == "goto":
        return f"await ui.goto({v})"
    if a in ("click", "hover", "check", "uncheck") and ref:
        return f"await {ref}.{a}()"
    if a == "fill" and ref and v is not None:
        return f"await {ref}.fill(ui.val({v}))"
    if a == "select" and ref and v is not None:
        return f"await {ref}.select({v})"
    if a == "press" and v is not None:
        return f"await {ref}.press({v})" if ref else f"await ui.press({v})"
    if a == "upload" and ref and v is not None:
        return f"await {ref}.upload(ui.val({v}))"
    if a == "wait_for" and ref:
        return f"await {ref}.expect_visible()"
    if a == "expect" and s.expect:
        k, ev, neg = s.expect.kind, s.expect.value, s.expect.negate
        if k == "url":
            return f"await ui.expect_url({ev!r}{', negate=True' if neg else ''})"
        if k == "title":
            return f"await ui.expect_title({ev!r})"
        if ref:
            if k in ("visible", "hidden", "enabled", "disabled"):
                return f"await {ref}.expect_{k}()"
            if k in ("text", "value"):
                return f"await {ref}.expect_{k}({ev!r}{', negate=True' if neg else ''})"
            if k == "state":
                return f"await {ref}.expect_state({ev!r})"
            if k == "count":
                return f"await {ref}.expect_count({int(ev or 0)})"
    raise GenerationError(f"step {s.n} ({a}) cannot be generated: {s.description}")


def generate(suite: TestSuite, page_models: list[PageModel], out: Path, *, include_pending: bool = False,
             priorities: set[str] | None = None, tags: set[str] | None = None, source_hash: str = "") -> dict:
    """Write the generated project. Returns {"cases": [...], "skipped": [{"case_id", "reason"}...]}."""
    pm_by_state = {}
    for pm in page_models:
        pm_by_state.setdefault((pm.page.url_pattern, pm.page.state_id), pm)

    wanted = {"approved"} | ({"pending"} if include_pending else set())
    skipped: list[dict] = []
    selected: list[TestCase] = []
    for c in suite.cases:
        if not c.enabled or c.review_status not in wanted:
            continue
        if priorities and c.priority not in priorities:
            continue
        if tags and not (tags & set(c.tags)):
            continue
        selected.append(c)

    locators: dict[str, dict] = {}
    pages: dict[str, dict[str, str]] = defaultdict(dict)        # page_key -> {component_id: attr}
    by_page: dict[str, list[tuple[TestCase, list[str]]]] = defaultdict(list)
    meta: list[dict] = []

    for c in selected:
        pm = pm_by_state.get((c.page_state.url_pattern, c.page_state.state_id))
        if pm is None:
            skipped.append({"case_id": c.id, "reason": f"no page model for {c.page_state.url_pattern} / {c.page_state.state_id}"})
            continue
        page_key = slug(f"{c.page_state.url_pattern}_{c.page_state.state_id}")
        comps = {x.id: x for x in pm.components}
        missing = [t for t in c.targets if t not in comps or comps[t].locator_status != "resolved"]
        if missing:
            skipped.append({"case_id": c.id, "reason": f"components not resolved in the page model: {missing}"})
            continue
        try:
            lines_probe = [_step_code(s, {t: "x" for t in c.targets}, "p") for s in c.steps]
        except GenerationError as e:
            skipped.append({"case_id": c.id, "reason": str(e)})
            continue
        del lines_probe
        by_id, ords = comps, scoring.ordinals_for(pm.components)
        pages.setdefault(page_key, {})       # a case with no target (page load, logout) still imports its page object
        for t in c.targets:
            comp = comps[t]
            locators[f"{page_key}::{t}"] = {
                "page_key": page_key, "url_pattern": pm.page.url_pattern, "frame_path": comp.frame_path,
                "descriptor": scoring.describe(comp, by_id, ords),
                "locators": [{"strategy": l.strategy, "args": l.args, "value": l.value} for l in comp.locators if l.unique],
            }
            pages[page_key].setdefault(t, "")
        by_page[page_key].append((c, c.targets))
        meta.append({
            "id": c.id, "title": c.title, "priority": c.priority, "tags": c.tags, "safety": c.safety, "origin": c.origin,
            "page_key": page_key, "module": f"test_{page_key}", "func": f"test_{c.id}",
            "authenticated": any(p.kind == "authenticated" for p in c.preconditions),
            "url": pm.page.url, "state_id": c.page_state.state_id, "captured_at": pm.page.captured_at.isoformat(),
        })

    # attribute names: from labels, de-duplicated in a stable order
    for page_key, comp_ids in pages.items():
        used: set[str] = {"ui"}                      # reserved: the page object's own attribute
        for cid in sorted(comp_ids):
            d = locators[f"{page_key}::{cid}"]["descriptor"]
            base = ident(d.get("label") or d.get("name") or d.get("placeholder") or d.get("text") or d["type"])
            name, n = base, 2
            while name in used:
                name, n = f"{base}_{n}", n + 1
            used.add(name)
            comp_ids[cid] = name

    header = (f"# generated by uiauto automator {TOOL} from suite {suite.suite_id} (source {source_hash[:12] or 'n/a'}).\n"
              f"# Regenerate rather than edit. Code between the keep markers is preserved.\n")
    for page_key, comp_ids in pages.items():
        cls = class_name(page_key)
        body = [header, "from uiauto.automator.runtime import Runtime\n\n",
                f"PAGE_KEY = {page_key!r}\n\n\nclass {cls}:\n    def __init__(self, ui: Runtime):\n        self.ui = ui\n"]
        for cid, attr in sorted(comp_ids.items(), key=lambda kv: kv[1]):
            nm = locators[f"{page_key}::{cid}"]["descriptor"]
            label = (nm.get("name") or nm.get("label") or nm.get("text") or cid)[:60]
            body.append(f"        self.{attr} = ui.element({page_key + '::' + cid!r})  # {nm['type']}: {label!r}\n")
        _write(out / "pages" / f"{page_key}.py", "".join(body))
    _write(out / "pages" / "__init__.py", "")

    for page_key, items in by_page.items():
        cls = class_name(page_key)
        lines = [header, f"from pages.{page_key} import {cls}\n\n"]
        for c, _ in items:
            el = pages[page_key]
            lines.append(f"\nasync def test_{c.id}(ui):\n")
            doc = c.title.replace('"""', "'''")
            lines.append(f'    """{doc}\n\n    Expected: {c.expected_result}\n    Case: {c.id} ({c.priority}, {c.type}, origin={c.origin})\n    """\n')
            lines.append(f"    page = {cls}(ui)\n")
            for s in c.steps:
                lines.append(f"    # {s.n}. {s.description}\n    {_step_code(s, el, 'page')}\n")
        _write(out / "tests" / f"test_{page_key}.py", "".join(lines), keep=True)

    _write(out / "locators.json", json.dumps(locators, indent=2, sort_keys=True))
    _write(out / "cases.json", json.dumps({"suite_id": suite.suite_id, "cases": meta}, indent=2))
    for ext, data in FIXTURES.items():
        p = out / "fixtures" / f"sample.{ext}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    _write(out / "conftest.py", CONFTEST)
    return {"cases": meta, "skipped": skipped}


CONFTEST = '''# generated: false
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
'''
