# Agent tracking

Every piece of work is tied to a task in `ai/specs/<feature>/tasks.md`, and every agent records what it is doing so the board shows who is doing what. This rule adds to the other rules and skills; it does not replace any step in them.

## The rules

1. **No work without a task.** If the work is not in `tasks.md`, add it to the plan first (the `planner` does this).
2. **Act as one defined agent.** The roles are the files in `ai/harness/agents/`. State which agent you are acting as and follow its file for what you may read, write and never do.
3. **Claim before you start.** Run the claim command before the first edit.
4. **Log as you go.** Record progress at milestones, and `block` with the reason the moment you are stuck.
5. **Finish cleanly.** Record `review` when ready for checking, `done` when verified. If you stop without finishing, `release` the task so another agent can take it.
6. **Never touch a task another agent has in progress.** The tool refuses a second claim.
7. **Do not edit the event log by hand.** It is append-only and one file per agent.

## Commands

Run from the workspace root (use `python` or `py`):

```
python ai/harness/tools/track.py claim    <feature> <T-id> --agent <name> --note "starting"
python ai/harness/tools/track.py progress <feature> <T-id> --agent <name> --note "validation done"
python ai/harness/tools/track.py block    <feature> <T-id> --agent <name> --note "needs decision on X"
python ai/harness/tools/track.py review   <feature> <T-id> --agent <name>
python ai/harness/tools/track.py done     <feature> <T-id> --agent <name>
python ai/harness/tools/track.py release  <feature> <T-id> --agent <name> --note "why"
python ai/harness/tools/track.py board                # who is doing what
python ai/harness/tools/track.py check                # tracking problems
```

## Statuses

`todo` -> `in-progress` -> `in-review` -> `done`, with `blocked` and `waiting` (dependencies not done) as side states.
