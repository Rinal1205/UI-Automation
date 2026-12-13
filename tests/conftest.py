import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fixture_server import FixtureServer  # noqa: E402


@pytest.fixture(scope="session")
def site():
    with FixtureServer() as s:
        yield s
