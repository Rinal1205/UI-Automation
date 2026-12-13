"""Run ids: the start time on this machine's own clock, e.g. 2026-12-08T22:04:18 written as 2026-12-08T22-04-18.

People match a run to what they did on their own clock, so the id (and the folder named after it) uses local time.
The exact moment is still stored in UTC in `started_at` fields and in the history database.
"""
from __future__ import annotations

import re
from datetime import datetime

RUN_ID_FORMAT = "%Y-%m-%dT%H-%M-%S"
RUN_ID_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d$")


def local_run_id(started: datetime) -> str:
    """The run id for a start time (timezone-aware, any zone)."""
    return started.astimezone().strftime(RUN_ID_FORMAT)
