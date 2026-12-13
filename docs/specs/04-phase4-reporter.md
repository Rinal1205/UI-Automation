# Phase 4 — Reporter (reporting, trends, CI)

| | |
| --- | --- |
| Status | Report, history, trends, flaky detection and quarantine, gate, CI examples, `uiauto run` pipeline `[built]`; notifications `[open]`; web dashboard `[built]`; staleness and time-to-first-failure `[planned]` |
| Owner module | `src/uiauto/reporter/` (+ `web/`) |
| Consumes | `RunResult` v1, `HealingProposal` v1, `TestSuite` v1, `PageModel` v1, evidence files |
| Produces | HTML report, JUnit XML / JSON summary, history store, trend views, CI status, notifications |

## 1. Purpose

Make results **understandable, comparable over time and actionable**: what failed and why, what
healed, what is flaky, how coverage and stability are trending, and whether a build may proceed.

### Scope
In: single-run report, history and trends, flake and heal analytics, CI integration, notifications, release gate.
Out: running tests (Phase 3), generating cases (Phase 2). Phase 4 is read-only with respect to all other phases' outputs.

## 2. Inputs and outputs

**Input**: one or more run directories containing `run_result.json`, `healing.json`, `junit.xml`, evidence; optional `reporter.yaml` (gate thresholds, retention, notification targets).

**Output**:
```
reports/<run-id>/
  index.html            self-contained single-run report (opens from disk, no server)
  summary.json          machine-readable summary (stable contract for CI)
  junit.xml             pass-through or normalised
  badges/status.svg
history/history.sqlite  per-test results across runs (or equivalent store behind an interface)
trends/trends.json      aggregated series for the dashboard
```

## 3. Functional requirements

### 3.1 Single-run report `[built]`
- `P4-FR-01` MUST produce a **self-contained HTML report** (no external network requests, `X-S-04` escaping) showing: totals and pass rate; duration; environment; failures first, grouped by **failure cause**; healed tests; flaky tests; skipped.
- `P4-FR-02` Each failed test MUST show: title, priority, failing step, error message, locator used, evidence (screenshot, trace link, console/network errors), attempt history, and a one-click reproduce command.
- `P4-FR-03` MUST classify each failure into a cause: `assertion` (behaviour differs), `locator` (element not found/ambiguous), `timeout`, `navigation`, `auth`, `environment`, `data`, `unknown`. Classification is rule-based from error type and context; an optional LLM pass MAY refine `unknown` ones (`X-L-*`) `[planned]`: rules only for now.
- `P4-FR-04` MUST show healing activity: each heal with old/new locator, method, score and before/after evidence, and its review status.
- `P4-FR-05` MUST be deterministic for the same inputs, and usable offline.

### 3.2 History and trends `[built]` except where noted
- `P4-FR-10` MUST ingest each run into a history store keyed by (`case_id`, `run_id`, `environment`), behind a storage interface so SQLite can be replaced by a server database.
- `P4-FR-11` MUST compute per case and per suite, over a window (default 30 runs): pass rate, mean/p95 duration, flake rate, heal rate, (`[planned]`: time-to-first-failure, which needs per-test timestamps), and **new failures vs previous run** (regressions) and **fixed** tests.
- `P4-FR-12` **Flaky detection**: a test is flaky when it has both pass and fail outcomes on the same `app_version`/commit within the window, or passed only on retry ≥ N times. Flaky tests MUST be listed with a flake score and can be **quarantined** (excluded from the gate, still run and reported).
- `P4-FR-13` Coverage trend: components covered by approved cases vs components discovered (Phase 2 `coverage.json`) over time `[built]`; and **staleness**: age of PageModels `[planned]` (the Automator already warns about stale models at run time).
- `P4-FR-14` Drift report: pages whose heal rate rose across runs, ranked, with suggested re-exploration.
- `P4-FR-15` Retention policy configurable (`keep_runs`, `keep_evidence_days`); pruning removes evidence before summaries.

### 3.3 CI/CD integration `[built]`
- `P4-FR-20` MUST publish **JUnit XML** and `summary.json` in a documented schema; MUST provide ready-to-use pipeline examples for GitHub Actions and Azure DevOps (`[open]` which is required).
- `P4-FR-21` **Release gate**: `reporter gate <run> --policy gate.yaml` returns exit 0/1 based on rules, e.g. `p0_pass_rate == 100%`, `overall_pass_rate >= 95%`, `new_failures == 0`, `heal_rate <= 20%`, `quarantined excluded`. The decision and each rule's verdict MUST be printed and written to `summary.json`.
- `P4-FR-22` MUST write a concise **Markdown summary** suitable for a pull-request comment or job summary.
- `P4-FR-23` MUST be runnable as a step after Phase 3 in one command: `uiauto run --url … --gate gate.yaml` (explore → design → generate → run → report) with each stage skippable. *As built:* exploring is skipped with `--pages`, designing with `--suite`, and the design stage is cached by a hash of the page models (ignoring run ids, timestamps and pixel positions) and the designer settings. Exploring and running are never cached because they observe the live application.

### 3.4 Notifications `[open]`
- `P4-FR-30` MAY notify a configured channel (email, Teams, Slack, webhook) on gate failure or a regression, with a link and a short summary. Webhook URLs and tokens are secrets (`X-S-01`).
- `P4-FR-31` Notifications MUST be rate-limited and de-duplicated (same failure set ⇒ one message per N hours).
- `P4-FR-32` Notification content MUST NOT include secrets, scraped personal data or full page text.

### 3.5 Web dashboard `[built]`
- `P4-FR-40` `[built]` Extend `explorer web` (`127.0.0.1`, `X-S-03`) with: runs list, run detail (same as HTML report), per-test history, flaky list with quarantine toggle, heal review queue, trend charts, and coverage view.
- `P4-FR-41` `[built]` Heal review in the UI MUST call `automator heal accept|reject` so there is one source of truth. The screen calls the same `heal_ops.accept` and `heal_ops.reject` functions the command uses.
- `P4-FR-42` `[built]` Charts MUST show the denominator (`n` runs / tests) and handle empty and single-run states.

### 3.6 Interfaces
- `P4-FR-50` CLI: `reporter build <results-dir>` (ingests, reports and, with `--gate`, decides; there is no separate `ingest` command); `reporter trends`; `reporter gate <summary.json> --policy`; `reporter quarantine add|remove`; `reporter prune`; `reporter schema`.
- `P4-FR-51` Exit codes: 0 gate passed; 1 gate failed; 3 invalid input; never non-zero merely because tests failed unless the gate says so.

## 4. Data contract: summary.json v1 (summary)

```
Summary
  schema_version, run_id, suite_id, generated_at
  verdict { gate: pass | fail | none, rules[] { name, expected, actual, passed } }
  totals { total, passed, passed_healed, failed, flaky, skipped, error, quarantined }
  rates { pass_rate, p0_pass_rate, heal_rate, flake_rate }
  duration_s
  failures[] { case_id, title, priority, cause, step, message, evidence_links[] }
  regressions[] { case_id }   fixed[] { case_id }
  flaky[] { case_id, score }
  healing { count, by_method{}, pending_review }
  coverage { components_total, components_covered }
  links { report, trace_dir }
```

## 5. Non-functional requirements

- `P4-NFR-01` HTML report for 1 000 tests MUST open in under 3 s and stay under 25 MB without video (large evidence is linked, not inlined). *Tested:* the file stays under 25 MB and builds in under 5 s; opening time in a browser is not measured.
- `P4-NFR-02` Ingestion of a run SHOULD take under 5 s for 1 000 tests.
- `P4-NFR-03` Reports MUST NOT contain secrets; evidence is scanned and masked before inclusion (`X-S-01`).
- `P4-NFR-04` Accessibility: HTML report meets WCAG AA contrast and is keyboard navigable; status is never conveyed by colour alone.
- `P4-NFR-05` Idempotent: ingesting the same run twice does not duplicate history.

## 6. Errors and edge cases

| Situation | Required behaviour |
| --- | --- |
| Missing evidence file | Report shows "evidence not available" and continues |
| Partially written / interrupted run | Report marked `incomplete`; gate fails closed |
| First run (no history) | Trends show empty state; regressions section says "no baseline" |
| Run from a different environment | Trends keyed by environment; never mixed silently |
| Schema MAJOR mismatch | Reject with message naming expected and found versions |
| Very large run | Paginate/virtualise lists; summary remains complete |

## 7. Acceptance criteria

- **AC-P4-01** *Given* a recorded `RunResult` with failures, healed, flaky and skipped tests, *when* built, *then* the HTML report lists each in its own section and opens with no network access. `[built]`
- **AC-P4-02** *Given* a failed locator test, *when* reported, *then* its cause is `locator` and the evidence screenshot is shown. `[built]`
- **AC-P4-03** *Given* history showing a test passing in run N-1 and failing in run N, *when* reported, *then* it appears under `regressions`. `[built]`
- **AC-P4-04** *Given* a test with pass and fail on the same commit, *when* analysed, *then* it is flagged flaky; *when* quarantined, *then* it no longer counts toward the gate but still appears in the report. `[built]`
- **AC-P4-05** *Given* policy `p0_pass_rate == 100%` and one failing P0, *when* gate runs, *then* exit 1 and the failing rule is named. `[built]`
- **AC-P4-06** *Given* an interrupted run, *when* gate runs, *then* it fails closed. `[built]`
- **AC-P4-07** *Given* the same run ingested twice, *then* history is unchanged. `[built]`
- **AC-P4-08** *Given* the report and summary, *when* searched for the password or API tokens, *then* none is found. `[built]`
- **AC-P4-09** *Given* hostile text in a page label (`<script>…</script>`), *when* rendered in the report/dashboard, *then* it is displayed as text and not executed. `[built]`
- **AC-P4-10** *Given* a GitHub Actions workflow from the examples, *when* run on the fixture, *then* the job fails or passes according to the gate and posts the Markdown summary. `[built]` in part: the example workflows are validated as YAML and `uiauto run` with a gate is run end to end on the fixture (pass, cached rerun, failing gate). They have not been run on GitHub Actions or Azure DevOps themselves.

## 8. Test strategy

Golden-file tests for HTML/summary from recorded `RunResult` fixtures (including hostile strings); history-store tests with synthetic multi-run sequences (regression, flake, heal-drift); gate policy table tests; CI example validated in a sample repository; accessibility check with an automated audit on the report.

## 9. Open questions

1. CI system(s) in use (GitHub Actions, Azure DevOps, Jenkins, GitLab)?
2. Notification channels required, and who owns webhook secrets?
3. Release-gate thresholds the business will accept; who may override a failed gate?
4. Where must history live (local SQLite vs shared server DB), and is multi-user access needed (which would require authentication, `X-S-03`)?
5. Retention requirements for evidence (privacy, storage cost).
6. Does a test-management tool need results pushed to it?

## 10. Definition of done

Report, history, flake and heal analytics, gate and CI examples implemented; summary schema committed; hostile-input and secret-leak tests green; dashboard views delivered; end-to-end `pipeline run` works on the fixture; ACs pass.

## 11. Implementation notes (as built)

- **Rates are percentages** (0-100) in `summary.json`; `null` means nothing to measure (for example no P0 tests), and a gate rule on a `null` metric passes with a note.
- **Pass rate** counts `passed`, `passed_healed` and `flaky` as passing, and excludes `skipped` and quarantined tests. Healed and flaky counts are reported beside it.
- **Environment** is the run's `base_url` unless `--env` is given. History, regressions and flaky detection never mix environments.
- **Regressions** compare with the most recent earlier *completed* run in the same environment. With none, the report says it is the baseline.
- **Flaky** means: the test was reported `flaky` in a run, or it both passed and failed on the same `--app-version`. Score = (flaky runs + pass/fail flips) / runs in the window. A pass-to-fail change across *different* versions is a regression, not flakiness.
- **Failure causes** come from the Automator's error type: `locator:*` is `locator`; `action` (the browser refused an action) is `assertion`; `config` is `auth` when the message mentions credentials or sign-in, otherwise `data`.
- **Fail closed:** a run with no `finished_at`, or a status other than `completed` (`needs_human_action`, `application_changed`, `config_error`, `interrupted`), fails every gate unless the policy sets `allow_incomplete`.
- **Secrets:** besides the Automator's own scrubbing, the reporter replaces the values of `UIAUTO_PASSWORD` and `UIAUTO_LLM_API_KEY` in everything it writes.
- **Report:** one HTML file with no scripts and no external requests. Failure screenshots up to 400 KB each (12 MB in total) are embedded; traces and logs are linked by relative path.
- **Dashboard (page *Results* in `explorer web`):** a project is a folder with `results/`, `reports/`, `generated/` and `history.sqlite`; the screen finds them under the work folder. Filters sit in one row above the content (project, environment, number of runs) and scope everything below; while data reloads the previous render stays, dimmed. Tabs: **Runs** (newest first, gate verdict and failed rules, the full report in a sandboxed frame), **Trends** (pass rate, tests needing repair, run time and coverage as one-series line charts with an end label, a crosshair readout that snaps to the nearest run, keyboard access with the arrow keys, and a table view; a run with no value leaves a gap; one run shows the point and says a line appears after the second), **Flaky tests** (quarantine and release), **Healed locators** (accept and reject, with the old and new locator and an element screenshot).
- **What the browser may fetch:** only report files and evidence (`reports/<run>/index.html|summary.json|summary.md|junit.xml|badges/status.svg`, `results/evidence/**.png|zip|log`). Reports are served with `Content-Security-Policy: default-src 'none'; sandbox` and `nosniff`, so a report cannot run script or load anything even if it were tampered with. Run results, history and generated tests cannot be downloaded.
- **Quarantine** takes effect the next time a report is built; it does not rewrite finished reports.
- **Heal rate in history** is computed from the recorded heals (tests with at least one heal over tests), the same measure the report uses.
