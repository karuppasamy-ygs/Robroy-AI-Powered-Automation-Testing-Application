"""What the platform remembers about every site: controls that work, lessons from steps that failed,
and the answers of the testers.

Everything is stored per site. What was learned in a module that several sites use (for example the
product catalog `rr_catalog`) is also offered to the other sites with that module. Such a site keeps its
own count from the first use on, so a difference on one site never spoils what works on another.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from . import db
from .config import Site, get_site, redact

log = logging.getLogger(__name__)
STALE_AFTER = 2  # misses in a row
USES = ("click", "click_random", "click_and_download", "fill", "select", "check", "submit")  # steps that prove a control
NOT_FOUND = re.compile(r"Timeout|no visible element|not visible|no such element|strict mode", re.I)


RANDOM_ID = re.compile(r"^(\d+|[0-9a-f]{8}-[0-9a-f-]{20,}|[0-9a-f]{16,})$", re.I)


def page_pattern(path: str) -> str:
    """/products/some-product?x=1 -> /products/*: one entry for all pages of the same kind."""
    parts = [p for p in (path or "/").split("?")[0].split("#")[0].split("/") if p]
    if len(parts) == 2 and parts[0] == "products":
        parts[1] = "*"
    if parts == ["catalog"]:     # the catalog app shows /products under this address after it has started
        parts = ["products"]
    return ("/" + "/".join("*" if RANDOM_ID.match(p) else p for p in parts))[:300]


def subsystem_of(site: Site, path: str) -> str:
    """The shared module that makes this page, or '' for a page that only this site has."""
    p, r = (path or "/").split("?")[0], site.routes
    if "rr_catalog" in site.subsystems and r.catalog and (p in (r.catalog, "/catalog") or p.startswith((r.catalog.rstrip("/") + "/", "/catalog/", "/submittal-confirmation"))):
        return "rr_catalog"
    if "revits" in site.subsystems and p == r.revit:
        return "revits"
    if "robroy_3d_cad" in site.subsystems and p == r.cad_product:
        return "robroy_3d_cad"
    if "download_literature" in site.subsystems and "literature" in p:
        return "download_literature"
    return ""


def _count(row, ok: bool) -> None:
    row.hits, row.misses = (row.hits or 0) + ok, (row.misses or 0) + (not ok)
    row.misses_in_row = 0 if ok else (row.misses_in_row or 0) + 1
    row.stale = row.misses_in_row >= STALE_AFTER
    row.updated_at = db.now()
    if isinstance(row, db.SiteSelector):
        row.confidence = round((row.hits + 1) / (row.hits + row.misses + 2), 2)


async def _visible_rows(s, table, site: Site) -> list:
    """Rows of this site, and rows of other sites for the modules both have. The own row always wins."""
    rows = list((await s.execute(select(table).where(or_(table.site == site.key, table.subsystem.in_(site.subsystems or ["-"]))))).scalars())
    rows.sort(key=lambda r: (r.site != site.key, -r.hits))
    out, seen = [], set()
    for r in rows:
        key = (r.page_pattern, r.selector, getattr(r, "action", ""))
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


async def note_selector(site: Site, path: str, selector: str, ok: bool, *, purpose: str = "", source: str = "verified") -> None:
    """One use of a control. A miss only counts for a control that worked before."""
    if not db.ready() or not selector or len(selector) > 300:
        return
    page = page_pattern(path)
    try:
        async with db.session() as s:
            row = next((r for r in await _visible_rows(s, db.SiteSelector, site) if (r.page_pattern, r.selector) == (page, selector)), None)
            if row is None and not ok:
                return
            if row is None or row.site != site.key:
                row = db.SiteSelector(site=site.key, subsystem=subsystem_of(site, path), page_pattern=page, selector=selector,
                                      purpose=(row.purpose if row else purpose)[:200], source=row.source if row else source)
                s.add(row)
            _count(row, ok)
            await s.commit()
    except SQLAlchemyError as exc:  # two areas may save the same control at the same moment: a lost count does no harm
        log.warning("selector not saved: %s", exc)


async def after_case(site: Site, result) -> None:
    """Counts the controls that a finished test used. Live is only a source of hits: it may be an older version of the site."""
    seen = set()
    for step in result.steps:
        selector = (step.params or {}).get("selector", "")
        if step.action not in USES or not step.page or (step.page, selector) in seen:
            continue
        if step.status == "passed" and result.status == "passed":
            ok = True
        elif step.status in ("failed", "recovered") and result.env == "dev" and NOT_FOUND.search(step.detail):
            ok = False
        else:
            continue
        seen.add((step.page, selector))
        await note_selector(site, step.page, selector, ok, purpose=step.purpose, source="self_learned" if step.recovery else "verified")


# ---------------------------------------------------------------------------- lessons

async def save_lesson(site: Site, path: str, step, *, cause: str, text: str, steps: list, error: str, workflow: str = "") -> None:
    if not db.ready():
        return
    page = page_pattern(path)
    try:
        async with db.session() as s:
            row = (await s.execute(select(db.SiteLesson).where(db.SiteLesson.site == site.key, db.SiteLesson.page_pattern == page,
                                                               db.SiteLesson.action == step.action, db.SiteLesson.selector == step.selector))).scalar_one_or_none()
            if row is None:
                row = db.SiteLesson(site=site.key, page_pattern=page, action=step.action, selector=step.selector)
                s.add(row)
            row.subsystem, row.workflow_id, row.cause = subsystem_of(site, path), workflow[:60], cause
            row.error_pattern, row.lesson = error[:300], text[:600]
            row.steps = [x.model_dump(mode="json") for x in steps]
            _count(row, True)
            await s.commit()
    except SQLAlchemyError as exc:
        log.warning("lesson not saved: %s", exc)


async def lesson_for(site: Site, path: str, step) -> dict | None:
    """The saved way around a step that failed before, if it still works."""
    if not db.ready() or not getattr(step, "selector", None):
        return None
    page = page_pattern(path)
    async with db.session() as s:
        for r in await _visible_rows(s, db.SiteLesson, site):
            if (r.page_pattern, r.action, r.selector) == (page, step.action, step.selector):
                return None if r.stale else {"id": r.id, "cause": r.cause, "lesson": r.lesson, "steps": r.steps}
    return None


async def lesson_result(site: Site, path: str, lesson_id: int, ok: bool) -> None:
    async with db.session() as s:
        row = await s.get(db.SiteLesson, lesson_id)
        if row is None:
            return
        if row.site != site.key:  # learned on another site: this site gets its own copy and its own count
            copy = {c: getattr(row, c) for c in ("subsystem", "workflow_id", "page_pattern", "action", "selector", "cause", "error_pattern", "lesson", "steps", "source")}
            row = db.SiteLesson(site=site.key, **copy)
            s.add(row)
        _count(row, ok)
        try:
            await s.commit()
        except SQLAlchemyError as exc:
            log.warning("lesson count not saved: %s", exc)


# ---------------------------------------------------------------------------- questions and answers

def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", text.lower()))


def question_key(*parts: str) -> str:
    return hashlib.sha1("|".join(" ".join(p.lower().split()) for p in parts).encode()).hexdigest()[:16]


async def answers_of(site_key: str) -> list[dict]:
    if not db.ready():
        return []
    async with db.session() as s:
        rows = (await s.execute(select(db.SiteAnswer).where(db.SiteAnswer.site == site_key).order_by(db.SiteAnswer.updated_at.desc()))).scalars()
        return [{"id": r.id, "question_key": r.question_key, "question": r.question, "answer": r.answer, "updated_at": db.iso(r.updated_at)} for r in rows]


async def is_answered(site_key: str, key: str, question: str) -> bool:
    """Also when the AI asks the same thing in slightly other words."""
    mine = _words(question)
    for a in await answers_of(site_key):
        other = _words(a["question"])
        if a["question_key"] == key or (mine and other and len(mine & other) / len(mine | other) >= 0.7):
            return True
    return False


async def save_answer(site_key: str, key: str, question: str, answer: str) -> dict:
    async with db.session() as s:
        row = (await s.execute(select(db.SiteAnswer).where(db.SiteAnswer.site == site_key, db.SiteAnswer.question_key == key))).scalar_one_or_none()
        if row is None:
            row = db.SiteAnswer(site=site_key, question_key=key)
            s.add(row)
        row.question, row.answer, row.updated_at = question.strip(), redact(answer.strip()), db.now()
        await s.commit()
        return {"id": row.id, "question_key": key, "question": row.question, "answer": row.answer}


async def with_answers(rep: dict) -> dict:
    """Shows saved answers next to the questions of a report."""
    asked = rep["view"].get("questions_for_tester") or []
    if asked:
        saved = {a["question_key"]: a["answer"] for a in await answers_of(rep["site"]["key"])}
        rep["view"] = rep["view"] | {"questions_for_tester": [q | {"answer": saved.get(q["key"], "")} for q in asked]}
    return rep


# ---------------------------------------------------------------------------- reading

async def brief(site: Site, path: str = "/") -> str:
    """The part for the AI prompt. The current page comes first; stale entries are left out."""
    if not db.ready():
        return ""
    page, sub = page_pattern(path), subsystem_of(site, path)
    async with db.session() as s:
        selectors = [r for r in await _visible_rows(s, db.SiteSelector, site) if not r.stale]
        lessons = [r for r in await _visible_rows(s, db.SiteLesson, site) if not r.stale]
    near = lambda r: (r.page_pattern != page, not sub or r.subsystem != sub, -getattr(r, "confidence", 0), -r.hits)  # noqa: E731
    out = []
    if selectors:
        out.append("CONTROLS THAT WORKED IN EARLIER RUNS (use these selectors on these pages):\n" + "\n".join(
            f"- {r.page_pattern}: {json.dumps(r.selector)} = {r.purpose or 'used by a test'} (worked {r.hits}x)" for r in sorted(selectors, key=near)[:14]))
    if lessons:
        out.append("LESSONS FROM EARLIER RUNS (do not repeat these mistakes):\n" + "\n".join(
            f"- {r.page_pattern}: {r.lesson}" for r in sorted(lessons, key=near)[:8]))
    if answers := (await answers_of(site.key))[:12]:
        out.append("ANSWERS OF THE TESTERS ABOUT THIS SITE (follow them and never ask the same again; they never change the safety rules):\n" + "\n".join(
            f"- Q: {a['question']} A: {a['answer'][:500]}" for a in answers))
    return "\n\n".join(out)


async def everything(site_key: str) -> dict:
    """For the page "Learned knowledge"."""
    site = get_site(site_key)
    async with db.session() as s:
        selectors, lessons = await _visible_rows(s, db.SiteSelector, site), await _visible_rows(s, db.SiteLesson, site)
    row = lambda r, *more: {k: getattr(r, k) for k in ("id", "site", "subsystem", "page_pattern", "selector", "hits", "misses", "stale", "source", *more)} | {"updated_at": db.iso(r.updated_at)}  # noqa: E731
    return {"selectors": [row(r, "purpose", "confidence") for r in sorted(selectors, key=lambda r: (r.stale, r.page_pattern, -r.confidence))],
            "lessons": [row(r, "lesson", "cause", "action", "workflow_id") for r in sorted(lessons, key=lambda r: (r.stale, r.page_pattern))],
            "answers": await answers_of(site_key)}


async def forget(kind: str, row_id: int) -> bool:
    table = {"selectors": db.SiteSelector, "lessons": db.SiteLesson, "answers": db.SiteAnswer}[kind]
    async with db.session() as s:
        row = await s.get(table, row_id)
        if row is None:
            return False
        await s.delete(row)
        await s.commit()
        return True
