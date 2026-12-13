# Phase 2 — Test Designer

| | |
| --- | --- |
| Status | Rule engine, data, coverage, review merge, diff, AI path (mock), CLI `[built]`; web review screen `[built]`; real LLM `[open]` |
| Owner module | `src/uiauto/designer/` (uses shared `src/uiauto/ai/`) |
| Consumes | `PageModel` v1, optional `AppModel` v1 |
| Produces | `TestSuite` v1 (`schemas/test_suite.v1.json`) |
| Consumed by | Phase 3 |

## 1. Purpose

Turn Page Models into a **reviewable set of test cases**: what to test, with which steps, which data
and which expected results, each traceable to the components it exercises. Rules produce a
deterministic baseline; the LLM (optional) adds business-meaningful cases and richer expectations.

### Scope
In: test-case design, test data generation (synthetic), traceability, coverage measurement, human review workflow.
Out: running tests (Phase 3), discovering the page (Phase 1), reporting (Phase 4). Phase 2 never opens a browser.

## 2. Inputs and outputs

**Input**: one or more `PageModel` files (or an `AppModel` referencing them); optional `designer.yaml` (priorities, data profiles, exclusions); optional free-text **intent** per page (e.g. "checkout flow") that guides AI generation.

**Output** (`output/<app>/<run-id>/designer/`):

```
manifest.json            inputs (hashes), tool/model versions, counts, warnings
test_suite.json          TestSuite v1
coverage.json            component and rule coverage
review/                  optional: per-case review state (approved|rejected|edited)
```

## 3. Functional requirements

### 3.1 Rule-based generation (no LLM) `[built]`
- `P2-FR-01` MUST generate a baseline suite from PageModels alone, deterministically: same input + config ⇒ byte-identical `test_suite.json` apart from timestamps.
- `P2-FR-02` MUST apply a catalogue of **design rules**, one module per rule, registered like Phase 1 detectors. Minimum catalogue:

| Rule | Applies to | Cases generated |
| --- | --- | --- |
| `smoke_load` | every page and page state | page loads, title present, key landmarks visible. The case id includes the page, so pages that share a navigation bar still get one smoke case each |
| `text_input_valid` / `_empty` / `_boundary` | text_input with `required`, `maxlength`, `min/max`, `pattern`, `type=email/number/…` | valid value; required left empty; just inside/outside length and range limits; format violations |
| `form_submit` | form | valid submit; each required field omitted; submit with all invalid |
| `login` | forms with `role_hint: login_form` | valid, wrong password, empty fields, locked-out handling is *not* generated (destructive) |
| `dropdown_options` | dropdown, radio_group | every option selectable; selection reflected in state |
| `toggle` | checkbox, switch | toggle on/off, state reflects |
| `tabs_navigation` | tabs | each tab selectable; its panel becomes visible |
| `accordion` | accordion | expand and collapse |
| `modal` | modal and its opener button (never a link) | open, close via close button, close via Escape. The Escape case is `needs_review` unless the dialog is a native `<dialog>`, because custom dialogs often do not close on Escape |
| `table_basic` | table | visible; row count as captured; each distinct row action available. Sorting is `[planned]`: Phase 1 does not yet record header controls as components |
| `navigation_links` | navigation | each same-origin link reaches a page without error |
| `search` | `role_hint: search` | non-empty query returns, empty query handled |
| `file_upload` | file_upload | accepts allowed type; rejects disallowed (when `accept` is set) |
| `logout` | `role_hint: logout` | returns to sign-in page |
| `destructive_actions` | buttons/links matching destructive words | one disabled `needs_review` case each, never run by default (`P2-FR-04`) |

- `P2-FR-03` Each case MUST have a stable `id` derived from (rule, target component ids, variant), so regenerating after a small change keeps unchanged cases' IDs.
- `P2-FR-04` Rules MUST NOT generate destructive or irreversible actions (delete, pay, submit order, send) as executable steps. They MAY emit them as `status: needs_review` with `safety: destructive` and `disabled: true`.
- `P2-FR-05` Generation MUST use only components with `locator_status: resolved`. Unresolved ones are listed in `coverage.json` as `untestable` with the reason.

### 3.2 AI-assisted generation `[built]` against a mocked LLM; `[open]` against the real endpoint
- `P2-FR-10` When `ai.enabled`, the designer MAY ask the LLM to propose additional cases from a page's **structure and text** plus the optional intent: end-to-end scenarios across components, business-rule validations, and clearer titles and expected results.
- `P2-FR-11` AI cases MUST reference only existing `component_id`s. A case referencing an unknown id MUST be discarded and counted.
- `P2-FR-12` AI cases MUST carry `origin: ai`, `ai.model`, and start as `review_status: pending`. Rule-based cases start as `approved` unless flagged.
- `P2-FR-13` The LLM MUST NOT invent selectors, URLs or credentials. Steps target components by id only.
- `P2-FR-14` Duplicate detection: a proposed AI case whose (targets, action sequence) equals an existing case MUST be dropped.
- `P2-FR-15` `X-L-01..07` apply.

### 3.3 Test data `[built]`
- `P2-FR-20` MUST generate **synthetic** values per field from a data profile: names, emails (`@example.com`), phone, address, dates, numbers, free text; plus boundary and invalid variants (`X-S-05`).
- `P2-FR-21` Credentials MUST be referenced by logical name (`{{creds.default.username}}`), never embedded. Resolved at run time in Phase 3 from environment or secret store.
- `P2-FR-22` Data generation MUST be seeded (`seed` in config) for reproducibility.
- `P2-FR-23` Values that must be unique per run (emails, names) MUST use a template (`user+{{run_id}}@example.com`).

### 3.4 Traceability and coverage `[built]`
- `P2-FR-30` Every case and every step MUST list the `component_id`s and `page_state` it touches.
- `P2-FR-31` `coverage.json` MUST report: components covered / total by type; components with no case; rules that applied vs skipped; untestable components with reasons.
- `P2-FR-32` Re-running against a **newer** PageModel set MUST produce a `diff`: cases added, removed (target gone), changed (target locator or type changed), unchanged.

### 3.5 Review workflow `[built]` except the web screen
- `P2-FR-40` Cases have `review_status ∈ pending | approved | rejected | needs_review`. Rule cases whose outcome is application-specific (form submit, search, wrong-password login) start as `needs_review`. Phase 3 executes only `approved` cases unless `--include-pending` is given.
- `P2-FR-41` Reviewer edits (title, data, expected results, enabled flag) MUST survive regeneration: edited cases are matched by `id` and keep the human's changes; conflicts are reported, not silently overwritten.
- `P2-FR-42` `[built]` The web app MUST let a reviewer filter by origin/status/priority, edit and approve cases, and export the suite. *As built* (`explorer web`, page **Review cases**): filter by status, priority, origin, rule and text; approve, reject or mark needs-review one case or a selection; edit title, expected result, priority and the *values* of `fill`, `select` and `press` steps; switch a case on or off; see coverage and what is not covered; download the JSON; keyboard shortcuts (`j`/`k`, `a`/`r`/`n`). Rules enforced by the server, not just the screen: a wording or data edit sets `edited` so regeneration keeps it; the address in a `goto` step cannot be changed; a destructive case cannot be switched on without an explicit confirmation, and a bulk status change never switches one on; every save names the version it was based on and a stale save is refused with 409 instead of overwriting; saves are serialised, so simultaneous edits have exactly one winner.

### 3.6 Interfaces `[built]`
- `P2-FR-50` CLI: `designer generate <page-or-app-model...> [--ai] [-c config] [-o out]`; `designer coverage`; `designer diff <old> <new>`; `designer schema`.
- `P2-FR-51` Python API: `generate_suite(page_models, config) -> TestSuite` is pure (no I/O), for use in tests and other tools.
- `P2-FR-52` Exit code 0 on success even if some cases are `needs_review`; non-zero only for invalid input or internal failure.

## 4. Data contract: TestSuite v1 (summary)

```
TestSuite
  schema_version, suite_id, generated_at
  source { page_models[]: {file, sha256}, app_model?, designer_version, ai_model? }
  config_hash, seed
  cases[] {
    id, title, description?
    type: smoke | functional | negative | boundary | navigation | e2e
    priority: P0 | P1 | P2 | P3
    origin: rule | ai | human
    rule?: "text_input_boundary"
    review_status: pending | approved | rejected | needs_review
    edited: bool                      # a human changed it; regeneration keeps the change
    safety: safe | destructive
    enabled: bool
    tags[]
    preconditions[] { kind: authenticated | page | data, value }
    page_state: { url, url_pattern, state_id }
    targets[]: component_id           # all components exercised
    steps[] {
      n, action: goto | click | fill | select | check | uncheck | press | hover | upload | wait_for | expect
      target?: { component_id, role_hint? }
      data?: { value | template | from_profile }
      expect?: { kind: visible | hidden | text | value | state | url | title | count | enabled | disabled, value?, negate? }
      description
    }
    expected_result: string
    trace { components[], requirement_ids[]? }
  }
  coverage_summary
```

Rules: steps never contain locators (`X-V-02` safe against locator drift; Phase 3 resolves `component_id` → locator at generation/run time). Actions form a **closed vocabulary**; adding one is a MINOR bump and requires Phase 3 support.

## 5. Non-functional requirements

- `P2-NFR-01` Rule-based generation for a 500-component application SHOULD complete in under 5 s on a laptop.
- `P2-NFR-02` The suite SHOULD be small enough to review: a configurable per-page cap (`max_cases_per_component`, default 6) prevents combinatorial explosion; excess goes to coverage as `skipped_by_cap`.
- `P2-NFR-03` Output MUST be deterministic (`P2-FR-01`); AI output MUST be cached (`X-L-05`).

## 6. Errors and edge cases

| Situation | Required behaviour |
| --- | --- |
| PageModel has wrong `schema_version` MAJOR | Reject with clear error (`X-V-01`) |
| Page with 0 resolved components | Emit only `smoke_load`; warn |
| Hidden/disabled components | No interaction steps; at most an `expect hidden/disabled` check |
| Same control on many pages (header nav) | Generate once, reference the other pages (dedupe by `url_pattern` + component signature) |
| LLM unavailable | Complete with rule-based suite; manifest records `ai: skipped(reason)` |
| Case would need real data (SSN, card) | Mark `needs_review`, no value generated |

## 7. Acceptance criteria

- **AC-P2-01** *Given* the fixture PageModels, *when* generated twice with the same seed, *then* the two `test_suite.json` files are identical except timestamps. `[built]`
- **AC-P2-02** *Given* a required text input with `maxlength=20`, *when* generated, *then* cases exist for exactly 20 characters (all kept) and 21 characters (only the first 20 kept, because the browser enforces `maxlength`). Required-and-empty is covered by the `form_submit` rule. `[built]`
- **AC-P2-03** *Given* the fixture pages, *when* generated, *then* every component is either targeted by ≥ 1 case or listed in `coverage.json` with a reason, and for component types that have a rule (text input, form, tab, table, modal, accordion, radio, switch, date picker, file upload) ≥ 80 % are covered. `[built]` Overall coverage is lower (47 of 76 components on the fixture) because plain buttons, sliders and custom dropdowns have no generic rule: their outcome is application-specific. They are reported as `no_rule`, not hidden.
- **AC-P2-04** *Given* a destructive control (delete, logout-and-erase), *when* generated, *then* no executable step clicks it; the case is `needs_review` and `disabled`. `[built]`
- **AC-P2-05** *Given* a mocked LLM returning a case that references `component_id: "nope"`, *when* merged, *then* the case is discarded and counted in the manifest. `[built]`
- **AC-P2-06** *Given* a reviewer edits case C's expected result, *when* the suite is regenerated, *then* C keeps the edit. `[built]`
- **AC-P2-07** *Given* two PageModel sets where a button was removed, *when* diffed, *then* the cases targeting it are listed as `removed`. `[built]`
- **AC-P2-08** *Given* any output, *when* searched for passwords or real-looking PII, *then* none is found (`X-S-01`, `X-S-05`). `[built]`
- **AC-P2-09** *Given* the LLM disabled, *when* generation runs, *then* a valid schema-conformant suite is produced. `[built]`
- **AC-P2-10** *Given* the committed `test_suite.v1.json`, *when* regenerated from models in CI, *then* it matches (`X-V-03`). `[built]`

## 8. Test strategy

Pure-function unit tests per rule using small hand-written PageModels (no browser); snapshot tests of `test_suite.json` for the fixture; property tests for boundary generators; mocked LLM client with canned good, malformed and hostile outputs (including prompt-injection text inside page labels); review-merge tests.

## 9. Open questions

1. Which test types matter most to the business — smoke, regression, negative, e2e? (sets priority defaults)
2. Is there an existing test-management tool (Jira Xray, TestRail, Azure Test Plans) to export to? `[open]`
3. Who reviews AI-proposed cases, and is a review gate mandatory before execution?
4. Are there business rules or requirement documents that should feed AI generation as extra text input?
5. Data constraints per application (valid account types, reference data) that synthetic data must respect.

## 10. Definition of done

Rule catalogue implemented with unit tests; deterministic suite for fixture; coverage and diff reports; review state persisted; AI path implemented behind a flag with mocks; schema committed; web review screen; ACs pass.

## 11. Implementation notes (as built)

- **Smoke case ids include the page.** Smoke cases are page-level, so pages that share a navigation bar still get one each. (Found when a 6-page crawl produced 3.)
- **Custom dialogs:** the Escape-closes-dialog case is `needs_review` unless the dialog is a native `<dialog>`.
- **Review screen files:** it finds `test_suite.json` files under the work folder (`explorer web --workdir`), writes them atomically, and reads `coverage.json` beside the suite.
