"""Record screen API: start the recorder, list recorded cases, view steps and code, run, delete.

Everything works inside a named test suite: pass `suite=<slug>` (see /api/test-suites). With no suite it works on the
unsorted `recorded_tests` folder from before suites existed.
"""
from __future__ import annotations

import re
import threading
import uuid
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from uiauto.recorder import export as export_mod
from uiauto.recorder import gherkin, stepmeta
from uiauto.recorder import suite as suite_mod
from uiauto.recorder import suites as suites_mod
from uiauto.recorder.record import default_name, record, safe_name
from uiauto.recorder.runs import RunBusy, run_cases
from uiauto.web import files


class RecordRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    name: str | None = Field(default=None, max_length=80)
    add_checks: bool = True
    suite: str = Field(default="", max_length=60)       # the suite to record into; empty = the unsorted folder


class SuiteRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    url: str = Field(..., min_length=4, max_length=2048)


class MoveRequest(BaseModel):
    to_suite: str = Field(..., max_length=60)


def make_router(work: Path) -> APIRouter:
    r = APIRouter()
    jobs: dict[str, dict] = {}
    lock = threading.Lock()

    def F(suite: str = "") -> Path:
        """The folder of a suite ('' is the unsorted folder from before suites)."""
        try:
            return suites_mod.folder_for(work, suite)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except suites_mod.SuiteError as e:
            raise HTTPException(400, str(e))

    def guard(x_requested_with: str | None) -> None:
        if not x_requested_with:
            raise HTTPException(403, "Missing X-Requested-With header")

    def _case(cid: str, suite: str = ""):
        folder = F(suite)
        if not suite_mod.valid_id(cid):
            raise HTTPException(400, "Bad test name")
        c = next((c for c in suite_mod.load(folder).cases if c.id == cid), None) if (folder / suite_mod.SUITE_FILE).is_file() else None
        if c is None:
            raise HTTPException(404, "Test not found")
        return c

    def _work(job_id: str, req: RecordRequest, folder: Path) -> None:
        def stage(s: str) -> None:
            with lock:
                jobs[job_id]["status"] = s
        try:
            res = record(req.url, folder, req.name, add_checks=req.add_checks, on_stage=stage)
            out = {"status": "done", "name": res.case_id, "file": res.file.name, "steps": res.steps,
                   "checks": res.checks, "warnings": res.warnings}
        except Exception as e:  # noqa: BLE001
            out = {"status": "failed", "error": str(e)}
        with lock:
            jobs[job_id].update(out)

    @r.post("/api/record", status_code=202)
    def start(req: RecordRequest):
        if not re.match(r"^https?://", req.url):
            raise HTTPException(400, "URL must start with http:// or https://")
        folder = F(req.suite)
        meta = suites_mod.meta_of(folder)
        if meta and suites_mod.site_of(req.url) != meta["site"]:      # a suite holds the tests of one website
            raise HTTPException(400, f"The suite “{meta['name']}” is for {meta['site']}. Record a page of that site, "
                                     f"or create another suite for {suites_mod.site_of(req.url) or 'this address'}.")
        jid = uuid.uuid4().hex[:10]
        with lock:
            if any(j["status"] in ("recording", "analysing") for j in jobs.values()):
                raise HTTPException(409, "A recording is already open. Close its browser window first.")
            jobs[jid] = {"job_id": jid, "status": "recording", "url": req.url, "suite": req.suite,
                         "name": safe_name(req.name) if req.name else default_name(req.url)}
        threading.Thread(target=_work, args=(jid, req, folder), daemon=True).start()
        return {"job_id": jid}

    @r.get("/api/record/{jid}")
    def status(jid: str):
        with lock:
            if jid not in jobs:
                raise HTTPException(404, "Unknown recording")
            return dict(jobs[jid])

    @r.get("/api/recordings")
    def listing(suite: str = ""):
        folder = F(suite)
        if not (folder / suite_mod.SUITE_FILE).is_file():
            return []
        out = []
        for c in suite_mod.load(folder).cases:
            checks = sum(s.action == "expect" for s in c.steps)
            out.append({"name": c.id, "title": c.title, "file": f"test_{c.id}.py", "steps": len(c.steps) - checks,
                        "checks": checks, "review_status": c.review_status})
        return out

    def _target(key: str | None) -> export_mod.Target | None:
        if key is None:
            return None
        t = export_mod.TARGETS.get(key)
        if t is None:
            raise HTTPException(400, f"Unknown target '{key}'. Use one of: {', '.join(export_mod.TARGETS)}")
        return t

    @r.get("/api/export/targets")
    def export_targets():
        """The tools and languages a recorded test can be opened in."""
        return [{"key": t.key, "tool": t.tool, "language": t.language, "label": t.label, "runner": t.runner,
                 "install": list(t.install), "run": list(t.run), "file": t.filename("<name>")} for t in export_mod.TARGETS.values()]

    @r.get("/api/recordings.zip")
    def export_all(target: str | None = None, suite: str = ""):
        """All recorded tests of a suite as a drop-in bundle: test files, runner config and a README.
        Without `target` this is the Playwright (Python) bundle; with one it is that tool's bundle."""
        import io
        import zipfile
        from fastapi.responses import Response
        t = _target(target)
        folder = F(suite)
        tsuite, locs = suite_mod.load(folder), suite_mod.load_locs(folder)
        if not tsuite.cases:
            raise HTTPException(404, "Nothing recorded yet")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            if t is None:
                for c in tsuite.cases:
                    z.writestr(f"test_{c.id}.py", suite_mod.render_case(c, locs.get(c.id, {})))
                z.writestr("requirements.txt", "pytest-playwright>=0.5\n")
                z.writestr("pytest.ini", "[pytest]\naddopts = -p no:cacheprovider\n")
                z.writestr("README.md", "# Recorded Playwright tests\n\n```\npip install -r requirements.txt\nplaywright install\n"
                                        "pytest --headed\n```\n\nTests that sign in read the password from the environment variable "
                                        "`UIAUTO_PASSWORD`.\nThe files use the standard `page` fixture, so you can also copy them into an existing "
                                        "pytest-playwright project.\n")
                name = "recorded_playwright_tests.zip"
            else:
                try:
                    bundle, _ = export_mod.export_bundle(tsuite, locs, t.key)
                except export_mod.ExportError as e:
                    raise HTTPException(400, str(e))
                for path, text in bundle.items():
                    z.writestr(path, text)
                name = f"recorded_{t.key.replace('-', '_')}_tests.zip"
        meta = suites_mod.meta_of(folder)
        if meta:                                            # the file is named after the suite
            name = f"{meta['slug']}_{name.removeprefix('recorded_')}"
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @r.get("/api/recordings/{cid}/export")
    def export_one(cid: str, target: str | None = None, suite: str = ""):
        from fastapi.responses import Response
        c = _case(cid, suite)
        locs = suite_mod.load_locs(F(suite)).get(cid, {})
        t = _target(target)
        if t is None:                                   # the original download: the Python + Playwright file as saved
            code, fname, media = suite_mod.render_case(c, locs), f"test_{cid}.py", "text/x-python; charset=utf-8"
        else:
            try:
                ex = export_mod.export_case(c, locs, t.key)
            except export_mod.ExportError as e:
                raise HTTPException(400, str(e))
            code, fname = ex.code, ex.filename
            media = "text/x-python; charset=utf-8" if fname.endswith(".py") else "text/plain; charset=utf-8"
        return Response(code, media_type=media, headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    @r.get("/api/recordings/{cid}/code")
    def code_for(cid: str, target: str = "playwright-python", suite: str = ""):
        """The test as code for one tool and language, with how to install and run it, and anything that could not be translated."""
        c = _case(cid, suite)
        t = _target(target)
        try:
            ex = export_mod.export_case(c, suite_mod.load_locs(F(suite)).get(cid, {}), t.key)
        except export_mod.ExportError as e:
            raise HTTPException(400, str(e))
        return {"target": t.key, "label": t.label, "tool": t.tool, "language": t.language, "runner": t.runner, "file": ex.filename,
                "code": ex.code, "warnings": ex.warnings, "install": list(t.install),
                "run": [r_.replace("{id}", cid) for r_ in t.run]}

    @r.get("/api/recordings/{cid}")
    def detail(cid: str, suite: str = ""):
        c = _case(cid, suite)
        folder = F(suite)
        with suite_mod.LOCK:
            p = suite_mod.write_case_file(folder, c, suite_mod.load_locs(folder).get(cid, {}))
        locs, meta = suite_mod.load_locs(folder).get(cid, {}), stepmeta.get(folder, cid)
        plain = {s.n: s.description for s in c.steps}
        rows = []
        for l in gherkin.lines(c, locs, meta):
            has_shot = l["kind"] == "step" and stepmeta.shot_file(folder, cid, str(l["n"])) is not None
            rows.append({"n": l["n"], "label": "Then" if l["kind"] == "check" else f"{l['k']}.", "text": l["text"], "check": l["kind"] == "check",
                         "plain": plain.get(l["n"], ""),
                         "shot": f"/api/recordings/{cid}/shot/{l['n']}" + (f"?suite={suite}" if suite else "") if has_shot else None})
        return {"name": cid, "title": c.title, "file": p.name, "path": str(p), "code": p.read_text(encoding="utf-8"),
                "rows": rows, "feature": gherkin.feature(c, locs, meta), "review_path": files.rel(work, folder / suite_mod.SUITE_FILE),
                "url": c.page_state.url}

    @r.get("/api/recordings/{cid}/shot/{n}")
    def step_shot(cid: str, n: int, suite: str = ""):
        """The screenshot of one step: the page with the step's element framed."""
        from fastapi.responses import FileResponse
        _case(cid, suite)
        p = stepmeta.shot_file(F(suite), cid, str(n))
        if p is None:
            raise HTTPException(404, "No screenshot for this step")
        return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})

    @r.post("/api/recordings/{cid}/run")
    def run(cid: str, headed: bool = False, suite: str = ""):
        _case(cid, suite)
        folder = F(suite)
        try:
            res = run_cases(folder, [cid], headed=headed)
            res["project"] = files.rel(work, folder)
            return res
        except RunBusy as e:
            raise HTTPException(409, str(e))
        except (ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))

    @r.delete("/api/recordings/{cid}")
    def delete(cid: str, suite: str = ""):
        _case(cid, suite)
        suite_mod.remove_case(F(suite), cid)
        return {"ok": True}

    @r.delete("/api/recordings")
    def delete_all(suite: str = "", confirm: str = "", x_requested_with: str | None = Header(default=None)):
        """Delete every test of a suite (its runs stay). Needs ?confirm=all."""
        guard(x_requested_with)
        if confirm != "all":
            raise HTTPException(400, "Deleting every test needs ?confirm=all")
        folder = F(suite)
        ids = [c.id for c in suite_mod.load(folder).cases] if (folder / suite_mod.SUITE_FILE).is_file() else []
        for cid in ids:
            suite_mod.remove_case(folder, cid)
        return {"deleted": len(ids)}

    @r.post("/api/recordings/{cid}/move")
    def move(cid: str, req: MoveRequest, suite: str = "", x_requested_with: str | None = Header(default=None)):
        """Move a recorded test into another suite. It must be for that suite's website."""
        guard(x_requested_with)
        c = _case(cid, suite)
        dst = F(req.to_suite)
        meta = suites_mod.meta_of(dst)
        url = next((s.data.value for s in c.steps if s.action == "goto" and s.data and s.data.value), None) or c.page_state.url
        if meta and suites_mod.site_of(url) != meta["site"]:
            raise HTTPException(400, f"“{c.title}” is a test of {suites_mod.site_of(url) or 'another site'}, "
                                     f"but the suite “{meta['name']}” is for {meta['site']}.")
        try:
            new_id = suites_mod.move_case(F(suite), dst, cid)
        except suites_mod.SuiteError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "name": new_id}

    # ---- named test suites ----------------------------------------------------------------------------
    @r.get("/api/test-suites")
    def list_suites():
        """Every named suite (its website, how many tests and runs), plus the unsorted folder while it still holds anything."""
        return {"suites": suites_mod.listing(work), "unsorted": suites_mod.unsorted(work)}

    @r.post("/api/test-suites", status_code=201)
    def create_suite(req: SuiteRequest, x_requested_with: str | None = Header(default=None)):
        guard(x_requested_with)
        try:
            return suites_mod.create(work, req.name, req.url)
        except suites_mod.SuiteError as e:
            raise HTTPException(400, str(e))

    @r.delete("/api/test-suites/{slug}")
    def delete_suite(slug: str, x_requested_with: str | None = Header(default=None)):
        """Delete a suite with its tests and every run. This cannot be undone."""
        guard(x_requested_with)
        F(slug)                                              # 404 if there is no such suite
        with lock:
            if any(j["status"] in ("recording", "analysing") and j.get("suite") == slug for j in jobs.values()):
                raise HTTPException(409, "A recording into this suite is open. Close its browser window first.")
        suites_mod.delete(work, slug)
        return {"deleted": 1}

    @r.post("/api/test-suites/sort-unsorted")
    def sort_unsorted(x_requested_with: str | None = Header(default=None)):
        """Give each website in the unsorted folder its own suite and move its tests there."""
        guard(x_requested_with)
        return {"suites": suites_mod.sort_unsorted(work)}

    return r
