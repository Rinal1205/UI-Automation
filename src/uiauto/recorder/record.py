"""Recorder: you click, type and select in a real browser; the steps are captured, checks are added, and the
result is saved as a test case (test_suite.json) plus a ready-to-run Python + Playwright (pytest) file.

    1. Playwright's recorder watches you (a headed Chrome window).
    2. The steps are converted to numbered, readable steps ("Step 2: Enter "paintbrush" in "Search" field").
    3. The flow is replayed once to see what each step produced, and checks are proposed from that.
    4. A case is added to <folder>/test_suite.json and test_<id>.py is generated.

Anything typed into a password field is stored as the environment variable UIAUTO_PASSWORD, never as text.
The raw recording (which contains it) is deleted as soon as it has been read.
"""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from uiauto.recorder import checks as checks_mod
from uiauto.recorder import steps as steps_mod
from uiauto.recorder import suite as suite_mod


def safe_name(name: str) -> str:
    n = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")
    return n[:60] or "recorded_flow"


def default_name(url: str) -> str:
    host = urlparse(url).hostname or "site"
    return safe_name(host.replace("www.", "").split(".")[0] + "_flow")


@dataclass
class RecordResult:
    case_id: str
    file: Path
    steps: int
    checks: int
    warnings: list[str] = field(default_factory=list)


def build_case(folder: Path, raw: str, url: str, name: str, add_checks: bool = True, channel: str = "chrome",
               screenshots: bool | None = None) -> RecordResult:
    """From the recorder's raw output to a saved case. Separate from `record` so it can be tested without a browser.

    The flow is replayed once when checks are wanted, and also when `screenshots` is on (a framed screenshot per step).
    By default screenshots follow `add_checks`."""
    parsed = steps_mod.parse(raw)
    if not parsed.steps:
        raise RuntimeError("Nothing usable was recorded. Perform at least one click or entry before closing the browser."
                           + (" " + parsed.warnings[0] if parsed.warnings else ""))
    warnings = list(parsed.warnings)
    obs: list = [None] * len(parsed.steps)
    trace: list = []
    shots = add_checks if screenshots is None else screenshots
    if add_checks or shots:
        seen, note = checks_mod.replay(parsed.steps, channel, trace=trace, screenshots=shots)
        if add_checks:
            obs = seen
        if note:
            warnings.append(note)
    chk = checks_mod.derive_checks(parsed.steps, obs)
    cid = suite_mod.add_case(folder, name, url, parsed.steps, chk, trace=trace)
    return RecordResult(cid, folder / f"test_{cid}.py", len(parsed.steps), len(chk), warnings)


def record(url: str, folder: Path, name: str | None = None, add_checks: bool = True, channel: str = "chrome",
           on_stage=None) -> RecordResult:
    """Open the recorder and wait until the browser window is closed."""
    name = safe_name(name) if name else default_name(url)
    folder.mkdir(parents=True, exist_ok=True)
    raw_file = folder / f".{name}.raw.py"
    try:
        subprocess.run([sys.executable, "-m", "playwright", "codegen", "--target", "python-pytest",
                        "--channel", channel, "-o", str(raw_file), url], check=False)
        raw = raw_file.read_text(encoding="utf-8") if raw_file.is_file() else ""
    finally:
        raw_file.unlink(missing_ok=True)       # holds the password as typed
    if not raw.strip():
        raise RuntimeError("Nothing was recorded. Perform at least one action before closing the browser.")
    if on_stage:
        on_stage("analysing")
    return build_case(folder, raw, url, name, add_checks, channel, screenshots=True)
