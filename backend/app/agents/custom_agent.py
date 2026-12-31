"""Tests what the tester wrote in their own words, for example a page that was just built.

Every named page gets the same basic tests (opens, heading, texts in quotes, links, layout, forms)
on Dev and Live. With an AI model the agent adds its own tests from the request and the answers.
"""
from __future__ import annotations

import asyncio
import re
import time

from .. import dsl
from ..browser import same_origin_path
from ..config import get_credentials
from ..executor import CaseResult, StepResult
from ..health import Finding
from ..intent import quoted
from ..knowledge import match_workflows
from ..sweep import collect_routes
from ..visual import run_visual
from .base import AgentContext, AgentResult, case_findings, closed_loop, record_case
from .changes_agent import matching_routes, words_of
from .specialists import _case, _nav, _no_php, _ok, _shot, forms_rules

NO_VISIT = re.compile(r"^/(user/logout|cron|update\.php|core/|admin)|/(delete|edit)$", re.I)


NO_LOGIN = re.compile(r"\b(do not|don'?t|never) (log|sign) ?in\b|\bwithout (a |any )?(login|logging in|account)\b|\bnot (logged|signed) in\b|\banonymous(ly)?\b", re.I)


def page_rules(env: str, texts: list[str], closed: bool = False):
    """The fixed tests of one page. closed: the tester asked for a visitor without a login, and the page refuses that visitor."""
    def rules(obs: dict, path: str) -> list[dsl.TestCase]:
        def case(title, expected, steps):
            c = _case(title, "positive", [_nav(path), *steps])
            c.expected = expected
            return c

        if closed:
            refused = case(f"The page {path} is closed for visitors without a login", "The visitor is refused and sees no error message or private data.",
                           [dsl.AssertStatus(action="assert_status", equals=403), _no_php(), _shot("refused")])
            refused.kind = "negative"
            return [refused]
        out = [case(f"The page {path} opens without errors", "The page opens and shows no error message.", [_ok(), _no_php(), _shot("page")]),
               case(f"The page {path} has a visible main heading", "Visitors see at once what the page is about.",
                    [dsl.AssertVisible(action="assert_visible", selector="h1 >> visible=true")])]
        out[-1].severity = "warning"
        out += [case(f"The page {path} shows “{t}”", f"The text “{t}” is visible on the page.", [dsl.AssertText(action="assert_text", text=t)]) for t in texts]
        out.append(case(f"The page {path} fits desktop, tablet and mobile screens", "Nobody has to scroll sideways.",
                        [dsl.CheckResponsive(action="check_responsive")]))
        return out + forms_rules(env)(obs, path)
    return rules


async def _links(session, env: str, path: str, number: int) -> CaseResult:
    """Opens every link inside the page content (not the menu and footer, which all pages share)."""
    started = time.monotonic()
    await session.goto(path)
    hrefs = await session.page.evaluate("() => [...(document.querySelector('main, [role=main]') || document.body).querySelectorAll('a[href]')].map(a => a.getAttribute('href'))")
    paths = [p for p in dict.fromkeys(same_origin_path(h, session.base_url) for h in hrefs) if p and not NO_VISIT.search(p)][:25]
    slots = asyncio.Semaphore(5)

    async def check(p: str) -> str:
        async with slots:
            try:
                status = (await session.context.request.get(session.url(p), timeout=60_000)).status
            except Exception:
                return f"{p} (no answer)"
        return f"{p} ({status})" if status >= 400 else ""
    bad = [x for x in await asyncio.gather(*(check(p) for p in paths)) if x]
    return CaseResult(id=f"custom-links-{env}-{number}", title=f"The links on {path} work", kind="positive", env=env, agent="custom", source="rules",
                      status="failed" if bad else "passed", reason=f"{len(bad)} of {len(paths)} links do not work: {', '.join(bad[:6])}" if bad else "",
                      expected="Every link on the page opens a page.", url=path, screenshot=await session.screenshot(f"links-{path}"),
                      seconds=round(time.monotonic() - started, 1),
                      steps=[StepResult("links", "failed" if bad else "passed", ", ".join(bad), text=f"Open the {len(paths)} links on {path}")])


async def custom_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="custom")
    request = ctx.options.get("request") or ctx.focus
    texts = quoted(request)
    matched_wfs = match_workflows(request, ctx.site)
    pages, found_on = list(ctx.paths[:4]), {}
    missing: dict[str, list[str]] = {}
    if not pages and matched_wfs:
        pages = [p for w in matched_wfs for p in w.start_paths(ctx.site)][:4]
    if not pages:
        session = await ctx.bm.session(ctx.site, ctx.envs[0], label="custom")
        try:
            pages = matching_routes(words_of({"subject": request, "files": []}), await collect_routes(session, 300)) or ["/"]
        finally:
            await session.close()
        await ctx.emit.log(f"No page address was given. Pages that fit the text: {', '.join(pages)}")

    async def test_on(env: str):
        session = await ctx.bm.session(ctx.site, env, label="custom")
        try:
            if env == "dev":
                creds = get_credentials(ctx.site.key, env)
                needs_auth = any(w.requires_login for w in matched_wfs)
                if NO_LOGIN.search(request):
                    await ctx.emit.log(f"[{env}] The request asks for a visitor without a login, so nobody is logged in")
                elif creds.usable and (needs_auth or re.search(r"\b(login|log in|logged in|submittal|download|manage product|admin|editor)\b", request, re.I)):
                    login = await session.login(creds)
                    if login.ok:
                        await ctx.emit.log(f"[{env}] Logged in to understand and test the page/workflow")
                    elif needs_auth:
                        res.findings.append(Finding("custom", env, "warning", "skipped",
                                                    f"{matched_wfs[0].title} was not tested (login failed)", login.reason))
                elif needs_auth and not creds.usable:
                    msg = f"Login is required for {matched_wfs[0].title} on {ctx.site.name} (Dev), but no Dev login is saved."
                    res.findings.append(Finding("custom", env, "warning", "skipped",
                                                f"{matched_wfs[0].title} was not tested (login required)", msg))
            for n, page in enumerate(pages, 1):
                status, trouble = None, ""
                for wait in (0, 10, 30):  # one slow moment of the server is not a fault of the page
                    await asyncio.sleep(wait)
                    try:
                        status, trouble = await session.goto(page), ""
                        break
                    except Exception as exc:
                        trouble = str(exc)
                if trouble:
                    res.findings.append(Finding("custom", env, "error", "routing", f"{page} (anonymous): {trouble[:200]}", "", page))
                    continue
                if status in (404, 410):
                    missing.setdefault(page, []).append(env)
                    continue
                found_on.setdefault(page, []).append(env)
                cases, brain = await closed_loop(session, ctx.emit, "custom", f"Test exactly this request, nothing else: {request[:3000]}", page,
                                                 page_rules(env, texts, closed=status == 403 and bool(NO_LOGIN.search(request))), id_prefix=f"own-{env}-{n}", max_rounds=2, max_cases=16, workflow=matched_wfs[0].id if matched_wfs else "")
                res.brain = brain
                res.cases += cases
                links = await _links(session, env, page, n)
                await record_case(ctx.emit, links)
                res.cases.append(links)
        finally:
            await session.close()
    await asyncio.gather(*(test_on(env) for env in ctx.envs))  # Dev and Live at the same time
    for page, envs in missing.items():
        if envs == ["live"] and "dev" in found_on.get(page, []):
            res.findings.append(Finding("custom", "live", "info", "skipped", f"{page} was not tested on Live", "The page is not on Live yet, so there is nothing to compare."))
        else:
            for env in envs:
                res.findings.append(Finding("custom", env, "error", "routing", f"{page} (anonymous): HTTP 404", "", page))
    res.extra["visual"] = []
    for envs in (["dev", "live"], ["dev"], ["live"]):
        same = [p for p, on in found_on.items() if sorted(on) == envs]
        if same:
            comparisons, findings = await run_visual(ctx.bm, ctx.site, envs, same, ctx.emit, use_vision=bool(ctx.options.get("use_vision", True)))
            res.extra["visual"] += [c.as_dict() for c in comparisons]
            res.findings += findings
    res.findings += case_findings(res.cases)
    res.summary = f"{len(res.cases)} test(s) on {len(found_on)} page(s)"
    return res
