"""Command line: `explorer run <url>`, `explorer schema`."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Optional

import typer

from uiauto.browser.auth import Credentials
from uiauto.core.config import load_config
from uiauto.core.logging import setup_logging
from uiauto.core.models import AppModel, PageModel, RunManifest

app = typer.Typer(add_completion=False, help="AI UI automation - Phase 1 Explorer: find every UI component on a page.")


@app.command()
def run(
    url: str = typer.Argument(..., help="Page to explore, e.g. https://myapp.example.com/dashboard"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="YAML config overriding the defaults"),
    out: Optional[str] = typer.Option(None, "--out", "-o", help="Output folder (default: output/)"),
    headed: bool = typer.Option(False, "--headed", help="Show the Chrome window"),
    verify_logout: bool = typer.Option(False, "--verify-logout", help="Click logout at the end to prove it works"),
    no_screenshots: bool = typer.Option(False, "--no-screenshots", help="Do not save page screenshots"),
    max_pages: Optional[int] = typer.Option(None, "--max-pages", help="Follow links to explore up to this many pages (default 1: just the given page)"),
    max_depth: Optional[int] = typer.Option(None, "--max-depth", help="Link hops from the start page when crawling (default 2)"),
    allow: Optional[list[str]] = typer.Option(None, "--allow", help="Regex: only follow links whose path matches (repeatable)"),
    deny: Optional[list[str]] = typer.Option(None, "--deny", help="Regex: never follow links whose path matches (repeatable)"),
    username: Optional[str] = typer.Option(None, "--username", "-u", help="Email ID (default: $UIAUTO_USERNAME)"),
    log_level: str = typer.Option("INFO", "--log-level"),
):
    """Explore one URL and write Page Model JSON files.

    The password is read from $UIAUTO_PASSWORD only (never from the command line).
    """
    setup_logging(log_level)
    overrides: dict = {}
    if out:
        overrides["output_dir"] = out
    if verify_logout:
        overrides["auth"] = {"verify_logout": True}
    crawl = {k: v for k, v in {"max_pages": max_pages, "max_depth": max_depth, "allow": allow or None, "deny": deny or None}.items() if v is not None}
    if crawl:
        overrides["crawl"] = crawl
    cfg = load_config(config, **overrides)
    creds = Credentials(username or os.environ.get("UIAUTO_USERNAME"), os.environ.get("UIAUTO_PASSWORD"))

    from uiauto.explorer.session import ExplorationSession

    session = ExplorationSession(cfg, headless=not headed, credentials=creds, screenshots=not no_screenshots)
    manifest: RunManifest = asyncio.run(session.run(url))
    typer.echo("")
    typer.echo(f"Status : {manifest.status}")
    typer.echo(f"Sign-in: {manifest.auth.status}" + (f" (session '{manifest.auth.session_used}')" if manifest.auth.session_used else ""))
    for p in manifest.pages:
        typer.echo(f"Page   : {p.state_id:<16} {p.components:>4} components  -> {p.file}")
    if manifest.crawl:
        skipped = ", ".join(f"{k}={v}" for k, v in sorted(manifest.crawl["skipped"].items())) or "none"
        typer.echo(f"Crawl  : {manifest.crawl['visited']} page(s) visited; not followed: {skipped}  -> {manifest.app_model}")
    typer.echo(f"Logout : {'found' if manifest.auth.logout_found else 'not found'}"
               + ("" if manifest.auth.logout_verified is None else f", verified={manifest.auth.logout_verified}"))
    for e in manifest.errors:
        typer.echo(f"Error  : {e}")
    raise typer.Exit(code=0 if manifest.status == "completed" else 1)


@app.command()
def record(
    url: str = typer.Argument(..., help="Application URL to open"),
    name: Optional[str] = typer.Option(None, "--name", "-n", help="Test name (default: from the host)"),
    out: Path = typer.Option(Path("recorded_tests"), "--out", "-o", help="Folder for the generated test"),
):
    """Open a browser, record your clicks/typing/selections, and save a Python + Playwright (pytest) test."""
    from uiauto.recorder.record import record as do_record

    typer.echo("A browser window opens. Perform your steps, then close the window to save the test.")
    try:
        f = do_record(url, out, name)
    except RuntimeError as e:
        typer.echo(str(e))
        raise typer.Exit(code=1)
    typer.echo(f"Saved {f}\nRun it:  cd {out} && pytest {f.name} --headed")


@app.command()
def web(
    host: str = typer.Option("127.0.0.1", "--host", help="Keep 127.0.0.1: the app has no login of its own"),
    port: int = typer.Option(8000, "--port"),
    out: str = typer.Option("output", "--out", "-o", help="Output folder to read and write runs"),
    workdir: str = typer.Option(".", "--workdir", help="Folder to search for test suites, results and reports (the review screens work only inside it)"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the page in your browser"),
):
    """Start the local web app (http://127.0.0.1:8000)."""
    import threading
    import webbrowser

    import uvicorn

    from uiauto.web.server import create_app

    setup_logging("INFO")
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://{host}:{port}")).start()
    uvicorn.run(create_app(out, config, workdir), host=host, port=port, log_level="warning")


@app.command("migrate-run-ids")
def migrate_run_ids(
    folder: Path = typer.Argument(Path("."), help="Folder holding your output, reports and history (default: here)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change and write nothing"),
):
    """Rename old runs (UTC ids) to local-time ids. Safe to run twice. Close the web app first."""
    from uiauto.core.migrate import migrate

    changes = migrate(folder, dry_run=dry_run)
    for c in changes:
        typer.echo(f"{c['kind']:13} {c['where']}: {c['old']} -> {c['new']}")
    if not changes:
        typer.echo("Nothing to change: every run id is already in local time.")
    elif dry_run:
        typer.echo(f"\n{len(changes)} change(s) would be made. Run again without --dry-run to apply them.")
    else:
        typer.echo(f"\n{len(changes)} change(s) made. Every rename is listed in {Path(folder) / 'run-id-migration.json'}.")


@app.command()
def schema(
    out: Path = typer.Option(Path("schemas/page_model.v1.json"), "--out", "-o"),
    app_out: Path = typer.Option(Path("schemas/app_model.v1.json"), "--app-out"),
):
    """Export the Page Model and App Model JSON Schemas (the contract for Phases 2-4)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(PageModel.model_json_schema(), indent=2), encoding="utf-8")
    app_out.parent.mkdir(parents=True, exist_ok=True)
    app_out.write_text(json.dumps(AppModel.model_json_schema(), indent=2), encoding="utf-8")
    typer.echo(f"Wrote {out} and {app_out}")


if __name__ == "__main__":
    app()
