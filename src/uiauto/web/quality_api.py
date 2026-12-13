"""Requirements, the traceability matrix and defects of a named test suite (see recorder/quality.py)."""
from __future__ import annotations

import csv
import io
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from uiauto.recorder import quality as q
from uiauto.recorder import suites as suites_mod


class ReqIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    description: str = Field(default="", max_length=3000)
    priority: str = "P1"


class ReqEdit(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=3000)
    priority: str | None = None


class CasesIn(BaseModel):
    case_ids: list[str] = Field(default_factory=list, max_length=2000)


class DefectIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    severity: str = "major"
    description: str = Field(default="", max_length=5000)
    case_id: str | None = Field(default=None, max_length=100)
    run_id: str | None = Field(default=None, max_length=80)
    steps: str = Field(default="", max_length=5000)
    expected: str = Field(default="", max_length=2000)
    actual: str = Field(default="", max_length=2000)
    assignee: str = Field(default="", max_length=120)


class DefectEdit(BaseModel):
    status: str | None = None
    severity: str | None = None
    title: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=5000)
    assignee: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=2000)


def _cell(v: object) -> str:
    """A CSV cell that a spreadsheet will not run as a formula."""
    s = " ".join(str(v if v is not None else "").split())
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


def make_router(work: Path) -> APIRouter:
    r = APIRouter()

    def F(slug: str) -> Path:
        try:
            return suites_mod.folder_for(work, slug)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except suites_mod.SuiteError as e:
            raise HTTPException(400, str(e))

    def W(x_requested_with: str | None) -> None:
        if not x_requested_with:
            raise HTTPException(403, "Missing X-Requested-With header")

    def call(fn, *a, **k):
        try:
            return fn(*a, **k)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except q.QualityError as e:
            raise HTTPException(400, str(e))

    # ---- requirements and the matrix ------------------------------------------------------------------
    @r.get("/api/test-suites/{slug}/rtm")
    def get_rtm(slug: str):
        return q.rtm(F(slug))

    @r.post("/api/test-suites/{slug}/requirements", status_code=201)
    def add_req(slug: str, b: ReqIn, x_requested_with: str | None = Header(default=None)):
        W(x_requested_with)
        return call(q.add_requirement, F(slug), b.title, b.description, b.priority)

    @r.patch("/api/test-suites/{slug}/requirements/{rid}")
    def edit_req(slug: str, rid: str, b: ReqEdit, x_requested_with: str | None = Header(default=None)):
        W(x_requested_with)
        return call(q.update_requirement, F(slug), rid, **b.model_dump(exclude_unset=True))

    @r.delete("/api/test-suites/{slug}/requirements/{rid}")
    def del_req(slug: str, rid: str, x_requested_with: str | None = Header(default=None)):
        W(x_requested_with)
        call(q.delete_requirement, F(slug), rid)
        return {"deleted": 1}

    @r.delete("/api/test-suites/{slug}/requirements")
    def del_all_reqs(slug: str, confirm: str = "", x_requested_with: str | None = Header(default=None)):
        W(x_requested_with)
        if confirm != "all":
            raise HTTPException(400, "Deleting every requirement needs ?confirm=all")
        return {"deleted": q.delete_all_requirements(F(slug))}

    @r.put("/api/test-suites/{slug}/requirements/{rid}/cases")
    def link_cases(slug: str, rid: str, b: CasesIn, x_requested_with: str | None = Header(default=None)):
        """Make exactly these tests the ones that cover the requirement."""
        W(x_requested_with)
        return {"changed": call(q.set_requirement_cases, F(slug), rid, b.case_ids)}

    @r.get("/api/test-suites/{slug}/rtm.csv")
    def rtm_csv(slug: str):
        """The matrix as a spreadsheet: one row per requirement and test (a requirement with no test has one empty row)."""
        m = q.rtm(F(slug))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Requirement", "Title", "Priority", "Requirement status", "Test case", "Test title", "Latest result", "Open defects"])
        for rq in m["requirements"]:
            cs = rq["cases"] or [None]
            for c in cs:
                w.writerow([_cell(rq["id"]), _cell(rq["title"]), rq["priority"], rq["status"], _cell(c["id"]) if c else "",
                            _cell(c["title"]) if c else "", c["result"] if c else "", _cell(", ".join(rq["open_defects"]))])
        for c in m["unlinked_cases"]:
            w.writerow(["", "(no requirement)", "", "", _cell(c["id"]), _cell(c["title"]), c["result"], ""])
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{slug}_rtm.csv"'})

    # ---- defects ---------------------------------------------------------------------------------------
    @r.get("/api/test-suites/{slug}/defects")
    def list_defects(slug: str):
        return {"defects": sorted(q.defects(F(slug)), key=lambda d: d["id"], reverse=True),
                "severities": list(q.SEVERITIES), "statuses": list(q.STATUSES)}

    @r.post("/api/test-suites/{slug}/defects", status_code=201)
    def add_defect(slug: str, b: DefectIn, x_requested_with: str | None = Header(default=None)):
        W(x_requested_with)
        return call(q.add_defect, F(slug), **b.model_dump())

    @r.patch("/api/test-suites/{slug}/defects/{did}")
    def edit_defect(slug: str, did: str, b: DefectEdit, x_requested_with: str | None = Header(default=None)):
        W(x_requested_with)
        return call(q.update_defect, F(slug), did, **b.model_dump(exclude_unset=True))

    @r.delete("/api/test-suites/{slug}/defects/{did}")
    def del_defect(slug: str, did: str, x_requested_with: str | None = Header(default=None)):
        W(x_requested_with)
        call(q.delete_defect, F(slug), did)
        return {"deleted": 1}

    @r.delete("/api/test-suites/{slug}/defects")
    def del_all_defects(slug: str, confirm: str = "", x_requested_with: str | None = Header(default=None)):
        W(x_requested_with)
        if confirm != "all":
            raise HTTPException(400, "Deleting every defect needs ?confirm=all")
        return {"deleted": q.delete_all_defects(F(slug))}

    @r.get("/api/test-suites/{slug}/defects.csv")
    def defects_csv(slug: str):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Defect", "Title", "Severity", "Status", "Test case", "Run", "Requirements", "Assignee", "Reason", "Created", "Updated"])
        for d in sorted(q.defects(F(slug)), key=lambda d: d["id"]):
            w.writerow([_cell(d["id"]), _cell(d["title"]), d["severity"], d["status"], _cell(d.get("case_id")), _cell(d.get("run_id")),
                        _cell(", ".join(d.get("requirement_ids", []))), _cell(d.get("assignee")), _cell(d.get("reason")),
                        d["created_at"], d["updated_at"]])
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{slug}_defects.csv"'})

    return r
