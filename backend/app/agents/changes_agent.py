"""Tests written for the latest commits only.

Every changed file is turned into a check a tester would do by hand: open the page it belongs to,
use the changed control, open the admin page a changed class builds, check the module version.
A change that cannot be linked to a page is listed in the report instead of being ignored.
"""
from __future__ import annotations

import re

import yaml

from .. import dsl, llm
from ..config import get_credentials
from ..drupal_org import versions_match
from ..executor import CaseResult, StepResult, run_case
from ..git_mirror import GitMirror
from ..health import parse_modules
from ..sweep import collect_routes
from ..visual import run_visual
from .base import AgentContext, AgentResult, case_findings, closed_loop, record_case

HEADER_CONFIG = re.compile(r"http_response_headers\.response_header\.|remove_http_headers\.settings", re.I)
STOP_WORDS = set("""add adds added fix fixes fixed update updates updated remove removed removes change changes changed
config configuration custom module modules theme themes drupal better exposed filters when with from into that this page
pages site live dev deploy merge error errors issue issues support robroy template templates html twig node type block
style styles script scripts global main index security list builder form forms controller service services sync content
http https headers header using after before should make deprecated upgrade the and for not""".split())


def words_of(commit: dict) -> set[str]:
    """Words that may name a page: from the subject and from template / view names."""
    text = commit["subject"] + " " + " ".join(
        re.sub(r"^(page|node|views?-view|paragraph|block)(--?|\.)", "", f.rsplit("/", 1)[-1].split(".")[0])
        for f in commit["files"] if f.endswith((".twig", ".scss", ".css", ".js", ".vue")))
    return {w for w in re.findall(r"[a-z0-9]{4,}", text.lower()) if w not in STOP_WORDS}


def matching_routes(words: set[str], routes: list[str], limit: int = 2) -> list[str]:
    """Routes whose address contains one of the words; the shortest address is the main page."""
    scored = []
    for r in routes:
        path = r.split("?")[0]
        parts = {p for p in re.split(r"[^a-z0-9]+", path.lower()) if p}
        hits = len(words & parts)
        if hits:
            scored.append((path.count("/"), -hits, len(path), path))
    scored.sort()  # deeper pages (one blog post, one product) only when no main page matches
    return list(dict.fromkeys(s[-1] for s in scored if s[0] == scored[0][0]))[:limit]


def changed_controls(source: str, diff: str) -> list[str]:
    """Class names of clickable lists built or used close to the changed lines of a JS file."""
    lines, out = source.splitlines(), []
    for m in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.M):
        start, length = int(m[1]), int(m[2] or 1)
        near = "\n".join(lines[max(0, start - 45):start + length + 10])
        if ".on('click'" not in near and '.on("click"' not in near and "addEventListener('click'" not in near:
            continue
        out += re.findall(r"class=[\"']([\w-]+)[\"']", near)
    return list(dict.fromkeys(out))


async def admin_paths_for(mirror: GitMirror, path: str) -> list[str]:
    """Static addresses of the pages a changed PHP file builds."""
    m = re.match(r"(.*?modules/custom/([^/]+))/", path)
    if not m:
        return []
    folder, module = m[1], m[2]
    cls = path.rsplit("/", 1)[-1].removesuffix(".php")
    found: list[str] = []
    for file in await mirror.files_mentioning(cls, folder):
        if file == path and "/Entity/" not in file:
            continue
        text = await mirror.read("dev", file)
        if file.endswith(".routing.yml"):
            for route in (yaml.safe_load(text) or {}).values():
                if isinstance(route, dict) and cls in str(route.get("defaults", {})):
                    found.append(str(route.get("path", "")))
        else:  # entity annotation or attribute: the list page is its "collection" link
            found += re.findall(r"[\"']collection[\"']\s*(?:=>|=|:)\s*[\"'](/[^\"']+)[\"']", text)
    return [p for p in dict.fromkeys(found) if p.startswith("/") and "{" not in p][:3]


def _nav(path): return dsl.Navigate(action="navigate", path=path)
def _ok(): return dsl.AssertStatus(action="assert_status")
def _no_php(): return dsl.AssertText(action="assert_text", text="unexpected error", present=False, note="Check that Drupal shows no error message")
def _shot(name): return dsl.CaptureScreenshot(action="capture_screenshot", name=name)


def _case(title, kind, steps, expected, commit, severity="error"):
    return dsl.TestCase(id="tmp", title=title[:200], kind=kind, steps=steps, expected=expected[:300], commit=commit["hash"], severity=severity)


async def _tab_case(session, page_path: str, classes: list[str], commit: dict) -> dsl.TestCase | None:
    """A changed click handler: choosing another entry of the list must really change the page."""
    for cls in classes:
        items = session.page.locator(f".{cls} a")
        try:
            await items.nth(1).wait_for(state="visible", timeout=6000)
            count = await items.count()
        except Exception:
            continue
        last = f".{cls} a >> nth={count - 1}"
        label = " ".join((await items.nth(count - 1).inner_text()).split())[:40]
        return _case(f"Choosing “{label}” on {page_path} changes what the page shows", "positive",
                     [_nav(page_path), dsl.WaitFor(action="wait_for", selector=last, ms=1500),
                      dsl.RememberContent(action="remember_content", selector="body"),
                      dsl.Click(action="click", selector=last, note=f"Click “{label}”"),
                      dsl.AssertContentChanged(action="assert_content_changed", selector="body"),
                      dsl.AssertNoConsoleErrors(action="assert_no_console_errors"), _shot("after-click")],
                     f"The page shows the entries for “{label}”.", commit)
    return None


async def changes_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="changes", extra={"commits": [], "visual": []})
    cs, site = ctx.changes, ctx.site
    if cs is None or not cs.commits:
        res.status, res.summary = "skipped", "The Git commits could not be read, so no tests could be written for them."
        return res
    mirror = GitMirror(site)
    env = "dev" if "dev" in ctx.envs else "live"
    session = await ctx.bm.session(site, env, label="changes")
    admin = await ctx.bm.session(site, env, label="changes-admin")
    creds = get_credentials(site.key, env)
    login_problem = "" if creds.usable else f"No admin login is saved for {site.name} ({env}). Add it on the Logins page."
    compare: list[str] = []
    n = 0
    try:
        if not login_problem:
            login = await admin.login(creds)
            login_problem = "" if login.ok else login.reason
        routes = await collect_routes(session, 300)

        async def run(sess, case) -> None:
            nonlocal n
            n += 1
            case.id = f"chg-{n}"
            r = await run_case(sess, case, agent="changes", source="rules")
            await record_case(ctx.emit, r)
            res.cases.append(r)

        async def skipped(title: str, commit: dict, why: str, expected: str = "") -> None:
            nonlocal n
            n += 1
            r = CaseResult(id=f"chg-{n}", title=title[:200], kind="positive", env=env, agent="changes", status="skipped",
                           reason=why, source="rules", expected=expected, commit=commit["hash"])
            await record_case(ctx.emit, r)
            res.cases.append(r)

        installed: dict | None = None
        done_files: set[tuple] = set()
        for commit in cs.commits:
            key = tuple(sorted(commit["files"]))
            row = {k: commit[k] for k in ("hash", "subject", "date", "time", "author", "branches", "files")} | {"note": ""}
            res.extra["commits"].append(row)
            if key in done_files:
                row["note"] = "Same files as another commit of this day: tested once."
                continue
            done_files.add(key)
            before = len(res.cases)
            if any(HEADER_CONFIG.search(f) for f in commit["files"]):
                row["note"] = "Tested by the “HTTP headers & network” checks."
            # 1. pages the commit is about
            front = [f for f in commit["files"] if f.endswith((".twig", ".scss", ".css", ".js", ".vue")) and "/custom/" in f]
            pages = matching_routes(words_of(commit), routes) if front or any("views.view." in f for f in commit["files"]) else []
            for f in commit["files"]:
                if "views.view." in f:
                    view = yaml.safe_load(await mirror.read("dev", f)) or {}
                    for d in (view.get("display") or {}).values():
                        p = "/" + str((d.get("display_options") or {}).get("path") or "").strip("/")
                        if p != "/" and "%" not in p and "{" not in p:
                            pages.append(p)
            if front and not pages:
                pages = site.routes.visual[:2]
                row["note"] = "Shared design files: the main pages were checked."
            controls = []
            for f in front:
                if f.endswith(".js"):
                    controls += changed_controls(await mirror.read("dev", f), commit["diff"])
            for p in list(dict.fromkeys(pages))[:3]:
                is_admin = p.startswith("/admin")
                title = f"{p} works after “{commit['subject'][:90]}”"
                if is_admin and login_problem:
                    await skipped(title, commit, login_problem)
                    continue
                await run(admin if is_admin else session, _case(
                    title, "positive", [_nav(p), _ok(), _no_php(), dsl.AssertNoConsoleErrors(action="assert_no_console_errors"), _shot("page")],
                    "The page opens, with no Drupal error and no JavaScript error.", commit))
                if not is_admin:
                    compare.append(p)
                    tab = await _tab_case(session, p, controls, commit) if controls else None
                    if tab:
                        await run(session, tab)
            # 2. admin pages built by changed PHP classes
            for f in commit["files"]:
                if not f.endswith(".php"):
                    continue
                for p in await admin_paths_for(mirror, f):
                    title = f"{p} works after “{commit['subject'][:90]}”"
                    if p.startswith("/admin"):
                        await run(session, _case(f"{p} is closed for visitors", "negative",
                                                 [_nav(p), dsl.AssertStatus(action="assert_status", equals=403)],
                                                 "A visitor without a login gets “Access denied” (403).", commit))
                        if login_problem:
                            await skipped(title, commit, login_problem, "The admin page opens without an error.")
                            continue
                    await run(admin if p.startswith("/admin") else session, _case(
                        title, "positive", [_nav(p), _ok(), _no_php(), _shot("page")], "The page opens without an error.", commit))
            # 3. modules that were added or updated
            for p in [p for p in cs.packages if p.name in commit["packages"] and p.kind == "contrib" and p.new]:
                title = f"Module {p.project} {p.new} is installed and switched on"
                if login_problem:
                    await skipped(title, commit, login_problem, "The Extend page lists the module as enabled, in this version.")
                    continue
                if installed is None:
                    await admin.goto("/admin/modules")
                    installed = parse_modules(await admin.page.content())
                n += 1
                found = installed.get(p.project)
                problem = "The module is not on the Extend page." if not found else "The module is installed but switched off." if not found["enabled"] \
                    else f"The site runs {found['version']}, the commit installs {p.new}." if found["version"] and not versions_match(found["version"], p.new) else ""
                r = CaseResult(id=f"chg-{n}", title=title, kind="positive", env=env, agent="changes", source="rules",
                               status="failed" if problem else "passed", reason=problem, commit=commit["hash"], url="/admin/modules",
                               expected="The Extend page lists the module as enabled, in this version.",
                               screenshot=await admin.screenshot(f"module-{p.project}"),
                               steps=[StepResult("assert_module", "failed" if problem else "passed", problem, text=f"Look up {p.project} on /admin/modules")])
                await record_case(ctx.emit, r)
                res.cases.append(r)
            if len(res.cases) == before and not row["note"]:
                row["note"] = "No page could be linked to these files automatically: please check this change by hand."
        # With an AI model the agent also invents its own tests from the code difference.
        if llm.available("smart"):
            goal = ("Test exactly what these commits changed, nothing else. Commits: "
                    + "; ".join(c["subject"] for c in cs.commits[:10]) + ". Code difference: " + cs.diff_excerpt[:5000])
            cases, res.brain = await closed_loop(session, ctx.emit, "changes", goal, (compare or ctx.paths or ["/"])[0],
                                                 lambda obs, path: [], id_prefix="chg-ai", max_rounds=2, max_cases=6)
            res.cases += cases
        if compare:
            comparisons, findings = await run_visual(ctx.bm, site, ctx.envs, compare[:3], ctx.emit)
            res.extra["visual"] = [c.as_dict() for c in comparisons]
            for f in findings:
                f.agent = "changes"
            res.findings += findings
    finally:
        await session.close()
        await admin.close()
    res.findings += case_findings(res.cases)
    res.summary = f"{len(cs.commits)} commit(s) of {cs.day}: {len(res.cases)} test(s)"
    return res
