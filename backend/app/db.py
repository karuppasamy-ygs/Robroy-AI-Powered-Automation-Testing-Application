"""SQLite storage (async SQLAlchemy). Swap the URL for Postgres later without code changes."""
from __future__ import annotations

import datetime as dt
import json
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .settings import settings


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(value: dt.datetime | None) -> str | None:
    """SQLite drops the timezone: stored times are UTC, so say so for the browser."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.isoformat()


def run_label(mode: str, options: dict) -> str:
    """What was tested, in the words of the start page."""
    if options.get("rerun_of"):
        return f"Failed tests of run #{options['rerun_of']} again"
    names = {"latest": "Latest changes", "complete": "Complete site", "custom": "Own request", "reps": "Rep locator data"}
    return " + ".join(names[s] for s in options.get("scopes") or [] if s in names) or {
        "recent_changes": "Latest changes", "full_site": "Complete site", "core_update": "Core update", "visual_compare": "Design: Dev and Live"}.get(mode, "Own request")


class Base(DeclarativeBase):
    pass


def rep_changes(report: dict | None) -> dict | None:
    """How many rows of the client's rep sheet are changed, new or removed, for the History page."""
    diff = ((report or {}).get("rep_data") or {}).get("diff")
    if not diff:
        return None
    rows = diff["places"] + diff["reps"] + diff.get("zips", [])
    return {k: sum(r["kind"] == k for r in rows) for k in ("modified", "added", "removed")}


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(32), default="", index=True)
    site: Mapped[str] = mapped_column(String(40), index=True)
    mode: Mapped[str] = mapped_column(String(40))
    env: Mapped[str] = mapped_column(String(10))
    prompt: Mapped[str] = mapped_column(Text, default="")
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|done|error|cancelled
    verdict: Mapped[str] = mapped_column(String(30), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    track: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # how many problems are new, came back, or are known
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def brief(self) -> dict:
        return {
            "id": self.id,
            "batch_id": self.batch_id,
            "site": self.site,
            "mode": self.mode,
            "label": run_label(self.mode, self.options or {}),
            "env": self.env,
            "prompt": self.prompt,
            "options": self.options,
            "status": self.status,
            "verdict": self.verdict,
            "summary": self.summary,
            "track": self.track,
            "rep_changes": rep_changes(self.report),
            "created_at": iso(self.created_at),
            "started_at": iso(self.started_at or self.created_at),
            "finished_at": iso(self.finished_at),
        }


class IssueMark(Base):
    """The decision of a tester about one problem of a site, with notes. See triage.py."""
    __tablename__ = "issue_marks"
    __table_args__ = (UniqueConstraint("site", "key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site: Mapped[str] = mapped_column(String(40), index=True)
    key: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="")
    title: Mapped[str] = mapped_column(Text, default="")
    comments: Mapped[list] = mapped_column(JSON, default=list)  # [{at, run_id, text, status?}]
    data: Mapped[dict] = mapped_column(JSON, default=dict)      # what was accepted: environments, pages, rows of the sheet
    run_id: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)


class SiteSelector(Base):
    """A control that a test really used on a page. See memory.py."""
    __tablename__ = "site_selectors"
    __table_args__ = (UniqueConstraint("site", "page_pattern", "selector"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site: Mapped[str] = mapped_column(String(40), index=True)
    subsystem: Mapped[str] = mapped_column(String(40), default="", index=True)  # sites with the same module share it
    page_pattern: Mapped[str] = mapped_column(String(300))
    purpose: Mapped[str] = mapped_column(Text, default="")
    selector: Mapped[str] = mapped_column(String(300))
    hits: Mapped[int] = mapped_column(Integer, default=0)
    misses: Mapped[int] = mapped_column(Integer, default=0)
    misses_in_row: Mapped[int] = mapped_column(Integer, default=0)
    stale: Mapped[bool] = mapped_column(Boolean, default=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    source: Mapped[str] = mapped_column(String(20), default="verified")  # verified | self_learned
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)


class SiteLesson(Base):
    """What to do instead of a step that did not work. `steps` are checked again by the safety rules before every use."""
    __tablename__ = "site_lessons"
    __table_args__ = (UniqueConstraint("site", "page_pattern", "action", "selector"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site: Mapped[str] = mapped_column(String(40), index=True)
    subsystem: Mapped[str] = mapped_column(String(40), default="", index=True)
    workflow_id: Mapped[str] = mapped_column(String(60), default="")
    page_pattern: Mapped[str] = mapped_column(String(300))
    action: Mapped[str] = mapped_column(String(40))          # the step that failed
    selector: Mapped[str] = mapped_column(String(300))
    cause: Mapped[str] = mapped_column(String(30), default="")
    error_pattern: Mapped[str] = mapped_column(Text, default="")
    lesson: Mapped[str] = mapped_column(Text)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    hits: Mapped[int] = mapped_column(Integer, default=0)
    misses: Mapped[int] = mapped_column(Integer, default=0)
    misses_in_row: Mapped[int] = mapped_column(Integer, default=0)
    stale: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(20), default="self_learned")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)


class SiteAnswer(Base):
    """A business rule in the words of a tester: never asked again."""
    __tablename__ = "site_answers"
    __table_args__ = (UniqueConstraint("site", "question_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site: Mapped[str] = mapped_column(String(40), index=True)
    question_key: Mapped[str] = mapped_column(String(60))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)
    kind: Mapped[str] = mapped_column(String(20))  # stage|log|case|finding|done
    stage: Mapped[str] = mapped_column(String(40), default="")
    agent: Mapped[str] = mapped_column(String(40), default="")
    level: Mapped[str] = mapped_column(String(10), default="info")
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[str] = mapped_column(Text, default="{}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "ts": iso(self.ts),
            "kind": self.kind,
            "stage": self.stage,
            "agent": self.agent,
            "level": self.level,
            "message": self.message,
            "data": json.loads(self.data or "{}"),
        }


_engine = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


async def init_db(url: str | None = None) -> None:
    global _engine, _sessionmaker
    if url is None:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        url = f"sqlite+aiosqlite:///{settings.db_path}"
    _engine = create_async_engine(url)
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        columns = [row[1] for row in await conn.exec_driver_sql("PRAGMA table_info(runs)")] if url.startswith("sqlite") else ["started_at", "track"]
        if "started_at" not in columns:  # databases made before 2026-12-28
            await conn.exec_driver_sql("ALTER TABLE runs ADD COLUMN started_at DATETIME")
        if "track" not in columns:
            await conn.exec_driver_sql("ALTER TABLE runs ADD COLUMN track JSON")


async def close_db() -> None:
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None


def ready() -> bool:
    return _sessionmaker is not None


def session() -> AsyncSession:
    if _sessionmaker is None:
        raise RuntimeError("Database is not initialised: call init_db() first")
    return _sessionmaker()


async def get_run(run_id: int) -> Run | None:
    async with session() as s:
        return await s.get(Run, run_id)


async def list_runs(limit: int = 100) -> list[Run]:
    async with session() as s:
        res = await s.execute(select(Run).order_by(Run.id.desc()).limit(limit))
        return list(res.scalars())


async def update_run(run_id: int, **fields: Any) -> None:
    async with session() as s:
        run = await s.get(Run, run_id)
        if run is None:
            return
        for k, v in fields.items():
            setattr(run, k, v)
        await s.commit()


async def events_after(run_id: int, after_id: int = 0) -> list[Event]:
    async with session() as s:
        res = await s.execute(
            select(Event).where(Event.run_id == run_id, Event.id > after_id).order_by(Event.id)
        )
        return list(res.scalars())
