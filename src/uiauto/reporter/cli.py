"""Command line: `reporter build | gate | trends | quarantine | prune | schema` (spec P4-FR-50, 51).

Exit codes: 0 gate passed (or no gate set) · 1 gate failed · 3 invalid input.
A run with failing tests does not by itself return non-zero: the gate decides.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from uiauto.reporter import analysis, gate
from uiauto.reporter.build import InputError, build_report, environment_of, load_results
from uiauto.reporter.history import SQLiteHistory, prune_evidence
from uiauto.reporter.models import Summary

app = typer.Typer(add_completion=False, help="AI UI automation - Phase 4 Reporter: reports, trends, flaky tests and the release gate.")
quarantine_app = typer.Typer(add_completion=False, help="Exclude known-flaky tests from the gate (they still run and are reported).")
app.add_typer(quarantine_app, name="quarantine")

HISTORY = typer.Option(Path("history/history.sqlite"), "--history", help="History database")


def _fail(msg: str) -> "typer.Exit":
    typer.echo(f"Error: {msg}")
    return typer.Exit(3)


def _print_verdict(s: Summary) -> None:
    v = s.verdict
    typer.echo(f"Gate   : {v.gate.upper()}" + (f" ({v.reason})" if v.reason else ""))
    for r in v.rules:
        typer.echo(f"  {'ok  ' if r.passed else 'FAIL'} {r.name}  (actual {r.actual}{', ' + r.note if r.note else ''})")


@app.command()
def build(
    results: Path = typer.Argument(..., help="results/ folder written by `automator run`"),
    out: Path = typer.Option(Path("reports"), "--out", "-o", help="Reports folder; one subfolder per run"),
    history: Path = HISTORY,
    policy: Optional[Path] = typer.Option(None, "--gate", help="Gate policy YAML; omit for no gate"),
    environment: Optional[str] = typer.Option(None, "--env", help="Environment name (default: the run's base URL)"),
    app_version: Optional[str] = typer.Option(None, "--app-version", help="Commit or build id of the application"),
    generated: Optional[str] = typer.Option(None, "--generated", help="Path of the generated tests, used in reproduce commands"),
    coverage: Optional[Path] = typer.Option(None, "--coverage", help="coverage.json from the Test Designer"),
    window: int = typer.Option(30, "--window"),
):
    """Ingest a run into history and write index.html, summary.json, summary.md, junit.xml and a badge."""
    try:
        pol = gate.load_policy(policy) if policy else None
        h = SQLiteHistory(history)
        s = build_report(results, out, h, environment=environment, app_version=app_version, policy=pol,
                         generated_dir=generated, coverage_file=coverage, window=window)
    except (InputError, gate.PolicyError) as e:
        raise _fail(str(e))
    t = s.totals
    typer.echo(f"Run    : {s.run_id}  passed={t.passed} healed={t.passed_healed} failed={t.failed} error={t.error} "
               f"flaky={t.flaky} skipped={t.skipped} quarantined={t.quarantined}")
    typer.echo(f"New    : {len(s.regressions)} regression(s), {len(s.fixed)} fixed" + ("  (baseline run)" if s.baseline else ""))
    typer.echo(f"Report : {out / s.run_id / 'index.html'}")
    if policy:
        _print_verdict(s)
        raise typer.Exit(0 if s.verdict.gate == "pass" else 1)


@app.command("gate")
def gate_cmd(
    summary: Path = typer.Argument(..., help="summary.json (or the report folder holding it)"),
    policy: Path = typer.Option(..., "--policy"),
):
    """Apply a gate policy to an existing summary."""
    path = summary / "summary.json" if summary.is_dir() else summary
    try:
        s = Summary.model_validate_json(path.read_text(encoding="utf-8"))
        s.verdict = gate.evaluate(s, gate.load_policy(policy))
    except (OSError, ValueError) as e:
        raise _fail(f"{e}")
    path.write_text(s.model_dump_json(indent=2), encoding="utf-8")
    _print_verdict(s)
    raise typer.Exit(0 if s.verdict.gate == "pass" else 1)


@app.command()
def trends(
    environment: str = typer.Argument(..., help="Environment name as used in `build`"),
    history: Path = HISTORY,
    window: int = typer.Option(30, "--window"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Write trends.json here"),
):
    """Pass rate, durations, flaky tests and heal drift over recent runs."""
    t = analysis.trends(SQLiteHistory(history), environment, window)
    if out:
        out.write_text(json.dumps(t, indent=2), encoding="utf-8")
    for r in t["runs"]:
        typer.echo(f"{r['run_id']}  pass={r['pass_rate']}%  healed={r['heal_rate']}%  {r['duration_s']}s  v={r['app_version'] or '-'}")
    typer.echo(f"Flaky: {', '.join(f'{f['case_id']} ({f['score']})' for f in t['flaky']) or 'none'}")
    typer.echo(f"Drift: {', '.join(d['page'] for d in t['drift'] if d['rising']) or 'none'}")


@quarantine_app.command("add")
def q_add(case_id: str, environment: str = typer.Option(..., "--env"), reason: str = typer.Option("", "--reason"), history: Path = HISTORY):
    SQLiteHistory(history).quarantine_add(environment, case_id, reason)
    typer.echo(f"Quarantined {case_id} in {environment}")


@quarantine_app.command("remove")
def q_remove(case_id: str, environment: str = typer.Option(..., "--env"), history: Path = HISTORY):
    SQLiteHistory(history).quarantine_remove(environment, case_id)
    typer.echo(f"Removed {case_id} from quarantine in {environment}")


@quarantine_app.command("list")
def q_list(environment: str = typer.Option(..., "--env"), history: Path = HISTORY):
    for c, why in SQLiteHistory(history).quarantined(environment).items():
        typer.echo(f"{c}  {why}")


@app.command()
def prune(
    history: Path = HISTORY,
    keep_runs: int = typer.Option(100, "--keep-runs"),
    results: Optional[Path] = typer.Option(None, "--results", help="results/ folder whose old evidence should go"),
    evidence_days: int = typer.Option(30, "--evidence-days"),
):
    """Remove old runs from history and old evidence (evidence first, summaries stay)."""
    if results:
        typer.echo(f"Removed evidence for {prune_evidence(results, evidence_days)} test(s)")
    typer.echo(f"Removed {len(SQLiteHistory(history).prune(keep_runs))} old run(s) from history")


@app.command()
def schema(out: Path = typer.Option(Path("schemas/summary.v1.json"), "--out", "-o")):
    """Export the summary.json JSON Schema (the contract for CI)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(Summary.model_json_schema(), indent=2), encoding="utf-8")
    typer.echo(f"Wrote {out}")


if __name__ == "__main__":
    app()
