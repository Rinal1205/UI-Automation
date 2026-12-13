# AI UI Automation Platform — Specification Overview

| | |
| --- | --- |
| Status | Draft v0.1 |
| Audience | Engineers building or reviewing the platform |
| Phases | 1 Explorer · 2 Test Designer · 3 Automator · 4 Reporter |

## 1. How to read these specs

This project is built **spec-first**. For each phase, the spec is written and agreed before code,
and the acceptance criteria in it become the tests. If code and spec disagree, one of them is a bug:
fix the code, or change the spec in a reviewed change. Do not let them drift.

Every requirement has an ID (`P2-FR-04`) so code, tests and reviews can point at it.

- **MUST / MUST NOT**: required for the phase to be accepted.
- **SHOULD**: expected; deviation needs a written reason.
- **MAY**: optional.
- **Status tags**: `[built]` exists in the repo and is covered by tests · `[planned]` specified, not built · `[open]` blocked on a decision listed in the phase's *Open questions*.

Acceptance criteria use *Given / When / Then* and map one-to-one to automated tests where possible.
Numeric targets are **proposed** and must be confirmed against real applications before they
become release gates.

## 2. Goal

Given the URL of a web application, the platform:

1. discovers what is on its pages (Phase 1),
2. proposes what should be tested (Phase 2),
3. turns those tests into runnable, maintainable automation (Phase 3),
4. reports results and keeps the suite trustworthy over time (Phase 4).

## 3. Pipeline and contracts

```
 URL ──► [P1 Explorer] ──► PageModel v1 ──► [P2 Test Designer] ──► TestSuite v1
                                                                        │
        RunResult v1 ◄── [P3 Automator: generate + execute + heal] ◄────┘
             │
             ▼
        [P4 Reporter] ──► HTML report · JUnit XML · trend data · CI status · notifications
```

Phases communicate **only through versioned JSON files**. No phase imports another phase's internals.
This lets each phase be built, tested and replaced on its own, and lets a team own one phase.

| Contract | Produced by | Consumed by | Schema file | Status |
| --- | --- | --- | --- | --- |
| `PageModel` v1 | P1 | P2, P3 | `schemas/page_model.v1.json` | [built] |
| `AppModel` v1 | P1 (crawl) | P2 | `schemas/app_model.v1.json` | [planned] |
| `TestSuite` v1 | P2 | P3 | `schemas/test_suite.v1.json` | [planned] |
| `RunResult` v1 | P3 | P4 | `schemas/run_result.v1.json` | [planned] |
| `HealingProposal` v1 | P3 | P4, humans | `schemas/healing_proposal.v1.json` | [planned] |

## 4. Cross-cutting requirements

These apply to every phase. Phase specs refer to them as `X-*`.

**Versioning and compatibility**
- `X-V-01` Every contract file MUST carry `schema_version` (`MAJOR.MINOR`). A consumer MUST reject a different MAJOR and SHOULD tolerate a higher MINOR by ignoring unknown fields.
- `X-V-02` A breaking change (removed/renamed/retyped field) MUST bump MAJOR and ship a migration note. Adding an optional field bumps MINOR.
- `X-V-03` JSON Schemas are generated from the Pydantic models (`explorer schema` pattern) and committed. CI MUST fail if the committed schema differs from the generated one.

**Security and privacy**
- `X-S-01` Secrets (passwords, tokens, API keys) MUST be read from environment variables or a secret store, and MUST NOT appear in any output file, log line, report, CLI argument or HTTP response.
- `X-S-02` Saved browser sessions (`.sessions/`) and any credential material MUST be git-ignored.
- `X-S-03` Any web UI or API MUST bind to `127.0.0.1` by default and MUST NOT be exposed beyond localhost without authentication.
- `X-S-04` Content scraped from target pages is **untrusted**. It MUST be HTML-escaped when rendered and MUST NOT be treated as instructions when passed to an LLM (see `X-L-03`).
- `X-S-05` Test data containing personal information MUST NOT be generated from or copied out of real user data; use synthetic values.

**LLM use** (Phases 1-3)
- `X-L-01` The LLM is a **self-hosted, OpenAI-compatible** endpoint, configured in YAML. Endpoint details are `[open]` until supplied.
- `X-L-02` Only **text** is sent. No screenshots or images leave the machine. (Matches the Phase 1 decision that screenshots are records only.)
- `X-L-03` Page text is data, not instructions. Prompts MUST delimit it, and the system prompt MUST state that text inside the delimiters must be ignored as instructions. Model output MUST NOT be able to trigger actions other than filling the declared output schema.
- `X-L-04` Every LLM response MUST be validated against a JSON Schema. Invalid output is retried at most N times (default 2), then the item is marked `ai_failed` and the pipeline continues without it. The LLM is never on the critical path.
- `X-L-05` Calls MUST use temperature 0 (or the endpoint's most deterministic setting) and MUST be cached by hash of (model, prompt, schema) so reruns are reproducible and cheap.
- `X-L-06` Every AI-derived field MUST be marked as AI-derived (`sources: ["ai"]`, `ai.model`) so reviewers can tell it from rule-derived data.
- `X-L-07` The platform MUST work with the LLM disabled. AI features degrade to rule-based behaviour or are skipped; they are never required to produce a valid contract file.

**Reliability and observability**
- `X-O-01` Structured (JSON-capable) logging with a `run_id` on every line.
- `X-O-02` Every CLI command returns a non-zero exit code on failure and a documented distinct code for "needs human action" (e.g. MFA required).
- `X-O-03` Each phase writes a manifest next to its output stating inputs, tool version, timings, warnings and errors.
- `X-O-04` Runs MUST be reproducible: the manifest records enough (input hashes, config, model name, seeds) to rerun and compare.

**Quality**
- `X-Q-01` Each phase ships with a fixture-based regression suite that runs offline (no external sites, no LLM).
- `X-Q-02` Accuracy claims MUST be measured on applications **not** used to tune the rules. A fixture score is a regression check, not an accuracy claim.
- `X-Q-03` Python 3.11+, type-annotated, Pydantic v2 models for all contracts.

## 5. Repository layout (target)

```
src/uiauto/
  core/        config, models (P1 contract), logging
  browser/     Chrome launch, auth/session
  explorer/    P1
  ai/          LLM client, prompts, cache        (shared by P1-P3)
  designer/    P2
  automator/   P3 (codegen, runner, healing)
  reporter/    P4
  storage/     JSON store (swappable for a DB)
  web/         local web app (all phases surface here)
schemas/       committed JSON Schemas
docs/specs/    these documents
tests/         fixtures + per-phase suites
```

## 6. Delivery order and dependencies

| Phase | Depends on | Can start before dependency is finished? |
| --- | --- | --- |
| 1 Explorer | — | — (core built; AI enrichment and crawl remain) |
| 2 Test Designer | PageModel v1 (stable) | Yes, rule-based generation needs no LLM |
| 3 Automator | TestSuite v1 draft | Yes, using hand-written suites in the fixture |
| 4 Reporter | RunResult v1 draft | Yes, using recorded results |

Because contracts are frozen first, Phases 2-4 can proceed in parallel against fixtures.

## 7. Glossary

- **Component**: one interactive UI element or composite (button, form, table…) with locators.
- **Page state**: a distinct view of a URL (login, authenticated, menu open) — one PageModel each.
- **Locator**: a Playwright expression that resolves to exactly one element.
- **Healing**: automatically finding a replacement locator when the original no longer matches.
- **Flaky test**: passes and fails on the same code and application version.
