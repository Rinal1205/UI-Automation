"""One command for the whole chain (spec P4-FR-23):

    uiauto run --url https://app.example.com/dashboard --gate gate.yaml

    explore -> design -> generate -> run -> report -> gate

Each stage can be skipped by supplying what it would have produced. The design stage is cached: when the
page models and the designer settings are unchanged, the existing suite is reused. Exit code is the
gate's (0 pass, 1 fail), or 2/3 for a person-needed or configuration problem found along the way.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Optional

import typer

from uiauto.automator import codegen
from uiauto.automator.config import load_automator_config
from uiauto.automator.models import EXIT_CONFIG, EXIT_NEEDS_HUMAN
from uiauto.automator.runner import run_suite
from uiauto.browser.auth import Credentials
from uiauto.core.logging import setup_logging
from uiauto.core.models import PageModel
from uiauto.designer.config import load_designer_config
from uiauto.designer.generate import generate_suite
from uiauto.designer.models import SourceRef, TestSuite
from uiauto.reporter import gate
from uiauto.reporter.build import InputError, build_report
from uiauto.reporter.history import SQLiteHistory

app = typer.Typer(add_completion=False, help="Run the whole pipeline: explore, design, generate, run, report, gate.")


def _design_key(pms: list[PageModel], dcfg) -> str:
    """Hash of what test design depends on. Run ids, timestamps, screenshots and pixel positions are left out,
    so exploring an unchanged app again gives the same key."""
    volatile_page = {"captured_at", "screenshot"}
    parts = []
    for pm in pms:
        d = pm.model_dump(mode="json", exclude={"run_id": True, "components": {"__all__": {"bbox", "dom_ref"}}})
        d["page"] = {k: v for k, v in d["page"].items() if k not in volatile_page}
        parts.append(d)
    return hashlib.sha256(json.dumps([parts, dcfg.model_dump(exclude={"ai"})], sort_keys=True).encode()).hexdigest()


def _stage(n: int, name: str, note: str = "") -> None:
    typer.echo(f"[{n}/5] {name}{' - ' + note if note else ''}")


@app.callback()
def _root() -> None:
    """Whole-pipeline commands."""


@app.command()
def run(
    url: Optional[str] = typer.Option(None, "--url", help="Page to explore (not needed with --pages)"),
    out: Path = typer.Option(Path("uiauto-out"), "--out", "-o"),
    pages: Optional[list[Path]] = typer.Option(None, "--pages", help="Skip exploring: use these page models / run folders"),
    suite: Optional[Path] = typer.Option(None, "--suite", help="Skip designing: use this test_suite.json"),
    gate_policy: Optional[Path] = typer.Option(None, "--gate", help="Gate policy YAML"),
    base_url: Optional[str] = typer.Option(None, "--base-url", help="Run the tests against this origin"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="automator.yaml (also used for the explorer settings)"),
    designer_config: Optional[Path] = typer.Option(None, "--designer-config"),
    history: Optional[Path] = typer.Option(None, "--history", help="History database (default: <out>/history.sqlite)"),
    app_version: Optional[str] = typer.Option(None, "--app-version"),
    workers: Optional[int] = typer.Option(None, "--workers"),
    retries: Optional[int] = typer.Option(None, "--retries"),
    headed: bool = typer.Option(False, "--headed"),
    include_pending: bool = typer.Option(False, "--include-pending"),
):
    """Run the pipeline. Credentials come from UIAUTO_USERNAME / UIAUTO_PASSWORD."""
    setup_logging("WARNING")
    out.mkdir(parents=True, exist_ok=True)
    acfg = load_automator_config(config, base_url=base_url, workers=workers, retries=retries)
    creds = Credentials.from_env()
    try:
        policy = gate.load_policy(gate_policy) if gate_policy else None
    except gate.PolicyError as e:
        typer.echo(f"Error: {e}")
        raise typer.Exit(EXIT_CONFIG)

    # 1. explore
    if pages:
        files: list[Path] = []
        for p in pages:
            files += (sorted(p.glob("pages/*.json")) or sorted(p.glob("*.json"))) if p.is_dir() else [p]
        _stage(1, "explore", f"skipped, using {len(files)} page model(s)")
    else:
        if not url:
            typer.echo("Error: give --url, or --pages to skip exploring")
            raise typer.Exit(EXIT_CONFIG)
        from uiauto.explorer.session import ExplorationSession
        _stage(1, "explore", url)
        ecfg = acfg.explorer.model_copy(update={"output_dir": str(out / "explore")})
        m = asyncio.run(ExplorationSession(ecfg, headless=not headed, credentials=creds).run(url))
        if m.status != "completed":
            typer.echo(f"Explore {m.status}: {'; '.join(m.errors)}")
            raise typer.Exit(EXIT_NEEDS_HUMAN if m.status == "needs_sign_in" else 1)
        run_dir = next((out / "explore").glob("*/" + m.run_id))
        files = [run_dir / pe.file for pe in m.pages]
        typer.echo(f"      {sum(pe.components for pe in m.pages)} components on {len(files)} page state(s)")
    pms = [PageModel.model_validate_json(f.read_text(encoding="utf-8")) for f in files]
    refs = [SourceRef(file=str(f), sha256=hashlib.sha256(f.read_bytes()).hexdigest()) for f in files]

    # 2. design (cached by input hash)
    d_dir = out / "designer"
    d_dir.mkdir(parents=True, exist_ok=True)
    dcfg = load_designer_config(designer_config)
    if suite:
        s = TestSuite.model_validate_json(suite.read_text(encoding="utf-8"))
        _stage(2, "design", f"skipped, using {suite}")
    else:
        key = _design_key(pms, dcfg)
        cache, sp = d_dir / "input.sha256", d_dir / "test_suite.json"
        if sp.is_file() and cache.is_file() and cache.read_text() == key:
            s = TestSuite.model_validate_json(sp.read_text(encoding="utf-8"))
            _stage(2, "design", f"cached ({len(s.cases)} cases; inputs unchanged)")
        else:
            s, cov = generate_suite(pms, dcfg, refs)
            sp.write_text(s.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
            (d_dir / "coverage.json").write_text(cov.model_dump_json(indent=2), encoding="utf-8")
            cache.write_text(key)
            _stage(2, "design", f"{len(s.cases)} cases, {cov.summary.components_covered}/{cov.summary.components_total} components covered")

    # 3. generate
    gen_dir = out / "generated"
    info = codegen.generate(s, pms, gen_dir, include_pending=include_pending)
    _stage(3, "generate", f"{len(info['cases'])} test(s)" + (f", {len(info['skipped'])} skipped" if info["skipped"] else ""))
    if not info["cases"]:
        typer.echo("Error: no approved, enabled cases to run. Review the suite or use --include-pending.")
        raise typer.Exit(EXIT_CONFIG)

    # 4. run
    res, proposal, code = asyncio.run(run_suite(gen_dir, acfg, out, creds=creds, headed=headed))
    t = res.totals
    _stage(4, "run", f"{res.status}: passed={t.passed} healed={t.passed_healed} failed={t.failed} flaky={t.flaky} error={t.error}")
    if res.message:
        typer.echo(f"      {res.message}")

    # 5. report + gate (a run that could not start still gets a report, and the gate fails closed)
    h = SQLiteHistory(history or out / "history.sqlite")
    try:
        summary = build_report(out / "results", out / "reports", h, app_version=app_version, policy=policy,
                               generated_dir=str(gen_dir), coverage_file=d_dir / "coverage.json")
    except InputError as e:
        typer.echo(f"Error: {e}")
        raise typer.Exit(EXIT_CONFIG)
    _stage(5, "report", str(out / "reports" / summary.run_id / "index.html"))
    if policy:
        typer.echo(f"Gate: {summary.verdict.gate.upper()}" + (f" ({summary.verdict.reason})" if summary.verdict.reason else ""))
        raise typer.Exit(0 if summary.verdict.gate == "pass" else 1)
    raise typer.Exit(code)


if __name__ == "__main__":
    app()
