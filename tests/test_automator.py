"""Phase 3 acceptance tests (docs/specs/03-phase3-automator.md).

Pure tests (matching, code generation, safety) run without a browser. End-to-end tests explore a fixture
page, design a suite, generate code and run it against a copy of the site that has been changed.
"""
import json
import os
import re
from pathlib import Path

import pytest

from pipeline_helpers import acfg, design, explore, generate, mutated_site, tree_hash
from fixture_server import FixtureServer
from uiauto.automator import heal_ops, scoring
from uiauto.automator.codegen import KEEP_BEGIN, KEEP_END, SKIP_MARK
from uiauto.automator.runner import run_suite, safety_check
from uiauto.automator.runtime import Runtime
from uiauto.browser.auth import Credentials
from uiauto.core.models import Component, ComponentState, ComponentType as T


# ---------------------------------------------------------------- matching (no browser) -------------
def desc(name, type_="button", attrs=None, parent=None, ordinal=0, role="button", subtype=None):
    return {"type": type_, "subtype": subtype, "role": role, "name": name, "label": None, "text": name, "placeholder": None,
            "attributes": attrs or {}, "parent": parent, "ordinal": ordinal, "row_key": None}


def test_renamed_button_with_same_meaning_matches():
    m = scoring.best_match(desc("Save"), [desc("Save changes"), desc("Cancel", ordinal=1)])
    assert m.index == 0 and m.reason == ""


def test_save_becoming_delete_is_never_healed():                       # AC-P3-04
    m = scoring.best_match(desc("Save"), [desc("Delete")])
    assert m.index is None and m.reason == "meaning_changed"


def test_type_change_is_rejected():
    m = scoring.best_match(desc("Save", "button"), [desc("Save", "link", role="link")])
    assert m.index is None and m.reason == "type_changed"


def test_two_equally_good_candidates_are_ambiguous():
    m = scoring.best_match(desc("Edit"), [desc("Edit"), desc("Edit")])
    assert m.index is None and m.reason == "ambiguous_match"


def test_dropped_attributes_are_a_mild_penalty_changed_ones_count_against():
    old = {"name": "n", "autocomplete": "nickname", "title": "t", "data-testid": "x"}
    dropped = scoring.score(desc("Name", attrs=old), desc("Name", attrs={"autocomplete": "nickname", "title": "t"}))[0]
    changed = scoring.score(desc("Name", attrs=old), desc("Name", attrs={"name": "other", "autocomplete": "zzz", "title": "q"}))[0]
    assert dropped >= 0.85 > changed


def test_nothing_similar_means_component_missing():
    m = scoring.best_match(desc("Save", attrs={"name": "a"}, parent={"type": "form", "name": "F"}),
                           [desc("Save", attrs={"name": "b"}, parent={"type": "table", "name": "T"}, ordinal=5)], min_score=0.97)
    assert m.index is None and m.reason == "component_missing"


# ---------------------------------------------------------------- safety (no browser) --------------
def meta(url="http://app.test/p", safety="safe"):
    return {"url": url, "safety": safety}


def test_origin_not_allowed_is_refused():                              # AC-P3-06
    cfg = acfg(Path("."), allowed_origins=["http://other.test"])
    assert "not in allowed_origins" in safety_check([meta()], cfg, False)


def test_destructive_needs_flag_and_non_production_origin():
    assert "--allow-destructive" in safety_check([meta(safety="destructive")], acfg(Path(".")), False)
    assert "non_production_origins" in safety_check([meta(safety="destructive")], acfg(Path(".")), True)
    ok = acfg(Path("."), non_production_origins=["http://app.test"])
    assert safety_check([meta(safety="destructive")], ok, True) is None


def test_secrets_are_scrubbed_from_text():
    rt = Runtime.__new__(Runtime)
    rt.secrets = ["s3cret-pw-xyz"]
    assert rt.scrub("fill 's3cret-pw-xyz' failed") == "fill '***' failed"


# ---------------------------------------------------------------- end to end ------------------------
HEAL = "/app/heal.html"


async def build(site, tmp):
    files = await explore(site.app(HEAL), tmp)
    suite, _ = design(files, tmp)
    return suite, files, generate(suite, files, tmp)


def results(tmp) -> dict:
    return json.loads((tmp / "results" / "run_result.json").read_text(encoding="utf-8"))


async def test_generated_code_is_clean_and_deterministic(site, tmp_path):   # AC-P3-01, P3-FR-07
    suite, files, gen = await build(site, tmp_path)
    first = tree_hash(gen)
    for py in gen.rglob("*.py"):
        compile(py.read_text(encoding="utf-8"), str(py), "exec")
    tests = "\n".join(p.read_text(encoding="utf-8") for p in (gen / "tests").glob("*.py"))
    assert not re.search(r"get_by_|\.locator\(|css=", tests), "tests must not contain raw selectors (P3-FR-02)"
    assert "await ui.goto" in tests and "page.display_name" in tests
    assert generate(suite, files, tmp_path) == gen and tree_hash(gen) == first


async def test_keep_regions_and_generated_false_survive_regeneration(site, tmp_path):   # AC-P3-10
    suite, files, gen = await build(site, tmp_path)
    t = next((gen / "tests").glob("test_*.py"))
    t.write_text(t.read_text(encoding="utf-8").replace(KEEP_BEGIN + "\n", KEEP_BEGIN + "\n# my hand-written note\n"), encoding="utf-8")
    (gen / "conftest.py").write_text(SKIP_MARK + "\n# mine\n", encoding="utf-8")
    generate(suite, files, tmp_path)
    assert "# my hand-written note" in t.read_text(encoding="utf-8")
    assert (gen / "conftest.py").read_text(encoding="utf-8").endswith("# mine\n")
    assert KEEP_END in t.read_text(encoding="utf-8")


async def test_unchanged_app_passes_without_healing(site, tmp_path):     # AC-P3-02
    _, _, gen = await build(site, tmp_path)
    res, prop, code = await run_suite(gen, acfg(tmp_path, base_url=site.app("")), tmp_path)
    assert code == 0 and res.totals.passed == len(res.tests) >= 4 and not prop.heals
    assert (tmp_path / "results" / "junit.xml").is_file()


async def test_changed_test_id_heals_by_fallback_and_acceptance_sticks(tmp_path):   # AC-P3-03, 07
    with FixtureServer() as orig:
        _, _, gen = await build(orig, tmp_path)
    mutated = mutated_site(tmp_path, "app/heal.html", {'data-testid="display-name"': 'data-testid="display-name-v2"'})
    before = tree_hash(gen)
    with FixtureServer(mutated) as s:
        cfg = acfg(tmp_path, base_url=s.app(""), heal={"max_rate": 1.0, "max_heals_per_run": 99})
        res, prop, code = await run_suite(gen, cfg, tmp_path)
        assert code == 0 and res.totals.passed_healed >= 3 and res.totals.failed == 0
        assert {h.method for h in prop.heals} == {"fallback"}
        assert tree_hash(gen) == before, "a heal must not modify the generated source (P3-FR-25)"
        junit = (tmp_path / "results" / "junit.xml").read_text(encoding="utf-8")
        assert "healed (fallback)" in junit
        # accept one heal per component: afterwards the test is a plain pass
        for h in {h.component_key: h for h in prop.heals}.values():
            heal_ops.accept(gen, tmp_path / "results", h.id)
        assert tree_hash(gen) != before
        res2, prop2, code2 = await run_suite(gen, cfg, tmp_path)
        assert code2 == 0 and res2.totals.passed == len(res2.tests) and not prop2.heals


async def test_relabelled_field_heals_by_rematch(tmp_path):
    with FixtureServer() as orig:
        _, _, gen = await build(orig, tmp_path)
    mutated = mutated_site(tmp_path, "app/heal.html", new_text="""<!doctype html><html><head><title>Heal demo</title></head><body>
<main><h1>Profile</h1><div class="box"><label for="x">Display name (public)</label>
<input id="x" autocomplete="nickname" title="Shown on your profile" maxlength="20"></div>
<button type="button" data-testid="save-btn">Save</button></main></body></html>""")
    with FixtureServer(mutated) as s:
        cfg = acfg(tmp_path, base_url=s.app(""), heal={"max_rate": 1.0, "max_heals_per_run": 99})
        res, prop, code = await run_suite(gen, cfg, tmp_path)
    assert code == 0 and res.totals.passed_healed >= 3, [(r.status, r.attempts[-1].error) for r in res.tests]
    h = prop.heals[0]
    assert h.method == "rematch" and h.score >= 0.85 and h.evidence.get("dom_snippet")


async def test_field_that_changed_meaning_is_not_healed(tmp_path):        # AC-P3-04
    with FixtureServer() as orig:
        _, _, gen = await build(orig, tmp_path)
    mutated = mutated_site(tmp_path, "app/heal.html", new_text="""<!doctype html><html><head><title>Heal demo</title></head><body>
<main><h1>Profile</h1><div><label for="x">Billing address</label><input id="x" maxlength="20"></div>
<button type="button">Save</button></main></body></html>""")
    with FixtureServer(mutated) as s:
        res, prop, code = await run_suite(gen, acfg(tmp_path, base_url=s.app("")), tmp_path)
    failed = [r for r in res.tests if r.status == "failed"]
    assert code == 1 and failed and not prop.heals
    assert all(r.attempts[-1].error.type.startswith("locator:") for r in failed)
    assert any(r.attempts[-1].error.type == "locator:meaning_changed" for r in failed)


async def test_too_many_heals_means_application_changed(tmp_path):        # AC-P3-05
    with FixtureServer() as orig:
        _, _, gen = await build(orig, tmp_path)
    mutated = mutated_site(tmp_path, "app/heal.html", {'data-testid="display-name"': 'data-testid="other"'})
    with FixtureServer(mutated) as s:
        res, _, code = await run_suite(gen, acfg(tmp_path, base_url=s.app("")), tmp_path)   # default budget: 20 % of tests
    assert code == 4 and res.status == "application_changed" and "re-explore" in res.message.lower()


async def test_no_heal_flag_fails_instead_of_healing(tmp_path):
    with FixtureServer() as orig:
        _, _, gen = await build(orig, tmp_path)
    mutated = mutated_site(tmp_path, "app/heal.html", {'data-testid="display-name"': 'data-testid="other"'})
    with FixtureServer(mutated) as s:
        res, prop, code = await run_suite(gen, acfg(tmp_path, base_url=s.app("")), tmp_path, heal=False)
    assert code == 1 and res.totals.failed >= 3 and not prop.heals


async def test_rejected_heal_is_not_proposed_again(tmp_path):
    with FixtureServer() as orig:
        _, _, gen = await build(orig, tmp_path)
    mutated = mutated_site(tmp_path, "app/heal.html", {'data-testid="display-name"': 'data-testid="display-name-v2"'})
    with FixtureServer(mutated) as s:
        cfg = acfg(tmp_path, base_url=s.app(""), heal={"max_rate": 1.0, "max_heals_per_run": 99})
        _, prop, _ = await run_suite(gen, cfg, tmp_path)
        for h in prop.heals:
            heal_ops.reject(gen, tmp_path / "results", h.id)
        # the fallback locator was rejected, but rematch may still find the same element by another locator;
        # what must hold is that the rejected (component, locator) pair never comes back
        _, prop2, _ = await run_suite(gen, cfg, tmp_path)
    rejected = {(r["component_key"], r["new_value"]) for r in json.loads((gen / "healing_rejected.json").read_text())}
    assert rejected and all((h.component_key, h.new["value"]) not in rejected for h in prop2.heals if h.method == "rematch")


async def test_full_pipeline_with_sign_in_on_dashboard(site, tmp_path):   # AC-P3-02 (authenticated), AC-P3-08
    pw = "correct-horse"
    creds = Credentials("ankit@example.com", pw)
    files = await explore(site.app("/app/dashboard.html"), tmp_path, creds)
    suite, _ = design(files, tmp_path)
    gen = generate(suite, files, tmp_path)
    res, prop, code = await run_suite(gen, acfg(tmp_path, base_url=site.app(""), heal={"max_rate": 1.0}), tmp_path, creds=creds)
    bad = [(r.title, r.attempts[-1].error.message) for r in res.tests if r.status in ("failed", "error")]
    assert code == 0 and not bad, bad
    assert res.totals.passed >= 25
    leaks = [str(p) for p in tmp_path.rglob("*") if p.is_file() and p.suffix in (".json", ".py", ".log", ".xml")
             and pw in p.read_text(encoding="utf-8", errors="ignore")]
    assert not leaks, leaks


async def test_missing_credentials_is_needs_human_action(site, tmp_path):    # AC-P3-11
    creds = Credentials("ankit@example.com", "correct-horse")
    files = await explore(site.app("/app/dashboard.html"), tmp_path, creds)
    suite, _ = design(files, tmp_path)
    gen = generate(suite, files, tmp_path)
    (tmp_path / "sessions").unlink() if (tmp_path / "sessions").is_file() else None
    import shutil
    shutil.rmtree(tmp_path / "sessions", ignore_errors=True)
    res, _, code = await run_suite(gen, acfg(tmp_path, base_url=site.app("")), tmp_path, creds=Credentials(None, None))
    assert code == 2 and res.status == "needs_human_action" and res.totals.failed == 0 and not res.tests


async def test_flaky_test_is_reported_flaky(tmp_path):                    # AC-P3-09
    with FixtureServer() as orig:
        _, _, gen = await build(orig, tmp_path)
    counter = tmp_path / "n"
    t = next((gen / "tests").glob("test_*.py"))
    src = t.read_text(encoding="utf-8")
    first = re.search(r"async def (test_tc_\w+)\(ui\):\n(?:.*\n)*?    page = \w+\(ui\)\n", src)
    inject = (f"    import pathlib\n    _c = pathlib.Path({str(counter)!r})\n    _n = int(_c.read_text()) if _c.exists() else 0\n"
              f"    _c.write_text(str(_n + 1))\n    assert _n >= 1, 'fails on the first attempt only'\n")
    t.write_text(src[:first.end()] + inject + src[first.end():], encoding="utf-8")
    with FixtureServer() as s:
        res, _, code = await run_suite(gen, acfg(tmp_path, base_url=s.app(""), retries=1), tmp_path)
    flaky = [r for r in res.tests if r.status == "flaky"]
    assert len(flaky) == 1 and len(flaky[0].attempts) == 2 and code == 0


# ---------------------------------------------------------------- X-V-03 committed schemas -----------
@pytest.mark.parametrize("name,model_path", [("run_result.v1.json", "RunResult"), ("healing_proposal.v1.json", "HealingProposal")])
def test_committed_phase3_schemas_match_models(name, model_path):
    from uiauto.automator import models
    root = Path(__file__).resolve().parents[1] / "schemas"
    assert json.loads((root / name).read_text(encoding="utf-8")) == getattr(models, model_path).model_json_schema(), \
        f"schemas/{name} is stale: run `automator schema`"


def test_a_case_without_a_target_still_gets_its_page_object(tmp_path):
    """'Page loads' and 'Logout' cases target no element. Their test still imports the page object, so it must exist
    (it used to be missing, which made running one such case from the Review screen fail before anything was recorded)."""
    from pathlib import Path
    from uiauto.automator import codegen
    from uiauto.core.models import PageModel
    from uiauto.designer.generate import generate_suite
    sample = Path(__file__).resolve().parents[1] / "samples" / "fixture-run" / "pages"
    pms = [PageModel.model_validate_json(f.read_text(encoding="utf-8")) for f in sorted(sample.glob("*.json"))]
    suite, _ = generate_suite(pms)
    smoke = next(c for c in suite.cases if c.rule == "smoke_load" and not c.targets)
    one = suite.model_copy(update={"cases": [smoke.model_copy(update={"enabled": True, "review_status": "approved"})]})
    info = codegen.generate(one, pms, tmp_path / "gen")
    assert [m["id"] for m in info["cases"]] == [smoke.id]
    page_key = info["cases"][0]["page_key"]
    assert (tmp_path / "gen" / "pages" / f"{page_key}.py").is_file()
    assert f"from pages.{page_key} import" in (tmp_path / "gen" / "tests" / f"test_{page_key}.py").read_text(encoding="utf-8")
