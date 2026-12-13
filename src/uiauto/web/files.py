"""Finding and safely resolving the project files the web screens read and write.

Everything is confined to the work directory. A path from a browser is a *relative* path that must
resolve inside it and name one of a fixed set of files. Nothing else can be read or written.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from fastapi import HTTPException

SKIP_DIRS = {".venv", "venv", "node_modules", ".git", "site-packages", "__pycache__", ".sessions", ".ai_cache", ".pytest_cache"}
MAX_DEPTH = 5


def find_files(root: Path, filename: str, max_depth: int = MAX_DEPTH) -> list[Path]:
    """All files called `filename` under root, to a limited depth, skipping tool and dependency folders."""
    found: list[Path] = []
    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).parts) - base_depth
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") and depth < max_depth]
        if filename in filenames:
            found.append(Path(dirpath) / filename)
    return found


def resolve(root: Path, rel: str, filename: str | None = None) -> Path:
    """Turn a browser-supplied relative path into a real file inside `root`, or raise 400/404."""
    if not rel or "\x00" in rel or len(rel) > 400:
        raise HTTPException(400, "Bad path")
    p = (root / rel).resolve()
    if root != p and root not in p.parents:
        raise HTTPException(400, "Path is outside the work folder")
    if filename and p.name != filename:
        raise HTTPException(400, f"Not a {filename} file")
    if not p.is_file():
        raise HTTPException(404, "File not found")
    return p


def rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def etag(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
