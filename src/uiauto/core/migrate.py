"""Convert run ids written before the local-time change (a UTC stamp) to local-time ids.

    uiauto migrate-run-ids [folder] [--dry-run]

What it touches, for every run it can find a start time for:
  * Explorer runs     output/<site>/<run id>/   (folder name, manifest.json and page files)
  * Reports           <project>/reports/<run id>/ and reports/trends.json
  * Results           <project>/results/ files and results/evidence/<run id>/
  * History databases the run_id column of runs, results and heals

The new id comes from the run's stored `started_at` (an exact UTC instant), never from the old id, so running this
twice changes nothing the second time. A history database is copied to `<name>.before-local-ids` first.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from uiauto.core.runid import RUN_ID_RE, local_run_id

SKIP = {".venv", "venv", "node_modules", "__pycache__", ".git", "site-packages"}
TEXT = {".json", ".html", ".md", ".xml", ".svg"}
TABLES = ("runs", "results", "heals")


def _dirs(root: Path):
    for p in sorted(root.iterdir()):
        if p.is_dir() and p.name not in SKIP:
            yield p
            yield from _dirs(p)


def _local(started: str | None) -> str | None:
    if not started:
        return None
    try:
        d = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
    except ValueError:
        return None
    return local_run_id(d if d.tzinfo else d.replace(tzinfo=timezone.utc))


def _read_json(p: Path) -> dict:
    try:
        v = json.loads(p.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _db_map(db: Path) -> dict[str, str]:
    """old run id -> new run id, from the start times stored in a history database."""
    out: dict[str, str] = {}
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        return out
    try:
        for rid, started in con.execute("SELECT run_id, started_at FROM runs"):
            new = _local(started)
            if new and new != rid and RUN_ID_RE.match(rid):
                out.setdefault(rid, new)
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return out


def _db_apply(db: Path, mp: dict[str, str]) -> None:
    backup = db.with_name(db.name + ".before-local-ids")
    if not backup.exists():
        shutil.copy2(db, backup)
    con = sqlite3.connect(db)
    try:
        with con:
            for t in TABLES:      # two steps so a new id that equals another run's old id cannot collide
                for old, new in mp.items():
                    con.execute(f"UPDATE {t} SET run_id=? WHERE run_id=?", ("~" + new, old))
                con.execute(f"UPDATE {t} SET run_id=substr(run_id, 2) WHERE run_id LIKE '~%'")
    finally:
        con.close()


def _retext(folder: Path, mp: dict[str, str]) -> None:
    if not folder.is_dir() or not mp:
        return
    pat = re.compile("|".join(re.escape(k) for k in mp))
    for f in folder.rglob("*"):
        if f.is_file() and f.suffix in TEXT:
            try:
                t = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            n = pat.sub(lambda m: mp[m.group(0)], t)
            if n != t:
                f.write_text(n, encoding="utf-8", newline="")


def _rename(parent: Path, mp: dict[str, str]) -> list[tuple[str, str]]:
    """Rename the folders in `parent` named by the keys of mp. Skips one whose new name is taken by something else."""
    todo = [(o, n) for o, n in mp.items() if (parent / o).is_dir()]
    moving = {o for o, _ in todo}
    todo = [(o, n) for o, n in todo if not (parent / n).exists() or n in moving]
    for o, _ in todo:
        (parent / o).rename(parent / (o + ".migrating"))
    for o, n in todo:
        (parent / (o + ".migrating")).rename(parent / n)
    return todo


def migrate(root: str | Path, dry_run: bool = False) -> list[dict]:
    """Returns one entry per change: {kind, where, old, new}. With dry_run nothing is written."""
    root = Path(root).resolve()
    log: list[dict] = []
    seen_db: set[Path] = set()

    def note(kind: str, where: Path, old: str, new: str) -> None:
        log.append({"kind": kind, "where": where.relative_to(root).as_posix() or ".", "old": old, "new": new})

    # Explorer runs: <site>/<run id>/manifest.json
    explorer: dict[Path, dict[str, str]] = {}
    for d in _dirs(root):
        if RUN_ID_RE.match(d.name) and (d / "manifest.json").is_file():
            new = _local(_read_json(d / "manifest.json").get("started_at"))
            if new and new != d.name:
                explorer.setdefault(d.parent, {})[d.name] = new
    for parent, mp in explorer.items():
        for old, new in mp.items():
            if not dry_run:
                _retext(parent / old, {old: new})
            note("explorer run", parent, old, new)
        if not dry_run:
            _rename(parent, mp)

    # Test projects: anything with a reports/ folder
    for p in [root, *list(_dirs(root))]:     # snapshot: folders are renamed below
        if not (p / "reports").is_dir():
            continue
        dbs = [c for c in (p / "history.sqlite", p / "history" / "history.sqlite", root / "history" / "history.sqlite", root / "history.sqlite") if c.is_file()]
        mp: dict[str, str] = {}
        for db in dbs:
            for k, v in _db_map(db).items():
                mp.setdefault(k, v)
        rr = _read_json(p / "results" / "run_result.json")
        rid, new = rr.get("run_id"), _local(rr.get("started_at"))
        if rid and new and new != rid and RUN_ID_RE.match(rid):
            mp.setdefault(rid, new)
        present = {k: v for k, v in mp.items() if (p / "reports" / k).is_dir() or (p / "results" / "evidence" / k).is_dir() or k == rid}
        for old, new in present.items():
            note("report run", p, old, new)
        if not dry_run and present:
            _retext(p / "reports", present)
            _retext(p / "results", present)
            _rename(p / "reports", present)
            if (p / "results" / "evidence").is_dir():
                _rename(p / "results" / "evidence", present)
        for db in dbs:
            if db in seen_db:
                continue
            seen_db.add(db)
            dmp = _db_map(db)
            for old, new in dmp.items():
                note("history row", db.parent, old, new)
            if not dry_run and dmp:
                _db_apply(db, dmp)

    if log and not dry_run:
        f = root / "run-id-migration.json"
        prev = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else []
        f.write_text(json.dumps(prev + log, indent=2), encoding="utf-8")
    return log
