"""JSON file storage. Layout:

output/<app>/<run_id>/manifest.json
output/<app>/<run_id>/pages/<page>__<state>.json
output/<app>/<run_id>/screenshots/<page>__<state>.png   (records only; never analysed)

Later phases can swap this for a database behind the same three methods.
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

from uiauto.core.models import AppModel, PageModel, RunManifest


def slug(text: str, max_len: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return (s or "root")[:max_len]


def app_slug(url: str) -> str:
    u = urlparse(url)
    return slug(u.netloc.replace(":", "-"))


def page_slug(url: str) -> str:
    u = urlparse(url)
    return slug(u.path.strip("/") or "home")


class JsonStore:
    def __init__(self, root: str | Path, target_url: str, run_id: str):
        self.dir = Path(root) / app_slug(target_url) / run_id
        (self.dir / "pages").mkdir(parents=True, exist_ok=True)
        (self.dir / "screenshots").mkdir(parents=True, exist_ok=True)

    def screenshot_path(self, url: str, state: str) -> Path:
        return self.dir / "screenshots" / f"{page_slug(url)}__{slug(state)}.png"

    def save_page(self, pm: PageModel) -> str:
        rel = Path("pages") / f"{page_slug(pm.page.url)}__{slug(pm.page.state_id)}.json"
        (self.dir / rel).write_text(pm.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
        return rel.as_posix()

    def save_app_model(self, am: AppModel) -> Path:
        p = self.dir / "app_model.json"
        p.write_text(am.model_dump_json(indent=2), encoding="utf-8")
        return p

    def save_manifest(self, m: RunManifest) -> Path:
        p = self.dir / "manifest.json"
        p.write_text(m.model_dump_json(indent=2), encoding="utf-8")
        return p
