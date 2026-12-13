"""Execute a generated suite (spec P3-FR-10..17, 24..32, 41).

Order of work: safety checks, sign in once, run each test in its own browser context (up to `workers`
at a time), retry, collect evidence, then write run_result.json, healing.json and junit.xml.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import platform
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Error as PWError
from playwright.async_api import TimeoutError as PWTimeout

from uiauto.automator.config import AutomatorConfig
from uiauto.automator.models import (
    EXIT_APP_CHANGED, EXIT_CONFIG, EXIT_FAILURES, EXIT_NEEDS_HUMAN, EXIT_OK, Attempt, Environment, ErrorInfo, Heal,
    HealingProposal, RunResult, TestResult, Totals,
)
from uiauto.automator.runtime import ConfigError, GeneratedData, LocatorError, Runtime
from uiauto.browser.auth import AuthHandler, Credentials, SessionStore, auto_sign_in, host_of, origin_of
from uiauto.browser.manager import BrowserManager
from uiauto.core.logging import get_logger
from uiauto.core.runid import local_run_id
from uiauto.explorer.navigation.stabilizer import PageStabilizer

log = get_logger(__name__)


class NeedsHumanAction(Exception):
    pass


def _origin(url: str, base_url: str | None) -> str:
    if base_url:
        return origin_of(base_url)
    return origin_of(url)


def _mapped_url(url: str, base_url: str | None) -> str:
    if not base_url:
        return url
    p = urlparse(url)
    return base_url.rstrip("/") + (p.path or "/") + (f"?{p.query}" if p.query else "")


def safety_check(metas: list[dict], cfg: AutomatorConfig, allow_destructive: bool) -> str | None:
    """Return an error message when the run must be refused (P3-FR-15), else None."""
    origins = {_origin(m["url"], cfg.base_url) for m in metas}
    if cfg.allowed_origins:
        bad = sorted(o for o in origins if o not in cfg.allowed_origins)
        if bad:
            return f"refusing to run: {bad} is not in allowed_origins"
    destructive = [m for m in metas if m["safety"] == "destructive"]
    if destructive:
        if not allow_destructive:
            return f"refusing to run {len(destructive)} destructive case(s) without --allow-destructive"
        bad = sorted(o for o in origins if o not in cfg.non_production_origins)
        if bad:
            return f"refusing to run destructive cases against {bad}: not listed in non_production_origins"
    return None


async def ensure_session(cfg: AutomatorConfig, url: str, creds: Credentials, headless: bool) -> Path | None:
    """Sign in once for the whole run (reuses Phase 1's sign-in and saved sessions)."""
    ecfg = cfg.explorer
    store, handler, stab = SessionStore(ecfg.auth.sessions_dir), AuthHandler(ecfg.auth), PageStabilizer(ecfg.stability)
    origin, host = origin_of(url), host_of(url)
    async with BrowserManager(ecfg.browser, headless=headless) as bm:
        saved = store.session_for(origin)
        ctx = await bm.new_context(saved[1] if saved else None)
        page = await ctx.new_page()
        await page.goto(url, wait_until="domcontentloaded")
        await stab.wait(page)
        if not await handler.needs_sign_in(page, host):
            return saved[1] if saved else None
        if creds.available:
            ok, detail = await auto_sign_in(handler, page, creds, host, stab.wait)
        elif not headless:
            ok = await handler.wait_for_person(page, host)
            detail = "timed out waiting for sign-in"
        else:
            raise NeedsHumanAction("sign-in required: set UIAUTO_USERNAME and UIAUTO_PASSWORD, or sign in once with --headed")
        if not ok:
            raise NeedsHumanAction(f"sign-in did not complete ({detail}). MFA or CAPTCHA cannot be automated: sign in once with --headed")
        return await store.save(ctx, handler.last_idp or host, origin)


def load_tests(gen_dir: Path, metas: list[dict]) -> dict[str, object]:
    sys.path.insert(0, str(gen_dir))
    for k in [k for k in sys.modules if k == "pages" or k.startswith("pages.")]:
        del sys.modules[k]
    funcs: dict[str, object] = {}
    try:
        for module in sorted({m["module"] for m in metas}):
            name = f"uiauto_gen_{abs(hash(str(gen_dir)))}_{module}"
            spec = importlib.util.spec_from_file_location(name, gen_dir / "tests" / f"{module}.py")
            mod = importlib.util.module_from_spec(spec)           # type: ignore[arg-type]
            spec.loader.exec_module(mod)                          # type: ignore[union-attr]
            for m in metas:
                if m["module"] == module:
                    funcs[m["id"]] = getattr(mod, m["func"])
    finally:
        sys.path.remove(str(gen_dir))
    return funcs


def _classify(exc: BaseException) -> tuple[str, str, ErrorInfo]:
    """-> (attempt status, kind, error). `error` status = the test could not run properly, `failed` = behaviour differs."""
    msg = str(exc).strip().splitlines()[0][:400] if str(exc).strip() else type(exc).__name__
    if isinstance(exc, LocatorError):
        return "failed", "locator", ErrorInfo(type=f"locator:{exc.code}", message=msg)
    if isinstance(exc, ConfigError):
        return "error", "config", ErrorInfo(type="config", message=msg)
    if isinstance(exc, asyncio.TimeoutError):
        return "failed", "timeout", ErrorInfo(type="timeout", message="test exceeded its time limit")
    if isinstance(exc, AssertionError):
        return "failed", "assertion", ErrorInfo(type="assertion", message=msg)
    low = str(exc).lower()
    if "net::" in low or "err_connection" in low or "err_name_not_resolved" in low:
        return "error", "navigation", ErrorInfo(type="navigation", message=msg)
    if "target closed" in low or "browser has been closed" in low or "context or browser" in low:
        return "error", "environment", ErrorInfo(type="environment", message=msg)
    if isinstance(exc, PWTimeout):
        return "failed", "timeout", ErrorInfo(type="timeout", message=msg)
    if isinstance(exc, PWError):                     # the browser refused the action: the application did not behave as expected
        return "failed", "action", ErrorInfo(type="action", message=msg)
    return "error", "unknown", ErrorInfo(type="unknown", message=f"{type(exc).__name__}: {msg}")


async def run_suite(gen_dir: Path, cfg: AutomatorConfig, out: Path, *, creds: Credentials | None = None, headed: bool = False,
                    allow_destructive: bool = False, priorities: set[str] | None = None, tags: set[str] | None = None,
                    heal: bool | None = None, run_id: str | None = None,
                    case_ids: set[str] | None = None) -> tuple[RunResult, HealingProposal, int]:
    started = datetime.now(timezone.utc)
    run_id = run_id or local_run_id(started)
    creds = creds or Credentials.from_env()
    heal_on = cfg.heal.enabled if heal is None else heal
    index = json.loads((gen_dir / "cases.json").read_text(encoding="utf-8"))
    metas = [m for m in index["cases"]
             if (not priorities or m["priority"] in priorities) and (not tags or tags & set(m["tags"]))
             and (not case_ids or m["id"] in case_ids)]
    res = RunResult(run_id=run_id, suite_id=index["suite_id"], started_at=started,
                    environment=Environment(base_url=cfg.base_url, workers=cfg.workers, os=platform.platform(),
                                            origins=sorted({_origin(m["url"], cfg.base_url) for m in metas})))
    proposal = HealingProposal(run_id=run_id)
    results_dir = out / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    def finish(status: str, code: int, message: str | None = None):
        res.status, res.message = status, message          # type: ignore[assignment]
        res.finished_at = datetime.now(timezone.utc)
        res.duration_s = round((res.finished_at - started).total_seconds(), 2)
        _write_results(results_dir, res, proposal)
        return res, proposal, code

    if not metas:
        return finish("config_error", EXIT_CONFIG, "no test cases selected")
    err = safety_check(metas, cfg, allow_destructive)
    if err:
        return finish("config_error", EXIT_CONFIG, err)
    old = [m for m in metas if datetime.fromisoformat(m["captured_at"]) < started - timedelta(days=cfg.stale_after_days)]
    stale_note = f"{len({m['page_key'] for m in old})} page model(s) are older than {cfg.stale_after_days} days; healing may be heavy" if old else None

    storage: Path | None = None
    first_auth = next((m for m in metas if m["authenticated"]), None)
    if first_auth:
        try:
            storage = await ensure_session(cfg, _mapped_url(first_auth["url"], cfg.base_url), creds, headless=not headed)
        except NeedsHumanAction as e:
            return finish("needs_human_action", EXIT_NEEDS_HUMAN, str(e))
        except Exception as e:  # noqa: BLE001
            return finish("needs_human_action", EXIT_NEEDS_HUMAN, f"sign-in failed: {type(e).__name__}")

    data = GeneratedData.load(gen_dir)
    funcs = load_tests(gen_dir, metas)
    secrets = [creds.password or ""]
    sem = asyncio.Semaphore(max(1, cfg.workers))
    heals: dict[str, Heal] = {}

    async with BrowserManager(cfg.explorer.browser, headless=not headed) as bm:
        res.environment.browser = bm.version

        async def attempt(meta: dict, n: int) -> tuple[Attempt, list[Heal]]:
            async with sem:
                t0 = time.monotonic()
                ev_dir = results_dir / "evidence" / meta["id"] / f"attempt-{n}"
                ev_rel = lambda p: p.relative_to(results_dir).as_posix()  # noqa: E731
                ctx = await bm.new_context(storage if meta["authenticated"] else None)
                ctx.set_default_timeout(cfg.action_timeout_ms)
                page = await ctx.new_page()
                console: list[str] = []
                page.on("console", lambda m: console.append(f"console.{m.type}: {m.text}") if m.type in ("error", "warning") else None)
                page.on("requestfailed", lambda r: console.append(f"request failed: {r.method} {r.url} ({r.failure})"))
                page.on("pageerror", lambda e: console.append(f"page error: {e}"))
                if cfg.trace != "never":
                    await ctx.tracing.start(screenshots=True, snapshots=True)
                rt = Runtime(page, data, cfg, meta["id"], ev_dir, run_id, heal=heal_on, secrets=secrets)
                status, error, evidence = "passed", None, {}
                try:
                    await asyncio.wait_for(funcs[meta["id"]](rt), cfg.test_timeout_s)
                except BaseException as exc:  # noqa: BLE001
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    status, _kind, error = _classify(exc)
                    error.message = rt.scrub(error.message)
                    error.step_n = next((s.n for s in rt.steps if s.status == "failed"), None)
                if status == "passed" and rt.heals:
                    status = "passed_healed"
                failed = status in ("failed", "error")
                ev_dir.mkdir(parents=True, exist_ok=True)
                try:
                    if failed:
                        p = ev_dir / "screenshot.png"
                        await page.screenshot(path=str(p), full_page=True)
                        evidence["screenshot"] = ev_rel(p)
                    if cfg.trace != "never":
                        if failed or cfg.trace == "always":
                            p = ev_dir / "trace.zip"
                            await ctx.tracing.stop(path=str(p))
                            evidence["trace"] = ev_rel(p)
                        else:
                            await ctx.tracing.stop()
                except Exception:  # noqa: BLE001  (the page may already be gone)
                    pass
                if console:
                    p = ev_dir / "console.log"
                    p.write_text(rt.scrub("\n".join(console)[:20000]), encoding="utf-8")
                    evidence["console"] = ev_rel(p)
                for h in rt.heals:
                    if h.evidence.get("screenshot"):
                        h.evidence["screenshot"] = ev_rel(ev_dir / h.evidence["screenshot"])
                await ctx.close()
                return Attempt(n=n, status=status, duration_s=round(time.monotonic() - t0, 2), error=error,  # type: ignore[arg-type]
                               evidence=evidence, steps=rt.step_results()), rt.heals

        by_id = {m["id"]: m for m in metas}
        results: dict[str, TestResult] = {
            m["id"]: TestResult(case_id=m["id"], title=m["title"], priority=m["priority"], tags=m["tags"], status="skipped")
            for m in metas}
        final_heals: dict[str, list[Heal]] = {}

        async def go(cid: str, n: int) -> None:
            a, hs = await attempt(by_id[cid], n)
            results[cid].attempts.append(a)
            final_heals[cid] = hs

        await asyncio.gather(*(go(cid, 1) for cid in by_id))
        for rnd in range(2, cfg.retries + 2):                    # `retries` applies to any failure
            again = [cid for cid, r in results.items() if r.attempts[-1].status in ("failed", "error")]
            if not again:
                break
            await asyncio.gather(*(go(cid, rnd) for cid in again))
        # infrastructure errors get one retry even when retries=0 (P3-FR-31)
        if cfg.retries == 0:
            again = [cid for cid, r in results.items() if r.attempts[-1].status == "error" and r.attempts[-1].error
                     and r.attempts[-1].error.type in ("navigation", "environment")]
            await asyncio.gather(*(go(cid, 2) for cid in again))

    for cid, r in results.items():
        last = r.attempts[-1]
        first_failed = any(a.status in ("failed", "error") for a in r.attempts[:-1])
        r.status = "flaky" if (last.status in ("passed", "passed_healed") and first_failed) else last.status  # type: ignore[assignment]
        r.duration_s = round(sum(a.duration_s for a in r.attempts), 2)
        for h in final_heals.get(cid, []):
            heals.setdefault(h.id, h)
    res.tests = list(results.values())
    t = Totals()
    for r in res.tests:
        setattr(t, r.status, getattr(t, r.status) + 1)
    res.totals = t
    proposal.heals = list(heals.values())
    healed_tests = sum(1 for r in res.tests if any(h.case_id == r.case_id for h in proposal.heals))
    res.heal_rate = round(healed_tests / len(res.tests), 3) if res.tests else 0.0

    if heal_on and proposal.heals and (len(proposal.heals) > cfg.heal.max_heals_per_run or res.heal_rate > cfg.heal.max_rate):
        return finish("application_changed", EXIT_APP_CHANGED,
                      f"{len(proposal.heals)} locator(s) healed in {healed_tests} of {len(res.tests)} tests: the application has "
                      f"probably changed. Re-explore and regenerate. {stale_note or ''}".strip())
    code = EXIT_FAILURES if (t.failed or t.error) else EXIT_OK        # flaky and healed tests pass the run but are reported
    return finish("completed", code, stale_note)


def _write_results(results_dir: Path, res: RunResult, proposal: HealingProposal) -> None:
    (results_dir / "run_result.json").write_text(res.model_dump_json(indent=2), encoding="utf-8")
    (results_dir / "healing.json").write_text(proposal.model_dump_json(indent=2), encoding="utf-8")
    write_junit(results_dir / "junit.xml", res, proposal)


def write_junit(path: Path, res: RunResult, proposal: HealingProposal) -> None:
    t = res.totals
    root = ET.Element("testsuite", name=res.suite_id, tests=str(len(res.tests)), failures=str(t.failed),
                      errors=str(t.error), skipped=str(t.skipped), time=str(res.duration_s),
                      timestamp=res.started_at.isoformat())
    for r in res.tests:
        tc = ET.SubElement(root, "testcase", classname=res.suite_id, name=f"{r.title} [{r.case_id}]", time=str(r.duration_s))
        last = r.attempts[-1] if r.attempts else None
        if r.status == "failed" and last and last.error:
            ET.SubElement(tc, "failure", message=last.error.message, type=last.error.type).text = last.error.message
        elif r.status == "error" and last and last.error:
            ET.SubElement(tc, "error", message=last.error.message, type=last.error.type).text = last.error.message
        elif r.status == "skipped":
            ET.SubElement(tc, "skipped")
        notes = []
        if r.status == "passed_healed":
            notes += [f"healed ({h.method}): {h.old['value']} -> {h.new['value']}" for h in proposal.heals if h.case_id == r.case_id]
        if r.status == "flaky":
            notes.append(f"flaky: passed after {len(r.attempts)} attempts")
        if notes:
            ET.SubElement(tc, "system-out").text = "\n".join(notes)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
