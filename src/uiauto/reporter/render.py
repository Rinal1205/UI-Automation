"""HTML report, Markdown summary and status badge (spec P4-FR-01..05, 22, P4-NFR-01/04).

The HTML report is one file that opens from disk. It loads nothing from the network and runs no script.
Every value that came from the application under test (titles, labels, error text) is escaped.
Status is always written as a word as well as a colour.
"""
from __future__ import annotations

import base64
import html
import os
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

from uiauto.automator.models import HealingProposal, RunResult, TestResult
from uiauto.reporter import diagnose
from uiauto.reporter.models import Summary

MAX_INLINE_IMAGE = 400_000        # bytes per screenshot
MAX_INLINE_TOTAL = 12_000_000     # bytes of screenshots per report (P4-NFR-01)

e = html.escape


def local_stamp(dt) -> str:
    """A start time in this machine's own timezone, e.g. 2026-12-08 22:04:18+05:30.

    Times are stored in UTC, but a person reading a report compares it with their own clock.
    """
    return dt.astimezone().isoformat(sep=" ", timespec="seconds")

CAUSE_HELP = {
    "assertion": "The application behaved differently from the test case",
    "locator": "An element could not be found again, or was ambiguous",
    "timeout": "Something took too long",
    "navigation": "A page could not be loaded",
    "auth": "Sign-in or credentials problem",
    "environment": "The browser or test environment failed",
    "data": "Missing test data or configuration",
    "unknown": "Not classified",
}

CSS = """
:root{--bg:#f6f7f9;--panel:#fff;--ink:#1b2430;--mute:#5d6977;--line:#dde2e8;--ok:#0f6b3f;--okbg:#dff3e8;--bad:#a4261b;--badbg:#fbe4e1;--warn:#8a5a00;--warnbg:#fbefd0;--info:#2b4fa0;--infobg:#e4eafa;--code:#eef1f5}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#0f141a;--panel:#171e27;--ink:#e6ebf1;--mute:#93a0b0;--line:#283240;--ok:#7ddba5;--okbg:#14382a;--bad:#ff9d93;--badbg:#431c18;--warn:#f2c35c;--warnbg:#3d2e0a;--info:#a9bdf2;--infobg:#1c2848;--code:#1e2733}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 system-ui,Segoe UI,sans-serif;padding:0 max(16px,env(safe-area-inset-left,0px))}
main{max-width:1100px;margin:0 auto;padding-block:24px 60px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:28px 0 8px;display:flex;gap:8px;align-items:baseline}h2 small{font-weight:400;color:var(--mute)}
.meta{color:var(--mute);font-size:13px}
.badge{display:inline-block;padding:2px 9px;border-radius:99px;font-weight:600;font-size:12px;border:1px solid currentColor}
.pass{color:var(--ok);background:var(--okbg)}.fail{color:var(--bad);background:var(--badbg)}.warn{color:var(--warn);background:var(--warnbg)}.info{color:var(--info);background:var(--infobg)}
.verdict{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:10px 0}
.totals{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:8px;margin:14px 0}
.t{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:8px 12px}.t b{display:block;font-size:20px;font-variant-numeric:tabular-nums}.t span{color:var(--mute);font-size:12px}
.card,details{background:var(--panel);border:1px solid var(--line);border-radius:8px;margin:6px 0}
details>summary{cursor:pointer;padding:9px 12px;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}details[open]>summary{border-bottom:1px solid var(--line)}
.body{padding:10px 12px}.body p{margin:4px 0}
pre{background:var(--code);padding:8px 10px;border-radius:6px;overflow:auto;white-space:pre-wrap;word-break:break-word;margin:6px 0;font-size:12.5px}
code{background:var(--code);padding:1px 5px;border-radius:4px;font-size:12.5px}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:6px 9px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--mute);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.tw{overflow-x:auto;border:1px solid var(--line);border-radius:8px;background:var(--panel)}
img.shot{max-width:100%;border:1px solid var(--line);border-radius:6px;margin-top:6px}
a{color:var(--info)}a:focus-visible,summary:focus-visible{outline:2px solid var(--info);outline-offset:2px}
.mute{color:var(--mute)}
.sum{display:flex;gap:22px;align-items:center;flex-wrap:wrap;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:14px 18px;margin:14px 0}
.sum svg{flex:none}.sum .totals{flex:1;min-width:260px;margin:0}
.donut text{fill:var(--ink);font:600 15px system-ui,sans-serif}
.tc>summary{gap:10px}.tc>summary .sp{flex:1}.tc.bad{border-left:4px solid var(--bad)}.tc.good{border-left:4px solid var(--ok)}.tc.other{border-left:4px solid var(--warn)}
.tc h4{margin:14px 0 6px;font-size:13px;color:var(--mute);text-transform:uppercase;letter-spacing:.04em}
.kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:6px 18px;margin:4px 0 8px}.kv div{font-size:13px}.kv span{display:block;color:var(--mute);font-size:11.5px;text-transform:uppercase;letter-spacing:.04em}
.failbox{border:1px solid var(--bad);background:var(--badbg);border-radius:8px;padding:8px 12px;margin:8px 0}.failbox h4{color:var(--bad);margin-top:2px}
.steps td.n{width:34px;color:var(--mute);font-variant-numeric:tabular-nums}.steps tr.failed td{background:var(--badbg)}.steps tr.skipped td{color:var(--mute)}
details.shot{display:inline-block;margin:0}details.shot>summary{display:inline-block;padding:1px 9px;border:1px solid var(--line);border-radius:6px;background:var(--code);font-size:12px;cursor:pointer}
details.shot[open]{display:block;border:0;background:none}details.shot[open]>summary{border-bottom:0;margin-bottom:4px}
.toolbar{margin:6px 0;font-size:13px}.toolbar a{margin-right:12px}
footer{margin-top:36px;padding-top:14px;border-top:1px solid var(--line);color:var(--mute);font-size:12.5px;text-align:center}
"""

STATUS_CLASS = {"passed": "pass", "passed_healed": "warn", "flaky": "warn", "failed": "fail", "error": "fail", "skipped": "info"}


def _badge(text: str, cls: str) -> str:
    return f'<span class="badge {cls}">{e(text)}</span>'


def _link(base: Path, results_dir: Path, rel: str) -> str:
    p = os.path.relpath(results_dir / rel, base).replace("\\", "/")
    return quote(p)


def _inline_image(path: Path, budget: list[int]) -> str:
    try:
        size = path.stat().st_size
        if size > MAX_INLINE_IMAGE or budget[0] + size > MAX_INLINE_TOTAL:
            return ""
        budget[0] += size
        return f'<img class="shot" alt="Screenshot taken when the test failed" src="data:image/png;base64,{base64.b64encode(path.read_bytes()).decode()}">'
    except OSError:
        return '<p class="mute">Evidence not available (the screenshot file is missing).</p>'


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in text)


def _inline_file(path: Path, budget: list[int], alt: str) -> str:
    """A picture of any kind (png / jpg) written into the page itself, as long as the budget allows."""
    mime = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    try:
        size = path.stat().st_size
        if size > MAX_INLINE_IMAGE or budget[0] + size > MAX_INLINE_TOTAL:
            return ""
        budget[0] += size
        return f'<img class="shot" alt="{e(alt)}" src="data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}">'
    except OSError:
        return ""


def _donut(parts: list[tuple[int, str]], centre: str) -> str:
    """A ring chart as plain SVG: one arc per (count, colour). No script, no library."""
    total = sum(n for n, _ in parts) or 1
    r, c, off, arcs = 42, 2 * 3.14159265 * 42, 0.0, []
    for n, col in parts:
        if n <= 0:
            continue
        ln = c * n / total
        arcs.append(f'<circle cx="60" cy="60" r="{r}" fill="none" stroke="{col}" stroke-width="16" stroke-dasharray="{ln:.2f} {c - ln:.2f}" '
                    f'stroke-dashoffset="{-off:.2f}" transform="rotate(-90 60 60)"/>')
        off += ln
    if not arcs:
        arcs.append(f'<circle cx="60" cy="60" r="{r}" fill="none" stroke="#9aa5b1" stroke-width="16"/>')
    return (f'<svg class="donut" width="140" height="140" viewBox="0 0 120 120" role="img" aria-label="Pass rate {e(centre)}">'
            + "".join(arcs) + f'<text x="60" y="66" text-anchor="middle">{e(centre)}</text></svg>')


def _test_block(tr: TestResult, s: Summary, rr: RunResult, results_dir: Path, report_dir: Path, budget: list[int]) -> str:
    """One test case, collapsed like a card: its facts, its steps with pictures, and the failure with its likely reasons."""
    bad = tr.status in ("failed", "error")
    cls = "bad" if bad else ("good" if tr.status in ("passed", "passed_healed") else "other")
    a = tr.attempts[-1] if tr.attempts else None
    ev = a.evidence if a else {}
    fail = next((f for f in s.failures if f.case_id == tr.case_id), None)
    label = tr.status.replace("_", " ").title()
    meta = [("Test case", tr.case_id), ("Priority", tr.priority), ("Browser", rr.environment.browser or "n/a"),
            ("Duration", f"{tr.duration_s:.1f}s"), ("Attempts", str(len(tr.attempts)) if tr.attempts else "not run"),
            ("Address", rr.environment.base_url or "n/a")]
    if tr.tags:
        meta.append(("Tags", ", ".join(tr.tags)))
    body = ['<div class="kv">' + "".join(f"<div><span>{e(k)}</span>{e(v)}</div>" for k, v in meta) + "</div>"]

    if bad and a and a.error:
        log = ev.get("log")
        detail = (results_dir / log).read_text(encoding="utf-8", errors="replace")[:diagnose.MAX_LOG] if log and (results_dir / log).is_file() else ""
        why = diagnose.diagnose(fail.cause if fail else "unknown", a.error.message, detail)
        fl = [f'<h4>Failure details</h4><p><b>What happened:</b> {e(why["headline"])}</p>',
              f'<pre>{e(a.error.message)}</pre>']
        if a.error.step_n:
            fl.append(f"<p><b>Failing step:</b> {a.error.step_n}</p>")
        if why["reasons"]:
            fl.append("<p><b>Possible reasons:</b></p><ul>" + "".join(f"<li>{e(r['reason'])}</li>" for r in why["reasons"][:3]) + "</ul>")
        body.append('<div class="failbox">' + "".join(fl) + "</div>")

    steps = a.steps if a else []
    if steps:
        any_time = any(x.duration_s for x in steps)
        rows = []
        for x in steps:
            st = {"passed": ("PASSED", "pass"), "failed": ("FAILED", "fail"), "skipped": ("NOT RUN", "info")}[x.status]
            pic = ""
            if x.screenshot:
                img = _inline_file(results_dir / x.screenshot, budget, f"Page at step {x.n}")
                full = _link(report_dir, results_dir, x.screenshot)
                pic = (f'<details class="shot"><summary>View</summary>{img or "<span class=mute>(too large to include)</span>"}'
                       f' <a href="{full}" target="_blank" rel="noopener">Open full size</a></details>')
            heal = f' <span class="mute">(healed: <code>{e(x.locator_used or "")}</code>)</span>' if x.healed else ""
            rows.append(f'<tr class="{x.status}"><td class="n">{x.n}</td><td>{e(x.action)}{heal}</td><td>{_badge(*st)}</td>'
                        + (f"<td>{x.duration_s:.1f}s</td>" if any_time else "") + f"<td>{pic}</td></tr>")
        body.append('<h4>Steps</h4><div class="tw steps"><table><thead><tr><th>#</th><th>Step</th><th>Result</th>'
                    + ("<th>Time</th>" if any_time else "") + "<th>Screenshot</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")
    elif a is None:
        body.append('<p class="mute">This test did not run.</p>')

    shot = ev.get("screenshot")
    if shot and (results_dir / shot).is_file():
        what = "when it failed" if bad else "at the end of the test"
        img = _inline_file(results_dir / shot, budget, f"Screenshot {what}")
        body.append(f'<h4>Screenshot {what}</h4>' + (img or f'<p><a href="{_link(report_dir, results_dir, shot)}">Open the screenshot</a></p>'))
    links = [f'<a href="{_link(report_dir, results_dir, p)}">{e(k)}</a>' for k, p in ev.items() if k != "screenshot"]
    if links:
        body.append("<p><b>Evidence:</b> " + " · ".join(links) + "</p>")
    if len(tr.attempts) > 1:
        body.append("<p><b>Attempts:</b> " + ", ".join(f"#{x.n} {e(x.status)}" for x in tr.attempts) + "</p>")
    return (f'<details class="tc {cls}" id="tc-{e(_slug(tr.case_id))}"{" open" if bad else ""}><summary>'
            f'<b>{e(tr.title)}</b> <span class="mute">({e(tr.case_id)})</span><span class="sp"></span>'
            f'{_badge(label, STATUS_CLASS.get(tr.status, "info"))} <span class="mute">{tr.duration_s:.1f}s</span></summary>'
            f'<div class="body">{"".join(body)}</div></details>')


def render_html(s: Summary, rr: RunResult, heals: HealingProposal, results_dir: Path, report_dir: Path,
                generated_dir: str | None = None) -> str:
    tests = {t.case_id: t for t in rr.tests}
    gen = generated_dir or "generated"
    budget = [0]
    v = s.verdict
    vcls, vtext = {"pass": ("pass", "GATE PASSED"), "fail": ("fail", "GATE FAILED"), "none": ("info", "NO GATE SET")}[v.gate]
    out = [f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<title>Test report {e(s.run_id)}</title><style>{CSS}</style></head><body><main>']
    out.append(f'<h1>Test report</h1><div class="meta">Run {e(s.run_id)} · suite {e(s.suite_id)} · environment {e(s.environment or "n/a")}'
               f'{" · version " + e(s.app_version) if s.app_version else ""} · {s.duration_s:.1f}s · {e(local_stamp(rr.started_at))}</div>')
    out.append(f'<div class="verdict">{_badge(vtext, vcls)}' + (f'<span>{e(v.reason)}</span>' if v.reason else "") + "</div>")
    if s.incomplete or s.run_status != "completed":
        out.append(f'<div class="card body">{_badge("INCOMPLETE", "warn")} The run ended as <b>{e(s.run_status)}</b>'
                   f'{": " + e(s.message) if s.message else ""}. Results below may be partial.</div>')
    if v.rules:
        rows = "".join(f'<tr><td>{e(r.name)}</td><td>{e(r.expected)}</td><td>{e(str(r.actual))}</td><td>{_badge("pass" if r.passed else "fail", "pass" if r.passed else "fail")}'
                       f'{" " + e(r.note) if r.note else ""}</td></tr>' for r in v.rules)
        out.append(f'<div class="tw"><table><thead><tr><th>Gate rule</th><th>Expected</th><th>Actual</th><th>Result</th></tr></thead><tbody>{rows}</tbody></table></div>')

    t = s.totals
    cells = [("Total", t.total), ("Passed", t.passed), ("Healed", t.passed_healed), ("Failed", t.failed), ("Errors", t.error),
             ("Flaky", t.flaky), ("Skipped", t.skipped), ("Quarantined", t.quarantined)]
    ok_n = t.passed + t.passed_healed + t.flaky
    chart = _donut([(ok_n, "#2e9e63"), (t.failed + t.error, "#d64538"), (t.skipped + t.quarantined, "#e0a42b")],
                   "n/a" if s.rates.pass_rate is None else f"{s.rates.pass_rate:g}%")
    out.append('<div class="sum">' + chart + '<div class="totals">' + "".join(f'<div class="t"><b>{n}</b><span>{l}</span></div>' for l, n in cells) + "</div></div>")
    r = s.rates
    fmt = lambda x: "n/a" if x is None else f"{x}%"  # noqa: E731
    out.append(f'<p class="meta">Pass rate {fmt(r.pass_rate)} · P0 pass rate {fmt(r.p0_pass_rate)} · healed {fmt(r.heal_rate)} · flaky {fmt(r.flake_rate)}'
               + (f' · coverage {s.coverage.components_covered}/{s.coverage.components_total} components' if s.coverage else "") + "</p>")

    # every test case: open the ones that failed
    out.append(f'<h2>Test cases <small>{len(rr.tests)}</small></h2>')
    if rr.tests:
        order = sorted(rr.tests, key=lambda x: (x.status not in ("failed", "error"), x.status != "flaky"))      # failures first, then flaky, then the rest in run order
        out.append("".join(_test_block(tr, s, rr, results_dir, report_dir, budget) for tr in order))
    else:
        out.append('<div class="card body mute">No tests in this run.</div>')

    # failures, grouped by cause
    out.append(f'<h2>Failures <small>{len(s.failures)}</small></h2>')
    if not s.failures:
        out.append('<div class="card body">No failures.</div>')
    groups: dict[str, list] = defaultdict(list)
    for f in s.failures:
        groups[f.cause].append(f)
    for cause, items in groups.items():
        out.append(f'<h3 class="mute" style="font-size:13px;margin:14px 0 4px">{e(cause)} ({len(items)}): {e(CAUSE_HELP[cause])}</h3>')
        for f in items:
            tr = tests.get(f.case_id)
            ev = (tr.attempts[-1].evidence if tr and tr.attempts else {})
            body = [f'<p><b>Failing step:</b> {f.step if f.step else "n/a"}</p><pre>{e(f.message)}</pre>']
            lg = ev.get("log")
            detail = (results_dir / lg).read_text(encoding="utf-8", errors="replace")[:diagnose.MAX_LOG] if lg and (results_dir / lg).is_file() else ""
            why = diagnose.diagnose(f.cause, f.message, detail)
            body.insert(0, f'<p><b>Possible reason:</b> {e(why["headline"])}</p>'
                           + "<ul>" + "".join(f'<li>{e(r["reason"])}</li>' for r in why["reasons"][:2]) + "</ul>")
            if "screenshot" in ev:
                body.append(_inline_image(results_dir / ev["screenshot"], budget))
            links = [f'<a href="{_link(report_dir, results_dir, p)}">{e(k)}</a>' for k, p in ev.items() if k != "screenshot"]
            if links:
                body.append("<p>Evidence: " + " · ".join(links) + "</p>")
            if tr and len(tr.attempts) > 1:
                body.append("<p><b>Attempts:</b> " + ", ".join(f"#{a.n} {e(a.status)}" for a in tr.attempts) + "</p>")
            steps = tr.attempts[-1].steps if tr and tr.attempts else []
            if steps:
                body.append('<div class="tw"><table><thead><tr><th>#</th><th>Action</th><th>Result</th><th>Locator used</th></tr></thead><tbody>'
                            + "".join(f'<tr><td>{x.n}</td><td>{e(x.action)}</td><td>{e(x.status)}{" (healed)" if x.healed else ""}</td>'
                                      f'<td>{"<code>" + e(x.locator_used) + "</code>" if x.locator_used else ""}</td></tr>' for x in steps) + "</tbody></table></div>")
            body.append(f'<p>Reproduce: <code>automator run {e(gen)} --case {e(f.case_id)} --headed</code></p>')
            q = " " + _badge("quarantined", "info") if f.quarantined else ""
            out.append(f'<details><summary>{_badge("FAILED", "fail")}{q} <b>{e(f.title)}</b> <span class="mute">{e(f.priority)} · {e(f.case_id)}</span></summary>'
                       f'<div class="body">{"".join(body)}</div></details>')

    def names(items) -> str:
        return "".join(f'<li>{e(i.title)} <span class="mute">{e(i.case_id)}</span></li>' for i in items)

    out.append(f'<h2>Regressions <small>{len(s.regressions)}</small></h2>')
    out.append(f'<div class="card body"><ul>{names(s.regressions)}</ul></div>' if s.regressions else
               '<div class="card body mute">' + ("No earlier run to compare with (this is the baseline)." if s.baseline else "None since the previous run.") + "</div>")
    if s.fixed:
        out.append(f'<h2>Fixed since the previous run <small>{len(s.fixed)}</small></h2><div class="card body"><ul>{names(s.fixed)}</ul></div>')

    out.append(f'<h2>Healed locators <small>{s.healing.count}</small></h2>')
    if heals.heals:
        rows = "".join(f'<tr><td>{e(h.case_id)}</td><td>{e(h.method)}</td><td>{"" if h.score is None else f"{h.score:.2f}"}</td>'
                       f'<td><code>{e(h.old["value"])}</code></td><td><code>{e(h.new["value"])}</code></td><td>{e(h.status)}</td></tr>' for h in heals.heals)
        out.append('<div class="tw"><table><thead><tr><th>Case</th><th>Method</th><th>Score</th><th>Old locator</th><th>New locator</th><th>Status</th></tr></thead>'
                   f'<tbody>{rows}</tbody></table></div><p class="meta">Review with <code>automator heal apply|reject &lt;id&gt;</code>. Heals are not applied to the source until accepted.</p>')
    else:
        out.append('<div class="card body mute">No locator needed healing.</div>')

    if s.flaky:
        out.append(f'<h2>Flaky tests <small>{len(s.flaky)}</small></h2><div class="tw"><table><thead><tr><th>Test</th><th>Flake score</th><th></th></tr></thead><tbody>'
                   + "".join(f'<tr><td>{e(f.title)} <span class="mute">{e(f.case_id)}</span></td><td>{f.score}</td><td>{_badge("quarantined", "info") if f.quarantined else ""}</td></tr>' for f in s.flaky)
                   + "</tbody></table></div>")

    out.append(f'<h2>All tests <small>{len(rr.tests)}</small></h2><div class="tw"><table><thead><tr><th>Status</th><th>Priority</th><th>Test</th><th>Time</th><th>Attempts</th></tr></thead><tbody>')
    for tr in rr.tests:
        out.append(f'<tr><td>{_badge(tr.status.replace("_", " "), STATUS_CLASS.get(tr.status, "info"))}</td><td>{e(tr.priority)}</td>'
                   f'<td>{e(tr.title)} <span class="mute">{e(tr.case_id)}</span></td><td>{tr.duration_s:.1f}s</td><td>{len(tr.attempts)}</td></tr>')
    out.append("</tbody></table></div>")
    out.append(f'<footer>Report generated by AI UI Automation at {e(local_stamp(s.generated_at))}'
               f' · {e(rr.environment.browser or "browser n/a")}{" · " + e(rr.environment.os) if rr.environment.os else ""}</footer></main></body></html>')
    return "".join(out)


def render_markdown(s: Summary) -> str:
    v = s.verdict
    icon = {"pass": "PASS", "fail": "FAIL", "none": "NO GATE"}[v.gate]
    t, r = s.totals, s.rates
    lines = [f"### Test run {s.run_id}: {icon}", ""]
    if v.reason:
        lines += [f"{v.reason}", ""]
    lines += [f"- **{t.passed + t.passed_healed + t.flaky} of {t.total - t.skipped - t.quarantined}** passed"
              f" (healed {t.passed_healed}, flaky {t.flaky}, failed {t.failed}, errors {t.error}, quarantined {t.quarantined})",
              f"- Pass rate {r.pass_rate if r.pass_rate is not None else 'n/a'}%, P0 {r.p0_pass_rate if r.p0_pass_rate is not None else 'n/a'}%",
              f"- {len(s.regressions)} new failure(s), {len(s.fixed)} fixed, {s.healing.count} healed locator(s)"]
    if v.rules:
        lines += ["", "| Rule | Actual | Result |", "| --- | --- | --- |"]
        lines += [f"| `{x.name}` | {x.actual if x.actual is not None else 'n/a'} | {'pass' if x.passed else 'FAIL'} |" for x in v.rules]
    if s.failures:
        lines += ["", "**Failures**"]
        lines += [f"- [{f.priority}] {_md(f.title)} ({f.cause}): {_md(f.message[:140])}" for f in s.failures[:15]]
        if len(s.failures) > 15:
            lines.append(f"- … and {len(s.failures) - 15} more")
    return "\n".join(lines) + "\n"


def _md(text: str) -> str:
    """Page-derived text goes into PR comments: neutralise markup and mentions."""
    return text.replace("|", "\\|").replace("`", "'").replace("<", "&lt;").replace(">", "&gt;").replace("@", "@​").replace("\n", " ")


def render_badge(s: Summary) -> str:
    t = s.totals
    ok = t.passed + t.passed_healed + t.flaky
    n = max(0, t.total - t.skipped - t.quarantined)
    colour = "#2e7d32" if s.verdict.gate == "pass" or (s.verdict.gate == "none" and t.failed + t.error == 0) else "#b3261e"
    label = f"{ok}/{n} passed"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="150" height="20" role="img" aria-label="tests: {label}">'
            f'<rect width="50" height="20" fill="#555"/><rect x="50" width="100" height="20" fill="{colour}"/>'
            f'<g fill="#fff" font-family="Verdana,sans-serif" font-size="11"><text x="8" y="14">tests</text><text x="58" y="14">{label}</text></g></svg>')
