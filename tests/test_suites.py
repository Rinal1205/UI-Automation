"""Named test suites: one website per suite, with its own tests and its own runs."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from uiauto.recorder import steps as ST, suite as S, suites as SU
from uiauto.web.server import create_app
from test_review import LiveServer

H = {"X-Requested-With": "t"}
AMAZON, FLIPKART = "https://www.amazon.in/", "https://www.flipkart.com/"


@pytest.fixture()
def work(tmp_path):
    return tmp_path


@pytest.fixture()
def client(work):
    return TestClient(create_app(work / "out", workdir=work))


def add(folder: Path, name: str, url: str, body: str = '    page.get_by_role("link", name="Home").click()\n') -> str:
    parsed = ST.parse(f'def test_x(page):\n    page.goto("{url}")\n{body}')
    assert not parsed.warnings, parsed.warnings
    return S.add_case(folder, name, url, parsed.steps, [])


def mk(client, name, url):
    r = client.post("/api/test-suites", json={"name": name, "url": url}, headers=H)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- creating ---------------------------------------------
def test_create_a_suite_for_a_website(client, work):
    m = mk(client, "Amazon checkout", "https://www.amazon.in/gp/cart")
    assert m["slug"] == "amazon-checkout" and m["site"] == "https://amazon.in"            # www. is ignored
    d = work / "suites" / "amazon-checkout"
    assert (d / "suite.json").is_file() and json.loads((d / "test_suite.json").read_text())["suite_id"] == "amazon-checkout"
    got = client.get("/api/test-suites").json()
    assert [s["name"] for s in got["suites"]] == ["Amazon checkout"] and got["unsorted"] is None
    assert got["suites"][0]["cases"] == 0 and got["suites"][0]["runs"] == 0


@pytest.mark.parametrize("body,why", [
    ({"name": "  ", "url": AMAZON}, "name"), ({"name": "A", "url": "ftp://x.test"}, "http"),
    ({"name": "A", "url": "not a url"}, "http"), ({"name": "!!!", "url": AMAZON}, "letter"),
    ({"name": "x" * 81, "url": AMAZON}, "80")])
def test_a_suite_needs_a_sensible_name_and_website(client, body, why):
    r = client.post("/api/test-suites", json=body, headers=H)
    assert r.status_code in (400, 422), r.text


def test_names_must_be_unique_and_the_guard_header_is_needed(client):
    assert client.post("/api/test-suites", json={"name": "Shop", "url": AMAZON}).status_code == 403
    mk(client, "Shop", AMAZON)
    r = client.post("/api/test-suites", json={"name": "shop", "url": FLIPKART}, headers=H)
    assert r.status_code == 400 and "already exists" in r.json()["detail"]
    assert mk(client, "Shop!", FLIPKART)["slug"] == "shop-2"                                # a different name, same slug: made unique


# ---------------------------------------------------------------- tests stay in their suite ----------------------------
def test_each_suite_has_only_its_own_tests(client, work):
    a, f = mk(client, "Amazon", AMAZON), mk(client, "Flipkart", FLIPKART)
    add(work / "suites" / a["slug"], "cart_flow", AMAZON)
    add(work / "suites" / f["slug"], "search_flow", FLIPKART)
    add(work / "suites" / f["slug"], "login_flow", FLIPKART)
    assert [x["name"] for x in client.get("/api/recordings", params={"suite": a["slug"]}).json()] == ["cart_flow"]
    assert sorted(x["name"] for x in client.get("/api/recordings", params={"suite": f["slug"]}).json()) == ["login_flow", "search_flow"]
    assert client.get("/api/recordings").json() == []                                       # the unsorted folder stays empty
    assert client.get("/api/recordings/cart_flow", params={"suite": f["slug"]}).status_code == 404
    assert client.get("/api/recordings/cart_flow", params={"suite": a["slug"]}).status_code == 200
    got = {s["slug"]: s for s in client.get("/api/test-suites").json()["suites"]}
    assert got["amazon"]["cases"] == 1 and got["flipkart"]["cases"] == 2


def test_two_suites_can_use_the_same_test_name(client, work):
    a, f = mk(client, "Amazon", AMAZON), mk(client, "Flipkart", FLIPKART)
    assert add(work / "suites" / a["slug"], "smoke", AMAZON) == "smoke"
    assert add(work / "suites" / f["slug"], "smoke", FLIPKART) == "smoke"


def test_recording_into_a_suite_is_refused_for_another_website(client, work):
    a = mk(client, "Amazon", AMAZON)
    r = client.post("/api/record", json={"url": "https://www.flipkart.com/x", "suite": a["slug"]})
    assert r.status_code == 400 and "is for https://amazon.in" in r.json()["detail"]
    assert client.post("/api/record", json={"url": AMAZON, "suite": "nope"}).status_code == 404
    assert client.post("/api/record", json={"url": AMAZON, "suite": "../x"}).status_code in (400, 404, 422)


def test_exploring_into_a_suite_is_refused_for_another_website(client, work):
    a = mk(client, "Amazon", AMAZON)
    r = client.post("/api/runs", json={"url": "https://www.flipkart.com/", "suite": a["slug"]})
    assert r.status_code == 400 and "is for https://amazon.in" in r.json()["detail"]
    assert client.post("/api/runs", json={"url": AMAZON, "suite": "nope"}).status_code == 404


# ---------------------------------------------------------------- moving and sorting -----------------------------------
def test_move_a_test_to_another_suite_of_the_same_website(client, work):
    a = mk(client, "Amazon", AMAZON)
    b = mk(client, "Amazon second", "https://amazon.in/other")
    f = mk(client, "Flipkart", FLIPKART)
    add(work / "suites" / a["slug"], "cart_flow", AMAZON)
    url = f"/api/recordings/cart_flow/move?suite={a['slug']}"
    assert client.post(url, json={"to_suite": b["slug"]}).status_code == 403                # guard header
    r = client.post(url, json={"to_suite": f["slug"]}, headers=H)
    assert r.status_code == 400 and "is for https://flipkart.com" in r.json()["detail"]     # a different website
    assert client.get("/api/recordings", params={"suite": a["slug"]}).json()                 # still there
    assert client.post(url, json={"to_suite": b["slug"]}, headers=H).json() == {"ok": True, "name": "cart_flow"}
    assert client.get("/api/recordings", params={"suite": a["slug"]}).json() == []
    assert [x["name"] for x in client.get("/api/recordings", params={"suite": b["slug"]}).json()] == ["cart_flow"]
    dst = work / "suites" / b["slug"]
    assert (dst / "test_cart_flow.py").is_file() and not (work / "suites" / a["slug"] / "test_cart_flow.py").exists()
    assert "cart_flow" in json.loads((dst / "recorded_locators.json").read_text())
    assert "page.goto" in client.get("/api/recordings/cart_flow/code", params={"suite": b["slug"]}).json()["code"]


def test_moving_a_test_with_a_taken_name_renames_it_and_keeps_it_working(client, work):
    a = mk(client, "Amazon", AMAZON)
    b = mk(client, "Amazon two", AMAZON)
    add(work / "suites" / a["slug"], "flow", AMAZON)
    add(work / "suites" / b["slug"], "flow", AMAZON, body='    page.get_by_role("link", name="Cart").click()\n')
    r = client.post(f"/api/recordings/flow/move?suite={a['slug']}", json={"to_suite": b["slug"]}, headers=H).json()
    assert r["name"] == "flow_2"
    suite = S.load(work / "suites" / b["slug"])
    moved = next(c for c in suite.cases if c.id == "flow_2")
    assert all(s.target.component_id.startswith("flow_2:") for s in moved.steps if s.target)      # steps point at the new id
    assert "Home" in client.get("/api/recordings/flow_2/code", params={"suite": b["slug"]}).json()["code"]
    assert "Cart" in client.get("/api/recordings/flow/code", params={"suite": b["slug"]}).json()["code"]


def test_sorting_the_old_folder_gives_each_website_its_own_suite(client, work):
    old = work / "recorded_tests"
    add(old, "amazon_flow", AMAZON)
    add(old, "amazon_flow_2", "https://www.amazon.in/gp/cart")
    add(old, "flipkart_flow", FLIPKART)
    got = client.get("/api/test-suites").json()
    assert got["suites"] == [] and got["unsorted"]["cases"] == 3
    assert client.post("/api/test-suites/sort-unsorted").status_code == 403
    r = client.post("/api/test-suites/sort-unsorted", headers=H).json()
    assert sorted((x["name"], sorted(x["moved"])) for x in r["suites"]) == [("amazon.in", ["amazon_flow", "amazon_flow_2"]), ("flipkart.com", ["flipkart_flow"])]
    got = client.get("/api/test-suites").json()
    assert got["unsorted"] is None and sorted((s["name"], s["cases"]) for s in got["suites"]) == [("amazon.in", 2), ("flipkart.com", 1)]
    assert client.get("/api/recordings").json() == []
    # sorting again changes nothing
    assert client.post("/api/test-suites/sort-unsorted", headers=H).json() == {"suites": []}


# ---------------------------------------------------------------- deleting ----------------------------------------------
def test_delete_a_suite_removes_it_with_its_tests_and_runs_only(client, work):
    a, f = mk(client, "Amazon", AMAZON), mk(client, "Flipkart", FLIPKART)
    add(work / "suites" / a["slug"], "x", AMAZON)
    add(work / "suites" / f["slug"], "y", FLIPKART)
    assert client.delete(f"/api/test-suites/{a['slug']}").status_code == 403
    assert client.delete(f"/api/test-suites/{a['slug']}", headers=H).json() == {"deleted": 1}
    assert not (work / "suites" / a["slug"]).exists() and (work / "suites" / f["slug"] / "test_y.py").is_file()
    assert client.delete(f"/api/test-suites/{a['slug']}", headers=H).status_code == 404
    for bad in ("..", "%2e%2e", "a%2fb"):
        assert client.delete(f"/api/test-suites/{bad}", headers=H).status_code in (400, 404, 405)
    assert (work / "suites" / f["slug"]).exists()


def test_suite_folders_are_not_read_outside_the_suites_folder(client, work):
    (work / "secret").mkdir()
    (work / "secret" / "suite.json").write_text("{}")
    assert client.get("/api/recordings", params={"suite": "../secret"}).status_code in (400, 404)
    assert client.get("/api/recordings", params={"suite": "..%2fsecret"}).status_code in (400, 404)


# ---------------------------------------------------------------- running keeps the history in the suite ---------------
def test_runs_are_kept_in_the_suite_that_ran(site, client, work):
    url = site.app("/crawl/index.html")
    a, f = mk(client, "Local one", url), mk(client, "Local two", url)
    add(work / "suites" / a["slug"], "open_a", url, '    page.get_by_role("link", name="Page A").click()\n')
    add(work / "suites" / f["slug"], "open_b", url, '    page.get_by_role("link", name="Page B").click()\n')
    r1 = client.post("/api/recordings/open_a/run", params={"suite": a["slug"]})
    assert r1.status_code == 200 and r1.json()["status"] == "passed" and r1.json()["project"] == "suites/local-one"
    r2 = client.post("/api/recordings/open_b/run", params={"suite": f["slug"]})
    assert r2.json()["project"] == "suites/local-two"
    assert (work / "suites" / "local-one" / "results" / "run_result.json").is_file() and (work / "suites" / "local-two" / "history.sqlite").is_file()
    projs = {p["path"]: p for p in client.get("/api/projects").json()}
    assert projs["suites/local-one"]["name"] == "Local one" and projs["suites/local-one"]["runs"] == 1 and projs["suites/local-two"]["runs"] == 1
    cases = client.get("/api/project/cases", params={"project": "suites/local-one"}).json()
    assert [c["case_id"] for c in cases] == ["open_a"]                                      # only this suite's tests
    got = {s["slug"]: s for s in client.get("/api/test-suites").json()["suites"]}
    assert got["local-one"]["runs"] == 1 and got["local-one"]["last_run"]["failed"] == 0
    # the Review screen runs a test of a named suite the same way
    rv = {s["path"]: s for s in client.get("/api/suites").json()}["suites/local-one/test_suite.json"]
    assert rv["name"] == "Local one" and rv["site"].startswith("http://127.0.0.1")
    r3 = client.post("/api/suite/run-case", json={"path": "suites/local-one/test_suite.json", "case_id": "open_a"})
    assert r3.status_code == 200 and r3.json()["project"] == "suites/local-one", r3.text
    assert client.get("/api/test-suites").json()["suites"][0]["runs"] == 2


# ---------------------------------------------------------------- the screens, in a browser ----------------------------
async def test_record_screen_suite_flow(work):
    old = work / "recorded_tests"
    add(old, "amazon_flow", AMAZON)
    add(old, "flipkart_flow", FLIPKART)
    errs = []
    with LiveServer(create_app(work / "out", workdir=work)) as srv:
        base = f"http://127.0.0.1:{srv.port}"
        async with async_playwright() as p:
            b = await p.chromium.launch(channel="chrome")
            pg = await (await b.new_context(viewport={"width": 1440, "height": 1000})).new_page()
            pg.on("pageerror", lambda e: errs.append(str(e)))
            await pg.goto(base + "/record")
            await pg.wait_for_selector("#sortbox:not([hidden])")
            assert await pg.locator("#go").is_disabled()                                   # no suite chosen: recording is off
            assert "2 tests" in await pg.locator("#suite option:checked").inner_text()

            await pg.click("#sortbtn")                                                     # sort the old folder by website
            await pg.wait_for_selector("#sortbox", state="hidden")
            names = await pg.locator("#suite option").all_inner_texts()
            assert any("amazon.in" in n and "1 test" in n for n in names) and any("flipkart.com" in n for n in names), names
            assert await pg.locator("#go").is_enabled()
            sel = await pg.locator("#suite option:checked").inner_text()
            first = sel.split(" · ")[0]
            assert (await pg.locator("#list .item").count()) == 1                          # only this suite's test is listed
            assert (await pg.input_value("#url")).startswith("https://")                   # the suite's website is filled in
            assert "must be on" in await pg.locator("#urlhint").inner_text()

            await pg.click("#newsuite")                                                    # make a new suite
            await pg.fill("#sname", first)                                                 # same name: refused
            await pg.fill("#surl", "https://shop.example.com")
            await pg.click("#screate")
            await pg.wait_for_function("document.querySelector('#smsg').textContent.includes('already exists')", timeout=5000)
            await pg.fill("#sname", "Shop regression")
            await pg.click("#screate")
            await pg.wait_for_selector("#newdlg", state="hidden")
            await pg.wait_for_function("document.querySelector('#suite option:checked').textContent.includes('Shop regression')", timeout=5000)
            assert "Shop regression" in await pg.locator("#suite option:checked").inner_text()
            assert await pg.input_value("#url") == "https://shop.example.com"
            await pg.wait_for_function("document.querySelectorAll('#list .item').length === 0", timeout=5000)   # a new suite starts empty

            await pg.select_option("#suite", label=next(n for n in await pg.locator("#suite option").all_inner_texts() if n.startswith("amazon.in")))
            await pg.wait_for_selector("#list .item")
            await pg.locator("#list .item").first.click()
            await pg.wait_for_selector("#moveto")
            opts = await pg.locator("#moveto option").all_inner_texts()
            assert any("Shop regression" in o for o in opts)
            await pg.screenshot(path=str(work / "record_suite.png"), full_page=True)
            await b.close()
    assert not errs, errs
    assert {m["name"] for m in SU.listing(work)} == {"amazon.in", "flipkart.com", "Shop regression"}
