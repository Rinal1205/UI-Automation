"""Runs the Explorer against the bundled fixture site (fake app + fake two-step sign-in page).

    python scripts/demo.py            # headless
    python scripts/demo.py --headed   # watch it in Chrome
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixture_server import FixtureServer  # noqa: E402

with FixtureServer() as s:
    env = dict(os.environ, UIAUTO_USERNAME="ankit@example.com", UIAUTO_PASSWORD="correct-horse")
    cmd = ["explorer", "run", s.app("/app/dashboard.html"), "-c", str(ROOT / "tests/fixtures/test_config.yaml"),
           "--out", str(ROOT / "output"), "--verify-logout", *sys.argv[1:]]
    sys.exit(subprocess.call(cmd, env=env))
