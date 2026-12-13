"""What is remembered about each step of a recorded test, beside the test itself.

  step_meta.json                 {case id: {step number: {"page": "the homepage", "shot": "steps/<case>/s2.jpg"}}}
  steps/<case id>/s<n>.jpg       a screenshot of the page with the step's element framed, taken while the flow was replayed

Kept apart from test_suite.json, which stays the one source of truth for what the test does. Losing these files loses
only the screenshots and the page names; the test and its Gherkin sentences still work.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from uiauto.web import files

META_FILE = "step_meta.json"
SHOTS_DIR = "steps"
MAX_SHOT_BYTES = 600_000          # a screenshot larger than this is not kept


def _load(folder: Path) -> dict:
    p = folder / META_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}


def get(folder: Path, cid: str) -> dict:
    return _load(folder).get(cid, {})


def save_case(folder: Path, cid: str, meta: dict[str, dict], shots: dict[str, bytes]) -> None:
    """Keep the page names and screenshots of one case. `shots` maps step number -> JPEG bytes."""
    d = folder / SHOTS_DIR / cid
    out = {k: dict(v) for k, v in meta.items()}
    for n, data in shots.items():
        if not data or len(data) > MAX_SHOT_BYTES:
            continue
        d.mkdir(parents=True, exist_ok=True)
        (d / f"s{n}.jpg").write_bytes(data)
        out.setdefault(n, {})["shot"] = f"{SHOTS_DIR}/{cid}/s{n}.jpg"
    allm = _load(folder)
    allm[cid] = out
    files.write_atomic(folder / META_FILE, json.dumps(allm, indent=1))


def drop(folder: Path, cid: str) -> None:
    allm = _load(folder)
    if cid in allm:
        allm.pop(cid)
        files.write_atomic(folder / META_FILE, json.dumps(allm, indent=1))
    shutil.rmtree(folder / SHOTS_DIR / cid, ignore_errors=True)


def copy(src: Path, dst: Path, cid: str, new_id: str) -> None:
    """Copy a case's page names and screenshots into another folder (under a new id if it needs one)."""
    meta = get(src, cid)
    shots: dict[str, bytes] = {}
    for n, m in meta.items():
        sp = src / m["shot"] if m.get("shot") else None
        if sp is not None and sp.is_file():
            shots[n] = sp.read_bytes()
    if meta:
        save_case(dst, new_id, {n: {k: v for k, v in m.items() if k != "shot"} for n, m in meta.items()}, shots)


def shot_file(folder: Path, cid: str, n: str) -> Path | None:
    """The screenshot file of a step, only when it really is inside the case's own screenshot folder."""
    m = get(folder, cid).get(str(n))
    if not m or not m.get("shot"):
        return None
    p = (folder / m["shot"]).resolve()
    base = (folder / SHOTS_DIR / cid).resolve()
    return p if base in p.parents and p.suffix == ".jpg" and p.is_file() else None
