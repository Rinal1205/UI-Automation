# Phase 3 — Automator (generate, execute, self-heal)

| | |
| --- | --- |
| Status | Generation, execution, evidence, healing Tiers 1-2, heal review CLI, flake handling, safety checks `[built]`; Tier 3 AI healing `[open]`; video/HAR, other browsers, rerun-failed, web UI `[planned]` |
| Owner module | `src/uiauto/automator/` |
| Consumes | `TestSuite` v1, `PageModel` v1 (locators) |
| Produces | Generated Playwright tests, `RunResult` v1, `HealingProposal` v1, traces/screenshots/videos |
| Consumed by | Phase 4 |

## 1. Purpose

Convert approved test cases into **readable, runnable Playwright (Python) tests**, execute them
reliably, and keep them working when the application changes by **healing locators** — with every
heal visible and reversible.

### Scope
In: code generation, execution (local/parallel), session and data handling, evidence capture, locator healing, flake handling.
Out: designing cases (Phase 2), dashboards/CI gating policy (Phase 4). Phase 3 never edits the application under test.

## 2. Inputs and outputs

**Input**: `test_suite.json` (only `approved` and `enabled` cases by default), the PageModels it was designed from, `automator.yaml` (base URL, browsers, parallelism, timeouts, credentials references), environment variables for secrets.

**Output** (`output/<app>/<run-id>/automator/`):

```
generated/                    pytest + Playwright tests (+ page-object modules)
results/run_result.json       RunResult v1
results/healing.json          HealingProposal v1 (all heals, applied or proposed)
evidence/<case-id>/           trace.zip, screenshot-on-failure.png, video (optional), console.log, network.har (optional)
junit.xml                     standard JUnit XML (also consumed by Phase 4)
manifest.json
```

## 3. Functional requirements

### 3.1 Code generation `[built]`
- `P3-FR-01` MUST generate one pytest test per case, named from `case.id` and title, using `pytest` + `playwright`. Generated code MUST be human-readable and safe to commit.
- `P3-FR-02` MUST generate **page objects**: one class per `url_pattern`/state, one attribute per targeted component, named from the component label (sanitised, de-duplicated). Tests call page-object members, never raw selectors, so a locator fix happens in one place.
- `P3-FR-03` MUST resolve each `component_id` to its locator using `Locator.args` (rebuilt through `locators.generator.build`), primary locator first, remaining unique locators as an **ordered fallback list** stored beside it.
- `P3-FR-04` Steps map 1:1 onto the closed action vocabulary of `TestSuite` v1; an unsupported action MUST fail generation for that case with a clear message, not emit broken code.
- `P3-FR-05` Generated files MUST begin with a header: suite id, case id, tool version, source hashes, "generated — edit via regeneration or the `# keep` regions".
- `P3-FR-06` Regeneration MUST preserve hand-written code inside marked `# --- keep ---` regions and MUST NOT overwrite files marked `# generated: false`.
- `P3-FR-07` Generation is deterministic (`X-O-04`): same inputs ⇒ same files.
- `P3-FR-08` Generated tests MUST use Playwright **auto-waiting** and `expect(...)` web-first assertions. Fixed sleeps are forbidden except via an explicit, documented `wait_for` step.

### 3.2 Execution `[built]` except where noted
- `P3-FR-10` MUST execute in Chrome (`[planned]`: other browsers) with isolated browser contexts per test; no shared state between tests.
- `P3-FR-11` Authentication MUST reuse Phase 1's `AuthHandler` and saved sessions: sign in once per worker, load `storage_state` per test. Credentials come from references resolved at run time (`P2-FR-21`, `X-S-01`).
- `P3-FR-12` MUST support parallel execution (`workers`, default 1) with per-test isolation. *As built:* one browser, one isolated context per test, up to `workers` tests at a time.
- `P3-FR-13` Per-step and per-test timeouts configurable (defaults: action 10 s, test 60 s).
- `P3-FR-14` MUST capture evidence per test: Playwright trace (on failure, optionally always), screenshot on failure, console errors, failed network requests. *As built:* trace (on failure by default, `trace: always|failure|never`), failure screenshot, console and failed-request log. Video and HAR are `[planned]`.
- `P3-FR-15` MUST run **safety checks** before executing: refuse to run against a URL outside `allowed_origins`; refuse cases with `safety: destructive` unless `--allow-destructive` and the origin is on a `non_production` list.
- `P3-FR-16` MUST support tags/priority filters (`--priority P0,P1`, `--tag smoke`) (`[planned]`: rerun-failed). Filters apply at generation and at run time.
- `P3-FR-17` On MFA/CAPTCHA at sign-in MUST stop the run with the "needs human action" exit code (`X-O-02`), not mark tests failed.

### 3.3 Self-healing `[built]` for Tiers 1-2; Tier 3 `[open]`
Goal: reduce maintenance without hiding real defects.

- `P3-FR-20` **Tier 1 — fallback locators.** When the primary locator matches 0 or >1 elements, MUST try the stored fallback locators in order. Success ⇒ continue, record a heal (`method: fallback`).
- `P3-FR-21` **Tier 2 — re-explore and re-match.** If Tier 1 fails, MUST re-scan the current page with Phase 1 and match the original component to a new one by a similarity score over: type, role, accessible name, label/text, attributes (ignoring generated ids), position within parent, and neighbouring components. A match is accepted only if score ≥ `heal.min_score` (default 0.85) **and** it is unique **and** type is unchanged. Record `method: rematch`, score and evidence.
- `P3-FR-22` **Tier 3 — AI assist** `[open]`. If enabled and Tiers 1-2 fail, MAY ask the LLM to choose among the Phase 1 candidates (text only, `X-L-02`). The LLM chooses from a closed list of candidate component ids; it MUST NOT write selectors. Always `status: proposed`, never auto-applied.
- `P3-FR-23` **Guard rails — a heal MUST NOT mask a real bug.** A heal is rejected, and the test fails, when: the candidate's type differs; the element's accessible name changed to something with a different meaning (similarity < threshold); the step is an assertion on that element's text/state; or the page is not the expected `url_pattern`.
- `P3-FR-24` Each heal MUST be logged to `healing.json` with: case, step, old locator, new locator, method, score, before/after evidence (screenshot of element region, DOM snippet), timestamp, and `status ∈ applied_in_run | proposed | accepted | rejected`.
- `P3-FR-25` Heals are **run-local by default**: the run passes using the healed locator, the test is reported as `passed_healed` (distinct from `passed`), and the source is not modified.
- `P3-FR-26` `automator heal apply <proposal-id>` MUST update the locator list in the page object (and the PageModel-derived data) in a reviewable diff; `heal reject` records the decision so the same heal is not proposed again. *As built:* locators live in `generated/locators.json` (the page objects read it), so accepting a heal is a small JSON diff there; page-object Python files are not edited. Rejections are stored in `generated/healing_rejected.json`.
- `P3-FR-27` A suite with more than `heal.max_heals_per_run` (default 10) or a heal rate above `heal.max_rate` (default 20 %) MUST fail the run as **"application likely changed — re-explore"**. Mass-healing is a signal, not a success.

### 3.4 Flakiness `[built]`
- `P3-FR-30` Configurable `retries` (default 0 locally, 1 in CI). A test that fails then passes is `flaky`, not `passed`.
- `P3-FR-31` Infrastructure-class errors (navigation failure, browser closed) are retried once automatically. `retries: N` retries any failed or errored test up to N times, and is 0 by default.
- `P3-FR-32` MUST record per-test duration and attempt history in `RunResult` for Phase 4's flake analytics.

### 3.5 Interfaces `[built]` except the web app
- `P3-FR-40` CLI: `automator generate <suite> [-o out]`; `automator run <suite|generated-dir> [--priority] [--tag] [--workers] [--headed] [--retries] [--heal/--no-heal]`; `automator heal list|apply|reject`; `automator schema`.
- `P3-FR-41` Exit codes: 0 all passed (incl. `passed_healed`, which is warned); 1 test failures; 2 needs human action; 3 configuration/input error; 4 application-changed (`P3-FR-27`).
- `P3-FR-42` `[planned]` Web app: run a suite, watch progress, open evidence, review and accept/reject heals.

## 4. Data contracts (summary)

### RunResult v1
```
RunResult
  schema_version, run_id, suite_id, started_at, finished_at, duration_s
  environment { base_url, browser, browser_version, os, tool_version, workers, git_sha?, ci? }
  totals { passed, passed_healed, failed, flaky, skipped, error }
  tests[] {
    case_id, title, priority, tags[], status, duration_s
    attempts[] { n, status, duration_s, error? { type, message, step_n }, evidence{ trace?, screenshot?, video?, console?, har? } }
    steps[] { n, action, status, duration_s, locator_used, healed? }
  }
```
`status ∈ passed | passed_healed | failed | flaky | skipped | error`. `error` = infrastructure problem, `failed` = assertion/behaviour problem.

### HealingProposal v1
```
HealingProposal
  schema_version, run_id
  heals[] { id, case_id, step_n, component_id, old{strategy,value}, new{strategy,value},
            method: fallback | rematch | ai, score, evidence{before,after,dom_snippet},
            status: applied_in_run | proposed | accepted | rejected }
```

## 5. Non-functional requirements

- `P3-NFR-01` Overhead of the healing check on a passing test MUST be negligible (no extra page scans when the primary locator works).
- `P3-NFR-02` Generated suite for ≥ 200 cases SHOULD run to completion with 4 workers without cross-test interference.
- `P3-NFR-03` Evidence files MUST be size-capped and traces retained only for failed/flaky tests by default.
- `P3-NFR-04` No secret may appear in traces, HAR or logs: sensitive request headers and form values MUST be masked (`X-S-01`).
- `P3-NFR-05` Generated code MUST pass a linter (`ruff`) and type check without errors.

## 6. Errors and edge cases

| Situation | Required behaviour |
| --- | --- |
| Component removed from the app | Heal attempts fail; test fails with `component_missing`; proposal lists candidates |
| Two candidates tie in rematch | Do not heal; fail with `ambiguous_match` and list both |
| App is down / DNS fails | All affected tests `error`; run exit 1, message `application_unreachable` |
| Session expired mid-run | Re-authenticate once; if it fails, `needs_sign_in` |
| Test depends on earlier test's data | Not allowed; cases must be independent (Phase 2 preconditions create state) |
| Dialog / new tab / download appears | Handled by generated helpers; unexpected dialogs auto-dismissed and logged |
| Stale PageModel | Warn when PageModel capture time is older than `stale_after_days`; healing will be heavier |

## 7. Acceptance criteria

- **AC-P3-01** *Given* the fixture `TestSuite`, *when* generated, *then* every enabled approved case yields a test file that compiles, contains no raw selectors, and imports cleanly. `[built]` (a `ruff` run is `[planned]`: not yet checked)
- **AC-P3-02** *Given* the fixture app, *when* the generated suite runs, *then* all `P0` cases pass in Chrome. `[built]`
- **AC-P3-03** *Given* the fixture app with a button's `id` changed, *when* run, *then* the test is `passed_healed` via `fallback` and `healing.json` records it. `[built]`
- **AC-P3-04** *Given* a button renamed from "Save" to "Delete", *when* run, *then* the heal is **rejected** and the test fails (`P3-FR-23`). `[built]`
- **AC-P3-05** *Given* 30 % of locators broken, *when* run, *then* exit code 4 is returned. `[built]`
- **AC-P3-06** *Given* a destructive case and a production-flagged origin, *when* run, *then* it is refused (exit 3) without opening the page. `[built]`
- **AC-P3-07** *Given* a heal proposal is accepted, *when* the suite is rerun, *then* it is `passed`, not `passed_healed`, and the change touched only `locators.json`. `[built]`
- **AC-P3-08** *Given* any output (code, traces, HAR, logs), *when* searched for the password, *then* it does not appear. `[built]`
- **AC-P3-09** *Given* a test that fails once then passes on retry, *when* reported, *then* its status is `flaky`. `[built]`
- **AC-P3-10** *Given* regenerate after the user edited a `# keep` region, *then* the edit is preserved. `[built]`
- **AC-P3-11** *Given* MFA at sign-in, *when* run, *then* exit code 2 and no test is marked failed. `[built]` for missing or failed sign-in; MFA itself is not simulated.

## 8. Test strategy

Fixture app extended with a **mutation mode** (flags that change ids, labels, structure, remove elements) so heal tiers and guard rails are tested deterministically; generated-code linting in CI; parallelism stress test; secret-leak scan over all artifacts; mocked LLM for Tier 3.

## 9. Open questions

1. Execution environment: developer laptops only, or also CI agents / containers? Which browsers beyond Chrome?
2. Target environments and their safety classification (prod vs test); allowed origins.
3. Test-data strategy for state-changing flows: reset endpoints, seeded accounts, or API setup?
4. Should accepted heals be committed automatically via pull request, or always by a human?
5. Acceptable language/framework for generated tests if the team prefers TypeScript Playwright over Python.

## 10. Definition of done

Generation, execution, evidence and all three healing tiers (Tier 3 behind flag) implemented; guard rails proven by mutation tests; exit codes documented; schemas committed; secret scan green; ACs pass; README quick-start.

## 11. Implementation notes (as built)

- **Generated tests are async** (`async def test_...(ui)`), because the Phase 1 scanner used for re-matching is async. `pytest generated/` works for people through the generated `conftest.py` (needs `pytest-asyncio`); the `automator run` command executes the same functions in-process and does not need pytest.
- **Locator order** is the Phase 1 order of stability. The primary locator gets `locate_timeout_ms` (default 3 s) to appear before any fallback is tried, so slow pages do not trigger heals.
- **Assertions are never rematched** (`expect_text`, `expect_value`, `expect_state`, `expect_count`); only fallbacks are tried. A missing element for an `expect hidden` step passes.
- **Matching** (`automator/scoring.py`): same type is required; name similarity must be at least 0.6; score is a weighted blend of name (0.40), attributes (0.20), parent (0.15), role (0.10), position among siblings (0.10) and subtype (0.05); it must reach `heal.min_score` (0.85) and beat the runner-up by `ambiguity_margin` (0.03).
- **Heal budget:** more than `max_heals_per_run` (10) heals, or more than `max_rate` (20 %) of tests healed, ends the run with status `application_changed` and exit code 4, whatever the pass/fail counts.
- **Origins:** `allowed_origins` empty means only the origins named in the suite; `base_url` redirects every URL in the suite to another environment.
