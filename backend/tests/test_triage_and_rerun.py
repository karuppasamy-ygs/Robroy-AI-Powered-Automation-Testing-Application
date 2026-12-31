"""Decisions about problems, known issues, and the re-run of failed tests."""
import asyncio
import datetime as dt

import pytest

from backend.app import db, dsl, orchestrator, rerun, triage
from backend.app.agents.base import FALSE_ALARMS, AgentResult, case_findings, case_fingerprint
from backend.app.executor import CaseResult
from backend.app.present import present
from backend.app.report import to_html

CASE = {"id": "c1", "title": "Search finds a product", "kind": "positive", "steps": [{"action": "navigate", "path": "/products"}, {"action": "assert_status"}]}


def case(title, env="dev", status="failed", source="ai", agent="catalog", replay=True, **kw):
    return CaseResult(id="c1", title=title, kind="positive", env=env, agent=agent, status=status, source=source, reason=kw.pop("reason", "HTTP status is 500, expected below 400"),
                      url="/products", replay={"case": CASE | {"title": title}, "admin": False} if replay else None, **kw)


def report(cases, findings=(), agents=("catalog",), **kw):
    found = [f.as_dict() for f in case_findings(cases)] + list(findings)
    return {"run_id": 1, "site": {"key": "ecn-korns", "name": "ECN Korns", "dev_url": "https://dev.test", "live_url": "https://live.test"}, "mode": "full_site", "env": "both",
            "envs": ["dev", "live"], "prompt": "", "scopes": [], "answers": [], "plan": {"understanding": ""}, "agents": [
                {"agent": a, "title": a, "status": "done", "summary": "", "brain": "rules", "seconds": 1} for a in agents],
            "changes": None, "headers": [], "rep_data": None, "health": {}, "sweep": {}, "visual": [], "releases": [], "cases": [c.as_dict() for c in cases], "findings": found} | kw


async def saved(rep, minutes=0):
    at = db.now() + dt.timedelta(minutes=minutes)
    async with db.session() as s:
        run = db.Run(site="ecn-korns", mode="full_site", env="both", status="done", report=rep, options={}, created_at=at, started_at=at, finished_at=at)
        s.add(run)
        await s.commit()
        return run


async def view_of(run):
    return await triage.overlay(present(run.report, run.brief()), run)


@pytest.fixture(autouse=True)
def _fresh():
    triage._seen.clear()


async def mark(run, title, status, note=""):
    rep = await view_of(run)
    await triage.set_mark(run, rep, next(i["id"] for i in triage.all_issues(rep["view"]) if title in i["title"] + i["key"]), status, note)


async def test_known_issue_is_not_counted_until_it_spreads(database):
    first = await saved(report([case("Search finds a product")]))
    assert (await view_of(first))["verdict"] == "FAIL"
    await mark(first, "Search finds a product", "known", "Accepted by the client")
    rep = await view_of(first)
    assert rep["verdict"] == "PASS" and rep["view"]["result"] == "No new problems" and rep["view"]["counts"]["error"] == 0
    assert [i["comments"][0]["text"] for i in rep["view"]["known"]] == ["Accepted by the client"]
    assert "1 known issue is listed separately" in rep["summary"]
    # Now also on Live: a regression, although the same problem is accepted for Dev.
    later = await saved(report([case("Search finds a product"), case("Search finds a product", "live"), case("Filter works")]), 5)
    rep = await view_of(later)
    tracks = {i["title"]: i["track_text"] for i in rep["view"]["issues"]}
    assert rep["verdict"] == "FAIL" and not rep["view"]["known"]
    assert any("Now it is also on Live" in t for t in tracks.values()) and "New in this run" in tracks.values()


async def test_accepted_sheet_rows_do_not_hide_new_ones(database):
    def sheet(*names):
        rows = [{"kind": "modified", "tab": "", "line": 2, "name": n, "cells": {"code": {"sheet": "E1", "site": "E2"}}} for n in names]
        finding = {"agent": "repdata", "env": "dev,live", "severity": "warning", "category": "rep-wrong", "title": str(len(rows)), "detail": "; ".join(names), "url": "", "screenshot": "", "other_screenshot": "", "expected": ""}
        data = {"file": "x", "places": 9, "right": 8, "reps": 1, "reps_right": 1, "notes": [], "sample": [], "details": [], "wrong": [], "diff": {"columns": {}, "places": rows, "reps": [], "zips": []}}
        return report([], [finding], ("repdata",), rep_data=data)
    first = await saved(sheet("Clark, NV"))
    await mark(first, "repdata rep-wrong", "known")
    same, more = await saved(sheet("Clark, NV"), 5), await saved(sheet("Clark, NV", "Nye, NV"), 6)
    assert len((await view_of(same))["view"]["known"]) == 1
    issue = (await view_of(more))["view"]["issues"][0]
    assert issue["track_text"].startswith("1 new since it was accepted: Nye, NV")


async def test_fixed_problem_that_comes_back_and_seen_before(database):
    first = await saved(report([case("Search finds a product"), case("Filter works")]), -5)
    await mark(first, "Search finds a product", "fixed")
    assert (await view_of(first))["view"]["track"]["back"] == 0
    again = await view_of(await saved(report([case("Search finds a product"), case("Filter works")]), 5))
    assert sorted(i["track"] for i in again["view"]["issues"]) == ["back", "seen"]
    assert f"Seen since run #{first.id}" in [i["track_text"] for i in again["view"]["issues"]]


async def test_false_positive_reaches_the_ai_and_the_reports_differ_by_reader(database, tmp_path):
    run = await saved(report([case("Search finds a product"), case("Filter works")]))
    await mark(run, "Search finds a product", "false_positive", "secret note")
    assert await triage.false_alarms("ecn-korns") == ["Search finds a product"] and await triage.false_alarms("stahlin") == []
    rep = await view_of(run)
    client, developer = to_html(rep, tmp_path, client=True), to_html(rep, tmp_path)
    assert "Details for the technical team" in developer and "Search finds a product" in developer
    assert "Details for the technical team" not in client and "For the developer" not in client and "Search finds a product" not in client
    assert "secret note" not in client + developer
    await mark(run, "Search finds a product", "")
    assert len((await view_of(run))["view"]["issues"]) == 2


async def test_plan_repeats_only_open_failures(database):
    page = {"agent": "routing", "env": "dev", "severity": "error", "category": "routing", "title": "/about (anonymous): HTTP 500", "detail": "", "url": "/about", "screenshot": "", "other_screenshot": "", "expected": ""}
    run = await saved(report([case("Search finds a product"), case("Filter works"), case("Good one", status="passed"), case("Old one", replay=False, agent="forms", source="rules")], [page], ("catalog", "routing", "forms")))
    await mark(run, "Filter works", "wont_fix")
    plan = rerun.make(await view_of(run))
    assert [c["title"] for c in plan.cases] == ["Search finds a product"] and plan.areas["routing"] == ["/about"] and "forms" in plan.areas
    assert plan.envs == ["dev"] and not plan.git
    dsl.TestCase.model_validate(plan.cases[0]["replay"]["case"])


async def test_compare_says_what_is_fixed():
    before = present(report([case("Search finds a product"), case("Search finds a product", "live"), case("Filter works"), case("Login works")]))["view"]["issues"]
    after = present(report([case("Search finds a product", status="passed"), case("Search finds a product", "live"), case("Filter works", status="passed"), case("Login works", status="skipped")]))
    result = {tuple(sorted(r["states"].items())) for r in rerun.compare(before, after)}
    assert result == {(("dev", "fixed"), ("live", "still")), (("dev", "fixed"),), (("dev", "unclear"),)}


async def test_rerun_uses_the_saved_steps_and_no_ai(database, monkeypatch):
    run = await saved(report([case("Search finds a product")]))
    seen = []

    class Manager:
        def __init__(self, *_): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *_): ...

    async def replay(site, bm, cases, emit):
        seen.append([c["title"] for c in cases])
        return [AgentResult(agent="catalog", cases=[case("Search finds a product", status="passed", reason="")])]

    async def never(*_a, **_k):
        raise AssertionError("no planning and no whole area in a re-run")
    for name, value in (("BrowserManager", Manager), ("run_agent", never)):
        monkeypatch.setattr(orchestrator, name, value)
    monkeypatch.setattr(orchestrator.rerun, "replay", replay)
    monkeypatch.setattr(orchestrator.coordinator, "make_plan", never)
    new = await orchestrator.rerun_failed(run)
    await asyncio.wait_for(orchestrator._tasks[new.id], 20)
    done = await db.get_run(new.id)
    assert (done.status, done.env, seen) == ("done", "dev", [["Search finds a product"]]), done.summary
    assert done.report["rerun"][0]["states"] == {"dev": "fixed"} and done.brief()["label"] == f"Failed tests of run #{run.id} again"
    with pytest.raises(orchestrator.ConfigError):
        await orchestrator.rerun_failed(done)


def test_api_saves_status_and_note(client):
    from backend.app.main import app  # noqa: F401
    run = client.portal.call(saved, report([case("Search finds a product")]))
    issue = client.get(f"/api/runs/{run.id}").json()["report"]["view"]["issues"][0]
    out = client.put(f"/api/runs/{run.id}/issues/{issue['id']}", json={"status": "confirmed", "comment": "Seen by hand"}).json()
    assert out["report"]["view"]["issues"][0]["status"] == "confirmed" and out["verdict"] == "FAIL"
    assert client.put(f"/api/runs/{run.id}/issues/{issue['id']}", json={"status": "nonsense"}).status_code == 422
    assert client.put(f"/api/runs/{run.id}/issues/nope", json={"status": "fixed"}).status_code == 404
    out = client.put(f"/api/runs/{run.id}/issues/{issue['id']}", json={"status": "known"}).json()
    listed = next(r for r in client.get("/api/runs").json()["runs"] if r["id"] == run.id)
    assert out["verdict"] == listed["verdict"] == "PASS" and listed["track"]["known"] == 1


def test_fingerprint_and_default():
    assert case_fingerprint("Search: finds a product!") == case_fingerprint("search finds a product") and FALSE_ALARMS.get() == ()


async def test_a_test_that_cannot_be_repeated_is_never_called_fixed(database):
    run = await saved(report([case("Search finds a product", replay=False)]))
    plan = rerun.make(await view_of(run))
    assert (plan.cases, plan.areas, plan.without_steps) == ([], {}, 1)
    assert rerun.compare(plan.issues, present(report([])))[0]["states"] == {"dev": "unclear"}
    with pytest.raises(orchestrator.ConfigError, match="not saved"):
        await orchestrator.rerun_failed(run)
