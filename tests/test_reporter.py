"""Phase 4 acceptance tests (docs/specs/04-phase4-reporter.md). Synthetic run results: no browser needed,
except the last test, which runs the whole pipeline on the fixture site."""
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from uiauto.automator.models import Attempt, ErrorInfo, Heal, HealingProposal, RunResult, StepResult, TestResult, Totals
from uiauto.reporter import analysis, gate
from uiauto.reporter.build import InputError, build_report, load_results
from uiauto.reporter.cli import app as rep_app
from uiauto.reporter.history import SQLiteHistory, prune_evidence
from uiauto.reporter.models import Summary

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
ENV = "http://app.test"


def tcase(case_id, status, priority="P1", title=None, err=None, step=2, attempts=None, evidence=None):
    a = attempts or [Attempt(n=1, status="passed" if status in ("passed", "passed_healed") else "failed", duration_s=1.0,
                             error=ErrorInfo(type=err[0], message=err[1], step_n=step) if err else None,
                             evidence=evidence or {}, steps=[StepResult(n=1, action="goto"), StepResult(n=2, action="click", status="failed" if err else "passed", locator_used="page.get_by_role('button')")])]
    return TestResult(case_id=case_id, title=title or f"Case {case_id}", priority=priority, status=status, duration_s=1.0, attempts=a)


def run(run_id, tests, minutes=0, status="completed", finished=True, base=ENV) -> RunResult:
    t = Totals()
    for x in tests:
        setattr(t, x.status, getattr(t, x.status) + 1)
    s = T0 + timedelta(minutes=minutes)
    rr = RunResult(run_id=run_id, suite_id="suite_1", started_at=s, finished_at=s + timedelta(seconds=30) if finished else None,
                   duration_s=30, status=status, totals=t, tests=tests)  # type: ignore[arg-type]
    rr.environment.base_url = base
    return rr


def save(tmp: Path, rr: RunResult, heals: list[Heal] | None = None) -> Path:
    d = tmp / f"results_{rr.run_id}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "run_result.json").write_text(rr.model_dump_json(indent=2), encoding="utf-8")
    (d / "healing.json").write_text(HealingProposal(run_id=rr.run_id, heals=heals or []).model_dump_json(), encoding="utf-8")
    return d


def heal(case_id="c1", status="applied_in_run", page="app_p_authenticated"):
    return Heal(id=f"h_{case_id}", case_id=case_id, component_key=f"{page}::cmp_1", component_id="cmp_1",
                old={"strategy": "test_id", "value": "page.get_by_test_id('a')", "args": {}},
                new={"strategy": "role", "value": "page.get_by_role('button', name='Save')", "args": {}},
                method="fallback", status=status)  # type: ignore[arg-type]


def build(tmp, rr, hist, policy=None, version=None, heals=None, out=None):
    return build_report(save(tmp, rr, heals), out or tmp / "reports", hist, policy=policy, app_version=version)


@pytest.fixture
def hist(tmp_path):
    return SQLiteHistory(tmp_path / "h.sqlite")


# ---- AC-P4-01 report content, offline ---------------------------------------------------------------------
def mixed_run():
    return run("r1", [
        tcase("a", "passed", "P0"), tcase("b", "passed_healed"), tcase("c", "flaky"), tcase("d", "skipped"),
        tcase("e", "failed", "P0", err=("assertion", "Expected 'x' but got 'y'")),
        tcase("f", "failed", err=("locator:component_missing", "Save: not found")),
        tcase("g", "error", err=("navigation", "net::ERR_CONNECTION_REFUSED"))])


def test_report_has_a_section_for_each_kind_and_works_offline(tmp_path, hist):
    s = build(tmp_path, mixed_run(), hist, heals=[heal("b")])
    page = (tmp_path / "reports" / "r1" / "index.html").read_text(encoding="utf-8")
    for h in ("Failures", "Regressions", "Healed locators", "Flaky tests", "All tests"):
        assert f"<h2>{h}" in page
    assert "assertion (1)" in page and "locator (1)" in page and "navigation (1)" in page
    assert not re.search(r"""(src|href)=["']https?:""", page) and "<script" not in page and "@import" not in page
    assert s.totals.passed_healed == 1 and s.totals.flaky == 1 and s.totals.skipped == 1 and s.healing.count == 1
    assert (tmp_path / "reports" / "r1" / "summary.md").is_file() and (tmp_path / "reports" / "trends.json").is_file()


def test_failure_causes_and_screenshot_evidence(tmp_path, hist):          # AC-P4-02
    d = tmp_path / "results_r1"
    (d / "evidence" / "f").mkdir(parents=True)
    (d / "evidence" / "f" / "shot.png").write_bytes(b"\x89PNG fake")
    rr = run("r1", [tcase("f", "failed", err=("locator:component_missing", "gone"), evidence={"screenshot": "evidence/f/shot.png", "trace": "evidence/f/trace.zip"})])
    s = build_report(save(tmp_path, rr), tmp_path / "reports", hist)
    assert s.failures[0].cause == "locator" and s.failures[0].step == 2
    page = (tmp_path / "reports" / "r1" / "index.html").read_text(encoding="utf-8")
    assert "data:image/png;base64," in page and "automator run" in page and "--case f" in page
    assert "trace" in page                                                  # linked, not inlined


def test_missing_evidence_file_does_not_break_the_report(tmp_path, hist):
    rr = run("r1", [tcase("f", "failed", err=("assertion", "x"), evidence={"screenshot": "evidence/f/missing.png"})])
    build_report(save(tmp_path, rr), tmp_path / "reports", hist)
    assert "Evidence not available" in (tmp_path / "reports" / "r1" / "index.html").read_text(encoding="utf-8")


def test_causes_are_classified_from_the_error():
    cases = {("assertion", "m"): "assertion", ("action", "m"): "assertion", ("timeout", "m"): "timeout",
             ("locator:ambiguous_match", "m"): "locator", ("navigation", "m"): "navigation", ("environment", "m"): "environment",
             ("config", "{{creds.default.password}} is not available"): "auth", ("config", "fixture missing"): "data",
             ("weird", "m"): "unknown"}
    for (kind, msg), cause in cases.items():
        assert analysis.classify(tcase("x", "failed", err=(kind, msg)))[0] == cause


# ---- AC-P4-03 regressions ------------------------------------------------------------------------------
def test_regressions_and_fixed_against_previous_run(tmp_path, hist):
    build(tmp_path, run("r1", [tcase("a", "passed"), tcase("b", "failed", err=("assertion", "x")), tcase("c", "passed")], minutes=0), hist)
    s = build(tmp_path, run("r2", [tcase("a", "failed", err=("assertion", "x")), tcase("b", "passed"), tcase("c", "passed")], minutes=10), hist)
    assert [r.case_id for r in s.regressions] == ["a"] and [r.case_id for r in s.fixed] == ["b"] and not s.baseline


def test_first_run_is_a_baseline(tmp_path, hist):
    s = build(tmp_path, run("r1", [tcase("a", "failed", err=("assertion", "x"))]), hist)
    assert s.baseline and not s.regressions
    assert "baseline" in (tmp_path / "reports" / "r1" / "index.html").read_text(encoding="utf-8")


def test_environments_are_never_mixed(tmp_path, hist):
    build(tmp_path, run("r1", [tcase("a", "passed")], minutes=0, base="http://staging"), hist)
    s = build(tmp_path, run("r2", [tcase("a", "failed", err=("assertion", "x"))], minutes=5, base="http://prod"), hist)
    assert s.baseline and not s.regressions


# ---- AC-P4-04 flaky and quarantine ---------------------------------------------------------------------
def test_pass_and_fail_on_the_same_version_is_flaky_and_quarantine_excludes_it(tmp_path, hist):
    build(tmp_path, run("r1", [tcase("a", "passed", "P0"), tcase("b", "passed")], minutes=0), hist, version="v1")
    s = build(tmp_path, run("r2", [tcase("a", "failed", "P0", err=("assertion", "x")), tcase("b", "passed")], minutes=5), hist, version="v1")
    assert [f.case_id for f in s.flaky] == ["a"] and s.rates.p0_pass_rate == 0.0
    hist.quarantine_add(ENV, "a", "known timing issue")
    s2 = build(tmp_path, run("r2", [tcase("a", "failed", "P0", err=("assertion", "x")), tcase("b", "passed")], minutes=5), hist, version="v1",
               policy=gate.GatePolicy(rules=["p0_pass_rate == 100", "failed == 0"]))
    assert s2.verdict.gate == "pass" and s2.totals.quarantined == 1 and s2.totals.failed == 0
    page = (tmp_path / "reports" / "r2" / "index.html").read_text(encoding="utf-8")
    assert "quarantined" in page and "Case a" in page                        # still reported


def test_a_different_version_with_a_changed_result_is_not_flaky(tmp_path, hist):
    build(tmp_path, run("r1", [tcase("a", "passed")], minutes=0), hist, version="v1")
    s = build(tmp_path, run("r2", [tcase("a", "failed", err=("assertion", "x"))], minutes=5), hist, version="v2")
    assert not s.flaky and [r.case_id for r in s.regressions] == ["a"]


def test_tests_reported_flaky_are_listed(tmp_path, hist):
    s = build(tmp_path, run("r1", [tcase("a", "flaky")]), hist)
    assert s.flaky and s.flaky[0].case_id == "a"


# ---- AC-P4-05 / 06 gate ---------------------------------------------------------------------------------
def test_gate_names_the_failing_rule_and_cli_exits_1(tmp_path, hist):
    pol = tmp_path / "gate.yaml"
    pol.write_text("rules:\n  - p0_pass_rate == 100\n  - pass_rate >= 50\n")
    rr = run("r1", [tcase("a", "failed", "P0", err=("assertion", "x")), tcase("b", "passed"), tcase("c", "passed")])
    r = CliRunner().invoke(rep_app, ["build", str(save(tmp_path, rr)), "-o", str(tmp_path / "rep"), "--history", str(tmp_path / "h.sqlite"), "--gate", str(pol)])
    assert r.exit_code == 1 and "FAIL p0_pass_rate == 100" in r.output and "ok   pass_rate >= 50" in r.output
    s = json.loads((tmp_path / "rep" / "r1" / "summary.json").read_text())
    assert s["verdict"]["gate"] == "fail"


def test_gate_passes_and_cli_exits_0(tmp_path):
    pol = tmp_path / "gate.yaml"
    pol.write_text("rules:\n  - failed == 0\n")
    r = CliRunner().invoke(rep_app, ["build", str(save(tmp_path, run("r1", [tcase("a", "passed")]))), "-o", str(tmp_path / "rep"),
                                     "--history", str(tmp_path / "h.sqlite"), "--gate", str(pol)])
    assert r.exit_code == 0 and "Gate   : PASS" in r.output


def test_failing_tests_alone_do_not_fail_the_command_without_a_gate(tmp_path):
    r = CliRunner().invoke(rep_app, ["build", str(save(tmp_path, run("r1", [tcase("a", "failed", err=("assertion", "x"))]))),
                                     "-o", str(tmp_path / "rep"), "--history", str(tmp_path / "h.sqlite")])
    assert r.exit_code == 0


@pytest.mark.parametrize("kw", [dict(finished=False), dict(status="needs_human_action"), dict(status="application_changed"), dict(status="interrupted")])
def test_gate_fails_closed_on_incomplete_or_abnormal_runs(tmp_path, hist, kw):   # AC-P4-06
    s = build(tmp_path, run("r1", [tcase("a", "passed")], **kw), hist, policy=gate.GatePolicy(rules=["failed == 0"]))
    assert s.verdict.gate == "fail" and "closed" in s.verdict.reason
    assert "INCOMPLETE" in (tmp_path / "reports" / "r1" / "index.html").read_text(encoding="utf-8")


def test_no_p0_tests_is_not_a_failure():
    s = Summary(run_id="x", suite_id="x")
    v = gate.evaluate(s, gate.GatePolicy(rules=["p0_pass_rate == 100"]))
    assert v.gate == "pass" and v.rules[0].note == "nothing to measure"


def test_policy_typos_are_rejected_up_front(tmp_path):
    p = tmp_path / "g.yaml"
    p.write_text("rules:\n  - pass_rat >= 95\n")
    with pytest.raises(gate.PolicyError):
        gate.load_policy(p)


def test_new_failures_rule(tmp_path, hist):
    build(tmp_path, run("r1", [tcase("a", "passed")], minutes=0), hist)
    s = build(tmp_path, run("r2", [tcase("a", "failed", err=("assertion", "x"))], minutes=5), hist, policy=gate.GatePolicy(rules=["new_failures == 0"]))
    assert s.verdict.gate == "fail"


# ---- AC-P4-07 idempotent -----------------------------------------------------------------------------------
def test_ingesting_the_same_run_twice_changes_nothing(tmp_path, hist):
    rr = run("r1", [tcase("a", "passed"), tcase("b", "passed_healed")])
    d = save(tmp_path, rr, [heal("b")])
    rr2, hp = load_results(d)
    assert hist.ingest(rr2, hp, ENV, "v1") is True
    snap = [tuple(r) for r in hist.db.execute("SELECT * FROM results ORDER BY case_id")]
    heals1 = hist.db.execute("SELECT COUNT(*) FROM heals").fetchone()[0]
    assert hist.ingest(rr2, hp, ENV, "v1") is False
    assert [tuple(r) for r in hist.db.execute("SELECT * FROM results ORDER BY case_id")] == snap
    assert hist.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1 and hist.db.execute("SELECT COUNT(*) FROM heals").fetchone()[0] == heals1


# ---- AC-P4-08 / 09 secrets and hostile text ------------------------------------------------------------------
def test_secrets_never_reach_any_output(tmp_path, hist, monkeypatch):
    monkeypatch.setenv("UIAUTO_PASSWORD", "s3cret-pw-xyz")
    rr = run("r1", [tcase("a", "failed", err=("assertion", "page showed s3cret-pw-xyz in an error"))])
    build(tmp_path, rr, hist)
    leaks = [str(p) for p in (tmp_path / "reports").rglob("*") if p.is_file() and "s3cret-pw-xyz" in p.read_text(encoding="utf-8", errors="ignore")]
    assert not leaks


def test_hostile_text_is_displayed_not_executed(tmp_path, hist):
    evil = '<script>alert(1)</script><img src=x onerror=alert(2)>'
    rr = run("r1", [tcase("a", "failed", title=evil, err=("assertion", evil))], base="http://app.test")
    build(tmp_path, rr, hist, heals=None)
    page = (tmp_path / "reports" / "r1" / "index.html").read_text(encoding="utf-8")
    assert "<script>alert" not in page and "<img src=x" not in page and "&lt;script&gt;alert(1)" in page
    md = (tmp_path / "reports" / "r1" / "summary.md").read_text(encoding="utf-8")
    assert "<script>" not in md and "<img" not in md


def test_markdown_neutralises_mentions_and_tables():
    from uiauto.reporter.render import _md
    out = _md("ping @everyone | `code` <b>")
    assert "@everyone" not in out and "|" not in out.replace("\\|", "") and "<b>" not in out


# ---- trends, drift, prune ----------------------------------------------------------------------------------
def test_trends_flag_rising_heal_drift(tmp_path, hist):
    for i in range(6):
        hs = [heal(f"c{j}", page="app_orders") for j in range(i)] + [heal("z", page="app_home")]
        tests = [tcase("z", "passed_healed")] + [tcase(f"c{j}", "passed_healed") for j in range(i)]
        build(tmp_path, run(f"r{i}", tests, minutes=i * 10), hist, heals=hs)
    t = analysis.trends(hist, ENV, 30)
    assert len(t["runs"]) == 6
    drift = {d["page"]: d for d in t["drift"]}
    assert drift["app_orders"]["rising"] and not drift["app_home"]["rising"] and t["drift"][0]["page"] == "app_orders"


def test_trends_command_and_empty_state(tmp_path):
    r = CliRunner().invoke(rep_app, ["trends", "http://nothing", "--history", str(tmp_path / "h.sqlite")])
    assert r.exit_code == 0 and "Flaky: none" in r.output


def test_prune_keeps_newest_runs_and_old_evidence_goes_first(tmp_path, hist):
    for i in range(5):
        build(tmp_path, run(f"r{i}", [tcase("a", "passed")], minutes=i * 10), hist)
    assert sorted(hist.prune(2)) == ["r0", "r1", "r2"]
    assert [r["run_id"] for r in hist.runs(ENV, 10)] == ["r3", "r4"]
    ev = tmp_path / "res" / "evidence" / "old"
    ev.mkdir(parents=True)
    assert prune_evidence(tmp_path / "res", 30, now=time.time() + 40 * 86400) == 1 and not ev.exists()


# ---- input validation, schema ---------------------------------------------------------------------------------
def test_missing_or_wrong_version_results_are_rejected(tmp_path):
    with pytest.raises(InputError):
        load_results(tmp_path)
    d = tmp_path / "res"
    d.mkdir()
    (d / "run_result.json").write_text(json.dumps({"schema_version": "2.0"}))
    with pytest.raises(InputError, match="expects 1"):
        load_results(d)
    r = CliRunner().invoke(rep_app, ["build", str(d), "-o", str(tmp_path / "o"), "--history", str(tmp_path / "h.sqlite")])
    assert r.exit_code == 3


def test_committed_summary_schema_matches_model():                          # X-V-03
    p = Path(__file__).resolve().parents[1] / "schemas" / "summary.v1.json"
    assert json.loads(p.read_text(encoding="utf-8")) == Summary.model_json_schema(), "run `reporter schema`"


# ---- P4-NFR-01 size and speed -----------------------------------------------------------------------------------
def test_thousand_test_report_is_small_and_fast(tmp_path, hist):
    tests = [tcase(f"t{i}", "passed") for i in range(990)] + [tcase(f"f{i}", "failed", err=("assertion", "x" * 200)) for i in range(10)]
    t0 = time.monotonic()
    build(tmp_path, run("big", tests), hist)
    page = tmp_path / "reports" / "big" / "index.html"
    assert page.stat().st_size < 25_000_000 and time.monotonic() - t0 < 5


# ---- CI examples (AC-P4-10, partly) ----------------------------------------------------------------------------------
def test_ci_examples_are_valid_yaml_and_use_real_commands():
    root = Path(__file__).resolve().parents[1] / "docs" / "ci"
    gh = yaml.safe_load((root / "github-actions.yml").read_text(encoding="utf-8"))
    steps = gh["jobs"]["ui-tests"]["steps"]
    assert any("uiauto run" in (s.get("run") or "") and "--gate" in s["run"] for s in steps)
    assert any("summary.md" in (s.get("run") or "") for s in steps)
    az = yaml.safe_load((root / "azure-pipelines.yml").read_text(encoding="utf-8"))
    assert any("uiauto run" in (s.get("script") or "") for s in az["steps"])
    policy = gate.load_policy(root / "gate.yaml")
    assert "p0_pass_rate == 100" in policy.rules


# ---- the whole pipeline on the fixture site ----------------------------------------------------------------------------
def test_pipeline_runs_end_to_end_and_the_gate_decides(site, tmp_path):
    out = tmp_path / "out"
    passing = tmp_path / "pass.yaml"
    passing.write_text("rules:\n  - failed == 0\n  - pass_rate >= 100\n")
    from uiauto.pipeline import app as pipe
    cfg = tmp_path / "automator.yaml"
    cfg.write_text(yaml.safe_dump({"explorer": {"browser": {"channel": "chrome"}, "auth": {"sessions_dir": str(tmp_path / "sessions")}},
                                   "base_url": site.app("")}))
    args = ["run", "--url", site.app("/app/heal.html"), "-o", str(out), "-c", str(cfg), "--gate", str(passing), "--app-version", "abc123"]
    r = CliRunner().invoke(pipe, args)
    assert r.exit_code == 0, r.output
    assert "[5/5] report" in r.output and "Gate: PASS" in r.output
    run_dir = next((out / "reports").glob("20*"))
    s = json.loads((run_dir / "summary.json").read_text())
    assert s["verdict"]["gate"] == "pass" and s["app_version"] == "abc123" and s["totals"]["passed"] >= 4
    assert (run_dir / "index.html").is_file() and (run_dir / "junit.xml").is_file()
    # a second run reuses the designed suite and the history shows no regressions
    r2 = CliRunner().invoke(pipe, args)
    assert r2.exit_code == 0 and "cached" in r2.output
    # an impossible gate fails the build even though every test passed
    strict = tmp_path / "strict.yaml"
    strict.write_text("rules:\n  - pass_rate >= 101\n")
    r3 = CliRunner().invoke(pipe, ["run", "--pages", str(next((out / "explore").glob("*/*"))), "-o", str(out), "-c", str(cfg), "--gate", str(strict)])
    assert r3.exit_code == 1 and "Gate: FAIL" in r3.output
