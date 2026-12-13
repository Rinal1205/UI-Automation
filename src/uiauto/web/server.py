"""Local web app for the Explorer: start runs from a browser and browse the Page Models.

    explorer web            # http://127.0.0.1:8000

Runs execute in a worker thread with their own event loop (Playwright needs a Proactor loop on
Windows). Passwords are held in memory for the run only: never stored, logged or returned.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from uiauto.browser.auth import Credentials
from uiauto.core.config import load_config
from uiauto.recorder import suites as suites_mod
from uiauto.storage.json_store import app_slug

STATIC = Path(__file__).parent / "static"
_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


class RunRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    headed: bool = False
    verify_logout: bool = False
    screenshots: bool = True
    max_pages: int = Field(default=1, ge=1, le=300)  # >1 follows links (read-only) to explore more pages
    max_depth: int = Field(default=5, ge=1, le=12)   # link hops from the page you gave
    stay_under: bool = False                         # only follow links whose path starts with the given page's folder
    suite: str = Field(default="", max_length=60)    # the named test suite this exploration belongs to (optional)


def scope_pattern(url: str) -> str:
    """A regex on a link's path that keeps a crawl inside the folder of the given page.
    https://site/shop/ -> /shop ;  https://site/docs/index.html -> /docs ;  https://site/ -> everything."""
    from urllib.parse import urlparse
    path = urlparse(url).path or "/"
    if path.rsplit("/", 1)[-1].find(".") >= 0:
        path = path.rsplit("/", 1)[0]                 # a file name: its folder is the scope
    path = path.rstrip("/")
    return rf"^{re.escape(path)}(/|$|\?)" if path else ""


def create_app(output_dir: str | Path = "output", config_path: str | Path | None = None,
               workdir: str | Path = ".") -> FastAPI:
    out = Path(output_dir).resolve()
    work = Path(workdir).resolve()          # the review and results screens read and write only inside this folder
    app = FastAPI(title="AI UI Automation Explorer", docs_url="/api/docs", redoc_url=None)
    jobs: dict[str, dict[str, Any]] = {}
    lock = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=2)  # at most two browsers at once

    # ---- running -------------------------------------------------------------------------------
    def _execute(job_id: str, req: RunRequest) -> None:
        from uiauto.explorer.session import ExplorationSession

        try:
            overrides: dict = {"output_dir": str(out)}
            if req.verify_logout:
                overrides["auth"] = {"verify_logout": True}
            if req.max_pages > 1:
                crawl: dict = {"max_pages": req.max_pages, "max_depth": req.max_depth}
                if req.stay_under and scope_pattern(req.url):
                    crawl["allow"] = [scope_pattern(req.url)]
                overrides["crawl"] = crawl
            cfg = load_config(Path(config_path) if config_path else None, **overrides)
            creds = Credentials(req.username or None, req.password or None)
            session = ExplorationSession(cfg, headless=not req.headed, credentials=creds,
                                         screenshots=req.screenshots)

            def progress(ev: dict) -> None:
                with lock:
                    j = jobs[job_id]
                    if ev["event"] == "page":
                        j["pages"].append({k: ev[k] for k in ("url", "title", "components")})
                        j["current"] = None
                    else:
                        j["current"] = ev["url"]
                        j["queued"] = ev.get("queued", 0)
            session.on_progress = progress
            manifest = asyncio.run(session.run(req.url))
            if req.suite:                      # remember which suite this exploration belongs to (shown in the history)
                try:
                    (out / app_slug(req.url) / manifest.run_id / "suite.txt").write_text(req.suite, encoding="utf-8")
                except OSError:
                    pass
            with lock:
                jobs[job_id].update(status=manifest.status, host=app_slug(req.url), run_id=manifest.run_id,
                                    errors=manifest.errors)
        except Exception as e:  # noqa: BLE001 - surface any failure to the UI
            with lock:
                jobs[job_id].update(status="failed", errors=[f"{type(e).__name__}: {e}"])
        finally:
            with lock:
                jobs[job_id]["finished_at"] = datetime.now(timezone.utc).isoformat()

    @app.post("/api/runs", status_code=202)
    def start_run(req: RunRequest):
        if not re.match(r"^https?://", req.url):
            raise HTTPException(400, "URL must start with http:// or https://")
        if req.suite:                          # a suite is for one website
            try:
                meta = suites_mod.meta_of(suites_mod.folder_for(work, req.suite))
            except LookupError as e:
                raise HTTPException(404, str(e))
            except suites_mod.SuiteError as e:
                raise HTTPException(400, str(e))
            if meta and suites_mod.site_of(req.url) != meta["site"]:
                raise HTTPException(400, f"The suite “{meta['name']}” is for {meta['site']}. Explore a page of that site, or pick another suite.")
        job_id = uuid.uuid4().hex[:10]
        with lock:
            jobs[job_id] = {"job_id": job_id, "url": req.url, "status": "running", "errors": [],
                            "started_at": datetime.now(timezone.utc).isoformat(),
                            "host": None, "run_id": None, "finished_at": None,
                            "pages": [], "current": None, "queued": 0, "max_pages": req.max_pages}
        pool.submit(_execute, job_id, req)
        return {"job_id": job_id}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        with lock:
            if job_id not in jobs:
                raise HTTPException(404, "Unknown job")
            j = dict(jobs[job_id])
            j["pages"] = list(j.get("pages", []))           # a copy: the run keeps adding to the list
            return j

    # ---- browsing saved runs -------------------------------------------------------------------
    def _run_dir(host: str, run_id: str) -> Path:
        if not (_SAFE.match(host) and _SAFE.match(run_id)):
            raise HTTPException(400, "Bad run reference")
        d = (out / host / run_id).resolve()
        if out not in d.parents or not (d / "manifest.json").is_file():
            raise HTTPException(404, "Run not found")
        return d

    @app.get("/api/runs")
    def list_runs():
        runs = []
        for mf in out.glob("*/*/manifest.json"):
            try:
                m = json.loads(mf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            try:
                suite = (mf.parent / "suite.txt").read_text(encoding="utf-8").strip()
            except OSError:
                suite = ""
            runs.append({
                "suite": suite,
                "host": mf.parent.parent.name, "run_id": mf.parent.name, "target_url": m.get("target_url"),
                "status": m.get("status"), "started_at": m.get("started_at"), "duration_s": m.get("duration_s"),
                "auth_status": (m.get("auth") or {}).get("status"),
                "pages": [{"state_id": p["state_id"], "components": p["components"]} for p in m.get("pages", [])],
            })
        runs.sort(key=lambda r: r["started_at"] or "", reverse=True)
        return runs

    @app.get("/api/runs/{host}/{run_id}")
    def get_run(host: str, run_id: str):
        return json.loads((_run_dir(host, run_id) / "manifest.json").read_text(encoding="utf-8"))

    @app.get("/api/runs/{host}/{run_id}/page")
    def get_page(host: str, run_id: str, file: str):
        d = _run_dir(host, run_id)
        p = (d / file).resolve()
        if d / "pages" not in p.parents or p.suffix != ".json" or not p.is_file():
            raise HTTPException(404, "Page not found")
        return json.loads(p.read_text(encoding="utf-8"))

    @app.get("/api/runs/{host}/{run_id}/screenshot")
    def get_screenshot(host: str, run_id: str, file: str):
        d = _run_dir(host, run_id)
        p = (d / file).resolve()
        if d / "screenshots" not in p.parents or p.suffix != ".png" or not p.is_file():
            raise HTTPException(404, "Screenshot not found")
        return FileResponse(p, media_type="image/png")

    # ---- deleting history ----------------------------------------------------------------------
    def _delete_run(d: Path) -> None:
        """Remove one saved run (its folder under output/<host>/). Only folders that hold a manifest are touched."""
        shutil.rmtree(d)
        try:
            d.parent.rmdir()                 # the host folder too, once its last run is gone (fails harmlessly if not empty)
        except OSError:
            pass

    @app.delete("/api/runs/{host}/{run_id}")
    def delete_run(host: str, run_id: str, x_requested_with: str | None = Header(default=None)):
        if not x_requested_with:
            raise HTTPException(403, "Missing X-Requested-With header")
        _delete_run(_run_dir(host, run_id))
        return {"deleted": 1}

    @app.delete("/api/runs")
    def delete_all_runs(confirm: str = "", x_requested_with: str | None = Header(default=None)):
        if not x_requested_with:
            raise HTTPException(403, "Missing X-Requested-With header")
        if confirm != "all":                 # a mistyped address must never empty the history
            raise HTTPException(400, "Deleting every run needs ?confirm=all")
        n = 0
        for mf in list(out.glob("*/*/manifest.json")):
            if out in mf.parent.resolve().parents:
                _delete_run(mf.parent.resolve())
                n += 1
        return {"deleted": n}

    # ---- review and results screens ---------------------------------------------------------------
    from uiauto.web.results_api import make_router as results_router
    from uiauto.web.review_api import make_router as review_router
    from uiauto.web.record_api import make_router as record_router
    from uiauto.web.agents_api import make_router as agents_router
    from uiauto.web.highlight_api import make_router as highlight_router
    app.include_router(highlight_router(out, lambda: load_config(Path(config_path) if config_path else None, output_dir=str(out))))
    from uiauto.web.quality_api import make_router as quality_router
    app.include_router(quality_router(work))
    app.include_router(agents_router(work))
    app.include_router(record_router(work))
    app.include_router(review_router(work))
    app.include_router(results_router(work))

    # ---- UI ------------------------------------------------------------------------------------
    def _page(name: str) -> HTMLResponse:
        """A screen. Its script and stylesheet links carry the file's change time, so a browser that kept an older
        copy fetches the new one (otherwise a page can run against a stale common.js: 'fmtTime is not defined')."""
        html = (STATIC / name).read_text(encoding="utf-8")
        for f in ("app.css", "common.js"):
            html = html.replace(f'/static/{f}"', f'/static/{f}?v={int((STATIC / f).stat().st_mtime)}"')
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/", response_class=HTMLResponse)
    def index():
        return _page("index.html")

    @app.get("/review", response_class=HTMLResponse)
    def review_page():
        return _page("review.html")

    @app.get("/record", response_class=HTMLResponse)
    def record_page():
        return _page("record.html")

    @app.get("/results", response_class=HTMLResponse)
    def results_page():
        return _page("results.html")

    @app.get("/quality", response_class=HTMLResponse)
    def quality_page():
        return _page("quality.html")

    @app.get("/agents", response_class=HTMLResponse)
    def agents_page():
        return _page("agents.html")

    @app.get("/static/{name}")
    def static_file(name: str):
        types = {"app.css": "text/css", "common.js": "application/javascript"}
        if name not in types:
            raise HTTPException(404, "Not found")
        return FileResponse(STATIC / name, media_type=types[name], headers={"Cache-Control": "no-cache"})   # always re-check; unchanged = 304

    return app
