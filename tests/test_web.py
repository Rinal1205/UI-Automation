"""Web app API: browsing saved runs, path-traversal safety, input validation."""
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from uiauto.web.server import create_app

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "fixture-run"


@pytest.fixture()
def client(tmp_path):
    shutil.copytree(SAMPLE, tmp_path / "localhost" / "2026-01-01T00-00-00")
    (tmp_path / "secret.json").write_text("{}")
    return TestClient(create_app(tmp_path))


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "UI Explorer" in r.text


def test_list_and_open_run(client):
    runs = client.get("/api/runs").json()
    assert len(runs) == 1 and runs[0]["host"] == "localhost"
    m = client.get("/api/runs/localhost/2026-01-01T00-00-00").json()
    page = client.get("/api/runs/localhost/2026-01-01T00-00-00/page", params={"file": m["pages"][0]["file"]}).json()
    assert page["components"]
    shot = client.get("/api/runs/localhost/2026-01-01T00-00-00/screenshot", params={"file": page["page"]["screenshot"]})
    assert shot.status_code == 200 and shot.headers["content-type"] == "image/png"


@pytest.mark.parametrize("file", ["../manifest.json", "../../secret.json", "pages/../manifest.json", "/etc/passwd"])
def test_path_traversal_blocked(client, file):
    r = client.get("/api/runs/localhost/2026-01-01T00-00-00/page", params={"file": file})
    assert r.status_code == 404


def test_bad_run_reference(client):
    assert client.get("/api/runs/..%2f/x").status_code in (400, 404)
    assert client.get("/api/runs/localhost/nope").status_code == 404


def test_rejects_non_http_url(client):
    assert client.post("/api/runs", json={"url": "file:///etc/passwd"}).status_code == 400
    assert client.post("/api/runs", json={"url": "javascript:alert(1)"}).status_code == 400


def test_unknown_job(client):
    assert client.get("/api/jobs/nope").status_code == 404


@pytest.mark.parametrize("page", ["/", "/record", "/review", "/results"])
def test_screens_never_run_against_a_stale_script_or_stylesheet(client, page):
    """A browser that kept an old common.js made the Explore page fail with 'fmtTime is not defined'."""
    r = client.get(page)
    assert r.headers["cache-control"] == "no-cache"
    assert "/static/common.js?v=" in r.text and "/static/app.css?v=" in r.text      # the link changes whenever the file does
    for f in ("common.js", "app.css"):
        s = client.get(f"/static/{f}?v=123")
        assert s.status_code == 200 and s.headers["cache-control"] == "no-cache"


def test_every_helper_a_screen_calls_is_defined_in_the_shared_script_or_the_screen(client):
    """The failure above was a helper used by a page but missing from the script the browser loaded."""
    common = client.get("/static/common.js").text
    for helper in ("fmtTime", "runTime", "runWhen", "nav", "api", "esc", "badge", "jsonBody"):
        assert f"function {helper}(" in common or f"const {helper} =" in common, helper


# ---- deleting history ---------------------------------------------------------------------------------
RUN = "/api/runs/localhost/2026-01-01T00-00-00"
H = {"X-Requested-With": "explorer"}


def test_delete_one_run_removes_only_that_run(client, tmp_path):
    shutil.copytree(SAMPLE, tmp_path / "localhost" / "2026-02-02T00-00-00")
    assert client.delete(RUN).status_code == 403                                   # needs the guard header
    assert (tmp_path / "localhost" / "2026-01-01T00-00-00").exists()
    assert client.delete(RUN, headers=H).json() == {"deleted": 1}
    assert not (tmp_path / "localhost" / "2026-01-01T00-00-00").exists()
    assert [r["run_id"] for r in client.get("/api/runs").json()] == ["2026-02-02T00-00-00"]
    assert client.delete(RUN, headers=H).status_code == 404                        # already gone
    assert (tmp_path / "secret.json").exists()                                     # nothing else is touched


def test_deleting_the_last_run_removes_its_host_folder(client, tmp_path):
    client.delete(RUN, headers=H)
    assert not (tmp_path / "localhost").exists() and tmp_path.exists()


def test_delete_refuses_folders_that_are_not_runs(client, tmp_path):
    (tmp_path / "localhost" / "notes").mkdir()
    (tmp_path / "localhost" / "notes" / "keep.txt").write_text("x")
    assert client.delete("/api/runs/localhost/notes", headers=H).status_code == 404   # no manifest: not a run
    assert client.delete("/api/runs/..%2f/x", headers=H).status_code in (400, 404)
    assert client.delete("/api/runs/localhost/..", headers=H).status_code in (400, 404)   # becomes /api/runs: refused, not "delete all"
    assert (tmp_path / "localhost" / "notes" / "keep.txt").exists() and (tmp_path / "localhost" / "2026-01-01T00-00-00").exists()


def test_delete_all_runs(client, tmp_path):
    shutil.copytree(SAMPLE, tmp_path / "localhost" / "2026-02-02T00-00-00")
    assert client.delete("/api/runs").status_code == 403
    assert client.delete("/api/runs", headers=H).status_code == 400                 # needs ?confirm=all
    assert len(client.get("/api/runs").json()) == 2
    assert client.delete("/api/runs?confirm=all", headers=H).json() == {"deleted": 2}
    assert client.get("/api/runs").json() == [] and (tmp_path / "secret.json").exists()
