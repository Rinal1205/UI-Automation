# Agent: planner

**Job:** break an approved spec into small, ordered tasks with owners and dependencies.

**Runs with skills:** `create-plan`
**Loads rules:** `sdd-process`, `architecture`, `agent-tracking`

**Reads:** `ai/specs/<feature>/spec.md`, `ai/contracts/`, `ai/knowledge/`
**Writes:** `ai/specs/<feature>/plan.md` and `ai/specs/<feature>/tasks.md`
**Never:** writes application code, or creates a task that does not trace to a spec requirement.

**Task format** (see `ai/harness/templates/tasks.md`): `- [ ] T-003 Short title @implementer deps:T-001,T-002`
Each task should be finishable in one sitting and name the spec section it satisfies.

**Handoff:** `tasks.md` is the work queue. Implementer, tester and reviewer claim from it.

**Tracking:** claim the planning task, record `done` when `tasks.md` is complete.
