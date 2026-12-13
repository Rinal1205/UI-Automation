"""Command line: `designer generate | coverage | diff | schema` (spec P2-FR-50)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional

import typer

from uiauto.core.logging import setup_logging
from uiauto.core.models import SCHEMA_VERSION, PageModel
from uiauto.designer.ai_cases import propose_cases
from uiauto.designer.config import load_designer_config
from uiauto.designer.generate import diff_suites, generate_suite, merge_reviewed
from uiauto.designer.models import CoverageReport, SourceRef, TestSuite

app = typer.Typer(add_completion=False, help="AI UI automation - Phase 2 Test Designer: turn Page Models into test cases.")


def _load_page_models(paths: list[Path]) -> tuple[list[PageModel], list[SourceRef]]:
    files: list[Path] = []
    for p in paths:
        if p.is_dir():
            files += sorted(p.glob("pages/*.json")) or sorted(p.glob("*.json"))
        else:
            files.append(p)
    pms, refs = [], []
    for f in files:
        raw = f.read_bytes()
        data = json.loads(raw)
        major = str(data.get("schema_version", "")).split(".")[0]
        if major != SCHEMA_VERSION.split(".")[0]:
            raise typer.BadParameter(f"{f}: PageModel schema_version {data.get('schema_version')!r} is not supported "
                                     f"(expected {SCHEMA_VERSION.split('.')[0]}.x)")
        pms.append(PageModel.model_validate(data))
        refs.append(SourceRef(file=str(f), sha256=hashlib.sha256(raw).hexdigest()))
    if not pms:
        raise typer.BadParameter("no page model files found")
    return pms, refs


@app.command()
def generate(
    inputs: list[Path] = typer.Argument(..., help="Page model JSON files, or a run folder containing pages/"),
    out: Path = typer.Option(Path("designer-out"), "--out", "-o", help="Output folder"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="designer.yaml"),
    ai: bool = typer.Option(False, "--ai", help="Also ask the LLM for extra cases (needs ai settings in the config)"),
    previous: Optional[Path] = typer.Option(None, "--previous", help="Earlier test_suite.json: keep its review decisions and edits"),
    seed: Optional[int] = typer.Option(None, "--seed"),
):
    """Generate test_suite.json and coverage.json."""
    setup_logging("INFO")
    cfg = load_designer_config(config, **({"seed": seed} if seed is not None else {}))
    pms, refs = _load_page_models(inputs)
    suite, cov = generate_suite(pms, cfg, refs)

    if ai:
        from uiauto.ai.client import make_client

        client = make_client(cfg.ai.model_copy(update={"enabled": True}))
        if client is None:
            suite.ai = {"skipped": "AI not configured (set ai.base_url and ai.model)"}
            typer.echo("AI skipped: not configured. Rule-based suite only.")
        else:
            stats, extra = [], []
            for pm in pms:
                cases, s = propose_cases(pm, suite.cases + extra, cfg, client)
                extra += cases
                stats.append(s)
            suite.cases += extra
            suite.source.ai_model = client.model
            suite.ai = {"pages": stats}

    conflicts: list[str] = []
    if previous:
        suite, conflicts = merge_reviewed(suite, TestSuite.model_validate_json(previous.read_text(encoding="utf-8")))
    suite.coverage_summary.cases_total = len(suite.cases)
    cov.summary = suite.coverage_summary

    out.mkdir(parents=True, exist_ok=True)
    (out / "test_suite.json").write_text(suite.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
    (out / "coverage.json").write_text(cov.model_dump_json(indent=2), encoding="utf-8")
    pending = sum(c.review_status in ("pending", "needs_review") for c in suite.cases)
    typer.echo(f"Cases   : {len(suite.cases)} ({pending} need review)")
    typer.echo(f"Coverage: {cov.summary.components_covered}/{cov.summary.components_total} components")
    for c in conflicts:
        typer.echo(f"Conflict: {c}")
    typer.echo(f"Wrote   : {out / 'test_suite.json'}")


@app.command()
def coverage(suite_dir: Path = typer.Argument(..., help="Folder holding coverage.json")):
    """Print the coverage report."""
    rep = CoverageReport.model_validate_json((suite_dir / "coverage.json").read_text(encoding="utf-8"))
    s = rep.summary
    typer.echo(f"{s.components_covered}/{s.components_total} components covered by {s.cases_total} cases")
    for t, v in s.by_type.items():
        typer.echo(f"  {t:<14} {v['covered']:>3}/{v['total']:<3}")
    reasons: dict[str, int] = {}
    for u in rep.uncovered:
        reasons[u.reason] = reasons.get(u.reason, 0) + 1
    typer.echo("Uncovered: " + (", ".join(f"{k}={v}" for k, v in sorted(reasons.items())) or "none"))


@app.command()
def diff(old: Path, new: Path):
    """Compare two test_suite.json files."""
    d = diff_suites(TestSuite.model_validate_json(old.read_text(encoding="utf-8")),
                    TestSuite.model_validate_json(new.read_text(encoding="utf-8")))
    for k, v in d.items():
        typer.echo(f"{k:<10} {len(v)}")
        if k != "unchanged":
            for cid in v:
                typer.echo(f"    {cid}")


@app.command()
def schema(out: Path = typer.Option(Path("schemas/test_suite.v1.json"), "--out", "-o")):
    """Export the TestSuite JSON Schema (the contract for Phase 3)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(TestSuite.model_json_schema(), indent=2), encoding="utf-8")
    typer.echo(f"Wrote {out}")


if __name__ == "__main__":
    app()
