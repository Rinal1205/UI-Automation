"""Review heals: list, accept (write into locators.json), reject (never propose again). Spec P3-FR-26."""
from __future__ import annotations

import json
from pathlib import Path

from uiauto.automator.models import Heal, HealingProposal


def _load(results_dir: Path) -> HealingProposal:
    return HealingProposal.model_validate_json((results_dir / "healing.json").read_text(encoding="utf-8"))


def _save(results_dir: Path, p: HealingProposal) -> None:
    (results_dir / "healing.json").write_text(p.model_dump_json(indent=2), encoding="utf-8")


def _find(p: HealingProposal, heal_id: str) -> Heal:
    for h in p.heals:
        if h.id == heal_id:
            return h
    raise KeyError(f"no heal with id {heal_id}")


def list_heals(results_dir: Path) -> list[Heal]:
    return _load(results_dir).heals


def accept(gen_dir: Path, results_dir: Path, heal_id: str) -> str:
    """Make the healed locator the primary one in locators.json. Returns a short before/after description."""
    p = _load(results_dir)
    h = _find(p, heal_id)
    path = gen_dir / "locators.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    entry = data[h.component_key]
    before = entry["locators"][0]["value"] if entry["locators"] else None
    rest = [l for l in entry["locators"] if l["value"] not in (h.old["value"], h.new["value"])]
    entry["locators"] = [{"strategy": h.new["strategy"], "args": h.new["args"], "value": h.new["value"]}] + rest
    if h.evidence.get("new_descriptor"):
        entry["descriptor"] = h.evidence["new_descriptor"]       # future matching compares against the current page
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    h.status = "accepted"
    _save(results_dir, p)
    return f"{h.component_key}\n  - {before}\n  + {h.new['value']}"


def reject(gen_dir: Path, results_dir: Path, heal_id: str) -> None:
    """Remember the rejection so the same heal is not proposed again."""
    p = _load(results_dir)
    h = _find(p, heal_id)
    path = gen_dir / "healing_rejected.json"
    rej = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    rej.append({"component_key": h.component_key, "new_value": h.new["value"], "heal_id": h.id})
    path.write_text(json.dumps(rej, indent=2), encoding="utf-8")
    h.status = "rejected"
    _save(results_dir, p)
