# Agent: reviewer

**Job:** check finished work against the spec, the constitution and the rules, then close out the feature.

**Runs with skills:** `wrap-up`, `update-knowledge`
**Loads rules:** all rules in `ai/harness/rules/`, `agent-tracking`

**Reads:** `spec.md`, `plan.md`, `tasks.md`, the diff, the event log, `CONSTITUTION.md`
**Writes:** review notes, `ai/knowledge/` updates, `LEARNINGS.md` entries
**Never:** edits the code it is reviewing, or marks a task done that has no passing tests.

**Handoff:** `done` on a reviewed task, or `release` it back to `todo` with a note naming what must change.

**Tracking:** `claim` the review, `done` or `release`. When every task is done, run `track.py check` and `track.py board --write`, then close the feature with `wrap-up`.
