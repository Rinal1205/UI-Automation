"""Phase 2 acceptance tests (docs/specs/02-phase2-test-designer.md). Offline: no browser, no LLM."""
import json
import os
from pathlib import Path

import pytest

from uiauto.ai.client import AIUnavailable
from uiauto.core.models import Component, ComponentState, ComponentType as T, Locator, PageInfo, PageModel
from uiauto.designer.ai_cases import propose_cases
from uiauto.designer.config import DesignerConfig
from uiauto.designer.generate import diff_suites, generate_suite, merge_reviewed
from uiauto.designer.models import TestSuite

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "fixture-run" / "pages"


def load_samples() -> list[PageModel]:
    return [PageModel.model_validate_json(p.read_text(encoding="utf-8")) for p in sorted(SAMPLES.glob("*.json"))]


def comp(cid, type_, name, *, subtype=None, props=None, required=None, visible=True, enabled=True,
         parent=None, children=None, hint=None, resolved=True, attrs=None) -> Component:
    return Component(
        id=cid, type=type_, subtype=subtype, accessible_name=name, label=name, tag="input", attributes=attrs or {},
        state=ComponentState(visible=visible, enabled=enabled, required=required), properties=props or {},
        parent_id=parent, children=children or [], role_hint=hint,
        locators=[Locator(strategy="role", value="x", args={"kind": "role", "role": "textbox", "name": name},
                          unique=True, stability=0.9, primary=True)] if resolved else [],
        locator_status="resolved" if resolved else "unresolved")


def page(*comps, state="authenticated", url="http://app.test/p", title="P") -> PageModel:
    return PageModel(run_id="r", page=PageInfo(url=url, url_pattern="/p", title=title, state_id=state, fingerprint="sha1:x"),
                     components=list(comps))


class Fake:
    model = "fake-1"

    def __init__(self, reply=None, exc=None):
        self.reply, self.exc = reply, exc

    def complete_json(self, system, user, schema):
        if self.exc:
            raise self.exc
        return schema.model_validate(self.reply)


# --- AC-P2-01 deterministic ----------------------------------------------------------------------
def test_same_input_gives_identical_suite():
    a, _ = generate_suite(load_samples(), DesignerConfig(seed=7))
    b, _ = generate_suite(load_samples(), DesignerConfig(seed=7))
    da, db = a.model_dump(mode="json"), b.model_dump(mode="json")
    da.pop("generated_at"), db.pop("generated_at")
    assert da == db and len(a.cases) > 20


def test_case_ids_are_unique_and_stable_when_other_components_change():
    full = page(comp("a", T.TEXT_INPUT, "Name", subtype="text"), comp("b", T.TEXT_INPUT, "City", subtype="text"))
    less = page(comp("a", T.TEXT_INPUT, "Name", subtype="text"))
    s1, _ = generate_suite([full]); s2, _ = generate_suite([less])
    ids1 = {c.id for c in s1.cases}
    assert len(ids1) == len(s1.cases)
    assert {c.id for c in s2.cases if c.targets == ["a"]} <= ids1       # unchanged case keeps its id


# --- AC-P2-02 boundaries --------------------------------------------------------------------------
def test_maxlength_boundary_cases():
    pm = page(comp("t", T.TEXT_INPUT, "Code", subtype="text", props={"maxlength": "20"}, required=True))
    s, _ = generate_suite([pm])
    by = {c.title: c for c in s.cases}
    exact = by["'Code' accepts exactly 20 characters"]
    over = by["'Code' limits input to 20 characters"]
    assert exact.steps[1].data.value == "abcdefghij" * 2
    assert len(over.steps[1].data.value) == 21 and over.steps[2].expect.value == "abcdefghij" * 2


def test_number_min_max_boundaries():
    pm = page(comp("n", T.TEXT_INPUT, "Qty", subtype="number", props={"min": "1", "max": "10", "input_type": "number"}))
    s, _ = generate_suite([pm])
    vals = {c.steps[1].data.value: c.steps[2].expect.value for c in s.cases if c.rule == "text_input" and c.type == "boundary"}
    assert vals == {"1": "valid", "0": "invalid", "10": "valid", "11": "invalid"}


# --- AC-P2-03 coverage -----------------------------------------------------------------------------
def test_coverage_explains_every_uncovered_component():
    s, cov = generate_suite(load_samples())
    assert cov.summary.components_covered + len(cov.uncovered) == cov.summary.components_total
    assert all(u.reason for u in cov.uncovered)
    for t in ("text_input", "form", "tab", "table", "modal", "accordion", "radio", "switch", "date_picker", "file_upload"):
        v = cov.summary.by_type[t]
        assert v["covered"] / v["total"] >= 0.8, (t, v)


def test_unresolved_and_hidden_components_are_not_targeted():
    pm = page(comp("u", T.TEXT_INPUT, "Ghost", resolved=False), comp("h", T.TEXT_INPUT, "Hidden", visible=False))
    s, cov = generate_suite([pm])
    assert not any(t in ("u", "h") for c in s.cases for t in c.targets)
    reasons = {u.component_id: u.reason for u in cov.uncovered}
    assert reasons == {"u": "untestable_unresolved_locator", "h": "hidden_or_disabled"}


# --- AC-P2-04 destructive --------------------------------------------------------------------------
def test_destructive_controls_are_disabled_cases():
    pm = page(comp("d", T.BUTTON, "Delete account", subtype="button"))
    s, _ = generate_suite([pm])
    d = [c for c in s.cases if c.targets == ["d"]]
    assert d and all(c.safety == "destructive" and not c.enabled and c.review_status == "needs_review" for c in d)


def test_destructive_submit_button_is_disabled():
    form = comp("f", T.FORM, "Order", children=["i", "b"])
    pm = page(form, comp("i", T.TEXT_INPUT, "Note", subtype="text", parent="f", required=True),
              comp("b", T.BUTTON, "Place order", subtype="submit", parent="f"))
    s, _ = generate_suite([pm])
    sub = [c for c in s.cases if c.rule == "form_submit"]
    assert sub and all(not c.enabled for c in sub)


# --- AC-P2-08 secrets and PII ------------------------------------------------------------------------
def test_no_password_or_real_looking_pii_in_output(monkeypatch):
    monkeypatch.setenv("UIAUTO_PASSWORD", "s3cret-pw-xyz")
    s, cov = generate_suite(load_samples())
    blob = s.model_dump_json() + cov.model_dump_json()
    assert "s3cret-pw-xyz" not in blob
    import re
    emails = set(re.findall(r"[\w.+{}-]+@[\w.-]+", blob))
    assert all(e.endswith("@example.com") for e in emails), emails


def test_login_uses_credential_references():
    form = comp("f", T.FORM, "Sign in", hint="login_form", children=["u", "p", "s"])
    pm = page(form, comp("u", T.TEXT_INPUT, "Email", hint="username", parent="f"),
              comp("p", T.TEXT_INPUT, "Password", subtype="password", hint="password", parent="f"),
              comp("s", T.BUTTON, "Sign in", hint="login_submit", parent="f"), state="login")
    s, _ = generate_suite([pm])
    login = [c for c in s.cases if c.rule == "login"]
    assert {c.title for c in login} >= {"Login succeeds with valid credentials", "Login is blocked when fields are empty"}
    vals = [st.data.value for c in login for st in c.steps if st.data]
    assert "{{creds.default.password}}" in vals
    wrong = next(c for c in login if c.title.startswith("Login fails"))
    assert wrong.review_status == "needs_review"          # may lock a real account


# --- AI cases (AC-P2-05, 09) ------------------------------------------------------------------------
def base_page():
    return page(comp("a", T.TEXT_INPUT, "Name", subtype="text"), comp("b", T.BUTTON, "Save", subtype="button"))


def ai_case(**kw):
    c = {"title": "Fill then save", "type": "e2e", "priority": "P1", "expected_result": "Saved",
         "steps": [{"action": "fill", "component_id": "a", "value": "Test"}, {"action": "click", "component_id": "b"}]}
    c.update(kw)
    return c


def test_ai_case_with_unknown_component_is_discarded_and_counted():
    pm = base_page()
    fake = Fake({"cases": [ai_case(steps=[{"action": "click", "component_id": "nope"}]), ai_case()]})
    cases, st = propose_cases(pm, [], DesignerConfig(), fake)
    assert st["discarded_unknown_id"] == 1 and st["kept"] == 1 and len(cases) == 1
    c = cases[0]
    assert c.origin == "ai" and c.review_status == "pending" and c.ai.model == "fake-1"
    assert c.steps[0].action == "goto"


def test_ai_duplicates_and_destructive_handling():
    pm = page(comp("a", T.TEXT_INPUT, "Name", subtype="text"), comp("x", T.BUTTON, "Delete", subtype="button"))
    first = ai_case(steps=[{"action": "fill", "component_id": "a", "value": "T"}])
    dup = ai_case(title="Another title", steps=[{"action": "fill", "component_id": "a", "value": "Other"}])
    bad = ai_case(title="Remove it", steps=[{"action": "click", "component_id": "x"}])
    cases, st = propose_cases(pm, [], DesignerConfig(), Fake({"cases": [first, dup, bad]}))
    assert st["discarded_duplicate"] == 1 and len(cases) == 2
    d = next(c for c in cases if c.title == "Remove it")
    assert d.safety == "destructive" and not d.enabled


def test_ai_failure_leaves_a_valid_suite():
    pm = base_page()
    cases, st = propose_cases(pm, [], DesignerConfig(), Fake(exc=AIUnavailable("down")))
    assert cases == [] and st["skipped"] == "down"
    suite, _ = generate_suite([pm])
    TestSuite.model_validate_json(suite.model_dump_json())


# --- AC-P2-06 / 07 review merge and diff ----------------------------------------------------------------
def test_reviewer_edits_survive_regeneration():
    pm = base_page()
    s1, _ = generate_suite([pm])
    target = next(c for c in s1.cases if c.rule == "text_input")
    target.title, target.expected_result, target.edited, target.review_status = "Human title", "Human result", True, "rejected"
    other = next(c for c in s1.cases if c.rule == "smoke_load")
    other.review_status = "rejected"                                   # a plain reject, no edit
    s2, _ = generate_suite([pm])
    merged, conflicts = merge_reviewed(s2, s1)
    m = {c.id: c for c in merged.cases}
    assert m[target.id].title == "Human title" and m[target.id].expected_result == "Human result"
    assert m[other.id].review_status == "rejected" and conflicts == []


def test_diff_lists_cases_for_removed_component():
    full = page(comp("a", T.TEXT_INPUT, "Name", subtype="text"), comp("b", T.BUTTON, "Save", subtype="button"),
                comp("t", T.CHECKBOX, "Agree"))
    less = page(comp("a", T.TEXT_INPUT, "Name", subtype="text"), comp("b", T.BUTTON, "Save", subtype="button"))
    d = diff_suites(generate_suite([full])[0], generate_suite([less])[0])
    old = generate_suite([full])[0]
    removed = {c.id for c in old.cases if c.targets == ["t"]}
    assert removed and set(d["removed"]) == removed and d["added"] == [] and d["unchanged"]


# --- Interfaces ---------------------------------------------------------------------------------------
def test_page_model_major_version_mismatch_is_rejected(tmp_path):
    from typer.testing import CliRunner
    from uiauto.designer.cli import app
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"schema_version": "2.0"}))
    r = CliRunner().invoke(app, ["generate", str(f), "-o", str(tmp_path / "o")])
    assert r.exit_code != 0


def test_cli_generate_writes_valid_suite(tmp_path):
    from typer.testing import CliRunner
    from uiauto.designer.cli import app
    r = CliRunner().invoke(app, ["generate", str(SAMPLES.parent), "-o", str(tmp_path)])
    assert r.exit_code == 0, r.output
    TestSuite.model_validate_json((tmp_path / "test_suite.json").read_text(encoding="utf-8"))
    assert (tmp_path / "coverage.json").is_file()


# --- X-V-03 committed schemas match the models ----------------------------------------------------------
@pytest.mark.parametrize("name,model", [("page_model.v1.json", PageModel), ("test_suite.v1.json", TestSuite)])
def test_committed_schema_matches_models(name, model):
    root = Path(__file__).resolve().parents[1] / "schemas"
    assert json.loads((root / name).read_text(encoding="utf-8")) == model.model_json_schema(), \
        f"schemas/{name} is stale: regenerate it ({'explorer' if 'page' in name else 'designer'} schema)"
