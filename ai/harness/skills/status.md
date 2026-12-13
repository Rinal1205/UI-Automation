# Status

Show which agent is doing what, and flag tracking problems. Read-only apart from the generated status file.

## Steps

1. Run `python ai/harness/tools/track.py board` (add `--feature <name>` for one feature).
2. Run `python ai/harness/tools/track.py check` and report any problems it lists.
3. Run `python ai/harness/tools/track.py board --write` to refresh `ai/progress/STATUS.md`.
4. Summarise for the user in a few lines: what is in progress and by whom, what is blocked and why, what is waiting on dependencies, what is next.
5. Do not change task state. If a task looks stale, tell the user and suggest `release`.
