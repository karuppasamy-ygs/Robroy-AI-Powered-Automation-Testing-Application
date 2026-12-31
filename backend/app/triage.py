"""What the testers decided about a problem (status and notes), and how a run compares with earlier runs.

A decision belongs to the site, not to one run: the same problem found again next week still has it.
It is laid over the report when the report is read. The saved results of a run are never changed."""
from __future__ import annotations

import copy
import hashlib

from sqlalchemy import select

from . import db
from .present import RESULT, headline, verdict

STATUSES = {"confirmed": "Confirmed", "known": "Known issue", "false_positive": "False positive", "fixed": "Fixed", "wont_fix": "Won't fix"}
QUIET = ("known", "false_positive", "wont_fix")  # listed, but no longer counted as a problem of the run
REP_ROWS = {"rep-wrong": "places:modified", "rep-missing": "places:added", "rep-uncovered": "places:removed", "rep-details": "reps:modified",
            "rep-gone": "reps:removed", "rep-zip-missing": "zips:added", "rep-zip-wrong": "zips:modified"}


def issue_id(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def all_issues(view: dict) -> list[dict]:
    return [*view["issues"], *(view.get("tests_to_review") or []), *(view.get("known") or [])]


def rows_of(rep: dict, issue: dict) -> list[str]:
    """One entry per wrong row of the client's sheet, so an accepted list does not hide a row that breaks later."""
    if not issue["key"].startswith("repdata rep-"):
        return []
    category = issue["key"].split(" ", 1)[1]
    diff = (rep.get("rep_data") or {}).get("diff") or {}
    if category not in REP_ROWS:
        return [issue["what"]]
    part, kind = REP_ROWS[category].split(":")
    return [r["name"] + "".join(f" | {n}: {c['sheet']} -> {c['site']}" for n, c in r["cells"].items() if isinstance(c, dict))
            for r in diff.get(part) or [] if r["kind"] == kind]


def snapshot(rep: dict, issue: dict) -> dict:
    """What the tester saw when they decided."""
    return {"envs": issue["envs"], "pages": issue["pages"][:50], "rows": rows_of(rep, issue), "tests": issue.get("ai_tests") or []}


def _grown(rep: dict, issue: dict, mark: db.IssueMark) -> str:
    """Why an accepted problem is reported again, or ''."""
    more = [e for e in issue["envs"] if e not in mark.data.get("envs", [])]
    if more:
        return f"It was accepted for {' and '.join(mark.data.get('envs', [])).title() or 'another place'} only. Now it is also on {' and '.join(more).title()}."
    known = set(mark.data.get("rows", []))
    new = [r for r in rows_of(rep, issue) if r not in known]
    if new:
        return f"{len(new)} new since it was accepted: {'; '.join(x[:120] for x in new[:4])}" + (f"; and {len(new) - 4} more" if len(new) > 4 else "")
    return ""


def apply(rep: dict, run: db.Run, marks: dict[str, db.IssueMark], earlier: dict[int, dict]) -> dict:
    """The report with the decisions of the testers. `rep` comes from present() and is not changed."""
    rep = dict(rep)
    view = rep["view"] = copy.deepcopy(rep["view"])
    started = db.iso(run.started_at or run.created_at)
    known: list[dict] = []
    track = {"new": 0, "back": 0, "seen": 0, "known": 0}

    def decide(issue: dict) -> bool:
        """True when the problem stays in the list of open problems."""
        key = issue["key"]
        issue["id"], issue["status"], issue["comments"], issue["track"], issue["track_text"] = issue_id(key), "", [], "", ""
        since = [n for n, r in sorted(earlier.items()) if key in r["keys"]]
        before = [r for r in earlier.values() if set(issue["agents"]) & set(r["agents"])]
        if since:
            issue["track"], issue["track_text"] = "seen", f"Seen since run #{since[0]}"
            if not any(e in earlier[n]["keys"][key] for n in since for e in issue["envs"]):
                issue["track"], issue["track_text"] = "new", f"New on {' and '.join(issue['envs']).title()}"
        elif before:
            issue["track"], issue["track_text"] = "new", "New in this run"
        mark = marks.get(key)
        if mark is None:
            return True
        issue["status"], issue["comments"] = mark.status, mark.comments
        if mark.status == "fixed" and mark.run_id != run.id and started > db.iso(mark.updated_at):
            issue["track"], issue["track_text"] = "back", "Came back: it was marked as fixed"
        if mark.status not in QUIET:
            return True
        if text := _grown(rep, issue, mark):
            issue["track"], issue["track_text"] = "new", text
            return True
        issue["track"], issue["track_text"] = "known", ""
        return False

    for part in ("issues", "tests_to_review"):
        keep = []
        for issue in view.get(part) or []:
            (keep if decide(issue) else known).append(issue)
        view[part] = keep
    for issue in view["issues"]:
        if issue["track"] and issue["severity"] != "info":
            track[issue["track"]] += 1
    track["known"] = len(known)
    view["known"], view["track"] = known, track
    if known:
        for level, name in (("error", "error"), ("warning", "warning"), ("info", "info")):
            view["counts"][name] = sum(i["severity"] == level for i in view["issues"])
        view["counts"] |= {"warnings": view["counts"]["warning"], "review": len(view["tests_to_review"])}
        # the checks of an accepted problem still fail, but they do not decide the result any more
        checks = view["counts"] | {"failed": 0, "warning": sum(a["warning"] for a in view["areas"])}
        rep["verdict"] = verdict(view | {"counts": checks})
        # an accepted problem is not counted, but a flow that the tester asked for and that did not finish is never a clean pass
        stopped = "custom" in (rep.get("scopes") or []) and any(c["status"] == "failed" and c.get("severity") != "warning" for c in rep["cases"])
        if rep["verdict"] == "PASS" and stopped:
            rep["verdict"] = "PASS WITH WARNINGS"
        view["result"] = "No new problems" if rep["verdict"] == "PASS" else RESULT[rep["verdict"]]
        rep["summary"] = headline(rep) + f" {len(known)} known {'issue is' if len(known) == 1 else 'issues are'} listed separately and not counted."
        if stopped:
            rep["summary"] += " A test that you asked for did not finish, because of a problem that is marked as known or false positive."
    return rep


# ---------------------------------------------------------------------------- database

_seen: dict[int, dict] = {}  # run -> its problems. A finished report never changes, so each one is read once.


def _facts(rep: dict) -> dict:
    return {"keys": {i["key"]: i["envs"] for i in all_issues(rep["view"])}, "agents": [a["agent"] for a in rep["agents"] if a["status"] == "done"]}


async def marks_of(site: str) -> dict[str, db.IssueMark]:
    async with db.session() as s:
        return {m.key: m for m in (await s.execute(select(db.IssueMark).where(db.IssueMark.site == site))).scalars()}


async def _earlier(site: str, run_id: int, limit: int = 30) -> dict[int, dict]:
    from .present import present

    async with db.session() as s:
        ids = list((await s.execute(select(db.Run.id).where(db.Run.site == site, db.Run.id < run_id, db.Run.status == "done")
                                    .order_by(db.Run.id.desc()).limit(limit))).scalars())
        for n in ids:
            if n not in _seen and (old := await s.get(db.Run, n)) and old.report:
                _seen[n] = _facts(present(old.report, old.brief()))
    return {n: _seen[n] for n in ids if n in _seen}


async def overlay(rep: dict, run: db.Run) -> dict:
    return apply(rep, run, await marks_of(run.site), await _earlier(run.site, run.id))


async def set_mark(run: db.Run, rep: dict, wanted: str, status: str | None, comment: str) -> None:
    """status None keeps the status (only a note), '' opens the problem again."""
    issue = next((i for i in all_issues(rep["view"]) if i["id"] == wanted), None)
    if issue is None:
        raise KeyError(wanted)
    async with db.session() as s:
        mark = (await s.execute(select(db.IssueMark).where(db.IssueMark.site == run.site, db.IssueMark.key == issue["key"]))).scalar_one_or_none()
        if mark is None:
            mark = db.IssueMark(site=run.site, key=issue["key"], status="", comments=[], data={})
            s.add(mark)
        entry = {"at": db.iso(db.now()), "run_id": run.id, "text": comment.strip()}
        if status is not None and (status != mark.status or status in QUIET):
            entry["status"] = status
            mark.status, mark.title, mark.run_id, mark.updated_at, mark.data = status, issue["title"][:300], run.id, db.now(), snapshot(rep, issue)
        if entry["text"] or "status" in entry:
            mark.comments = [*mark.comments, entry][-100:]
        await s.commit()


async def refresh(site: str, limit: int = 30) -> None:
    """History shows the same result as the reports."""
    from .present import present

    async with db.session() as s:
        ids = list((await s.execute(select(db.Run.id).where(db.Run.site == site, db.Run.status == "done").order_by(db.Run.id.desc()).limit(limit))).scalars())
    for n in ids:
        run = await db.get_run(n)
        if run and run.report:
            rep = await overlay(present(run.report, run.brief()), run)
            await db.update_run(n, verdict=rep["verdict"], summary=rep["summary"], track=rep["view"]["track"])


async def false_alarms(site: str) -> list[str]:
    """Names of AI tests that a tester marked as false positive. Only the names go to the AI model, never the notes."""
    return list(dict.fromkeys(t for m in (await marks_of(site)).values() if m.status == "false_positive" for t in m.data.get("tests", [])))[:40]


