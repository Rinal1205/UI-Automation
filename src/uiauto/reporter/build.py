"""Build the report for one run: ingest, analyse, gate, write files (spec P4-FR-01..05, 10, 21, 22)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from pydantic import ValidationError

from uiauto.automator.models import RESULT_SCHEMA_VERSION, HealingProposal, RunResult
from uiauto.reporter import analysis, gate
from uiauto.reporter.history import History
from uiauto.reporter.models import Summary
from uiauto.reporter.render import render_badge, render_html, render_markdown


class InputError(Exception):
    """The results folder is missing files or has an unsupported schema version."""


SECRET_ENV = ("UIAUTO_PASSWORD", "UIAUTO_LLM_API_KEY")


def _masker():
    """Last line of defence: replace known secrets in anything written to a report (P4-NFR-03)."""
    import os
    secrets = [os.environ[k] for k in SECRET_ENV if len(os.environ.get(k, "")) >= 4]

    def mask(text: str) -> str:
        for sec in secrets:
            text = text.replace(sec, "***")
        return text
    return mask


def load_results(results_dir: Path) -> tuple[RunResult, HealingProposal]:
    rp = results_dir / "run_result.json"
    if not rp.is_file():
        raise InputError(f"{rp} not found. Point at the 'results' folder written by `automator run`.")
    raw = json.loads(rp.read_text(encoding="utf-8"))
    major = str(raw.get("schema_version", "")).split(".")[0]
    if major != RESULT_SCHEMA_VERSION.split(".")[0]:
        raise InputError(f"run_result.json has schema_version {raw.get('schema_version')!r}; this tool expects {RESULT_SCHEMA_VERSION.split('.')[0]}.x")
    try:
        rr = RunResult.model_validate(raw)
        hp = results_dir / "healing.json"
        heals = HealingProposal.model_validate_json(hp.read_text(encoding="utf-8")) if hp.is_file() else HealingProposal(run_id=rr.run_id)
    except ValidationError as exc:
        raise InputError(f"results are not valid: {exc.errors()[0]['loc']} {exc.errors()[0]['msg']}") from exc
    return rr, heals


def environment_of(rr: RunResult, override: str | None) -> str:
    return override or rr.environment.base_url or (rr.environment.origins[0] if rr.environment.origins else "default")


def build_report(results_dir: Path, out_root: Path, history: History, *, environment: str | None = None,
                 app_version: str | None = None, policy: gate.GatePolicy | None = None, generated_dir: str | None = None,
                 coverage_file: Path | None = None, window: int = 30) -> Summary:
    rr, heals = load_results(results_dir)
    env = environment_of(rr, environment)
    coverage = None
    if coverage_file and coverage_file.is_file():
        c = json.loads(coverage_file.read_text(encoding="utf-8")).get("summary", {})
        if "components_total" in c:
            coverage = {"components_total": c["components_total"], "components_covered": c["components_covered"]}
    history.ingest(rr, heals, env, app_version, coverage)
    s = analysis.summarize(rr, heals, history, env, app_version, coverage, window)
    if policy is not None:
        s.verdict = gate.evaluate(s, policy)

    report_dir = out_root / rr.run_id
    report_dir.mkdir(parents=True, exist_ok=True)
    s.links.report = "index.html"
    s.links.evidence_dir = str(results_dir / "evidence")
    mask = _masker()
    (report_dir / "index.html").write_text(mask(render_html(s, rr, heals, results_dir, report_dir, generated_dir)), encoding="utf-8")
    (report_dir / "summary.json").write_text(mask(s.model_dump_json(indent=2)), encoding="utf-8")
    (report_dir / "summary.md").write_text(mask(render_markdown(s)), encoding="utf-8")
    (report_dir / "badges").mkdir(exist_ok=True)
    (report_dir / "badges" / "status.svg").write_text(render_badge(s), encoding="utf-8")
    if (results_dir / "junit.xml").is_file():
        shutil.copyfile(results_dir / "junit.xml", report_dir / "junit.xml")
    (out_root / "trends.json").write_text(json.dumps(analysis.trends(history, env, window), indent=2), encoding="utf-8")
    return s
