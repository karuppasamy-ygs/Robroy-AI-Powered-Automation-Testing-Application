"""Run pipeline: Git sync -> change analysis -> coordinator -> parallel agents -> report."""
from __future__ import annotations

import asyncio
import datetime as dt
import traceback

from . import repsheet, rerun, triage, db, drupal_org, intent as intents, report as reporting
from .agents import coordinator
from .agents.base import AGENT_TITLES, FALSE_ALARMS, FIXED_ONLY, AgentContext, AgentResult, case_findings, record_case
from .agents.specialists import run_agent
from .browser import BrowserManager
from .config import ConfigError, get_credentials, get_site, load_sites
from .events import Emitter
from .executor import run_case
from .git_mirror import GitError, GitMirror
from .health import Finding
from .missing import check_missing_pages
from .settings import settings

MODES = {
    "recent_changes": "Latest changes",
    "full_site": "Complete site",
    "custom": "Own request",
    # Not offered in the dashboard any more: a prompt such as "test the core update" or
    # "compare the design" leads to the same checks. Kept for the API and for old runs.
    "core_update": "Core update",
    "visual_compare": "Design: Dev vs Live",
}
OFFERED_MODES = ("recent_changes", "full_site")
SCOPES = ("latest", "complete", "custom", "reps")  # the boxes on the start page; more than one can be ticked
ENVS = {"dev": ["dev"], "live": ["live"], "both": ["dev", "live"]}
STAGES = ["git_sync", "analysis", "coordinator", "agents", "report"]

_tasks: dict[int, asyncio.Task] = {}
_run_slots: asyncio.Semaphore | None = None


def _slots() -> asyncio.Semaphore:
    global _run_slots
    if _run_slots is None:
        _run_slots = asyncio.Semaphore(2)  # at most two site runs at a time on the server
    return _run_slots


def start(run_id: int) -> asyncio.Task:
    task = asyncio.create_task(_guarded(run_id))
    _tasks[run_id] = task
    task.add_done_callback(lambda _: _tasks.pop(run_id, None))
    return task


def cancel(run_id: int) -> bool:
    task = _tasks.get(run_id)
    if task and not task.done():
        task.cancel()
        return True
    return False


async def _guarded(run_id: int) -> None:
    emit = Emitter(run_id)
    try:
        async with _slots():
            await db.update_run(run_id, status="running", started_at=db.now())
            await execute(run_id, emit)
    except asyncio.CancelledError:
        await db.update_run(run_id, status="cancelled", finished_at=db.now(), summary="Cancelled by the tester.")
        await emit.emit("done", "Run cancelled", level="warning", data={"status": "cancelled"})
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        await emit.log(traceback.format_exc()[-1500:], level="error")
        await db.update_run(run_id, status="error", finished_at=db.now(), summary=detail[:500])
        await emit.emit("done", detail[:300], level="error", data={"status": "error"})


async def execute(run_id: int, emit: Emitter) -> None:
    run = await db.get_run(run_id)
    site = get_site(run.site)
    envs = ENVS[run.env]
    options = dict(run.options or {})
    for env in envs:
        site.base_url(env)  # fail early with a clear message if a URL is missing
    run_dir = settings.runs_dir / str(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    extra_findings: list[Finding] = []
    changes, releases = None, []
    again = None
    if options.get("rerun_of"):
        old = await db.get_run(options["rerun_of"])
        again = rerun.make(await triage.overlay(reporting.present(old.report, old.brief()), old), options.get("only_issue_id"))
        # If re-testing a failed catalog filter issue, remember the exact filter group + option so it runs FIRST.
        for issue in again.issues:
            for step_txt in issue.get("steps") or []:
                if m := re.search(r"Choose the filter ([a-z0-9 _-]+?)\s+[“\"]([^”\"]+?)(?:\s*\(\d+\))?[”\"]", step_txt, re.I):
                    options["prefer_filter"] = (m[1].strip().replace(" ", "_"), m[2].strip())
                    break
        envs = [e for e in envs if e in again.envs]
        if (old.report.get("changes") or {}).get("day"):
            options["commit_day"] = old.report["changes"]["day"]

    # ---- 1. Git sync + 2. change analysis
    scopes, answers = options.get("scopes") or [], options.get("answers") or []
    intent = intents.understand(run.prompt, answers, {})
    options["request"] = intents.with_answers(run.prompt, answers)
    if again:
        needs_git = again.git
    elif scopes:
        needs_git = "latest" in scopes or ("http" in intent.topics and "complete" not in scopes)
    else:
        needs_git = run.mode in ("recent_changes", "core_update") or options.get("use_git")
    if needs_git:
        await emit.stage_update("git_sync", "running", f"Fetching {site.git_repo_ssh}")
        try:
            mirror = GitMirror(site)
            how = await mirror.sync()
            if (scopes or run.mode == "recent_changes") and not (options.get("last_n") or options.get("since")):
                day, why = intents.choose_day(await mirror.commit_days(60), intent, options.get("commit_day") or "")
                changes = await mirror.changes_on(day, why)
            else:
                changes = await mirror.changes(last_n=options.get("last_n") or None, since=options.get("since") or None)
            await emit.stage_update("git_sync", "done",
                                    f"Repository {how}. " + (f"Commits of {changes.day}, {changes.day_reason}: " if changes.day
                                                             else f"Comparing {changes.base_ref}..{changes.head_ref}: ") +
                                    f"{len(changes.commits)} commit(s), {len(changes.files)} file(s)")
        except (GitError, OSError) as exc:
            await emit.stage_update("git_sync", "error", str(exc))
            extra_findings.append(Finding("coordinator", ",".join(envs), "warning", "git",
                                          "Git changes could not be read", f"{exc}. The run continues without change awareness."))
        await emit.stage_update("analysis", "running", "Classifying changes")
        if changes is not None:
            counts = ", ".join(f"{k.replace('_', ' ')}: {len(v)}" for k, v in changes.buckets.items() if v) or "no changes"
            await emit.log(f"Change buckets: {counts}")
            if changes.packages:
                wanted = [p for p in changes.packages if p.kind != "library"]
                await emit.log(f"Looking up {len(wanted)} release(s) on drupal.org")
                try:
                    releases = await drupal_org.fetch_releases(changes.packages)
                except Exception as exc:
                    await emit.log(f"drupal.org lookup failed: {exc}", level="warning")
                for r in releases:
                    await emit.log(f"📦 {r.summary}", level="warning" if r.security else "info")
            await emit.stage_update("analysis", "done", counts)
        else:
            await emit.stage_update("analysis", "skipped", "No Git data")
    else:
        await emit.stage_update("git_sync", "skipped", "Not needed for this mode")
        await emit.stage_update("analysis", "skipped", "Not needed for this mode")

    options["only_paths"] = bool(intent.paths) and not intent.whole and not {"complete", "latest"} & set(scopes)

    # ---- 3. coordinator
    await emit.stage_update("coordinator", "running", "Planning which agents to run")
    if again:
        areas = dict.fromkeys([c["agent"] for c in again.cases] + list(again.areas))
        plan, plan_brain = coordinator.CoordinatorPlan(
            understanding=f"Only the {len(again.issues)} open problem(s) of run #{options['rerun_of']} are tested again.",
            assignments=[coordinator.Assignment(agent=a, paths=again.areas.get(a, [])[:8]) for a in areas]), "rules"
    else:
        plan, plan_brain = await coordinator.make_plan(site, run.mode, options["request"] if scopes else run.prompt, changes, releases, scopes=scopes, intent=intent)
    if options.get("agents"):  # tester picked agents by hand
        plan.assignments = [a for a in plan.assignments if a.agent in options["agents"]] or plan.assignments
    names = [a.agent for a in plan.assignments]
    await emit.emit("plan", plan.understanding, stage="coordinator",
                    data={"assignments": [a.model_dump() | {"title": AGENT_TITLES[a.agent]} for a in plan.assignments],
                          "brain": plan_brain})
    await emit.stage_update("coordinator", "done", f"{len(names)} agent(s): {', '.join(AGENT_TITLES[n] for n in names)}")

    # ---- 4. agents
    await emit.stage_update("agents", "running", "Agents are testing")
    parallel = bool(options.get("multi_agent", True))
    sem = asyncio.Semaphore(settings.max_parallel_agents if parallel else 1)
    results: list[AgentResult] = []
    FALSE_ALARMS.set(tuple(await triage.false_alarms(site.key)))
    FIXED_ONLY.set(bool(again))
    async with BrowserManager(run_dir) as bm:
        async def one(assignment) -> AgentResult:
            async with sem:
                ctx = AgentContext(site=site, envs=envs, bm=bm, emit=emit.child(assignment.agent, "agents"),
                                   focus=assignment.focus, paths=again.areas[assignment.agent] if again else assignment.paths,
                                   options=options | {"only_paths": bool(again.areas[assignment.agent])} if again else options,
                                   changes=changes, releases=releases)
                return await run_agent(assignment.agent, ctx)

        results = list(await asyncio.gather(*(one(a) for a in plan.assignments if not again or a.agent in again.areas)))
        if again and again.cases:
            covered = {(c.agent, c.title, c.env) for r in results for c in r.cases}  # an area that ran again has done some of them already
            results = rerun.merge(results + await rerun.replay(site, bm, [c for c in again.cases if (c["agent"], c["title"], c["env"]) not in covered], emit))
        await recheck_failed(site, bm, results, emit)
        await check_missing_pages(site, bm, results, envs, emit, intent.paths)
        if len(envs) == 2:
            await emit.log("Taking Dev and Live screenshots of the pages with problems")
            await add_other_screenshots(site, bm, results)
    failed_agents = [r.agent for r in results if r.status == "error"]
    await emit.stage_update("agents", "error" if failed_agents else "done",
                            f"{len(results)} agent(s) finished" + (f", {len(failed_agents)} with errors" if failed_agents else ""))

    # ---- 5. report
    await emit.stage_update("report", "running", "Writing the report")
    run = await db.get_run(run_id)
    rep = await reporting.build_report(run, site, envs, plan, plan_brain, changes, releases, results, extra_findings)
    if again:
        rep["rerun_of"], rep["rerun"] = options["rerun_of"], rerun.compare(again.issues, rep)
    shown = await triage.overlay(rep, run)
    await db.update_run(run_id, status="done", verdict=shown["verdict"], summary=shown["summary"], report=rep, track=shown["view"]["track"],
                        finished_at=dt.datetime.now(dt.timezone.utc))
    await emit.stage_update("report", "done", shown["verdict"])
    await emit.emit("done", shown["summary"], level={"FAIL": "error", "PASS WITH WARNINGS": "warning"}.get(shown["verdict"], "info"),
                    data={"status": "done", "verdict": shown["verdict"]})


async def rerun_failed(run: db.Run, only_issue_id: str | None = None) -> db.Run:
    """A new run with only the failed tests of `run` (or a single issue when `only_issue_id` is set)."""
    todo = rerun.make(await triage.overlay(reporting.present(run.report, run.brief()), run), only_issue_id)
    if not todo.cases and not todo.areas:
        raise ConfigError("The steps of these tests were not saved, because the run is older than this function. Start a new test once, then its failed tests can be repeated."
                          if todo.without_steps else ("This issue could not be matched to a repeatable test." if only_issue_id else "This run has no failed tests to run again."))
    options = {k: v for k, v in (run.options or {}).items() if k not in ("rerun_of", "only_issue_id")} | {"rerun_of": run.id}
    if only_issue_id:
        options["only_issue_id"] = only_issue_id
    async with db.session() as s:
        new = db.Run(site=run.site, mode=run.mode, env="both" if len(todo.envs) == 2 else todo.envs[0], prompt=run.prompt, options=options)
        s.add(new)
        await s.commit()
        await s.refresh(new)
    start(new.id)
    return new


async def recheck_failed(site, bm: BrowserManager, results: list[AgentResult], emit: Emitter, limit: int = 15) -> None:
    """Failed tests are repeated once when nothing else is running: a site that was only slow while
    many tests ran at the same time is not reported as broken."""
    todo = [(r, c) for r in results for c in r.cases if c.status == "failed" and c.test][:limit]
    if not todo:
        return
    await emit.log(f"Repeating {len(todo)} failed test(s) to be sure")
    for env in dict.fromkeys(c.env for _, c in todo):
        session = await bm.session(site, env, label="recheck")
        try:
            for r, old in (x for x in todo if x[1].env == env):
                new = await run_case(session, old.test, agent=old.agent, source="rules")
                new.seconds = round(new.seconds + old.seconds, 1)
                if new.status == "passed":
                    new.reason = "Passed when repeated. The first try failed while other tests were running, so the site may be slow under load."
                r.cases[r.cases.index(old)] = new
                r.findings = [f for f in r.findings if not (f.category == "test-case" and f.env == env and f.title.endswith(f"failed: {old.title}"))]
                r.findings += case_findings([new])
                await record_case(emit.child(old.agent, "agents"), new)
        finally:
            await session.close()


async def add_other_screenshots(site, bm: BrowserManager, results: list[AgentResult], limit: int = 24) -> None:
    """For every error and warning on a page: the same page on the other environment."""
    todo: dict[tuple[str, str], list[Finding]] = {}
    for f in (f for r in results for f in r.findings):
        if f.severity in ("error", "warning") and f.env in ("dev", "live") and f.category not in ("skipped", "cleanup", "dblog", "status-report") \
                and f.url.startswith("/") and not f.other_screenshot and (not f.url.startswith("/admin") or get_credentials(site.key, "live").usable):
            todo.setdefault(("live" if f.env == "dev" else "dev", f.url), []).append(f)
    for env in ("dev", "live"):
        jobs = [(path, fs) for (e, path), fs in todo.items() if e == env][:limit]
        for admin in (False, True):
            mine = [j for j in jobs if j[0].startswith("/admin") == admin]
            if not mine:
                continue
            session = await bm.session(site, env, label="compare-admin" if admin else "compare")
            try:
                if admin and not (await session.login()).ok:
                    continue
                for path, found in mine:
                    try:
                        await session.goto(path)
                        await session.settle(ms=5000)
                    except Exception:
                        continue
                    shot = await session.screenshot(f"same-page-{path}")
                    for f in found:
                        f.other_screenshot = shot
            finally:
                await session.close()


def interpret(prompt: str, sites: list[str], mode: str, env: str, scopes: list[str] | None = None, answers: list[dict] | None = None) -> dict:
    """What a run would do, in plain words. The dashboard shows this before the tester presses Run."""
    from .agents.coordinator import rules_from_prompt, rules_from_request, site_supports
    from .knowledge import match_workflows

    known = load_sites()
    scopes = [x for x in SCOPES if x in (scopes or [])]
    intent = intents.understand(prompt, answers or [], known)
    chosen = [k for k in sites if k in known] or (list(known) if intent.all_sites else intent.sites)
    env = intent.env or env
    if intent.core_update and not intent.whole and (scopes == ["custom"] or (not scopes and mode == "full_site")):
        mode, scopes = "core_update", []
    elif scopes:
        if intent.day and "latest" not in scopes:
            scopes = ["latest", *scopes]
        mode = "full_site" if "complete" in scopes else "recent_changes" if "latest" in scopes else "custom"
    notes = []
    if sites and intent.sites and set(intent.sites) - set(sites):
        notes.append("Your text names " + ", ".join(known[k].name for k in intent.sites if k not in sites)
                     + ", but the site you selected is used. Unselect it to use the text.")
    if intent.env:
        notes.append("Dev or Live was taken from your text.")
    commits = f"The commits of {intent.day}" if intent.day else "The latest commits"
    if not chosen:
        what = "Select a site, or write its name in the text box."
    elif mode == "core_update":
        what = "The Drupal core and module update: versions, status report, logs and all areas it can affect."
    elif scopes:
        parts = [commits] if "latest" in scopes else []
        parts += ["The complete site"] if "complete" in scopes else []
        if "custom" in scopes:
            if prompt.strip():
                plan = rules_from_request(prompt, known[chosen[0]], intent)
                parts.append("Your own request" + (f" on {', '.join(intent.paths)}" if intent.paths else "") if any(a.agent == "custom" for a in plan.assignments)
                             else ", ".join(w.title for w in match_workflows(prompt, known[chosen[0]])) or ", ".join(AGENT_TITLES[a.agent] for a in plan.assignments) or plan.understanding)
            else:
                notes.append("Write your request in the text box.")
        elif prompt.strip():
            extra = [f"also {', '.join(intent.paths)}"] if intent.paths else []
            extra += [f"also {AGENT_TITLES[t]}" for t in intent.topics if "complete" not in scopes]
            parts += extra
            notes.append("Your note is passed on to the test.")
        parts += ["The client's rep sheet"] if "reps" in scopes else []
        what = " + ".join(parts) or "Nothing yet"
    elif intent.topics:
        what = ", ".join(AGENT_TITLES[a] for a in AGENT_TITLES if a in intent.topics)
        lacking = [known[k].name for k in chosen if not any(site_supports(known[k], a) for a in intent.topics)]
        if lacking:
            notes.append(f"Not available on {', '.join(lacking)}.")
    elif mode == "recent_changes":
        what = commits
    elif intent.paths and not intent.whole:
        what = "Only these pages: " + ", ".join(intent.paths)
    else:
        what = "The complete site"
    return {"sites": chosen, "site_names": [known[k].name for k in chosen], "from_prompt": not sites and bool(chosen),
            "env": env, "mode": mode, "scopes": scopes, "what": what, "notes": notes, "intent": intent.as_dict()}


async def create_runs(sites: list[str], mode: str, env: str, prompt: str, options: dict) -> list[db.Run]:
    import uuid

    if mode not in MODES:
        raise ConfigError(f"Unknown mode '{mode}'")
    if env not in ENVS:
        raise ConfigError(f"Unknown environment '{env}'")
    scopes = options.get("scopes") or []
    if set(scopes) - set(SCOPES):
        raise ConfigError(f"Unknown test choice: {', '.join(sorted(set(scopes) - set(SCOPES)))}")
    if scopes == ["custom"] and not prompt.strip():
        raise ConfigError("Write in the text box what should be tested.")
    plan = interpret(prompt, sites, mode, env, scopes, options.get("answers") or [])
    unknown = [k for k in sites if k not in load_sites()]
    if unknown:
        get_site(unknown[0])  # raises the "Unknown site" message
    sites, env, mode = plan["sites"], plan["env"], plan["mode"]
    options = options | {"scopes": plan["scopes"]}
    with_reps: list[str] = []
    if "reps" in scopes:  # the sheet decides which sites are compared
        _, rows = await asyncio.to_thread(repsheet.load, options.get("rep_file") or "")
        known, brands = load_sites(), {x.brand for x in rows}
        in_sheet = [k for k, x in known.items() if x.rep_brand and x.rep_brand in brands]
        if not in_sheet:
            raise ConfigError("The rep sheet has no rows for a site with a rep locator.")
        if scopes == ["reps"]:
            wanted, sites = sites, [k for k in sites or in_sheet if k in in_sheet]
            if not sites:
                raise ConfigError(f"The rep sheet has no rows for {', '.join(known[k].name for k in wanted)}. It has rows for {', '.join(known[k].name for k in in_sheet)}.")
        with_reps = [k for k in sites if k in in_sheet]
        if not with_reps and sites:
            raise ConfigError(f"The rep sheet has rows for {', '.join(known[k].name for k in in_sheet)} only. Select that site too, or untick “Rep locator data”.")
    if not sites:
        raise ConfigError("Select a site, or write its name in the text (for example: check the Stahlin site).")
    batch = uuid.uuid4().hex[:12] if len(sites) > 1 else ""
    runs = []
    async with db.session() as s:
        for key in sites:
            get_site(key)
            own = options if key in with_reps else options | {"scopes": [x for x in options["scopes"] if x != "reps"]}
            run = db.Run(batch_id=batch, site=key, mode=mode, env=env, prompt=prompt.strip(), options=own)
            s.add(run)
            runs.append(run)
        await s.commit()
        for run in runs:
            await s.refresh(run)
    for run in runs:
        start(run.id)
    return runs
