"""Run one designed test case from a test_suite.json (used by the Review cases screen).

The case is generated and run through the normal Automator (with self-healing), then reported into the
same history as any other run. Results land in <suite folder>/automator-out/.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

from uiauto.automator import codegen
from uiauto.automator.config import load_automator_config
from uiauto.automator.runner import run_suite
from uiauto.browser.auth import Credentials
from uiauto.core.models import PageModel
from uiauto.designer.models import TestSuite
from uiauto.recorder.runs import RUN_LOCK, RunBusy
from uiauto.reporter.build import build_report
from uiauto.reporter.history import SQLiteHistory


def run_designed_case(suite_path: Path, case_id: str, headed: bool = False) -> dict:
    suite = TestSuite.model_validate_json(suite_path.read_text(encoding="utf-8"))
    case = next((c for c in suite.cases if c.id == case_id), None)
    if case is None:
        raise ValueError("Case not found")
    files = []
    for ref in suite.source.page_models:
        f = Path(ref.file)
        f = f if f.is_file() else suite_path.parent / ref.file
        if not f.is_file():
            raise ValueError(f"Page model {ref.file} was not found. Run the Explorer again, or use `automator run --pages <run folder>`.")
        files.append(f)
    pms = [PageModel.model_validate_json(f.read_text(encoding="utf-8")) for f in files]
    if not RUN_LOCK.acquire(blocking=False):
        raise RunBusy("A test run is already in progress. Wait for it to finish.")
    try:
        one = suite.model_copy(update={"cases": [case.model_copy(update={"enabled": True, "review_status": "approved"})]})
        out = suite_path.parent / "automator-out"
        gen = out / "generated"
        info = codegen.generate(one, pms, gen, source_hash=hashlib.sha256(suite_path.read_bytes()).hexdigest())
        if not info["cases"]:
            why = "; ".join(s["reason"] for s in info["skipped"]) or "nothing to generate"
            raise ValueError(f"This case cannot be run: {why}")
        cfg = load_automator_config(None)
        try:
            res, _proposal, _code = asyncio.run(run_suite(gen, cfg, out, creds=Credentials.from_env(), headed=headed,
                                                          case_ids={case_id}))
        except (ImportError, SyntaxError) as e:      # the generated test could not even be loaded
            raise RuntimeError(f"The generated test could not be loaded: {type(e).__name__}: {e}") from e
        h = SQLiteHistory(out / "history.sqlite")
        try:
            build_report(out / "results", out / "reports", h, generated_dir=str(gen))
        finally:
            h.close()
        return {"run_id": res.run_id, "status": "passed" if not (res.totals.failed + res.totals.error) and res.status == "completed" else "failed",
                "message": res.message, "totals": json.loads(res.totals.model_dump_json()),
                "tests": [{"case_id": t.case_id, "title": t.title, "status": t.status, "duration_s": round(t.duration_s, 2),
                           "message": (t.attempts[-1].error.message if t.attempts and t.attempts[-1].error else None)}
                          for t in res.tests],
                "results_path": str(out)}
    finally:
        RUN_LOCK.release()
