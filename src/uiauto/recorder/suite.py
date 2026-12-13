"""Recorded flows as a normal TestSuite, and the Python + Playwright files generated from it.

`test_suite.json` is the single source of truth, so the Review cases screen can approve, edit and run
recorded cases exactly like designed ones. The Playwright locators live beside it in
`recorded_locators.json` (the suite itself never contains locators). `test_<id>.py` is generated from both:
edit a value in Review cases and the next run, or the next time you open the file, uses it.
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

from uiauto.designer.models import Expect, PageState, Step, StepData, TargetRef, TestCase, TestSuite
from uiauto.recorder import gherkin, stepmeta
from uiauto.recorder.checks import Check
from uiauto.recorder.steps import ENV_PLACEHOLDER, ParsedStep, is_safe_locator
from uiauto.web import files

SUITE_ID = "recorded"
SUITE_FILE = "test_suite.json"
LOC_FILE = "recorded_locators.json"
LOCK = threading.RLock()          # one writer at a time for the suite file (recorder and review screen share it)
_METHODS = {"click", "dblclick", "fill", "press", "select_option", "check", "uncheck", "hover"}
_ID = re.compile(r"^[a-z0-9_]{1,60}$")


def load(folder: Path) -> TestSuite:
    p = folder / SUITE_FILE
    if p.is_file():
        return TestSuite.model_validate_json(p.read_text(encoding="utf-8"))
    return TestSuite(suite_id=SUITE_ID)


def load_locs(folder: Path) -> dict:
    p = folder / LOC_FILE
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _unique_id(suite: TestSuite, base: str) -> str:
    ids = {c.id for c in suite.cases}
    if base not in ids:
        return base
    i = 2
    while f"{base}_{i}" in ids:
        i += 1
    return f"{base}_{i}"


def title_of(name: str) -> str:
    return re.sub(r"[_\s]+", " ", name).strip().capitalize()


def add_case(folder: Path, name: str, url: str, steps: list[ParsedStep], checks: list[Check], trace: list | None = None) -> str:
    """Add a recorded flow to the suite. Returns the case id. `trace` is what the replay saw per step (page and screenshot)."""
    with LOCK:
        folder.mkdir(parents=True, exist_ok=True)
        suite = load(folder)
        locs = load_locs(folder)
        cid = _unique_id(suite, name)
        out: list[Step] = []
        cl: dict[str, dict] = {}
        by_after: dict[int, list[Check]] = {}
        for c in checks:
            by_after.setdefault(c.after, []).append(c)

        def push(desc: str, has_target: bool, **kw) -> int:
            n = len(out) + 1
            out.append(Step(n=n, description=desc, target=TargetRef(component_id=f"{cid}:s{n}") if has_target else None, **kw))
            return n

        step_n: dict[int, int] = {}
        for i, s in enumerate(steps):
            n = push(s.description, bool(s.loc), action=s.action,
                     data=StepData(value=s.value) if s.value is not None else None)
            step_n[i] = n
            if s.loc:
                cl[str(n)] = {"loc": s.loc, "method": s.method, "extra": s.extra}
            for c in by_after.get(i, []):
                tgt_loc = steps[c.locator_of].loc if c.locator_of is not None else None
                cn = push(c.text, bool(tgt_loc), action="expect", data=StepData(value=c.value),
                          expect=Expect(kind=c.kind, value=c.value))
                if tgt_loc:
                    cl[str(cn)] = {"loc": tgt_loc}
        u = urlsplit(url)
        n_checks = sum(1 for s in out if s.action == "expect")
        case = TestCase(
            id=cid, title=title_of(name), description=f"Recorded from {url}", type="e2e", priority="P1", origin="human",
            review_status="approved", tags=["recorded"], steps=out,
            page_state=PageState(url=url, url_pattern=u.path or "/", state_id="recorded"),
            expected_result=f"All {n_checks} check(s) hold after the {len(out) - n_checks} recorded step(s).")
        suite.cases.append(case)
        suite.coverage_summary.cases_total = len(suite.cases)
        locs[cid] = cl
        files.write_atomic(folder / LOC_FILE, json.dumps(locs, indent=2))
        files.write_atomic(folder / SUITE_FILE, suite.model_dump_json(indent=2, exclude_none=True))
        write_case_file(folder, case, cl)
        meta, shots = {}, {}
        cur = (url, "")                                              # the page a step happens on: from the replay, else the last address opened
        for i, s in enumerate(steps):
            t = trace[i] if trace and i < len(trace) else None
            if s.action == "goto":
                cur = (s.value or cur[0], "")
            elif t and str(t.get("url", "")).startswith("http"):
                cur = (t["url"], t.get("title", ""))
            ph = gherkin.page_phrase(*cur) if s.action != "goto" else ""
            if ph:
                meta[str(step_n[i])] = {"page": ph}
            if t and t.get("shot"):
                shots[str(step_n[i])] = t["shot"]
        if meta or shots:
            stepmeta.save_case(folder, cid, meta, shots)
        return cid


def remove_case(folder: Path, cid: str) -> None:
    with LOCK:
        suite = load(folder)
        suite.cases = [c for c in suite.cases if c.id != cid]
        suite.coverage_summary.cases_total = len(suite.cases)
        locs = load_locs(folder)
        locs.pop(cid, None)
        files.write_atomic(folder / LOC_FILE, json.dumps(locs, indent=2))
        files.write_atomic(folder / SUITE_FILE, suite.model_dump_json(indent=2, exclude_none=True))
        (folder / f"test_{cid}.py").unlink(missing_ok=True)
        stepmeta.drop(folder, cid)


# ---------------------------------------------------------------------------------------------------------------
def _loc(locs: dict, n: int) -> str:
    e = locs.get(str(n))
    if not e or not is_safe_locator(e["loc"]):
        raise ValueError(f"step {n} has no valid locator")
    return e["loc"]


def _value(v: str | None) -> str:
    """A Python expression for a step value. {{ENV:NAME}} reads an environment variable."""
    m = ENV_PLACEHOLDER.match(v or "")
    return f'os.environ["{m.group(1)}"]' if m else repr(v or "")


def _text(s: object) -> str:
    """Text for a docstring or a comment: one line, no control characters, nothing that could end a docstring."""
    t = "".join(ch for ch in " ".join(str(s if s is not None else "").split()) if ch.isprintable())
    return t.replace('"""', "'''").replace("\\", "/")


def _origin(url: str | None) -> str:
    u = urlsplit(url or "")
    return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else ""


def render_case(case: TestCase, locs: dict, *, portable: bool = False) -> str:
    """The pytest-playwright test for one case. Raises ValueError when a locator is missing or unsafe.

    `portable` reads the address from the BASE_URL environment variable (the recorded address is the default), so the
    same file runs against any environment."""
    uses_env = any(ENV_PLACEHOLDER.match((s.data.value if s.data else "") or "") for s in case.steps)
    origin = next((_origin(s.data.value) for s in case.steps if s.action == "goto" and s.data and s.data.value), "") if portable else ""

    def addr(v: str | None) -> str:
        if origin and (v or "").startswith(origin):
            rest = (v or "")[len(origin):]
            return f"BASE_URL + {rest!r}" if rest else "BASE_URL"
        return repr(v)

    lines = [f'"""{_text(case.title)}', "", f"{_text(case.description)}",
             "Standalone pytest + Playwright test. It uses the standard `page` fixture of pytest-playwright,",
             "so it runs in any Playwright (Python) project:",
             "    pip install pytest-playwright && playwright install",
             f"    pytest test_{case.id}.py --headed",
             *(["    BASE_URL=https://staging.example.com pytest ...   changes the address it runs against"] if portable else []),
             *(["Set the password first:  UIAUTO_PASSWORD=<your password>  (it is never stored in this file)."] if uses_env else []),
             '"""', "import os", "import re", "",
             "from playwright.sync_api import Page, expect", "",
             *([f'BASE_URL = os.environ.get("BASE_URL", {origin!r}).rstrip("/")', ""] if origin else []),
             "", f"def test_{case.id}(page: Page) -> None:"]
    k = 0
    for s in case.steps:
        v = s.data.value if s.data else None
        if s.action == "expect":
            label = f"    # Check: {_text(s.description)}"
        else:
            k += 1
            label = f"    # Step {k}: {_text(s.description)}"
        lines.append(label)
        if s.action == "goto":
            lines.append(f"    page.goto({addr(v)})")
        elif s.action == "expect":
            kind = s.expect.kind if s.expect else ""
            if kind == "url":
                lines.append(f'    expect(page).to_have_url(re.compile("^" + re.escape({addr(v)})))')
            elif kind == "title":
                lines.append(f"    expect(page).to_have_title(re.compile(re.escape({v!r})))")
            elif kind == "text":
                lines.append(f'    expect(page.locator("body")).to_contain_text({v!r}, ignore_case=True)')
            elif kind == "value":
                lines.append(f"    expect({_loc(locs, s.n)}).to_have_value({v!r})")
            elif kind == "state":
                lines.append(f"    expect({_loc(locs, s.n)}).{'to_be_checked' if v == 'checked' else 'not_to_be_checked'}()")
            else:
                raise ValueError(f"step {s.n}: unsupported check '{kind}'")
        else:
            e = locs.get(str(s.n), {})
            loc = _loc(locs, s.n)
            m = e.get("method") or {"select": "select_option"}.get(s.action, s.action)
            if m not in _METHODS:
                raise ValueError(f"step {s.n}: unsupported method {m}")
            extra = e.get("extra", "")
            if m in ("fill", "press", "select_option"):
                args = _value(v) + (", " + extra if extra else "")
            else:
                args = extra
            lines.append(f"    {loc}.{m}({args})")
    return "\n".join(lines) + "\n"


def write_case_file(folder: Path, case: TestCase, locs: dict) -> Path:
    p = folder / f"test_{case.id}.py"
    files.write_atomic(p, render_case(case, locs))
    ini = folder / "pytest.ini"
    if not ini.exists():
        ini.write_text("[pytest]\naddopts = -p no:cacheprovider\n", encoding="utf-8")
    return p


def write_all(folder: Path) -> list[Path]:
    suite, locs = load(folder), load_locs(folder)
    return [write_case_file(folder, c, locs.get(c.id, {})) for c in suite.cases]


def valid_id(cid: str) -> bool:
    return bool(_ID.match(cid))
