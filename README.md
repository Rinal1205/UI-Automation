# AI UI Automation Platform: Phase 1 Explorer

Give it a URL. It opens the page in Google Chrome, signs in if it has to, waits for the
page to settle, and writes a JSON **Page Model** listing every interactive component:
its type, label, accessible name, state, attributes and tested Playwright locators.

Built with Python and Playwright only. It does no image processing: screenshots are saved
as records and are never analysed.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
playwright install chromium      # only needed if Google Chrome is not installed
```

## Run it

```bash
export UIAUTO_USERNAME="you@yourcompany.com"            # Windows: set UIAUTO_USERNAME=...
export UIAUTO_PASSWORD="..."
explorer run https://yourapp.example.com/dashboard
```

Options:

| Option | What it does |
| --- | --- |
| `--headed` | Show the Chrome window |
| `--verify-logout` | At the end, click logout and check the sign-in page comes back |
| `-c configs/default.yaml` | Override defaults (test-ID attributes, waits, identity-provider hosts) |
| `-o out/` | Output folder |
| `--no-screenshots` | Don't save screenshots |
| `--max-pages N` | Follow links to explore up to N pages (default 1). Read-only: it never clicks buttons, submits forms, or follows logout/delete links |
| `--max-depth N` | Link hops from the start page when crawling (default 2). The web screen uses 5 |
| `--allow REGEX`, `--deny REGEX` | Limit which link paths are followed (repeatable) |

To try it without a real app: `python scripts/demo.py --headed`. This runs the bundled test
site, which includes a two-step sign-in page.

## Web app

```bash
explorer web            # opens http://127.0.0.1:8000
```

Screens, linked at the top:

- **Deleting**: every list has delete buttons, each with a confirmation. Explore: one run or all history. Record: one test,
  all tests of a suite, or the whole suite. Review cases: the open case, or the ticked ones (a recorded test loses its file too).
  Results: one run, or all runs of a project (its report, screenshots and history; evidence a defect uses is kept). Quality: one
  or all requirements, one or all defects. "Delete all" actions need an explicit `?confirm=all` in the API. Deleted designed cases
  come back if the suite is generated again: reject a case to keep it out. The Agent status board is an append-only log and has no delete.
- **Test suites**: a suite has a name and belongs to one website (for example "Amazon checkout" for amazon.in). Its
  recorded tests, their locators and **every run** are kept together in `suites/<name>/`, apart from other suites.
  Create one with **New suite** on the Record screen. You can only record a test into a suite for the same website.
  Move a test to another suite of that site, or delete a suite with all its tests and runs. Review cases and Results show
  suites by name and website; Explore can also put an exploration under a suite and filter its history by suite.
  Tests recorded before suites existed stay in `recorded_tests/` as "Unsorted"; **Sort them into suites by website** gives
  each site its own suite.
- **Quality**: the requirements side of a suite, for one website at a time.
  - **Traceability matrix (RTM)**: list requirements (REQ-001, ...), then link the tests that check each one. The matrix shows each
    requirement's result from the latest run of its tests (passed, failed, not run, or not covered by any test), the defects
    open against it, and the tests that prove nothing. Download it as a `.csv`. The links are stored on the test case
    (`trace.requirement_ids`), so the Designer and Review cases see the same thing.
  - **Defects**: log a failed test as a defect (DEF-001, ...) in one click from its failure on Results or Record. The error, the
    failing step, the likely reason, the screenshot and the trace are attached, and it is tied to the requirements the test covers.
    A defect moves through open, in progress, fixed, closed (or reopened, rejected), with a history of who and when. Mark it
    fixed and run its test again: it passes, the defect closes; it fails, it is reopened. Download them as a `.csv`.
- **Record**: click through your app in a real browser and keep the flow as a test.
  Recorded steps are shown in Gherkin style, as sentences about the user (`User clicks the "Login" button on the homepage`,
  `User selects the "Male" radio button`), with the checks as `Then ...` lines. Each step has a camera icon that opens a
  screenshot of the page at that step with the element framed, taken while the flow is replayed once after recording
  (so test steps recorded before this existed have the sentences but no screenshots). The **Gherkin** tab shows the whole test
  as a `Feature` / `Scenario` with Given / When / Then, to copy or save as a `.feature` file. The saved test code and its
  step comments are unchanged. Open it as **Playwright**
  (Python, TypeScript, JavaScript), **Selenium** (Python, JavaScript) or **Cypress** code, copy or download one file, or
  download every test as a ready-to-run project (see "Recorded tests in any framework" below).
- **Explore**: enter a URL (and an email ID and password if the app needs sign-in), click **Explore**. By default it
  explores **the page and every page it links to** on the same site (up to 50 pages, 5 clicks deep; both can be changed,
  and **Stay under this URL's folder** keeps it inside one section). You watch the pages being found. Then browse the
  result: a page picker, component-type filters, search, per-component locators with a copy button, and a JSON
  download. Earlier runs in `output/` are listed on the left.
  - **Where it is on the page**: select any element and its place is framed on the screenshot. **Enlarge** shows the whole
    page with that element framed (the other elements are outlined; click one to switch). **Download this view** saves a
    PNG with the frame and the locator drawn on it.
  - **Show on live page**: opens the real page in Chrome, finds the element with its saved locator and frames it. The
    window stays open, so press F12 and inspect it. Nothing is clicked or typed. It uses the saved sign-in if there is one.
  - It follows plain links only (`<a href>`). Pages reached only by a button, a `#/route` or a form are not found.
- **Review cases**: approve, reject and edit the test cases the Test Designer produced (filters, bulk actions,
  editable titles, expected results and test data, coverage, download). Edits are kept when the suite is regenerated.
- **Results**: every failed test shows **why it may have failed**: a plain-language headline, the step that failed,
  expected vs actual, possible reasons ranked most likely first with what to try, the screenshot, trace and the error
  details. The reasons are suggestions read from the error text (rule-based, no AI), and the screen says so. A saved
  failure log keeps only the error lines, never the full traceback, and secret values are removed from it. Also: runs with the full report, trend charts (pass rate, locator repairs, run time, coverage),
  flaky tests with quarantine, and healed locators to accept or reject.

The review and results screens look for `test_suite.json`, `reports/`, `results/` and `history.sqlite` under
the folder you start the app in (`--workdir <folder>` to change it), and read and write nothing outside it.

It binds to `127.0.0.1` only because it has no login of its own. Don't expose it on a network.
The password is kept in memory for that run and is never saved, logged or returned by the API.
Options: `--port`, `--out`, `-c config.yaml`, `--no-open`. API docs are at `/api/docs`.

## Recorded tests in any framework

On the **Record** screen, pick a recorded test, then **Open in** Playwright, Selenium or Cypress, and a language.
Each file is self-contained and needs only that tool's own runner:

| Open in | File | Needs |
| --- | --- | --- |
| Playwright · Python | `test_<name>.py` | `pytest-playwright` |
| Playwright · TypeScript / JavaScript | `<name>.spec.ts` / `.spec.js` | `@playwright/test` |
| Selenium · Python | `test_<name>.py` | `selenium` 4 and `pytest` |
| Selenium · JavaScript | `<name>.test.js` | `selenium-webdriver` and `mocha` |
| Cypress · JavaScript | `<name>.cy.js` | Cypress 12 to 16 |

- `BASE_URL` sets the address the test runs against (the recorded address is the default). For Cypress use
  `CYPRESS_BASE_URL` or its `baseUrl` setting.
- A password typed while recording is never in the file. It is read from `UIAUTO_PASSWORD` (`CYPRESS_UIAUTO_PASSWORD` for Cypress).
- Locators are the recorded Playwright locators. Selenium and Cypress files carry a small in-page locator engine (below the
  test, under a marker) that finds the same elements by role, label, text and so on.
- Whatever cannot be translated is not guessed at. The step becomes a line that fails with a clear message, and the
  screen lists it under "Check these before you run it". Known limits: `.and_()` / `.or_()`, `filter(has=...)`,
  Playwright-only selector syntax and CSS selectors that cross a Shadow DOM boundary (Selenium and Cypress);
  Cypress cannot press Tab or really hover; Cypress needs `chromeWebSecurity: false` (set in the bundle) for cross-origin iframes.
- **Download all** gives a zip for the chosen tool: the tests, runner config (`package.json`, `requirements.txt`, ...) and a README.

## Phase 2: Test Designer

Turns Page Models into test cases. Specs are in `docs/specs/`.

```bash
explorer run https://yourapp.example.com/dashboard          # Phase 1 writes output/<host>/<run>/pages/*.json
designer generate output/<host>/<run> -o designer-out       # writes test_suite.json and coverage.json
designer coverage designer-out                              # per-type coverage and why anything is uncovered
designer diff old/test_suite.json new/test_suite.json       # added / removed / changed cases
designer generate <run> -o designer-out --previous designer-out/test_suite.json   # keep reviewer edits
designer generate <run> --ai -c designer.yaml               # also ask the LLM for extra cases
```

Rules produce a deterministic baseline (same input and seed give the same suite). Cases whose outcome
depends on the application (form submit, search, wrong-password login) start as `needs_review`.
Destructive actions (delete, pay, send) become disabled cases and are never run by default.
AI cases always start as `pending` and can only reference components that exist.

To use the LLM, set `ai.enabled`, `ai.base_url` and `ai.model` in the YAML config, and put the key
(if any) in `UIAUTO_LLM_API_KEY`. Only text is sent, never images. Without it everything still works.

## Phase 3: Automator

Turns approved test cases into Playwright tests, runs them, and repairs broken locators safely.

```bash
automator run designer-out/test_suite.json --pages output/<host>/<run> --base-url https://test.yourapp.example.com
automator generate designer-out/test_suite.json -o generated      # code only, no run
automator run generated/ --priority P0,P1 --workers 4 --retries 1
automator heal list automator-out/results                         # what was repaired, and how
automator heal apply <heal-id>                                    # make a repair permanent (diff in generated/locators.json)
automator heal reject <heal-id>                                   # never propose that repair again
```

Output (`automator-out/`): `generated/` (page objects, tests, `locators.json`) and `results/`
(`run_result.json`, `healing.json`, `junit.xml`, and `evidence/<case>/` with trace, screenshot, console log).

Healing, in order: stored fallback locators, then a re-scan that matches the element by type, name,
attributes and position. It never heals assertions, never accepts a different type or a changed meaning
(Save to Delete), and never guesses between two equal candidates. Healed tests report `passed_healed`,
and if too many need healing the run stops with "application changed" instead of quietly passing.

Exit codes: 0 passed · 1 failures · 2 needs a person (sign-in, MFA) · 3 configuration or safety refusal ·
4 application changed. Cases marked destructive run only with `--allow-destructive` against an origin
listed in `non_production_origins`.

## Phase 4: Reporter and the whole pipeline

```bash
uiauto run --url https://test.yourapp.example.com --gate docs/ci/gate.yaml --app-version $GIT_SHA
```
runs explore, design, generate, run, report and gate in one go, and exits 0 only if the gate passes.
Or step by step:

```bash
reporter build automator-out/results --gate docs/ci/gate.yaml --app-version $GIT_SHA   # report + history + gate
reporter trends http://test.yourapp.example.com                                         # pass rate, flaky tests, heal drift
reporter quarantine add tc_ab12cd34ef --env http://test.yourapp.example.com --reason "timing issue"
reporter prune --keep-runs 100 --results automator-out/results --evidence-days 30
```

Each run writes `reports/<run-id>/`: `index.html` (one self-contained file), `summary.json` (for CI),
`summary.md` (for pull-request comments), `junit.xml` and `badges/status.svg`. The report groups failures by
cause (assertion, locator, timeout, navigation, auth, environment, data), shows regressions against the
previous run, healed locators, and flaky tests. Quarantined tests still run and are reported, but do not
count toward the gate. An unfinished run always fails the gate.

The report opens with a summary (donut chart, totals, pass rate), then a **Test cases** section: one collapsible block per
test case with its facts (id, priority, browser, time), a step list (Gherkin sentence, passed / failed / not run, and a
**View** button for the step's screenshot), the failure details with likely reasons, and the final screenshot. Failed
tests open by themselves. Runs of recorded tests fill in the steps; the step pictures are the ones taken while recording.
The Results screen shows this report under each run, with *Open in a new tab* and *Download*.

CI examples for GitHub Actions and Azure DevOps, and a sample gate policy, are in `docs/ci/`.

## Sign-in

1. The Explorer opens the URL. If it lands on a sign-in page (the app's own page or an SSO
   page such as Microsoft or Okta), it fills in the email ID and password itself. It finds
   the fields by type and label, with no app-specific selectors. It handles the
   "email, then Next, then password" flow and "Stay signed in?" prompts.
2. The browser session is saved in `.sessions/` and reused on the next run, and by other
   apps on the same sign-in. When the session expires, it signs in again.
3. The password is read only from `UIAUTO_PASSWORD`. It is never written to output or logs.
4. MFA and CAPTCHA can't be automated. The run stops with `needs_sign_in`. Use
   `--headed` without a password to sign in by hand once, and that session is reused.

## Output

```
output/<app-host>/<run-id>/
  manifest.json                         run summary, sign-in result, logout result
  app_model.json                        only with --max-pages > 1: pages, links between them, links not followed
  pages/<page>__login.json              the sign-in screen, if one was shown
  pages/<page>__authenticated.json      the target page
  pages/<page>__user-menu-open.json     only if logout was inside a user menu
  screenshots/...
```

A real example is in `samples/fixture-run/`. The schema (the contract for Phases 2–4) is
in `schemas/page_model.v1.json`; regenerate it with `explorer schema`.

Each component has:

- `type` / `subtype`: text_input, button, dropdown, checkbox, radio, switch, link, slider,
  file_upload, date_picker, accordion, tab, menu_item, option, clickable, plus composites:
  form, table, navigation, menu, modal, tabs, tab_panel, radio_group
- `locators`: ordered by stability, each checked to match exactly one element. The
  first one is marked `primary`. `value` is ready to paste into Playwright Python, and
  `args` rebuilds it in code (`uiauto.explorer.locators.generator.build`).
- `detection.confidence` and `detection.signals`: why it was classified that way.
  Anything below 0.7 is what the AI step will review.
- `role_hint`: logout, user_menu, login_form, login_submit, username, password, search
- `parent_id` / `children`: which form, table, menu or modal it belongs to. Forms built from `div`s with no `<form>` tag are grouped too (`subtype: implicit`, lower confidence, named after their heading)

## How it works

```
open URL -> wait until stable -> sign in if needed -> capture -> detect -> locate -> save
```

| Module | Role |
| --- | --- |
| `browser/manager.py` | Launches Chrome (falls back to bundled Chromium) |
| `browser/auth.py` | Detects sign-in pages, fills email and password, saves and reuses sessions |
| `explorer/navigation/stabilizer.py` | Network idle, then DOM quiet, then no visible loaders |
| `explorer/extraction/js/walker.js` | One injected script: walks the DOM, open shadow roots, labels, state |
| `explorer/extraction/dom_snapshot.py` | Runs the walker in every frame; joins Chrome's accessibility tree |
| `explorer/detection/detectors.py` | One rule-based detector per component type; add one with `@register` |
| `explorer/detection/builder.py` | Labels, composites, role hints, stable IDs |
| `explorer/locators/generator.py` | Builds candidate locators and keeps only verified-unique ones |
| `explorer/session.py` | Orchestrates one run; finds logout (opens the user menu once if needed) |
| `storage/json_store.py` | Writes the JSON files |

## Tests and accuracy

```bash
pytest -q
```

`tests/fixtures/site/app/dashboard.html` has 73 components marked with their expected type.
They cover the hard cases: shadow DOM, an iframe, custom `div` widgets, duplicate buttons in
table rows, hidden menus and modals, collapsed sections, generated IDs, and content that
loads late. Current result: **100% type accuracy and 100% of components with a verified
locator**. The test fails below 95%. The rules were tuned against this page, so treat 100% as
a regression check. The real accuracy figure comes from reviewing runs on your own apps (step 8).

## Not in this step yet

- AI enrichment is built (`ai.enabled` in the config) and tested against a fake model, but has not
  been run against your self-hosted endpoint yet. It sends page text only, no images.
- Following in-app navigation that isn't a plain link (buttons, single-page-app routes) when crawling.
