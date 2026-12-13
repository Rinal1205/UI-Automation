"""API behind the case review screen (spec P2-FR-40..42).

A reviewer approves, rejects and edits test cases. Edits are written back to test_suite.json, so
`designer generate --previous` and `automator run` see them. Rules:
  * a human edit of wording or data sets `edited`, so regeneration keeps it (P2-FR-41)
  * a status change or an on/off switch does not set `edited`
  * a destructive case cannot be switched on without an explicit confirmation
  * every write names the version it was based on (`if_match`); a stale write gets 409, not an overwrite
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from uiauto.designer.models import CoverageReport, TestSuite
from uiauto.recorder import suites as suites_mod
from uiauto.recorder.suite import LOCK as write_lock      # shared with the recorder: one writer at a time
from uiauto.web import files

Status = Literal["pending", "approved", "rejected", "needs_review"]
EDITABLE_ACTIONS = {"fill", "select", "press", "expect"}   # an expected value may be edited; a goto address may not


class CaseEdit(BaseModel):
    path: str
    case_id: str
    if_match: str
    review_status: Status | None = None
    enabled: bool | None = None
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    expected_result: str | None = Field(default=None, max_length=1000)
    step_data: dict[int, str] | None = None            # step number -> new value for that step's data
    confirm_destructive: bool = False


class RunCase(BaseModel):
    path: str
    case_id: str
    headed: bool = False


class DeleteCases(BaseModel):
    path: str
    case_ids: list[str] = Field(min_length=1, max_length=2000)
    if_match: str


class BulkEdit(BaseModel):
    path: str
    case_ids: list[str] = Field(min_length=1, max_length=2000)
    review_status: Status
    if_match: str


def make_router(workdir: Path) -> APIRouter:
    router = APIRouter()

    def load(rel: str) -> tuple[Path, TestSuite]:
        p = files.resolve(workdir, rel, "test_suite.json")
        try:
            return p, TestSuite.model_validate_json(p.read_text(encoding="utf-8"))
        except (ValidationError, ValueError) as e:
            raise HTTPException(422, f"test_suite.json is not valid: {str(e)[:200]}")

    def save(p: Path, suite: TestSuite, if_match: str) -> str:
        if files.etag(p) != if_match:
            raise HTTPException(409, "The suite changed since you loaded it. Reload to see the latest version.")
        suite.coverage_summary.cases_total = len(suite.cases)
        files.write_atomic(p, suite.model_dump_json(indent=2, exclude_none=True))
        return files.etag(p)

    @router.get("/api/suites")
    def list_suites():
        out = []
        for p in files.find_files(workdir, "test_suite.json"):
            try:
                s = TestSuite.model_validate_json(p.read_text(encoding="utf-8"))
            except (ValidationError, ValueError, OSError):
                continue
            meta = suites_mod.meta_of(p.parent)               # a named suite: show its name and website, not a file path
            out.append({"path": files.rel(workdir, p), "suite_id": s.suite_id, "cases": len(s.cases),
                        "name": meta["name"] if meta else None, "site": meta["site"] if meta else None,
                        "needs_review": sum(c.review_status in ("pending", "needs_review") for c in s.cases),
                        "approved": sum(c.review_status == "approved" and c.enabled for c in s.cases),
                        "generated_at": s.generated_at.isoformat(), "mtime": p.stat().st_mtime})
        return sorted(out, key=lambda r: -r["mtime"])

    @router.get("/api/suite")
    def get_suite(path: str):
        p, suite = load(path)
        cov = None
        cp = p.with_name("coverage.json")
        if cp.is_file():
            try:
                cov = json.loads(CoverageReport.model_validate_json(cp.read_text(encoding="utf-8")).model_dump_json())
            except (ValidationError, ValueError):
                cov = None
        return {"etag": files.etag(p), "suite": json.loads(suite.model_dump_json(exclude_none=True)), "coverage": cov}

    @router.patch("/api/suite/case")
    def edit_case(e: CaseEdit):
        with write_lock:
            return apply_edit(e)

    def apply_edit(e: CaseEdit):
        p, suite = load(e.path)
        case = next((c for c in suite.cases if c.id == e.case_id), None)
        if case is None:
            raise HTTPException(404, "Case not found")
        if case.safety == "destructive" and e.enabled and not e.confirm_destructive:
            raise HTTPException(400, "This case is destructive. Confirm before switching it on, and only use a disposable test environment.")
        wording = False
        if e.title is not None and e.title.strip() != case.title:
            case.title, wording = e.title.strip(), True
        if e.description is not None and (e.description or None) != case.description:
            case.description, wording = e.description or None, True
        if e.expected_result is not None and e.expected_result != case.expected_result:
            case.expected_result, wording = e.expected_result, True
        if e.step_data:
            by_n = {s.n: s for s in case.steps}
            for n, value in e.step_data.items():
                s = by_n.get(n)
                if s is None or s.data is None or s.data.value is None:
                    raise HTTPException(400, f"Step {n} has no data value to edit")
                if s.action not in EDITABLE_ACTIONS:      # a reviewer must not be able to point a test at another address
                    raise HTTPException(400, f"Step {n} ({s.action}) cannot be edited here. Only {', '.join(sorted(EDITABLE_ACTIONS))} values can.")
                if len(value) > 500:
                    raise HTTPException(400, f"Step {n}: value is too long")
                if s.data.value != value:
                    s.data.value, wording = value, True
        if e.priority is not None:
            case.priority = e.priority
        if e.review_status is not None:
            case.review_status = e.review_status
        if e.enabled is not None:
            case.enabled = e.enabled
        if wording:
            case.edited = True
            if case.origin == "rule":
                case.tags = sorted(set(case.tags) | {"edited"})
        new_etag = save(p, suite, e.if_match)
        return {"etag": new_etag, "case": json.loads(case.model_dump_json(exclude_none=True))}

    @router.post("/api/suite/bulk")
    def bulk(b: BulkEdit):
        with write_lock:
            p, suite = load(b.path)
            ids = set(b.case_ids)
            changed = 0
            for c in suite.cases:
                if c.id in ids and c.review_status != b.review_status:
                    c.review_status = b.review_status      # never touches `enabled`: a destructive case stays switched off
                    changed += 1
            return {"etag": save(p, suite, b.if_match), "changed": changed}

    @router.post("/api/suite/delete-cases")
    def delete_cases(d: DeleteCases, x_requested_with: str | None = Header(default=None)):
        """Delete cases from a suite. For a recorded suite the test files and locators go too. A suite the Designer made gets them back
        if it is regenerated: reject a case to keep it out for good."""
        if not x_requested_with:
            raise HTTPException(403, "Missing X-Requested-With header")
        p, suite = load(d.path)
        ids = set(d.case_ids)
        with write_lock:
            if files.etag(p) != d.if_match:
                raise HTTPException(409, "The suite changed since you loaded it. Reload to see the latest version.")
            have = {c.id for c in suite.cases}
            gone = sorted(ids & have)
            if not gone:
                raise HTTPException(404, "Those cases are not in this suite")
            if suite.suite_id == "recorded" or suites_mod.meta_of(p.parent):
                from uiauto.recorder import suite as suite_mod
                for cid in gone:
                    suite_mod.remove_case(p.parent, cid)
            else:
                suite.cases = [c for c in suite.cases if c.id not in ids]
                save(p, suite, d.if_match)
            return {"etag": files.etag(p), "deleted": len(gone)}

    @router.post("/api/suite/run-case")
    def run_case(r: RunCase):
        """Run one case now and record pass/failed in the project's results (shown on the Results screen)."""
        from uiauto.automator.single import run_designed_case
        from uiauto.recorder.runs import RunBusy, run_cases
        p, suite = load(r.path)
        if not any(c.id == r.case_id for c in suite.cases):
            raise HTTPException(404, "Case not found")
        try:
            if suite.suite_id == "recorded" or suites_mod.meta_of(p.parent):      # recorded tests, in a named suite or the old folder
                res = run_cases(p.parent, [r.case_id], headed=r.headed)
                project = p.parent
            else:
                res = run_designed_case(p, r.case_id, headed=r.headed)
                project = p.parent / "automator-out"
        except RunBusy as e:
            raise HTTPException(409, str(e))
        except (ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))
        res["project"] = files.rel(workdir, project) if project != workdir else "."
        res.pop("results_path", None)
        return res

    @router.get("/api/suite/export")
    def export(path: str):
        p, _suite = load(path)
        return FileResponse(p, media_type="application/json", filename="test_suite.json")

    return router
