"""Choosing which links a crawl may follow (spec P1-FR-60, 61).

Pure functions: no browser. The crawl is read-only. It only follows plain links, using GET, and it
never follows a link that could log out or change data (by its text, its address, or the logout hint).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlparse

from uiauto.core.config import CrawlConfig
from uiauto.core.models import AppSkip, Component, ComponentType as T, PageModel

MAX_SKIPS_RECORDED = 300


@dataclass
class Candidate:
    component: Component
    url: str                      # absolute, without fragment


def _words(text: str) -> str:
    return " " + " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split()) + " "


def is_destructive(comp: Component, url: str, cfg: CrawlConfig) -> bool:
    if comp.role_hint == "logout":
        return True
    hay = _words(" ".join(filter(None, [comp.accessible_name, comp.label, comp.text, comp.attributes.get("title"), urlparse(url).path])))
    return any(_words(w) in hay for w in cfg.deny_words)


def _matches(patterns: list[str], target: str) -> bool:
    return any(re.search(p, target) for p in patterns)


def candidate_links(pm: PageModel, origin: str, cfg: CrawlConfig, from_pattern: str) -> tuple[list[Candidate], list[AppSkip]]:
    """Links on `pm` that a crawl may follow, in page order, and why the others were left out."""
    out: list[Candidate] = []
    skipped: list[AppSkip] = []
    seen: set[str] = set()
    for c in pm.components:
        if c.type != T.LINK:
            continue
        href = c.properties.get("href")
        if not href or c.properties.get("in_page"):
            continue                                              # same-page anchors and javascript: links are not navigation
        absolute, _frag = urldefrag(urljoin(pm.page.url, href))
        p = urlparse(absolute)

        def skip(reason: str) -> None:
            skipped.append(AppSkip(url=absolute, reason=reason, from_url_pattern=from_pattern))

        if p.scheme not in ("http", "https"):
            skip("not_http")
        elif f"{p.scheme}://{p.netloc}" != origin:
            skip("external")
        elif is_destructive(c, absolute, cfg):
            skip("destructive")
        elif any(p.path.lower().endswith(ext) for ext in cfg.skip_extensions):
            skip("file_download")
        elif cfg.deny and _matches(cfg.deny, p.path + (f"?{p.query}" if p.query else "")):
            skip("denied")
        elif cfg.allow and not _matches(cfg.allow, p.path + (f"?{p.query}" if p.query else "")):
            skip("not_allowed")
        elif absolute not in seen:
            seen.add(absolute)
            out.append(Candidate(c, absolute))
    return out, skipped
