"""Named test suites.

A suite is a folder `suites/<slug>/` with the name and the website it belongs to (`suite.json`), and everything the
recorder keeps for it: its test cases (`test_suite.json`), their locators, the generated test files, and every run
(`results/`, `reports/`, `history.sqlite`). Cases and runs of one suite never mix with another's.

A suite belongs to one website (scheme, host and port; `www.` is ignored). A test can only be recorded into a suite
for the website it was made for. The folder `recorded_tests/` from before suites existed is still read as the
"unsorted" suite, and can be sorted into suites by website.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from uiauto.designer.models import TestSuite
from uiauto.recorder import stepmeta
from uiauto.recorder import suite as suite_mod
from uiauto.web import files

SUITES_DIR = "suites"
META_FILE = "suite.json"
LEGACY_DIR = "recorded_tests"
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")
MAX_NAME = 80


class SuiteError(ValueError):
    """A problem the person can fix: shown to them as is."""


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50].strip("-")


def site_of(url: str | None) -> str:
    """The website a URL belongs to: 'https://shop.example.com' (no www., default ports dropped). '' when it is not http(s)."""
    u = urlsplit((url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        return ""
    host = u.hostname.lower().removeprefix("www.")
    port = f":{u.port}" if u.port and u.port not in (80, 443) else ""
    return f"{u.scheme}://{host}{port}"


def root(work: Path) -> Path:
    return work / SUITES_DIR


def legacy(work: Path) -> Path:
    return work / LEGACY_DIR


def folder_for(work: Path, slug: str | None) -> Path:
    """The folder of a suite. An empty slug is the unsorted `recorded_tests` folder."""
    if not slug:
        return legacy(work)
    if not SLUG.match(slug):
        raise SuiteError("Bad suite name")
    d = (root(work) / slug).resolve()
    if root(work).resolve() not in d.parents or not (d / META_FILE).is_file():
        raise LookupError("Suite not found")
    return d


def meta_of(folder: Path) -> dict | None:
    p = folder / META_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
    except (OSError, ValueError):
        return None


def create(work: Path, name: str, url: str) -> dict:
    name = " ".join((name or "").split())
    if not name:
        raise SuiteError("Give the suite a name.")
    if len(name) > MAX_NAME:
        raise SuiteError(f"The name can be at most {MAX_NAME} characters.")
    site = site_of(url)
    if not site:
        raise SuiteError("Give the website this suite is for, starting with http:// or https://")
    base = slugify(name)
    if not base:
        raise SuiteError("The name needs at least one letter or number.")
    for m in (meta_of(d) for d in root(work).glob("*") if d.is_dir()):
        if m and m["name"].lower() == name.lower():
            raise SuiteError(f"A suite called “{m['name']}” already exists.")
    slug, i = base, 2
    while (root(work) / slug).exists():
        slug = f"{base[:46]}-{i}"
        i += 1
    d = root(work) / slug
    with suite_mod.LOCK:
        d.mkdir(parents=True)
        meta = {"name": name, "slug": slug, "url": url.strip(), "site": site, "created_at": datetime.now(timezone.utc).isoformat()}
        files.write_atomic(d / META_FILE, json.dumps(meta, indent=2))
        files.write_atomic(d / suite_mod.SUITE_FILE, TestSuite(suite_id=slug).model_dump_json(indent=2, exclude_none=True))
    return meta


def _counts(folder: Path) -> dict:
    n = 0
    p = folder / suite_mod.SUITE_FILE
    if p.is_file():
        try:
            n = len(suite_mod.load(folder).cases)
        except ValueError:
            pass
    reports = sorted((folder / "reports").glob("*/summary.json"), reverse=True) if (folder / "reports").is_dir() else []
    last = None
    if reports:
        try:
            s = json.loads(reports[0].read_text(encoding="utf-8"))
            t = s.get("totals", {})
            last = {"run_id": reports[0].parent.name, "failed": t.get("failed", 0) + t.get("error", 0), "total": t.get("total", 0)}
        except (OSError, ValueError):
            pass
    return {"cases": n, "runs": len(reports), "last_run": last}


def listing(work: Path) -> list[dict]:
    out = []
    if root(work).is_dir():
        for d in sorted(root(work).iterdir()):
            m = meta_of(d) if d.is_dir() else None
            if m:
                out.append({**m, **_counts(d), "folder": d.relative_to(work).as_posix()})
    out.sort(key=lambda s: s["name"].lower())
    return out


def unsorted(work: Path) -> dict | None:
    """The folder from before suites, when it still holds tests or runs."""
    d = legacy(work)
    c = _counts(d) if d.is_dir() else {"cases": 0, "runs": 0}
    if not c["cases"] and not c["runs"]:
        return None
    return {"slug": "", "name": "Unsorted (recorded before suites)", "url": "", "site": "", **c, "folder": LEGACY_DIR, "unsorted": True}


def delete(work: Path, slug: str) -> None:
    d = folder_for(work, slug)
    if not slug:
        raise SuiteError("The unsorted folder cannot be deleted here.")
    with suite_mod.LOCK:
        shutil.rmtree(d)


def _rename_targets(case, old: str, new: str) -> None:
    for s in case.steps:
        if s.target and s.target.component_id.startswith(old + ":"):
            s.target.component_id = new + s.target.component_id[len(old):]


def move_case(src: Path, dst: Path, cid: str) -> str:
    """Move one recorded case, with its locators and test file, from one suite folder to another. Returns its id there.
    Run history stays with the suite it was run in."""
    if src.resolve() == dst.resolve():
        raise SuiteError("That test is already in this suite.")
    with suite_mod.LOCK:
        s_suite, s_locs = suite_mod.load(src), suite_mod.load_locs(src)
        case = next((c for c in s_suite.cases if c.id == cid), None)
        if case is None:
            raise LookupError("Test not found")
        d_suite, d_locs = suite_mod.load(dst), suite_mod.load_locs(dst)
        new_id = suite_mod._unique_id(d_suite, cid)
        moved = case.model_copy(deep=True)
        if new_id != cid:
            moved.id = new_id
            _rename_targets(moved, cid, new_id)
        d_suite.cases.append(moved)
        d_suite.coverage_summary.cases_total = len(d_suite.cases)
        d_locs[new_id] = s_locs.get(cid, {})
        dst.mkdir(parents=True, exist_ok=True)
        files.write_atomic(dst / suite_mod.LOC_FILE, json.dumps(d_locs, indent=2))
        files.write_atomic(dst / suite_mod.SUITE_FILE, d_suite.model_dump_json(indent=2, exclude_none=True))
        suite_mod.write_case_file(dst, moved, d_locs[new_id])
        stepmeta.copy(src, dst, cid, new_id)
        suite_mod.remove_case(src, cid)
    return new_id


def sort_unsorted(work: Path) -> list[dict]:
    """Give each website in the unsorted folder its own suite (created if needed) and move its tests there."""
    src = legacy(work)
    if not src.is_dir():
        return []
    moved: dict[str, list[str]] = {}
    for c in list(suite_mod.load(src).cases):
        url = next((s.data.value for s in c.steps if s.action == "goto" and s.data and s.data.value), None) or c.page_state.url
        site = site_of(url)
        if not site:
            continue
        existing = next((m for m in listing(work) if m["site"] == site), None)
        if existing is None:
            host = urlsplit(site).hostname or "site"
            meta = create(work, _free_name(work, host.removeprefix("www.")), url)
        else:
            meta = existing
        move_case(src, folder_for(work, meta["slug"]), c.id)
        moved.setdefault(meta["slug"], []).append(c.id)
    by_slug = {m["slug"]: m for m in listing(work)}
    return [{"slug": s, "name": by_slug[s]["name"], "moved": ids} for s, ids in moved.items()]


def _free_name(work: Path, base: str) -> str:
    names = {m["name"].lower() for m in listing(work)}
    n, i = base, 2
    while n.lower() in names:
        n = f"{base} {i}"
        i += 1
    return n
