# Phase 1 — Explorer

| | |
| --- | --- |
| Status | Core, AI enrichment (against a mock), stable IDs, crawling and implicit-form grouping `[built]`; live LLM endpoint and real-app accuracy `[open]` |
| Owner module | `src/uiauto/explorer/`, `browser/`, `storage/` |
| Produces | `PageModel` v1.1 (`schemas/page_model.v1.json`), `RunManifest` |
| Consumed by | Phase 2, Phase 3 |

## 1. Purpose

Open a URL in Google Chrome, sign in if required, wait for the page to settle, and write a JSON
**Page Model** listing every interactive component with its type, label, state, attributes and
**verified-unique Playwright locators**. Python and Playwright only; **no image processing**.

### Scope
In: single-page scan, sign-in (own page and SSO), saved sessions, logout detection, component detection and locators, JSON output, CLI and local web UI.
Out: interpreting what the page *means* (Phase 2), acting on the page (Phase 3), reporting (Phase 4), analysing screenshots.

## 2. Inputs and outputs

**Input**: target URL; optional `UIAUTO_USERNAME` / `UIAUTO_PASSWORD`; optional YAML config (`configs/default.yaml`).

**Output** (`output/<app-host>/<run-id>/`):

```
manifest.json                        RunManifest: status, auth result, pages, errors
pages/<page>__<state>.json           PageModel per page state
screenshots/<page>__<state>.png      records only, never analysed
```

`RunManifest.status` ∈ `running | completed | needs_sign_in | failed`.
`auth.status` ∈ `not_required | session_reused | signed_in | needs_sign_in`.

## 3. Functional requirements

### 3.1 Navigation and stability
- `P1-FR-01` `[built]` MUST open the URL in Google Chrome and fall back to bundled Chromium if Chrome is absent.
- `P1-FR-02` `[built]` MUST wait for the page to settle: network idle, then DOM quiet for `dom_quiet_ms` (default 600), then no visible loaders, bounded by `max_wait_ms` (default 15 000). On timeout it MUST proceed and record a warning, not fail.

### 3.2 Authentication
- `P1-FR-10` `[built]` MUST detect a sign-in page (the app's own or an SSO provider) without app-specific selectors, using field type and label.
- `P1-FR-11` `[built]` MUST complete single-step and multi-step flows (email → Next → password → "Stay signed in?").
- `P1-FR-12` `[built]` MUST read the password only from `UIAUTO_PASSWORD` (`X-S-01`).
- `P1-FR-13` `[built]` MUST save the authenticated session under `.sessions/` and reuse it for later runs against any app using the same sign-in, re-authenticating when it has expired.
- `P1-FR-14` `[built]` On MFA or CAPTCHA MUST stop with `needs_sign_in` and not retry. A headed run with no password lets a human sign in once; that session is then reused.
- `P1-FR-15` `[built]` MUST find the logout control and, when `verify_logout` is set, click it and confirm the sign-in page returns. If it is inside a user menu, MUST open the menu once and also capture that state as `user_menu_open`.

### 3.3 Capture
- `P1-FR-20` `[built]` MUST walk the DOM of the top document and every frame, including open shadow roots, and join Chrome's accessibility tree.
- `P1-FR-21` `[built]` MUST record per node: tag, attributes, label, accessible name, placeholder, text, visibility, enabled/required/readonly/checked/selected/expanded state, bounding box, frame path and shadow-DOM flag.

### 3.4 Detection
- `P1-FR-30` `[built]` MUST classify each component as one of: `text_input, button, dropdown, checkbox, radio, switch, link, slider, file_upload, date_picker, accordion, tab, menu_item, option, clickable`, plus composites `form, table, navigation, menu, modal, tabs, tab_panel, radio_group`.
- `P1-FR-31` `[built]` Detection MUST be rule-based, one detector per type, extensible by registering a new detector without editing the others.
- `P1-FR-32` `[built]` Every component MUST carry `detection.confidence` (0-1), `detection.detector` and `detection.signals` explaining the classification.
- `P1-FR-33` `[built]` MUST attach `role_hint` where applicable: `logout, user_menu, login_form, login_submit, username, password, search`.
- `P1-FR-34` `[built]` MUST record `parent_id` / `children` for components inside a form, table, menu or modal.
- `P1-FR-35` `[built]` MUST group controls into a `form` composite when no `<form>` element exists. *As built:* the smallest container that is not inside a real form, holds at least two visible fields, and has a submit-like button (`type=submit`, or text such as Save, Send, Create, Sign in, Continue). The form gets `subtype: implicit`, confidence 0.65 (so AI review sees it), its fields and buttons as children, and is named after its heading or legend. Containers inside `nav`, tables and tab lists are not considered, and open shadow roots are not searched.
- `P1-FR-36` `[built]` Component IDs MUST be stable across runs on an unchanged page (derived from type, role, name and structural position, not from a counter).

### 3.5 Locators
- `P1-FR-40` `[built]` MUST generate candidate locators and keep only those verified to match **exactly one** element at capture time, in the right frame.
- `P1-FR-41` `[built]` Strategies, most to least stable: `test_id` (configurable attributes), `role`, `label`, `placeholder`, `text`, `id`, `name`, `css`, `nth`. The first kept is `primary`.
- `P1-FR-42` `[built]` Each locator MUST include `value` (paste-ready Playwright Python) and `args` (machine-readable, rebuildable via `locators.generator.build`). Phase 3 depends on `args`.
- `P1-FR-43` `[built]` Auto-generated-looking IDs (hashes, counters) MUST NOT be used as `id` locators.
- `P1-FR-44` `[built]` A component with no unique locator MUST be marked `locator_status: unresolved` and counted in `summary.unresolved_locators`.

### 3.6 AI enrichment `[built]` against a mocked LLM; `[open]` against the real endpoint
- `P1-FR-50` `[built]` When `ai.enabled`, components with `confidence < ai_confidence_threshold` (default 0.7) or `type == clickable` MUST be sent to the LLM for review, **text and DOM-derived attributes only** (`X-L-02`).
- `P1-FR-51` `[built]` The LLM MAY propose `suggested_type`, `suggested_name`, `purpose`, `confidence`. It MUST NOT delete a component, change a locator, or overwrite rule-derived fields; it writes to the `ai` block only. A reviewer-facing flag marks components where `suggested_type != type`.
- `P1-FR-52` `[built]` Batch components per call and respect a configurable token budget per page; excess components are skipped and counted in the manifest.
- `P1-FR-53` `[open]` All of `X-L-01..07` apply. Implemented in `uiauto/ai/` and tested with a fake client; not yet run against the real self-hosted endpoint, whose details are still needed. Failures mark components `ai.status: ai_failed`; the run still completes. Enable with `ai: {enabled: true, base_url, model}` in the config; the key comes from `UIAUTO_LLM_API_KEY`.

### 3.7 Crawling `[built]`
- `P1-FR-60` MUST optionally explore beyond one page: follow same-origin links to a configurable `max_pages` (default 1 = today's behaviour) and `max_depth` (default 2), de-duplicating pages by `url_pattern` (numeric/UUID path segments collapse to `{id}`; the query string is ignored) and by content `fingerprint`. *As built:* plain links only, in breadth-first order. Following buttons or in-app navigation without a link (single-page-app routing) is `[planned]`.
- `P1-FR-61` MUST honour an allow/deny list of URL patterns (regexes on path and query; deny is checked first) and MUST NOT follow links whose `role_hint`, text or address indicates a destructive action (logout, sign out, delete, remove, unsubscribe, deactivate and similar; the word list is configurable). Crawling is read-only: it navigates with GET, never clicks a button and never submits a form. Mail and phone links, file downloads (by extension) and other origins are skipped. The logout check, if requested, runs after the crawl, from the start page.
- `P1-FR-62` MUST emit an `AppModel` v1 (`app_model.json`, `schemas/app_model.v1.json`) listing pages and states with their depth, navigation edges (`from_page → link component → to_page`), and every link that was not followed with the reason. Pages that return an HTTP error, redirect off the origin or to an already-visited page, or lose the session are skipped and recorded. The manifest carries `crawl: {visited, skipped: {reason: count}}`. Options: `explorer run --max-pages N --max-depth N --allow REGEX --deny REGEX`, and a "Pages to explore" field in the web app.

### 3.8 Interfaces
- `P1-FR-70` `[built]` CLI: `explorer run <url> [--headed] [--verify-logout] [-c config] [-o out] [--no-screenshots] [-u user]`; `explorer schema`; `explorer web`.
- `P1-FR-71` `[built]` Local web app (`explorer web`, `127.0.0.1:8000`): start a run, browse components with type filter and search, view locators, screenshot, download JSON, list previous runs. `X-S-03`/`X-S-04` apply.
- `P1-FR-72` `[built]` Exit code 0 only when `status == completed`.

## 4. Data contract: PageModel v1 (summary)

Authoritative definition: `schemas/page_model.v1.json`, generated from `src/uiauto/core/models.py`.

```
PageModel
  schema_version, run_id
  page        { url, url_pattern, title, state_id, fingerprint, screenshot, captured_at, viewport }
  summary     { total, by_type{}, unresolved_locators, low_confidence }
  logout?     { where the logout control is }
  components[] {
      id, type, subtype?, role?, role_hint?
      accessible_name?, label?, placeholder?, text?, tag, attributes{}
      state { visible, enabled, required?, readonly?, checked?, selected?, expanded? }
      properties{}                       type-specific: options, headers, href …
      bbox?, frame_path[], in_shadow_dom
      parent_id?, children[]
      locators[] { strategy, value, args{}, unique, stability, primary }
      locator_status
      detection { sources[], confidence, detector, signals[] }
      ai? { model, status (ok|ai_failed), disagrees, suggested_type?, suggested_name?, purpose?, confidence?, notes? }
  }
```

Contract rules: breaking changes follow `X-V-02`. Phases 2-3 MUST NOT rely on `dom_ref` (internal to one run).

Version history: 1.0 initial; **1.1** adds `ai.status`, `ai.disagrees` and `RunManifest.ai` (all optional, so 1.0 consumers still work).

## 5. Non-functional requirements

- `P1-NFR-01` A typical page (≈100 components) SHOULD be scanned in under 15 s after it settles (observed: 3-13 s on the fixture and flipkart.com home page).
- `P1-NFR-02` Scanning MUST NOT modify application data. Only read-only interactions are allowed (opening a user menu, sign-in).
- `P1-NFR-03` Output for an unchanged page SHOULD be identical across runs apart from timestamps and run id (supports `P1-FR-36` and Phase 3 healing).
- `P1-NFR-04` Detection rules MUST be unit-testable without a browser where they operate on the walker's JSON.

## 6. Errors and edge cases

| Situation | Required behaviour |
| --- | --- |
| Page never settles | Proceed after `max_wait_ms`; warning in manifest |
| Wrong password | `status: failed`, error text without the password |
| MFA / CAPTCHA | `status: needs_sign_in`, exit code 1, no retry |
| Cross-origin iframe | Component recorded with `frame_path`; if not scriptable, flagged and listed in manifest |
| Closed shadow root | Cannot be walked; recorded as a warning |
| Duplicate controls (e.g. row buttons) | Locators must still be unique, typically via `nth` or container scoping |
| Page redirects to another origin | Follow; record both in manifest |
| Network failure / DNS error | `status: failed` with the error |

## 7. Acceptance criteria

- **AC-P1-01** *Given* the fixture `dashboard.html` (73 labelled components), *when* explored, *then* type accuracy ≥ 95 % and ≥ 95 % of components have a verified locator. `[built]` (currently 100 % / 100 %; the test fails below 95 %)
- **AC-P1-02** *Given* the two-step fixture sign-in, *when* run with credentials, *then* `auth.status == signed_in`, and a second run reports `session_reused`. `[built]`
- **AC-P1-03** *Given* `verify_logout`, *when* the run ends, *then* the sign-in page is shown and `logout_verified == true`. `[built]`
- **AC-P1-04** *Given* any run, *when* all output files, saved sessions and logs are searched, *then* the password string does not appear. `[built]`
- **AC-P1-05** *Given* a real application not used for tuning, *when* a reviewer checks a sample of ≥ 200 components, *then* type accuracy is reported and ≥ 90 % `[proposed]`.
- **AC-P1-06** *Given* every locator in a PageModel, *when* resolved against the same live page, *then* each matches exactly one element. `[built]`
- **AC-P1-07** *Given* AI enabled and a mocked LLM returning invalid JSON, *when* enrichment runs, *then* the run completes and affected components are marked `ai_failed`. `[built]`
- **AC-P1-08** *Given* `max_pages: 5` on the fixture site, *when* crawled, *then* an `AppModel` lists ≤ 5 distinct pages, performs no form submissions, and never clicks logout. `[built]` Tested against a multi-page fixture by recording every request the server received: no logout or delete page was requested, and no request used a method other than GET.
- **AC-P1-09** *Given* an unchanged page explored twice, *when* component IDs are compared, *then* they are identical. `[built]`

## 8. Test strategy

Offline fixture site (`tests/fixtures/site/`) with a fake two-step IdP; unit tests for detectors; an accuracy test (`tests/accuracy.py`) with expected types marked in the fixture; mocked LLM for enrichment. Real-app accuracy is a manual review (`X-Q-02`).

## 9. Open questions

1. Self-hosted LLM: endpoint URL, model name, auth method, context size, request limits. (blocks `P1-FR-50..53`)
2. Which real applications are the evaluation set for `AC-P1-05`?
3. Is crawling required for MVP, or is single-page-per-run enough while Phase 2 starts?
4. Are closed shadow roots or cross-origin iframes present in target applications?

## 10. Definition of done

All `[planned]` requirements implemented or explicitly deferred in writing; ACs above pass; schema committed and CI-checked; README matches behaviour; real-app accuracy reported.
