"""Phase 1 acceptance tests that need a browser: AC-P1-04 (no password leaks) and AC-P1-09 (stable IDs)."""
import json
from pathlib import Path

import pytest

from uiauto.browser.auth import Credentials
from uiauto.core.config import load_config
from uiauto.explorer.session import ExplorationSession

CFG = Path(__file__).parent / "fixtures" / "test_config.yaml"
PASSWORD = "correct-horse"


@pytest.fixture
def cfg(tmp_path):
    return load_config(CFG, output_dir=str(tmp_path / "out"), auth={"sessions_dir": str(tmp_path / "sessions")})


def _run_dir(cfg, site, m) -> Path:
    return Path(cfg.output_dir) / f"127-0-0-1-{site.port}" / m.run_id


async def test_password_never_appears_in_any_output_or_log(site, cfg, capfd, tmp_path):
    cfg.auth.verify_logout = True
    m = await ExplorationSession(cfg, credentials=Credentials("ankit@example.com", PASSWORD)).run(site.app("/app/dashboard.html"))
    assert m.status == "completed", m.errors
    leaks = [str(p) for p in Path(cfg.output_dir).rglob("*") if p.is_file() and p.suffix in (".json", ".txt", ".log")
             and PASSWORD in p.read_text(encoding="utf-8", errors="ignore")]
    leaks += [str(p) for p in Path(cfg.auth.sessions_dir).rglob("*.json") if PASSWORD in p.read_text(encoding="utf-8", errors="ignore")]
    out = capfd.readouterr()
    assert not leaks, leaks
    assert PASSWORD not in out.out and PASSWORD not in out.err


async def test_component_ids_are_stable_across_runs(site, cfg):
    creds = Credentials("ankit@example.com", PASSWORD)
    ids = []
    for _ in range(2):
        m = await ExplorationSession(cfg, credentials=creds).run(site.app("/app/dashboard.html"))
        assert m.status == "completed", m.errors
        entry = next(p for p in m.pages if p.state_id == "authenticated")
        page = json.loads((_run_dir(cfg, site, m) / entry.file).read_text(encoding="utf-8"))
        ids.append([(c["id"], c["type"], c.get("accessible_name")) for c in page["components"]])
    assert ids[0] == ids[1] and len(ids[0]) > 50
    assert len({i[0] for i in ids[0]}) == len(ids[0])               # and unique within a page
