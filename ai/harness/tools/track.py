#!/usr/bin/env python3
"""Agent progress tracker for the spec-driven harness. Standard library only.

Who is doing what is derived from two kinds of file:

  ai/specs/<feature>/tasks.md          the plan: one line per task, written by humans / the planner
  ai/progress/events/<agent>.jsonl     append-only events, one file per agent (no merge conflicts)

Nothing here edits tasks.md, specs, rules or skills. The board is always recomputed
from the event files, so it can never disagree with the log.

Commands:
  claim|progress|block|review|done|release <feature> <task> --agent NAME [--note TEXT]
  add-task <feature> <title> [--role AGENT] [--deps T-001,T-002]
  board [--feature F] [--write] [--json]
  check [--stale-hours N]
  sync [--apply]        compare (or copy) ai/harness -> .windsurf and root mirrors
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

EVENT_STATUS = {
    "claim": "in-progress",
    "progress": "in-progress",
    "block": "blocked",
    "review": "in-review",
    "done": "done",
    "release": "todo",
}
TASK_RE = re.compile(r"^\s*[-*]\s*\[(?P<box>[ xX])\]\s*(?P<id>[A-Za-z]+-\d+)\s+(?P<rest>.*)$")
ROLE_RE = re.compile(r"@([\w-]+)")
DEPS_RE = re.compile(r"deps:\s*([\w\-, ]+)")
FEATURE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class TrackError(Exception):
    pass


# --------------------------------------------------------------------------- paths
def default_root() -> Path:
    # ai/harness/tools/track.py -> workspace root is three levels up
    return Path(__file__).resolve().parents[3]


def paths(root: Path) -> dict[str, Path]:
    return {
        "agents": root / "ai" / "harness" / "agents",
        "specs": root / "ai" / "specs",
        "events": root / "ai" / "progress" / "events",
        "status": root / "ai" / "progress" / "STATUS.md",
    }


def now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- loading
def agent_names(root: Path) -> list[str]:
    d = paths(root)["agents"]
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.md") if not p.stem.lower().startswith(("readme", "_")))


def load_tasks(root: Path) -> dict[str, dict[str, dict]]:
    """{feature: {task_id: {title, role, deps, checked}}} from every ai/specs/*/tasks.md."""
    out: dict[str, dict[str, dict]] = {}
    specs = paths(root)["specs"]
    if not specs.is_dir():
        return out
    for f in sorted(specs.glob("*/tasks.md")):
        tasks: dict[str, dict] = {}
        for line in f.read_text(encoding="utf-8").splitlines():
            m = TASK_RE.match(line)
            if not m:
                continue
            rest = m["rest"]
            role = ROLE_RE.search(rest)
            deps = DEPS_RE.search(rest)
            title = DEPS_RE.sub("", ROLE_RE.sub("", rest)).strip(" -|")
            tasks[m["id"].upper()] = {
                "title": title,
                "role": role.group(1) if role else "",
                "deps": [d.strip().upper() for d in deps.group(1).split(",") if d.strip() and d.strip() != "-"] if deps else [],
                "checked": m["box"].lower() == "x",
            }
        out[f.parent.name] = tasks
    return out


def load_events(root: Path) -> tuple[list[dict], int]:
    events: list[dict] = []
    bad = 0
    d = paths(root)["events"]
    if d.is_dir():
        for f in sorted(d.glob("*.jsonl")):
            for line in f.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    e = json.loads(line)
                    e["ts"], e["agent"], e["feature"], e["task"], e["event"]  # noqa: B018 - required keys
                    events.append(e)
                except (ValueError, KeyError):
                    bad += 1
    events.sort(key=lambda e: (e["ts"], e["agent"]))
    return events, bad


def fold(events: list[dict]) -> dict[tuple[str, str], dict]:
    """Latest event wins. 'release' clears the owner; 'done' keeps it."""
    state: dict[tuple[str, str], dict] = {}
    for e in events:
        key = (e["feature"], e["task"].upper())
        s = state.setdefault(key, {"status": "todo", "agent": "", "ts": "", "note": "", "claimed": False})
        s["status"] = EVENT_STATUS.get(e["event"], s["status"])
        s["agent"] = "" if e["event"] == "release" else e["agent"]
        s["ts"] = e["ts"]
        s["note"] = e.get("note", "")
        if e["event"] == "claim":
            s["claimed"] = True
    return state


def build_rows(root: Path, only: str | None = None) -> list[dict]:
    tasks = load_tasks(root)
    events, _ = load_events(root)
    state = fold(events)
    rows: list[dict] = []
    for feature, items in tasks.items():
        if only and feature != only:
            continue
        for tid, t in items.items():
            s = state.get((feature, tid))
            status = s["status"] if s else ("done" if t["checked"] else "todo")
            waiting = [d for d in t["deps"] if _status_of(state, tasks, feature, d) != "done"]
            if status == "todo" and waiting:
                status = "waiting"
            rows.append({
                "feature": feature, "task": tid, "title": t["title"], "planned": t["role"],
                "status": status, "agent": s["agent"] if s else "", "updated": s["ts"] if s else "",
                "note": s["note"] if s else "", "waiting_on": waiting,
            })
    return sorted(rows, key=lambda r: (r["feature"], _natural(r["task"])))


def _status_of(state: dict, tasks: dict, feature: str, tid: str) -> str:
    s = state.get((feature, tid))
    if s:
        return s["status"]
    return "done" if tasks.get(feature, {}).get(tid, {}).get("checked") else "todo"


def _natural(task_id: str) -> tuple[str, int]:
    prefix, _, num = task_id.rpartition("-")
    return prefix, int(num) if num.isdigit() else 0


# --------------------------------------------------------------------------- recording
def record(root: Path, event: str, feature: str, task: str, agent: str, note: str, force: bool) -> str:
    known = agent_names(root)
    if agent not in known:
        raise TrackError(f"unknown agent '{agent}'. Defined agents: {', '.join(known) or '(none - add ai/harness/agents/*.md)'}")
    tasks = load_tasks(root)
    task = task.upper()
    if feature not in tasks:
        raise TrackError(f"no ai/specs/{feature}/tasks.md. Work needs a task in the plan first.")
    if task not in tasks[feature]:
        raise TrackError(f"task {task} is not in ai/specs/{feature}/tasks.md. Add it to the plan before working on it.")

    events, _ = load_events(root)
    cur = fold(events).get((feature, task), {"status": "todo", "agent": ""})
    if event == "claim" and not force:
        if cur["status"] == "in-progress" and cur["agent"] != agent:
            raise TrackError(f"{task} is already in progress by '{cur['agent']}'. Use --force to take it over.")
        if cur["status"] == "done":
            raise TrackError(f"{task} is already done.")
        waiting = [d for d in tasks[feature][task]["deps"] if _status_of(fold(events), tasks, feature, d) != "done"]
        if waiting:
            raise TrackError(f"{task} is waiting on {', '.join(waiting)}. Use --force to start anyway.")
    if event in ("progress", "block", "review", "done") and not force:
        if cur["agent"] != agent:
            who = f"owned by '{cur['agent']}'" if cur["agent"] else "not claimed"
            raise TrackError(f"{task} is {who}. Claim it first (or --force).")

    d = paths(root)["events"]
    d.mkdir(parents=True, exist_ok=True)
    line = json.dumps({
        "ts": now().isoformat(timespec="milliseconds"), "agent": agent, "feature": feature,
        "task": task, "event": event, "note": note,
    }, ensure_ascii=False)
    with open(d / f"{agent}.jsonl", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(line + "\n")
    return f"{agent}: {event} {feature}/{task} -> {EVENT_STATUS[event]}"


def add_task(root: Path, feature: str, title: str, role: str = "", deps: list[str] | None = None) -> str:
    """Append a task to ai/specs/<feature>/tasks.md (creating it if needed) and return its id."""
    if not FEATURE_RE.match(feature or ""):
        raise TrackError("feature must be letters, digits, '.', '_' or '-' (max 64), e.g. 'checkout'")
    title = " ".join((title or "").split())
    if not title or len(title) > 200:
        raise TrackError("task title must be 1-200 characters")
    if "@" in title or "deps:" in title.lower():
        raise TrackError("task title cannot contain '@' or 'deps:' (they mark the agent and dependencies)")
    if role and role not in agent_names(root):
        raise TrackError(f"unknown agent '{role}'. Defined agents: {', '.join(agent_names(root))}")
    deps = [d.strip().upper() for d in (deps or []) if d and d.strip() and d.strip() != "-"]
    existing = load_tasks(root).get(feature, {})
    missing = [d for d in deps if d not in existing]
    if missing:
        raise TrackError(f"dependency {', '.join(missing)} is not a task in '{feature}'")
    nums = [int(i.split("-")[1]) for i in existing if i.startswith("T-") and i.split("-")[1].isdigit()]
    tid = f"T-{(max(nums) if nums else 0) + 1:03d}"
    f = paths(root)["specs"] / feature / "tasks.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    text = f.read_text(encoding="utf-8") if f.is_file() else f"# Tasks: {feature}\n\n"
    if text and not text.endswith("\n"):
        text += "\n"
    line = f"- [ ] {tid} {title}" + (f" @{role}" if role else "") + f" deps:{','.join(deps) or '-'}"
    f.write_text(text + line + "\n", encoding="utf-8", newline="\n")
    return tid


# --------------------------------------------------------------------------- views
def _ago(ts: str) -> str:
    if not ts:
        return "-"
    secs = int((now() - datetime.fromisoformat(ts)).total_seconds())
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= n:
            return f"{secs // n}{unit} ago"
    return "just now"


def by_agent(root: Path, rows: list[dict]) -> dict[str, list[dict]]:
    out = {a: [] for a in agent_names(root)}
    for r in rows:
        if r["agent"] and r["status"] in ("in-progress", "blocked", "in-review"):
            out.setdefault(r["agent"], []).append(r)
    return out


def render_text(root: Path, rows: list[dict]) -> str:
    if not rows:
        return "No tasks found. Add ai/specs/<feature>/tasks.md (see ai/harness/templates/tasks.md)."
    head = ["FEATURE", "TASK", "STATUS", "AGENT", "UPDATED", "TITLE"]
    data = [[r["feature"], r["task"], r["status"], r["agent"] or (f"({r['planned']})" if r["planned"] else "-"),
             _ago(r["updated"]), r["title"] + (f"  [{r['note']}]" if r["note"] else "")] for r in rows]
    widths = [max(len(str(x[i])) for x in [head] + data) for i in range(5)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths) + "  {}"
    lines = [fmt.format(*head), fmt.format(*["-" * w for w in widths], "-----")] + [fmt.format(*d) for d in data]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    lines += ["", "Totals: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), "", "By agent:"]
    for agent, items in by_agent(root, rows).items():
        if items:
            lines.append(f"  {agent}: " + "; ".join(f"{i['feature']}/{i['task']} ({i['status']})" for i in items))
        else:
            lines.append(f"  {agent}: idle")
    return "\n".join(lines)


def render_markdown(root: Path, rows: list[dict]) -> str:
    out = ["# Agent status", "", f"_Generated {now().strftime('%Y-%m-%d %H:%M UTC')} by `ai/harness/tools/track.py board --write`. "
           "Do not edit; it is rebuilt from `ai/progress/events/`._", "", "## By agent", "", "| Agent | Working on |", "|---|---|"]
    for agent, items in by_agent(root, rows).items():
        out.append(f"| {agent} | " + ("<br>".join(f"{i['feature']}/{i['task']} - {i['title']} ({i['status']})" for i in items) or "idle") + " |")
    out += ["", "## Tasks", "", "| Feature | Task | Status | Agent | Updated | Title | Note |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append(f"| {r['feature']} | {r['task']} | {r['status']} | {r['agent'] or '-'} | {_ago(r['updated'])} | {r['title']} | {r['note']} |")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- snapshot
def agent_jobs(root: Path) -> dict[str, str]:
    """Each agent's one-line job, from the '**Job:**' line of its definition file."""
    jobs: dict[str, str] = {}
    for name in agent_names(root):
        text = (paths(root)["agents"] / f"{name}.md").read_text(encoding="utf-8")
        line = next((ln for ln in text.splitlines() if ln.startswith("**Job:**")), "")
        jobs[name] = line.replace("**Job:**", "").strip()
    return jobs


def snapshot(root: Path) -> dict:
    """Everything a status view needs, in one read-only JSON-able dict."""
    rows = build_rows(root)
    events, _ = load_events(root)
    return {
        "generated": now().isoformat(timespec="seconds"),
        "rows": rows,
        "agents": by_agent(root, rows),
        "jobs": agent_jobs(root),
        "events": events[-40:][::-1],
        "problems": check(root, 24),
    }


# --------------------------------------------------------------------------- check
def check(root: Path, stale_hours: float) -> list[str]:
    issues: list[str] = []
    events, bad = load_events(root)
    if bad:
        issues.append(f"{bad} unreadable line(s) in ai/progress/events/")
    tasks = load_tasks(root)
    known = set(agent_names(root))
    for e in events:
        if e["agent"] not in known:
            issues.append(f"event by unknown agent '{e['agent']}' on {e['feature']}/{e['task']}")
        if e["task"].upper() not in tasks.get(e["feature"], {}):
            issues.append(f"event for {e['feature']}/{e['task']} which is not in tasks.md")
    for (feature, tid), s in fold(events).items():
        if s["status"] == "done" and not s["claimed"]:
            issues.append(f"{feature}/{tid} marked done but never claimed")
        if s["status"] == "in-progress" and s["ts"]:
            age = now() - datetime.fromisoformat(s["ts"])
            if age > timedelta(hours=stale_hours):
                issues.append(f"{feature}/{tid} in progress by {s['agent']} with no update for {int(age.total_seconds() // 3600)}h")
    return issues


# --------------------------------------------------------------------------- sync
def mirror_pairs(root: Path) -> list[tuple[Path, Path]]:
    h = root / "ai" / "harness"
    return [(h / "rules", root / ".windsurf" / "rules"), (h / "skills", root / ".windsurf" / "workflows"),
            (h / "AGENTS.md", root / "AGENTS.md"), (h / "LEARNINGS.md", root / "LEARNINGS.md")]


def sync(root: Path, apply: bool) -> list[str]:
    report: list[str] = []
    for src, dst in mirror_pairs(root):
        if not src.exists():
            continue
        files = [(src, dst)] if src.is_file() else [(p, dst / p.name) for p in sorted(src.glob("*.md"))]
        for s, d in files:
            rel = d.relative_to(root).as_posix()
            if not d.exists():
                state = "missing"
            elif s.read_bytes() != d.read_bytes():
                state = "differs"
            else:
                continue
            if apply:
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(s, d)
                report.append(f"copied   {rel}")
            else:
                report.append(f"{state:<8} {rel}")
        if src.is_dir() and dst.is_dir():
            names = {p.name for p in src.glob("*.md")}
            report += [f"extra    {p.relative_to(root).as_posix()} (not in ai/harness; left alone)" for p in sorted(dst.glob("*.md")) if p.name not in names]
    return report


# --------------------------------------------------------------------------- cli
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="track.py", description=__doc__.split("\n\n")[0])
    p.add_argument("--root", type=Path, default=None, help="workspace root (default: derived from this file's location)")
    sub = p.add_subparsers(dest="cmd", required=True)
    for ev in EVENT_STATUS:
        s = sub.add_parser(ev, help=f"record '{ev}' on a task")
        s.add_argument("feature")
        s.add_argument("task")
        s.add_argument("--agent", required=True)
        s.add_argument("--note", default="")
        s.add_argument("--force", action="store_true")
    n = sub.add_parser("add-task", help="append a task to ai/specs/<feature>/tasks.md")
    n.add_argument("feature")
    n.add_argument("title")
    n.add_argument("--role", default="", help="planned agent, e.g. implementer")
    n.add_argument("--deps", default="", help="comma-separated task ids, e.g. T-001,T-002")
    b = sub.add_parser("board", help="show who is doing what")
    b.add_argument("--feature")
    b.add_argument("--write", action="store_true", help="also write ai/progress/STATUS.md")
    b.add_argument("--json", action="store_true")
    c = sub.add_parser("check", help="find tracking problems (non-zero exit if any)")
    c.add_argument("--stale-hours", type=float, default=24)
    y = sub.add_parser("sync", help="compare ai/harness with .windsurf and root mirrors")
    y.add_argument("--apply", action="store_true", help="copy canonical -> mirror (default is report only)")

    a = p.parse_args(argv)
    root = (a.root or default_root()).resolve()
    try:
        if a.cmd in EVENT_STATUS:
            print(record(root, a.cmd, a.feature, a.task, a.agent, a.note, a.force))
        elif a.cmd == "add-task":
            tid = add_task(root, a.feature, a.title, a.role, a.deps.split(","))
            print(f"added {a.feature}/{tid}")
        elif a.cmd == "board":
            rows = build_rows(root, a.feature)
            if a.json:
                print(json.dumps(rows, indent=2))
            else:
                print(render_text(root, rows))
            if a.write:
                out = paths(root)["status"]
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(render_markdown(root, rows), encoding="utf-8", newline="\n")
        elif a.cmd == "check":
            issues = check(root, a.stale_hours)
            print("\n".join(issues) if issues else "ok: no tracking problems")
            return 1 if issues else 0
        elif a.cmd == "sync":
            rep = sync(root, a.apply)
            print("\n".join(rep) if rep else "mirrors are in sync")
            return 1 if rep and not a.apply and any(not r.startswith("extra") for r in rep) else 0
    except TrackError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
