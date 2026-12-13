"""Raw facts from the page: DOM nodes (all frames, open shadow roots) + accessibility tree."""
from __future__ import annotations

from dataclasses import dataclass, field
from importlib import resources
from typing import Any

from playwright.async_api import Frame, Page

from uiauto.core.config import ExplorerConfig
from uiauto.core.logging import get_logger

log = get_logger(__name__)

_WALKER_JS = resources.files("uiauto.explorer.extraction").joinpath("js/walker.js").read_text(encoding="utf-8")

ARIA_ROLES = {
    "button", "link", "checkbox", "radio", "switch", "textbox", "searchbox", "combobox", "listbox",
    "option", "menuitem", "menuitemcheckbox", "menuitemradio", "tab", "slider", "spinbutton",
    "treeitem", "dialog", "alertdialog", "form", "search", "table", "grid", "treegrid", "navigation",
    "menu", "menubar", "tablist", "tabpanel", "radiogroup", "heading",
}


@dataclass
class FrameSnapshot:
    index: int
    frame: Frame
    url: str
    path: list[str]                 # iframe selectors from the top document to this frame
    nodes: list[dict[str, Any]]


@dataclass
class PageSnapshot:
    url: str
    title: str
    viewport: dict[str, int]
    frames: list[FrameSnapshot] = field(default_factory=list)
    ax_joined: int = 0

    def all_nodes(self):
        for f in self.frames:
            for n in f.nodes:
                yield f, n


def _iframe_selector(meta: dict) -> str:
    for key, attr in (("name", "name"), ("id", "id"), ("title", "title")):
        if meta.get(key):
            return f'iframe[{attr}="{meta[key]}"]'
    if meta.get("src"):
        return f'iframe[src="{meta["src"]}"]'
    return meta["css"]


async def _frame_path(frame: Frame) -> list[str]:
    path: list[str] = []
    cur = frame
    while cur.parent_frame is not None:
        try:
            el = await cur.frame_element()
            meta = await el.evaluate(
                "f => ({name: f.getAttribute('name'), id: f.id || null, title: f.getAttribute('title'), src: f.getAttribute('src'), css: f.tagName.toLowerCase()})"
            )
            path.insert(0, _iframe_selector(meta))
        except Exception:
            path.insert(0, "iframe")
        cur = cur.parent_frame
    return path


async def _ax_join(page: Page, snap: PageSnapshot) -> None:
    """Overwrite JS-computed role/name with the browser's accessibility tree (main frame, Chromium)."""
    main = next((f for f in snap.frames if f.frame == page.main_frame), None)
    if not main or not main.nodes:
        return
    try:
        cdp = await page.context.new_cdp_session(page)
    except Exception:
        return  # not Chromium
    try:
        ax = await cdp.send("Accessibility.getFullAXTree")
        by_backend: dict[int, dict] = {}
        for n in ax.get("nodes", []):
            b = n.get("backendDOMNodeId")
            if b is not None and not n.get("ignored"):
                by_backend[b] = n
        arr = await cdp.send("Runtime.evaluate", {"expression": "window.__uiauto.els", "returnByValue": False})
        obj_id = arr["result"].get("objectId")
        props = await cdp.send("Runtime.getProperties", {"objectId": obj_id, "ownProperties": True})
        objs = {int(p["name"]): p["value"]["objectId"] for p in props["result"] if p["name"].isdigit() and "objectId" in p.get("value", {})}
        nodes_by_idx = {n["idx"]: n for n in main.nodes}
        joined = 0
        for idx, oid in objs.items():
            node = nodes_by_idx.get(idx)
            if node is None:
                continue
            try:
                d = await cdp.send("DOM.describeNode", {"objectId": oid})
            except Exception:
                continue
            axn = by_backend.get(d["node"]["backendNodeId"])
            if not axn:
                continue
            role = (axn.get("role") or {}).get("value")
            name = (axn.get("name") or {}).get("value")
            node["ax_role"] = role if role in ARIA_ROLES else None
            if isinstance(name, str) and name.strip():
                node["ax_name"] = " ".join(name.split())[:120]
            for prop in axn.get("properties", []):
                if prop["name"] in ("checked", "expanded", "disabled", "required", "selected", "focusable"):
                    node.setdefault("ax_props", {})[prop["name"]] = prop["value"].get("value")
            joined += 1
        snap.ax_joined = joined
    except Exception as exc:
        log.warning("ax_tree_unavailable", error=str(exc)[:200])
    finally:
        try:
            await cdp.detach()
        except Exception:
            pass


async def capture(page: Page, cfg: ExplorerConfig) -> PageSnapshot:
    opts_base = {"maxText": cfg.detection.max_text_length, "testIdAttrs": cfg.detection.test_id_attributes}
    top = await page.main_frame.evaluate(_WALKER_JS, {**opts_base, "frameIndex": 0})
    snap = PageSnapshot(url=top["url"], title=top["title"], viewport=top["viewport"])
    snap.frames.append(FrameSnapshot(0, page.main_frame, top["url"], [], top["nodes"]))
    fi = 0
    for frame in page.frames:
        if frame == page.main_frame or frame.is_detached():
            continue
        fi += 1
        try:
            res = await frame.evaluate(_WALKER_JS, {**opts_base, "frameIndex": fi})
        except Exception as exc:
            log.warning("frame_skipped", url=frame.url, error=str(exc)[:120])
            continue
        if not res["nodes"]:
            continue
        # Hidden iframes: mark their nodes invisible. Visible ones: move each box into page coordinates, so it can be
        # drawn on the page screenshot (a node's own box is measured from the top-left of its iframe).
        try:
            fel = await frame.frame_element()
            if not await fel.is_visible():
                for n in res["nodes"]:
                    n["visible"] = False
            else:
                box = await fel.bounding_box()           # position on the page as seen now, nested frames included
                if box:
                    sx, sy = await page.main_frame.evaluate("[scrollX, scrollY]")
                    # where the frame's own page starts: past its border and padding
                    ix, iy = await fel.evaluate("e => { const s = getComputedStyle(e); return [e.clientLeft + parseFloat(s.paddingLeft || 0), e.clientTop + parseFloat(s.paddingTop || 0)]; }")
                    for n in res["nodes"]:
                        b = n.get("bbox")
                        if b:
                            b["x"] = round(b["x"] + box["x"] + sx + ix)
                            b["y"] = round(b["y"] + box["y"] + sy + iy)
        except Exception:
            pass
        snap.frames.append(FrameSnapshot(fi, frame, res["url"], await _frame_path(frame), res["nodes"]))
    await _ax_join(page, snap)
    log.info("snapshot_captured", frames=len(snap.frames), nodes=sum(len(f.nodes) for f in snap.frames), ax_joined=snap.ax_joined)
    return snap
