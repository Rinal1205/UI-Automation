"""Suite generation, coverage, review merge and diff (spec P2-FR-01..05, 30..41, 51).

`generate_suite` is a pure function of (page models, config): the same input always gives the same
cases and the same ids. No I/O, clock or network. AI cases are added separately by ai_cases.py.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict

from uiauto.core.models import COMPOSITE_TYPES, PageModel
from uiauto.designer import rules as rules_mod
from uiauto.designer.config import DesignerConfig
from uiauto.designer.models import (
    CoverageReport, CoverageSummary, Source, SourceRef, TestCase, TestSuite, UncoveredComponent,
)

PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def config_hash(cfg: DesignerConfig) -> str:
    d = cfg.model_dump(exclude={"ai"})
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:16]


def _apply_cap(cases: list[TestCase], cap: int) -> tuple[list[TestCase], list[TestCase]]:
    """Keep at most `cap` cases per primary target. P0 cases are never dropped."""
    kept, dropped = [], []
    per: Counter[str] = Counter()
    for c in sorted(cases, key=lambda c: (PRIORITY_ORDER[c.priority], c.id)):
        key = c.targets[0] if c.targets else ""
        if key and c.priority != "P0" and per[key] >= cap:
            dropped.append(c)
            continue
        per[key] += 1
        kept.append(c)
    order = {c.id: i for i, c in enumerate(cases)}
    kept.sort(key=lambda c: order[c.id])        # back to generation order for readable output
    return kept, dropped


def generate_cases(page_models: list[PageModel], cfg: DesignerConfig) -> tuple[list[TestCase], list[TestCase], dict[str, int]]:
    seen: dict[str, TestCase] = {}
    applied: Counter[str] = Counter()
    for pm in page_models:
        ctx = rules_mod.Ctx(pm, cfg)
        for name, fn in rules_mod.RULES.items():
            if name in cfg.disabled_rules:
                continue
            for case in fn(ctx):
                if case.id in seen:             # shared controls (e.g. header nav) are generated once
                    continue
                seen[case.id] = case
                applied[name] += 1
    kept, dropped = _apply_cap(list(seen.values()), cfg.max_cases_per_component)
    return kept, dropped, dict(applied)


def build_coverage(page_models: list[PageModel], cases: list[TestCase], dropped: list[TestCase],
                   applied: dict[str, int]) -> CoverageReport:
    covered = {t for c in cases for t in c.targets}
    dropped_targets = {t for c in dropped for t in c.targets}
    by_type: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "covered": 0})
    uncovered: list[UncoveredComponent] = []
    seen: set[str] = set()
    for pm in page_models:
        for comp in pm.components:
            if comp.id in seen:
                continue
            seen.add(comp.id)
            t = comp.type.value
            by_type[t]["total"] += 1
            # a composite counts as covered when it or any of its children is targeted
            hit = comp.id in covered or (comp.type in COMPOSITE_TYPES and any(k in covered for k in comp.children))
            if hit:
                by_type[t]["covered"] += 1
                continue
            if comp.locator_status != "resolved":
                reason = "untestable_unresolved_locator"
            elif not (comp.state.visible and comp.state.enabled):
                reason = "hidden_or_disabled"
            elif comp.id in dropped_targets:
                reason = "skipped_by_cap"
            else:
                reason = "no_rule"
            uncovered.append(UncoveredComponent(component_id=comp.id, type=t, name=comp.label or comp.accessible_name,
                                                page_state=pm.page.state_id, reason=reason))  # type: ignore[arg-type]
    total = sum(v["total"] for v in by_type.values())
    cov = sum(v["covered"] for v in by_type.values())
    return CoverageReport(
        summary=CoverageSummary(components_total=total, components_covered=cov, cases_total=len(cases),
                                by_type=dict(sorted(by_type.items()))),
        uncovered=uncovered, rules_applied=dict(sorted(applied.items())), skipped_by_cap=len(dropped))


def generate_suite(page_models: list[PageModel], cfg: DesignerConfig | None = None,
                   sources: list[SourceRef] | None = None) -> tuple[TestSuite, CoverageReport]:
    cfg = cfg or DesignerConfig()
    cases, dropped, applied = generate_cases(page_models, cfg)
    cov = build_coverage(page_models, cases, dropped, applied)
    chash = config_hash(cfg)
    ident = "|".join(sorted(pm.page.fingerprint + pm.page.state_id for pm in page_models)) + chash
    suite = TestSuite(
        suite_id="suite_" + hashlib.sha1(ident.encode()).hexdigest()[:10],
        source=Source(page_models=sources or []), config_hash=chash, seed=cfg.seed,
        cases=cases, coverage_summary=cov.summary)
    return suite, cov


# ---- review merge and diff ------------------------------------------------------------------------
def _shape(c: TestCase) -> str:
    """What a case *does*: targets and steps, ignoring the words a human may have edited."""
    return json.dumps([c.targets, [(s.action, s.target.component_id if s.target else None) for s in c.steps]])


def merge_reviewed(new: TestSuite, old: TestSuite) -> tuple[TestSuite, list[str]]:
    """Carry human decisions from `old` onto a regenerated suite (P2-FR-41).

    * review_status is always kept for a case that still exists.
    * An edited case keeps all of the human's changes. If what it targets or does has changed in the
      regenerated version, that is reported as a conflict (the human's version is still kept).
    * Human-written cases whose targets still exist are carried over.
    """
    old_by = {c.id: c for c in old.cases}
    new_ids = {c.id for c in new.cases}
    conflicts: list[str] = []
    merged: list[TestCase] = []
    for c in new.cases:
        o = old_by.get(c.id)
        if o is None:
            merged.append(c)
            continue
        if o.edited:
            if _shape(o) != _shape(c):
                conflicts.append(f"{c.id}: edited case differs from regenerated version; kept the edited one")
            merged.append(o)
        else:
            merged.append(c.model_copy(update={"review_status": o.review_status, "enabled": o.enabled and c.enabled}))
    known = {t for c in new.cases for t in c.targets}
    for o in old.cases:
        if o.id not in new_ids and o.origin == "human":
            if all(t in known for t in o.targets):
                merged.append(o)
            else:
                conflicts.append(f"{o.id}: human case dropped because a target component no longer exists")
    return new.model_copy(update={"cases": merged}), conflicts


def diff_suites(old: TestSuite, new: TestSuite) -> dict[str, list[str]]:
    o, n = {c.id: c for c in old.cases}, {c.id: c for c in new.cases}
    out: dict[str, list[str]] = {"added": [], "removed": [], "changed": [], "unchanged": []}
    for cid in sorted(set(o) | set(n)):
        if cid not in o:
            out["added"].append(cid)
        elif cid not in n:
            out["removed"].append(cid)
        elif _shape(o[cid]) != _shape(n[cid]) or o[cid].steps != n[cid].steps:
            out["changed"].append(cid)
        else:
            out["unchanged"].append(cid)
    return out
