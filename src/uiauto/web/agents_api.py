"""Agent status screen API: the spec-driven harness' task board, and the controls to move work along.

The board is built by the harness' own tracker (<workdir>/ai/harness/tools/track.py) from the task plans in
ai/specs/*/tasks.md and the agents' append-only logs in ai/progress/events/. The write endpoints call the same
functions the command line uses, so every rule it enforces (known agent, task in the plan, one owner at a time,
dependencies) applies here too. If the workspace has no harness, the screen says so and the rest of the app is unaffected.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

SETUP_HINT = ("Add the harness to this folder: ai/harness/tools/track.py, ai/harness/agents/*.md and a plan at "
              "ai/specs/<feature>/tasks.md.")
GUARD = "agent-board"        # sent by the page's own script; a form or script on another site cannot add this header


class EventRequest(BaseModel):
    feature: str = Field(..., min_length=1, max_length=64)
    task: str = Field(..., min_length=1, max_length=32)
    event: str = Field(..., min_length=1, max_length=16)       # claim | progress | block | review | done | release
    agent: str = Field(..., min_length=1, max_length=64)
    note: str = Field(default="", max_length=300)
    force: bool = False


class TaskRequest(BaseModel):
    feature: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    role: str = Field(default="", max_length=64)
    deps: list[str] = Field(default_factory=list, max_length=20)


def make_router(work: Path) -> APIRouter:
    r = APIRouter()
    tools = work / "ai" / "harness" / "tools"
    cache: dict = {"key": None, "mod": None}

    def _tracker() -> ModuleType | None:
        f = tools / "track.py"
        if not f.is_file():
            return None
        key = f.stat().st_mtime_ns          # reload if the tracker is edited while the app runs
        if cache["key"] != key:
            spec = importlib.util.spec_from_file_location("uiauto_agent_tracker", f)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            cache.update(key=key, mod=mod)
        return cache["mod"]

    def _ready() -> ModuleType:
        t = _tracker()
        if t is None or not hasattr(t, "snapshot") or not hasattr(t, "add_task"):
            raise HTTPException(404, "No agent tracker found in this folder. " + SETUP_HINT)
        return t

    def _guard(x_requested_with: str | None) -> None:
        if x_requested_with != GUARD:
            raise HTTPException(403, "Missing request header")

    @r.get("/api/agents/board")
    def board():
        try:
            t = _tracker()
            if t is None or not hasattr(t, "snapshot"):
                return {"available": False, "reason": "No agent tracker found in this folder.", "hint": SETUP_HINT}
            if not t.agent_names(work):
                return {"available": False, "reason": "No agents are defined yet.", "hint": SETUP_HINT}
            return {"available": True, **t.snapshot(work)}
        except Exception as e:                                          # a malformed plan or log must not take the app down
            raise HTTPException(500, f"Could not read the agent task files: {type(e).__name__}: {e}") from e

    @r.post("/api/agents/event")
    def record(req: EventRequest, x_requested_with: str | None = Header(default=None)):
        _guard(x_requested_with)
        t = _ready()
        if req.event not in t.EVENT_STATUS:
            raise HTTPException(400, f"Unknown action '{req.event}'. Use one of: {', '.join(t.EVENT_STATUS)}")
        try:
            return {"ok": True, "message": t.record(work, req.event, req.feature, req.task, req.agent, req.note, req.force)}
        except t.TrackError as e:
            raise HTTPException(409, str(e)) from e

    @r.post("/api/agents/task", status_code=201)
    def add_task(req: TaskRequest, x_requested_with: str | None = Header(default=None)):
        _guard(x_requested_with)
        t = _ready()
        try:
            tid = t.add_task(work, req.feature, req.title, req.role, req.deps)
        except t.TrackError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "feature": req.feature, "task": tid}

    return r
