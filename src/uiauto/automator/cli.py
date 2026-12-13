"""Command line: `automator generate | run | heal | schema` (spec P3-FR-40, 41).

Exit codes: 0 all passed (healed and flaky tests are warned) · 1 test failures · 2 needs a person
(MFA / sign-in) · 3 configuration or safety refusal · 4 application changed (too many heals).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Optional

import typer

from uiauto.automator import codegen, heal_ops
from uiauto.automator.config import load_automator_config
from uiauto.automator.models import EXIT_CONFIG, HealingProposal, RunResult
from uiauto.core.logging import setup_logging
from uiauto.core.models import PageModel
from uiauto.designer.models import TestSuite

app = typer.Typer(add_completion=False, help="AI UI automation - Phase 3 Automator: generate, run and heal Playwright tests.")
heal_app = typer.Typer(add_completion=False, help="Review locator heals from the last run.")
app.add_typer(heal_app, name="heal")


def _load_pms(suite: TestSuite, pages: list[Path] | None) -> list[PageModel]:
    files: list[Path] = []
    if pages:
        for p in pages:
            files += sorted(p.glob("pages/*.json")) or sorted(p.glob("*.json")) if p.is_dir() else [p]
    else:
        files = [Path(r.file) for r in suite.source.page_models]
    missing = [f for f in files if not f.is_file()]
    if missing:
        raise typer.BadParameter(f"page model file(s) not found: {', '.join(map(str, missing))}. Pass --pages <run folder>.")
    return [PageModel.model_validate_json(f.read_text(encoding="utf-8")) for f in files]


def _suite_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _generate(suite_path: Path, out: Path, pages: list[Path] | None, include_pending: bool,
              priority: str | None, tag: str | None) -> dict:
    suite = TestSuite.model_validate_json(suite_path.read_text(encoding="utf-8"))
    info = codegen.generate(
        suite, _load_pms(suite, pages), out, include_pending=include_pending,
        priorities=set(priority.split(",")) if priority else None, tags=set(tag.split(",")) if tag else None,
        source_hash=_suite_hash(suite_path))
    typer.echo(f"Generated {len(info['cases'])} test(s) in {out}")
    for s in info["skipped"]:
        typer.echo(f"Skipped {s['case_id']}: {s['reason']}")
    return info


@app.command()
def generate(
    suite: Path = typer.Argument(..., help="test_suite.json from the Test Designer"),
    out: Path = typer.Option(Path("automator-out/generated"), "--out", "-o"),
    pages: Optional[list[Path]] = typer.Option(None, "--pages", help="Page model files or run folders (default: the ones the suite names)"),
    include_pending: bool = typer.Option(False, "--include-pending", help="Also generate cases still awaiting review"),
    priority: Optional[str] = typer.Option(None, "--priority", help="e.g. P0,P1"),
    tag: Optional[str] = typer.Option(None, "--tag"),
):
    """Generate Playwright tests from approved cases."""
    setup_logging("WARNING")
    _generate(suite, out, pages, include_pending, priority, tag)


@app.command()
def run(
    source: Path = typer.Argument(..., help="test_suite.json (generates first) or a generated/ folder"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Output folder (default automator-out)"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="automator.yaml"),
    pages: Optional[list[Path]] = typer.Option(None, "--pages"),
    base_url: Optional[str] = typer.Option(None, "--base-url", help="Run against this origin instead of the one in the suite"),
    headed: bool = typer.Option(False, "--headed"),
    workers: Optional[int] = typer.Option(None, "--workers"),
    retries: Optional[int] = typer.Option(None, "--retries"),
    heal: bool = typer.Option(True, "--heal/--no-heal"),
    priority: Optional[str] = typer.Option(None, "--priority", help="e.g. P0,P1"),
    tag: Optional[str] = typer.Option(None, "--tag"),
    case: Optional[str] = typer.Option(None, "--case", help="Run only these case ids (comma separated)"),
    include_pending: bool = typer.Option(False, "--include-pending"),
    allow_destructive: bool = typer.Option(False, "--allow-destructive"),
    log_level: str = typer.Option("WARNING", "--log-level"),
):
    """Run a suite. Credentials come from UIAUTO_USERNAME / UIAUTO_PASSWORD."""
    from uiauto.automator.runner import run_suite

    setup_logging(log_level)
    cfg = load_automator_config(config, base_url=base_url, workers=workers, retries=retries)
    out = out or Path("automator-out")
    if source.is_dir():
        gen_dir = source
        out = out if out != Path("automator-out") else source.parent
    else:
        gen_dir = out / "generated"
        _generate(source, gen_dir, pages, include_pending, priority, tag)
    if not (gen_dir / "cases.json").is_file():
        typer.echo(f"{gen_dir} does not look like a generated folder (no cases.json)")
        raise typer.Exit(EXIT_CONFIG)

    res, proposal, code = asyncio.run(run_suite(
        gen_dir, cfg, out, headed=headed, allow_destructive=allow_destructive, heal=heal,
        priorities=set(priority.split(",")) if priority else None, tags=set(tag.split(",")) if tag else None,
        case_ids=set(case.split(",")) if case else None))
    t = res.totals
    typer.echo(f"\nStatus : {res.status}" + (f" - {res.message}" if res.message else ""))
    typer.echo(f"Tests  : {len(res.tests)}  passed={t.passed} healed={t.passed_healed} failed={t.failed} "
               f"flaky={t.flaky} error={t.error} skipped={t.skipped}")
    for r in res.tests:
        if r.status in ("failed", "error"):
            e = r.attempts[-1].error
            typer.echo(f"  {r.status.upper():6} {r.case_id} {r.title}\n         {e.type}: {e.message}" if e else f"  {r.status.upper()} {r.case_id}")
    for h in proposal.heals:
        typer.echo(f"  HEAL {h.id} [{h.method}] {h.case_id}: {h.old['value']}  ->  {h.new['value']}")
    typer.echo(f"Results: {out / 'results' / 'run_result.json'}")
    raise typer.Exit(code)


@heal_app.command("list")
def heal_list(results: Path = typer.Argument(Path("automator-out/results"), help="results folder")):
    """List heals from the last run."""
    for h in heal_ops.list_heals(results):
        typer.echo(f"{h.id}  {h.status:15} {h.method:8} score={h.score}  {h.case_id}\n    {h.old['value']}\n -> {h.new['value']}")


@heal_app.command("apply")
def heal_apply(heal_id: str, out: Path = typer.Option(Path("automator-out"), "--out", "-o")):
    """Accept a heal: the healed locator becomes primary in generated/locators.json (a reviewable diff)."""
    typer.echo(heal_ops.accept(out / "generated", out / "results", heal_id))


@heal_app.command("reject")
def heal_reject(heal_id: str, out: Path = typer.Option(Path("automator-out"), "--out", "-o")):
    """Reject a heal so it is not proposed again."""
    heal_ops.reject(out / "generated", out / "results", heal_id)
    typer.echo(f"Rejected {heal_id}")


@app.command()
def schema(out: Path = typer.Option(Path("schemas"), "--out", "-o", help="Folder for the schema files")):
    """Export the RunResult and HealingProposal JSON Schemas (the contract for Phase 4)."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "run_result.v1.json").write_text(json.dumps(RunResult.model_json_schema(), indent=2), encoding="utf-8")
    (out / "healing_proposal.v1.json").write_text(json.dumps(HealingProposal.model_json_schema(), indent=2), encoding="utf-8")
    typer.echo(f"Wrote {out / 'run_result.v1.json'} and {out / 'healing_proposal.v1.json'}")


if __name__ == "__main__":
    app()
