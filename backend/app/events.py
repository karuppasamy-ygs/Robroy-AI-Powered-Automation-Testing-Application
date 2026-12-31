"""Run event bus: every progress message is stored in SQLite and pushed to live SSE listeners."""
from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from typing import Any

from . import db
from .config import redact

_subscribers: dict[int, set[asyncio.Queue]] = defaultdict(set)


def subscribe(run_id: int) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue()
    _subscribers[run_id].add(q)
    return q


def unsubscribe(run_id: int, q: asyncio.Queue) -> None:
    _subscribers[run_id].discard(q)
    if not _subscribers[run_id]:
        _subscribers.pop(run_id, None)


class Emitter:
    """Bound to one run. Agents get a child emitter carrying their name."""

    def __init__(self, run_id: int, agent: str = "", stage: str = ""):
        self.run_id = run_id
        self.agent = agent
        self.stage = stage

    def child(self, agent: str, stage: str | None = None) -> "Emitter":
        return Emitter(self.run_id, agent=agent, stage=stage if stage is not None else self.stage)

    async def emit(self, kind: str, message: str = "", level: str = "info", stage: str | None = None,
                   data: dict[str, Any] | None = None) -> None:
        ev = db.Event(
            run_id=self.run_id,
            kind=kind,
            stage=stage if stage is not None else self.stage,
            agent=self.agent,
            level=level,
            message=redact(message),
            data=redact(json.dumps(data or {}, default=str)),
        )
        async with db.session() as s:
            s.add(ev)
            await s.commit()
            await s.refresh(ev)
        payload = ev.as_dict()
        for q in list(_subscribers.get(self.run_id, ())):
            q.put_nowait(payload)

    async def log(self, message: str, level: str = "info", **data: Any) -> None:
        await self.emit("log", message, level=level, data=data or None)

    async def stage_update(self, stage: str, state: str, message: str = "") -> None:
        """state: running | done | error | skipped"""
        await self.emit("stage", message, stage=stage, data={"state": state})
