"""Chain Explorer -> Designer -> codegen -> runner against a fixture server (used by Phase 3 tests)."""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from uiauto.automator import codegen
from uiauto.automator.config import AutomatorConfig
from uiauto.browser.auth import Credentials
from uiauto.core.config import load_config
from uiauto.core.models import PageModel
from uiauto.designer.config import DesignerConfig
from uiauto.designer.generate import generate_suite
from uiauto.designer.models import SourceRef, TestSuite
from uiauto.explorer.session import ExplorationSession

CFG = Path(__file__).parent / "fixtures" / "test_config.yaml"
SITE = Path(__file__).parent / "fixtures" / "site"


def mutated_site(tmp: Path, rel: str, replace: dict[str, str] | None = None, new_text: str | None = None) -> Path:
    """Copy the fixture site and change one file, to simulate the application changing."""
    dst = tmp / "site"
    if not dst.exists():
        shutil.copytree(SITE, dst)
    f = dst / rel
    text = new_text if new_text is not None else f.read_text(encoding="utf-8")
    for a, b in (replace or {}).items():
        assert a in text, f"mutation target not found: {a}"
        text = text.replace(a, b)
    f.write_text(text, encoding="utf-8")
    return dst


async def explore(url: str, tmp: Path, creds: Credentials | None = None, name: str = "explore") -> list[Path]:
    """Run the Explorer and return the page model files."""
    cfg = load_config(CFG, output_dir=str(tmp / name), auth={"sessions_dir": str(tmp / "sessions")})
    m = await ExplorationSession(cfg, credentials=creds or Credentials(None, None)).run(url)
    assert m.status == "completed", m.errors
    run_dir = next(Path(cfg.output_dir).glob("*/*"))
    return [run_dir / p.file for p in m.pages]


def design(page_files: list[Path], tmp: Path, **cfg) -> tuple[TestSuite, Path]:
    pms = [PageModel.model_validate_json(f.read_text(encoding="utf-8")) for f in page_files]
    refs = [SourceRef(file=str(f), sha256=hashlib.sha256(f.read_bytes()).hexdigest()) for f in page_files]
    suite, _ = generate_suite(pms, DesignerConfig(**cfg), refs)
    p = tmp / "test_suite.json"
    p.write_text(suite.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
    return suite, p


def generate(suite: TestSuite, page_files: list[Path], tmp: Path, **kw) -> Path:
    pms = [PageModel.model_validate_json(f.read_text(encoding="utf-8")) for f in page_files]
    out = tmp / "generated"
    codegen.generate(suite, pms, out, **kw)
    return out


def acfg(tmp: Path, **kw) -> AutomatorConfig:
    return AutomatorConfig(explorer=load_config(CFG, auth={"sessions_dir": str(tmp / "sessions")}), **kw)


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:     # importing the tests writes bytecode; that is not a source change
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()
