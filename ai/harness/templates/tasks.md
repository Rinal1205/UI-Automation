# Tasks: <feature>

Copy this to `ai/specs/<feature>/tasks.md`. One line per task.
Format: `- [ ] T-<n> <title> @<planned agent> deps:<T-ids or ->`
The checkbox is only a fallback; the live status comes from the event log (`track.py board`).

- [ ] T-001 Write and clarify the spec @spec-writer deps:-
- [ ] T-002 Break the spec into tasks @planner deps:T-001
- [ ] T-003 Implement <first slice> @implementer deps:T-002
- [ ] T-004 Test <first slice> @tester deps:T-003
- [ ] T-005 Review and wrap up @reviewer deps:T-004
