"""Pages that answer "not found" (404) in a test the AI wrote: is it a real problem, or did the AI guess an address?

  other site shows the page              -> real problem (a page that is only on Dev is new, not broken)
  404 on both, a link leads to the page  -> real problem (broken link)
  404 on both, no link leads there       -> guessed address, left out of the report
When the links or the other site could not be read, or only one site is tested, the problem stays in the report."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .agents.base import AgentResult, case_findings
from .browser import BrowserManager, SiteSession, same_origin_path
from .sweep import parse_sitemap

NOT_FOUND_RE = re.compile(r"HTTP status is (?:404|410), expected (?:below|2\d\d)")
GUESSED = "Not a problem of the site: the AI guessed this address."
OPENS_ELSEWHERE = "The same address opens on"


def plain(path: str) -> str:
    return path.split("#")[0].split("?")[0].rstrip("/").lower() or "/"


def decide(other_opens: bool | None, linked: bool | None) -> str:
    """other_opens / linked are None when they could not be found out."""
    if other_opens:
        return "only_here"
    if other_opens is False and linked is False:
        return "guessed"
    return "keep"


async def opens(session: SiteSession, path: str) -> bool | None:
    try:
        resp = await session.context.request.get(session.url(path), timeout=60_000)
        if resp.status in (404, 410):
            return False
        if resp.status != 200:
            return None
        # some sites send wrong addresses to a "not found" page that answers 200
        title = re.search(r"<title[^>]*>(.*?)</title>", await resp.text(), re.S | re.I)
        return not (urlsplit(resp.url).path.endswith("/404") or (title and re.search(r"page not found", title[1], re.I)))
    except Exception:
        return None


async def linked_paths(session: SiteSession, limit: int = 8) -> set[str] | None:
    """Every address in the sitemap and on the main pages. None if the home page could not be read."""
    routes, found = session.site.routes, set()
    pages = list(dict.fromkeys(p for p in ("/", routes.catalog, *routes.smoke, *routes.visual, *routes.forms) if p))[:limit]
    for page in pages:
        try:
            await session.goto(page)
            await session.settle(ms=5000)
            hrefs = await session.page.eval_on_selector_all("a[href]", "els => els.map(a => a.getAttribute('href'))")
        except Exception:
            if page == "/":
                return None
            continue
        found |= {plain(p) for p in (same_origin_path(h, session.base_url) for h in hrefs) if p}
    queue, seen = ["/sitemap.xml"], set()
    while queue and len(seen) < 10:
        url = queue.pop(0)
        seen.add(url)
        try:
            resp = await session.context.request.get(session.url(url) if url.startswith("/") else url, timeout=30_000)
            locs, children = parse_sitemap(await resp.text()) if resp.status == 200 else ([], [])
        except Exception:
            continue
        found |= {plain(p) for p in (same_origin_path(u, session.base_url) for u in locs) if p}
        queue += [c for c in children if c not in seen]
    return found


async def check_missing_pages(site, bm: BrowserManager, results: list[AgentResult], envs: list[str], emit, asked: list[str]) -> None:
    """Applies the rule above. `asked` are the addresses the tester named: they are never guessed."""
    asked_for = {plain(p) for p in asked}
    todo = [(r, c) for r in results for c in r.cases
            if c.source == "ai" and c.status in ("failed", "inconclusive") and c.url and NOT_FOUND_RE.search(c.reason) and plain(c.url) not in asked_for]
    if not todo or len(envs) < 2:
        return
    await emit.log(f"Checking {len({c.url for _, c in todo})} page(s) that were not found: real problem or guessed address?")
    sessions: dict[str, SiteSession] = {}
    links: dict[str, set[str] | None] = {}
    answers: dict[tuple[str, str], bool | None] = {}
    try:
        for env in envs:
            sessions[env] = await bm.session(site, env, label="missing")
        for r, c in todo:
            other = "live" if c.env == "dev" else "dev"
            if (other, c.url) not in answers:
                answers[other, c.url] = await opens(sessions[other], c.url)
            linked: bool | None = True if any(s.action == "click" for s in c.steps) else None  # the test itself followed a link
            if linked is None and answers[other, c.url] is False:
                if c.env not in links:
                    links[c.env] = await linked_paths(sessions[c.env])
                linked = None if links[c.env] is None else plain(c.url) in links[c.env]
            verdict = decide(answers[other, c.url], linked)
            if verdict == "keep":
                continue
            r.findings = [f for f in r.findings if not (f.category == "test-case" and f.env == c.env and f.title.endswith(f": {c.title}"))]
            if verdict == "guessed":
                c.status, c.reason = "skipped", f"{GUESSED} It is “not found” on Dev and Live, and no link to it was found."
                await emit.log(f"[{c.env}] {c.url}: guessed address, not reported")
                continue
            c.status, c.reason = "failed", f"{c.reason} — {OPENS_ELSEWHERE} {other.capitalize()}."
            found = case_findings([c])
            if c.env == "live":
                for f in found:
                    f.severity, f.category, f.title = "info", "not-released", f"{c.url} exists on Dev but not on Live yet"
                    f.detail = "This page is probably new. Check it again after the release."
                c.severity = "warning"
            r.findings += found
    finally:
        for s in sessions.values():
            await s.close()
