"""API behind the results screen (spec P4-FR-40..42).

A *project* is a folder holding what `uiauto run` or `automator run` + `reporter build` wrote:
`results/` (run_result.json, healing.json, evidence), `generated/` (locators.json), `reports/<run>/summary.json`
and a `history.sqlite`. Everything is confined to the work folder; nothing is read or written outside it.

Heals are accepted and rejected through the same functions the `automator heal` command uses, so the
screen and the command line can never disagree (P4-FR-41).
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, ValidationError

from uiauto.automator import heal_ops
from uiauto.automator.models import HealingProposal, RunResult
from uiauto.reporter import analysis, diagnose
from uiauto.reporter.history import SQLiteHistory
from uiauto.reporter.models import Summary
from uiauto.recorder import suites as suites_mod
from uiauto.reporter.render import local_stamp
from uiauto.web import files

ID = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
# the only files the browser may fetch from a project: reports and evidence, by extension
FILE_RULE = re.compile(r"^(?:.+/)?(?:reports/[^/]+/(?:index\.html|summary\.json|summary\.md|junit\.xml|badges/status\.svg)"
                       r"|results/evidence/.+\.(?:png|zip|log))$")
TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json", ".md": "text/markdown; charset=utf-8",
         ".xml": "application/xml", ".svg": "image/svg+xml", ".png": "image/png", ".zip": "application/zip", ".log": "text/plain; charset=utf-8"}
# a report is a document, not an app: no scripts, no outside requests, and no framing by other sites
REPORT_CSP = "default-src 'none'; img-src data: 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; sandbox"


UTC_STAMP = re.compile(r"(?<=· )(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(?:\+00:00|Z)(?=</div>)")


def localize_report(page: str) -> str:
    """Reports written before the fix print the start time in UTC; show it in this machine's timezone instead."""
    def conv(m: re.Match) -> str:
        return local_stamp(datetime.fromisoformat(m.group(1)).replace(tzinfo=timezone.utc))
    return UTC_STAMP.sub(conv, page, count=1)


class QuarantineEdit(BaseModel):
    project: str
    environment: str = Field(max_length=300)
    case_id: str
    quarantine: bool
    reason: str = Field(default="", max_length=300)


class HealAction(BaseModel):
    project: str


def make_router(workdir: Path) -> APIRouter:
    router = APIRouter()
    lock = threading.Lock()

    def is_project(p: Path) -> bool:
        if (p / "results" / "run_result.json").is_file():
            return True
        return (p / "reports").is_dir() and any((p / "reports").glob("*/summary.json"))

    def project_dir(rel: str) -> Path:
        if not rel or "\x00" in rel or len(rel) > 400:
            raise HTTPException(400, "Bad project")
        p = (workdir / rel).resolve()
        if p != workdir and workdir not in p.parents:
            raise HTTPException(400, "Project is outside the work folder")
        if not p.is_dir() or not is_project(p):
            raise HTTPException(404, "Project not found")
        return p

    def history_path(p: Path) -> Path | None:
        for c in (p / "history.sqlite", p / "history" / "history.sqlite", workdir / "history" / "history.sqlite", workdir / "history.sqlite"):
            if c.is_file():
                return c
        return None

    def summaries(p: Path) -> list[tuple[str, Summary]]:
        out = []
        for f in sorted((p / "reports").glob("*/summary.json"), reverse=True):
            try:
                out.append((f.parent.name, Summary.model_validate_json(f.read_text(encoding="utf-8"))))
            except (ValidationError, ValueError, OSError):
                continue
        return out

    def rel_of(p: Path) -> str:
        return "." if p == workdir else p.relative_to(workdir).as_posix()

    # ---- projects and runs ---------------------------------------------------------------------------------
    @router.get("/api/projects")
    def list_projects():
        found: set[Path] = set()
        for f in files.find_files(workdir, "run_result.json"):
            if f.parent.name == "results":
                found.add(f.parent.parent)
        for f in files.find_files(workdir, "summary.json"):
            if f.parent.parent.name == "reports":
                found.add(f.parent.parent.parent)
        rows = []
        for p in sorted(found):
            runs = summaries(p)
            last = runs[0][1] if runs else None
            meta = suites_mod.meta_of(p)                      # a named suite: show its name and website
            rows.append({"path": rel_of(p), "name": meta["name"] if meta else None, "site": meta["site"] if meta else None, "runs": len(runs), "has_history": history_path(p) is not None,
                         "last": None if last is None else {"run_id": last.run_id, "gate": last.verdict.gate, "pass_rate": last.rates.pass_rate,
                                                            "failed": last.totals.failed + last.totals.error},
                         "mtime": max([f.stat().st_mtime for f in (p / "reports").glob("*/summary.json")] or [p.stat().st_mtime])})
        return sorted(rows, key=lambda r: -r["mtime"])

    @router.get("/api/project/runs")
    def runs(project: str):
        p = project_dir(project)
        hp = history_path(p)
        started: dict[str, str] = {}
        tests: dict[str, list[dict]] = {}
        if hp:
            h = SQLiteHistory(hp)
            try:
                started, tests = h.started_times(), h.run_tests()
            finally:
                h.close()
        out = []
        for run_id, s in summaries(p):
            out.append({"run_id": run_id, "started_at": started.get(run_id), "tests": tests.get(run_id, []), "environment": s.environment, "app_version": s.app_version, "run_status": s.run_status,
                        "incomplete": s.incomplete, "message": s.message, "gate": s.verdict.gate, "reason": s.verdict.reason,
                        "rules": [r.model_dump() for r in s.verdict.rules], "totals": s.totals.model_dump(), "rates": s.rates.model_dump(),
                        "duration_s": s.duration_s, "failures": len(s.failures), "regressions": [r.model_dump() for r in s.regressions],
                        "flaky": len(s.flaky), "healing": s.healing.model_dump(), "baseline": s.baseline,
                        "report": f"/files/{rel_of(p)}/reports/{run_id}/index.html" if rel_of(p) != "." else f"/files/reports/{run_id}/index.html"})
        return out

    # ---- trends, flaky tests, quarantine ----------------------------------------------------------------------------
    def open_history(p: Path) -> SQLiteHistory | None:
        hp = history_path(p)
        return SQLiteHistory(hp) if hp else None

    def screenshot_of(p: Path, run_id: str, case_id: str) -> str | None:
        """The screenshot taken for a test in a run (passed or failed), as a path relative to results/."""
        base = p / "results" / "evidence" / run_id
        if not base.is_dir():
            return None
        want = re.sub(r"[^a-z0-9]", "", f"test_{case_id}".lower())
        for d in sorted(base.iterdir()):
            if d.is_dir() and want in re.sub(r"[^a-z0-9]", "", d.name.lower()):
                for f in sorted(d.glob("test-*.png")):
                    return f.relative_to(p / "results").as_posix()
        return None

    def why_of(p: Path, f) -> dict:
        """Possible reasons for one failure, the saved error text, and links to its screenshot, trace and log.

        `f` is the failure entry from the run's summary (None when the run has none for this test)."""
        base = rel_of(p)
        url = lambda link: f"/files/{base}/results/{link}" if base != "." else f"/files/results/{link}"
        detail, links = "", {}
        for l in (f.evidence_links if f else []):
            low = l.lower()
            if low.endswith(".png") and "screenshot" not in links:
                links["screenshot"] = url(l)
            elif low.endswith(".zip"):
                links["trace"] = url(l)
            elif low.endswith("failure.log"):
                links["log"] = url(l)
                lp = (p / "results" / l).resolve()
                if (p / "results" / "evidence").resolve() in lp.parents and lp.is_file():      # the log stays inside the evidence folder
                    detail = lp.read_text(encoding="utf-8", errors="replace")[:diagnose.MAX_LOG]
            elif low.endswith(".log"):
                links["console"] = url(l)
        d = diagnose.diagnose(f.cause if f else "unknown", f.message if f else "", detail)
        if f and f.step and not d["failed_at"]:
            d["failed_at"] = f"Step {f.step}"
        return {"diagnosis": d, "detail": detail, "links": links}

    @router.get("/api/project/run/tests")
    def run_tests(project: str, run_id: str):
        """Every test in one run with passed / failed, plus the reason and screenshot for failures."""
        if not ID.match(run_id):
            raise HTTPException(400, "Bad run id")
        p = project_dir(project)
        s = dict(summaries(p)).get(run_id)
        if s is None:
            raise HTTPException(404, "Run not found")
        failures = {f.case_id: f for f in s.failures}
        h = open_history(p)
        rows = h.results(run_id) if h else []
        if h:
            h.close()
        base = rel_of(p)
        out = []
        for r in rows:
            f = failures.get(r["case_id"])
            shot = next((l for l in (f.evidence_links if f else []) if l.lower().endswith(".png")), None) or screenshot_of(p, run_id, r["case_id"])
            out.append({**r, "message": f.message if f else None, "cause": f.cause if f else None,
                        "screenshot": (f"/files/{base}/results/{shot}" if base != "." else f"/files/results/{shot}") if shot else None,
                        **(why_of(p, f) if r["status"] in ("failed", "error") else {})})
        return out

    @router.get("/api/project/cases")
    def cases(project: str):
        """Every test case with its latest result (passed / failed), when it last ran, and its pass history. Failures first."""
        p = project_dir(project)
        h = open_history(p)
        if h is None:
            return []
        try:
            rows = h.case_overview()
        finally:
            h.close()
        sums = dict(summaries(p))
        base = rel_of(p)
        out = []
        for r in rows:
            s = sums.get(r["run_id"])
            f = next((x for x in (s.failures if s else []) if x.case_id == r["case_id"]), None)
            shot = next((l for l in (f.evidence_links if f else []) if l.lower().endswith(".png")), None) or screenshot_of(p, r["run_id"], r["case_id"])
            out.append({**r, "message": f.message if f else None,
                        "screenshot": (f"/files/{base}/results/{shot}" if base != "." else f"/files/results/{shot}") if shot else None,
                        **(why_of(p, f) if r["status"] in ("failed", "error") else {})})
        failing = [r for r in out if r["status"] not in ("passed", "passed_healed")]
        passing = [r for r in out if r["status"] in ("passed", "passed_healed")]
        failing.sort(key=lambda r: r["started_at"] or "", reverse=True)
        passing.sort(key=lambda r: r["started_at"] or "", reverse=True)
        return failing + passing

    @router.get("/api/project/trends")
    def trends(project: str, environment: str | None = None, window: int = 30):
        p = project_dir(project)
        h = open_history(p)
        if h is None:
            return {"environments": [], "environment": None, "trends": None}
        try:
            envs = h.environments()
            env = environment if environment in envs else (envs[0] if envs else None)
            if env is None:
                return {"environments": [], "environment": None, "trends": None}
            return {"environments": envs, "environment": env, "trends": analysis.trends(h, env, max(2, min(window, 200)))}
        finally:
            h.close()

    @router.get("/api/project/flaky")
    def flaky(project: str, environment: str, window: int = 30):
        h = open_history(project_dir(project))
        if h is None:
            return []
        try:
            series = h.series(environment, max(2, min(window, 200)))
            scores = analysis.flaky_scores(series)
            q = h.quarantined(environment)
            rows = []
            for cid in sorted(set(scores) | set(q)):
                last = series.get(cid, [None])[-1]
                rows.append({"case_id": cid, "title": last.title if last else cid, "score": scores.get(cid, 0.0),
                             "quarantined": cid in q, "reason": q.get(cid, ""), "runs": len(series.get(cid, []))})
            return sorted(rows, key=lambda r: (-r["score"], r["case_id"]))
        finally:
            h.close()

    @router.post("/api/project/quarantine")
    def quarantine(e: QuarantineEdit):
        if not ID.match(e.case_id):
            raise HTTPException(400, "Bad case id")
        h = open_history(project_dir(e.project))
        if h is None:
            raise HTTPException(409, "No history database for this project yet. Run `reporter build` first.")
        try:
            with lock:
                (h.quarantine_add(e.environment, e.case_id, e.reason) if e.quarantine else h.quarantine_remove(e.environment, e.case_id))
            return {"case_id": e.case_id, "quarantined": e.quarantine}
        finally:
            h.close()

    # ---- heal review ---------------------------------------------------------------------------------------------------
    def load_heals(p: Path) -> tuple[HealingProposal, dict[str, str]]:
        hp = p / "results" / "healing.json"
        if not hp.is_file():
            return HealingProposal(run_id=""), {}
        titles: dict[str, str] = {}
        try:
            rr = RunResult.model_validate_json((p / "results" / "run_result.json").read_text(encoding="utf-8"))
            titles = {t.case_id: t.title for t in rr.tests}
        except (OSError, ValidationError, ValueError):
            pass
        return HealingProposal.model_validate_json(hp.read_text(encoding="utf-8")), titles

    @router.get("/api/project/heals")
    def heals(project: str):
        p = project_dir(project)
        prop, titles = load_heals(p)
        gen = (p / "generated" / "locators.json").is_file()
        return {"run_id": prop.run_id, "can_apply": gen,
                "heals": [{"id": h.id, "case_id": h.case_id, "title": titles.get(h.case_id, h.case_id), "step_n": h.step_n, "method": h.method,
                           "score": h.score, "status": h.status, "old": h.old["value"], "new": h.new["value"],
                           "dom_snippet": h.evidence.get("dom_snippet"), "screenshot": h.evidence.get("screenshot")} for h in prop.heals]}

    def act(heal_id: str, a: HealAction, accept: bool):
        if not ID.match(heal_id):
            raise HTTPException(400, "Bad heal id")
        p = project_dir(a.project)
        gen, res = p / "generated", p / "results"
        if not (gen / "locators.json").is_file():
            raise HTTPException(409, "The generated tests folder was not found next to the results, so the heal cannot be applied.")
        with lock:
            try:
                if accept:
                    return {"id": heal_id, "status": "accepted", "diff": heal_ops.accept(gen, res, heal_id)}
                heal_ops.reject(gen, res, heal_id)
                return {"id": heal_id, "status": "rejected"}
            except KeyError:
                raise HTTPException(404, "Heal not found")

    @router.post("/api/project/heals/{heal_id}/accept")
    def accept_heal(heal_id: str, a: HealAction):
        return act(heal_id, a, True)

    @router.post("/api/project/heals/{heal_id}/reject")
    def reject_heal(heal_id: str, a: HealAction):
        return act(heal_id, a, False)

    # ---- deleting runs ------------------------------------------------------------------------------------------------------
    RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")       # starts with a letter or digit: never "." or ".."

    def forget_run(p: Path, run_id: str) -> dict:
        """Remove one run from a project: its report, its evidence, its history rows, and the "latest run" files when it was the latest.
        Evidence that a defect points at is kept, so the defect keeps its screenshot."""
        import shutil
        from uiauto.recorder import quality
        res, rep = p / "results", p / "reports"
        kept: list[str] = []
        ev = res / "evidence" / run_id
        for d in (ev, rep / run_id):                      # a run id names a folder directly inside these two, nothing else
            if d.resolve().parent not in ((res / "evidence").resolve(), rep.resolve()):
                raise HTTPException(400, "Bad run id")
        used = [d["id"] for d in quality._read(p, quality.DEF_FILE, "defects") if d.get("run_id") == run_id]
        if used:
            kept = used
        elif ev.is_dir():
            shutil.rmtree(ev, ignore_errors=True)
        if (rep / run_id).is_dir():
            shutil.rmtree(rep / run_id, ignore_errors=True)
        hp = history_path(p)
        if hp:
            h = SQLiteHistory(hp)
            try:
                h.delete_run(run_id)
            finally:
                h.close()
        rr = res / "run_result.json"
        try:
            if rr.is_file() and json.loads(rr.read_text(encoding="utf-8")).get("run_id") == run_id:
                rr.unlink()
                (res / "healing.json").unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        return {"kept_evidence_for": kept}

    @router.delete("/api/project/run")
    def delete_run(project: str, run_id: str, x_requested_with: str | None = Header(default=None)):
        if not x_requested_with:
            raise HTTPException(403, "Missing X-Requested-With header")
        if not RUN_ID.match(run_id):
            raise HTTPException(400, "Bad run id")
        p = project_dir(project)
        with lock:
            if run_id not in {r for r, _ in summaries(p)} and not (p / "results" / "evidence" / run_id).is_dir():
                raise HTTPException(404, "Run not found")
            return {"deleted": 1, **forget_run(p, run_id)}

    @router.delete("/api/project/runs")
    def delete_runs(project: str, confirm: str = "", x_requested_with: str | None = Header(default=None)):
        if not x_requested_with:
            raise HTTPException(403, "Missing X-Requested-With header")
        if confirm != "all":                       # a mistyped address must never empty a project
            raise HTTPException(400, "Deleting every run needs ?confirm=all")
        p = project_dir(project)
        with lock:
            ids = [r for r, _ in summaries(p)]
            kept: list[str] = []
            for rid in ids:
                kept += forget_run(p, rid)["kept_evidence_for"]
            return {"deleted": len(ids), "kept_evidence_for": sorted(set(kept))}

    # ---- files: reports and evidence only ------------------------------------------------------------------------------------
    @router.get("/files/{path:path}")
    def project_file(path: str):
        if ".." in path.split("/") or "\\" in path or not FILE_RULE.match(path):
            raise HTTPException(404, "Not found")
        p = (workdir / path).resolve()
        if workdir not in p.parents or not p.is_file():
            raise HTTPException(404, "Not found")
        headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
        if p.suffix == ".html":
            headers["Content-Security-Policy"] = REPORT_CSP
        if p.suffix == ".svg":
            headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        if p.suffix == ".zip":
            return FileResponse(p, media_type=TYPES[".zip"], filename=p.name, headers=headers)
        if p.name == "index.html":
            return Response(localize_report(p.read_text(encoding="utf-8")).encode("utf-8"), media_type=TYPES[".html"], headers=headers)
        return Response(p.read_bytes(), media_type=TYPES.get(p.suffix, "application/octet-stream"), headers=headers)

    return router
