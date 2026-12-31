"""Routing sweep: visit many pages as an anonymous visitor and as an admin and flag anything
broken: HTTP errors, white screens, PHP errors, JavaScript errors and failed asset requests."""
from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field

from .browser import PHP_ERROR_RE, SiteSession, same_origin_path
from .health import Finding


@dataclass
class RouteResult:
    path: str
    role: str                  # anonymous | admin
    status: int | None = None
    ok: bool = True
    problems: list[str] = field(default_factory=list)
    console_errors: int = 0
    failed_requests: int = 0
    screenshot: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def parse_sitemap(xml_text: str) -> tuple[list[str], list[str]]:
    """Returns (page URLs, child sitemap URLs)."""
    try:
        root = ET.fromstring(xml_text.encode() if isinstance(xml_text, str) else xml_text)
    except ET.ParseError:
        return [], []
    tag = root.tag.rsplit("}", 1)[-1]
    locs = [el.text.strip() for el in root.iter() if el.tag.rsplit("}", 1)[-1] == "loc" and el.text]
    return ([], locs) if tag == "sitemapindex" else (locs, [])


def sample(items: list[str], limit: int) -> list[str]:
    """Evenly spread sample so every section of a large sitemap is touched."""
    if limit <= 0:
        return []
    if len(items) <= limit:
        return items
    step = len(items) / limit
    return [items[int(i * step)] for i in range(limit)]


async def collect_routes(session: SiteSession, max_routes: int = 60) -> list[str]:
    """Profile smoke routes + navigation links from the home page + a sample of sitemap.xml."""
    base = session.base_url
    routes: list[str] = list(session.site.routes.smoke)
    for extra in (session.site.routes.catalog, *session.site.routes.forms, *session.site.routes.visual):
        if extra:
            routes.append(extra)
    try:
        await session.goto("/")
        hrefs = await session.page.eval_on_selector_all(
            "header a[href], nav a[href], footer a[href]", "els => els.map(a => a.getAttribute('href'))")
        routes += [p for p in (same_origin_path(h, base) for h in hrefs) if p]
    except Exception:
        pass
    sitemap_paths: list[str] = []
    queue, seen = ["/sitemap.xml"], set()
    while queue and len(seen) < 6:
        url = queue.pop(0)
        seen.add(url)
        try:
            resp = await session.context.request.get(session.url(url) if url.startswith("/") else url, timeout=30_000)
            if resp.status != 200:
                continue
            pages, children = parse_sitemap(await resp.text())
        except Exception:
            continue
        sitemap_paths += [p for p in (same_origin_path(u, base) for u in pages) if p]
        queue += [c for c in children if c not in seen]
    out, dedup = [], set()
    skip = re.compile(r"^/(user/logout|user/login|admin|core/|sites/|cron)|\.(pdf|zip|jpe?g|png|svg|docx?|xlsx?|rvt|rfa)$", re.I)
    for p in routes + sample(sitemap_paths, max(0, max_routes - len(set(routes)))):
        key = p.rstrip("/") or "/"
        if key in dedup or skip.search(p.split("?")[0]):
            continue
        dedup.add(key)
        out.append(p)
    return out[:max_routes]


async def visit(session: SiteSession, path: str, role: str, expect_denied: bool = False) -> RouteResult:
    res = RouteResult(path=path, role=role)
    console: list[dict] = []
    failed: list[dict] = []
    page = await session.context.new_page()
    session.watch(page, console, failed)
    try:
        try:
            resp = await page.goto(session.url(path), wait_until="domcontentloaded")
            res.status = resp.status if resp else None
        except Exception as exc:
            res.ok = False
            res.problems.append(f"Page did not load: {str(exc).splitlines()[0][:160]}")
            return res
        await session.settle(page, ms=5000)
        html = await page.content()
        text_len = await page.evaluate("document.body ? document.body.innerText.trim().length : 0")
        on_login = "/user/login" in page.url
        if expect_denied:
            if res.status == 200 and not on_login:
                res.problems.append("Anonymous visitors can open this admin page (expected 403 or a login redirect)")
        elif res.status is not None and res.status == session.site.expected_status.get(path) and role == "anonymous":
            return res  # e.g. a members-only site that answers 403 to visitors by design
        elif res.status is None or res.status >= 400:
            res.problems.append(f"HTTP {res.status}")
        if not expect_denied or res.status == 200:
            m = None if path.startswith("/admin/reports") else PHP_ERROR_RE.search(html)  # the log page lists old errors as text
            if m:
                res.problems.append(f"PHP error on page: {re.sub('<[^>]+>', '', m.group(0))[:160]}")
            if res.status == 200 and text_len < 20:
                res.problems.append("White screen: the page has almost no content")
        if not expect_denied:
            res.console_errors, res.failed_requests = len(console), len(failed)
            if console:
                res.problems.append(f"JavaScript error: {console[0]['text'][:240]}")
            if failed:
                res.problems.append(f"Failed request: {failed[0]['url'][:120]} ({failed[0]['error']})")
        res.ok = not res.problems
        if not res.ok:
            res.screenshot = await session.screenshot(f"sweep-{role}-{path}", page=page)
    finally:
        await page.close()
    return res


def _severity(problems: list[str]) -> str:
    hard = ("HTTP", "PHP error", "White screen", "did not load", "Anonymous visitors")
    return "error" if any(p.startswith(hard) for p in problems) else "warning"


async def run_sweep(session: SiteSession, emit, routes: list[str], role: str,
                    admin_routes: list[str] | None = None, concurrency: int = 3) -> tuple[list[RouteResult], list[Finding]]:
    """Visit `routes` in this session. For role 'anonymous', `admin_routes` are also checked to
    make sure they are NOT open to the public (a negative access test)."""
    sem = asyncio.Semaphore(concurrency)
    done = 0
    jobs = [(p, False) for p in routes]
    if role == "anonymous":
        jobs += [(p, True) for p in (admin_routes or [])]
    else:
        jobs += [(p, False) for p in (admin_routes or [])]

    async def one(path: str, denied: bool) -> RouteResult:
        nonlocal done
        async with sem:
            r = await visit(session, path, role, expect_denied=denied)
            done += 1
            if not r.ok:
                await emit.log(f"[{session.env}/{role}] {path}: {'; '.join(r.problems)}", level="warning")
            if done % 10 == 0 or done == len(jobs):
                await emit.log(f"[{session.env}/{role}] {done}/{len(jobs)} pages checked")
            return r

    results = await asyncio.gather(*(one(p, d) for p, d in jobs))
    # Many pages at once can make a small server slow: pages that timed out are tried again one by one.
    for i, r in enumerate(results):
        if any(p.startswith("Page did not load") for p in r.problems):
            results[i] = await visit(session, r.path, role, expect_denied=jobs[i][1])
    findings, shared = [], {}
    for r in results:
        if r.ok:
            continue
        if _severity(r.problems) == "error":
            findings.append(Finding("routing", session.env, "error", "routing", f"{r.path} ({role}): {r.problems[0]}",
                                    "; ".join(r.problems), r.path, r.screenshot))
        else:  # the same script/asset problem in a shared header is one finding, not one per page
            for problem in r.problems:
                shared.setdefault(problem, []).append(r)
    for problem, pages in shared.items():
        first = pages[0]
        title = f"{first.path} ({role}): {problem}" if len(pages) == 1 else f"{problem} — on {len(pages)} pages ({role})"
        findings.append(Finding("routing", session.env, "warning", "routing", title,
                                "" if len(pages) == 1 else "Pages: " + ", ".join(p.path for p in pages[:12]), first.path, first.screenshot))
    return list(results), findings
