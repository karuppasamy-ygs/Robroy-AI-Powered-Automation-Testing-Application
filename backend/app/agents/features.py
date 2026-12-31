"""Rep locator, advisor locator, literature library and locked videos: the functions the Robroy sites share.

Taken over from the older "robroy-automation" runner. The client's rep sheet is a different test, see repdata_agent.py.
"""
from __future__ import annotations

import asyncio
import io
import random
import re
import zipfile
from pathlib import Path

from pypdf import PdfReader

from ..executor import StepResult
from ..knowledge import match_workflows
from .base import AgentContext, AgentResult, case_findings
from .flow import Flow, Stop, run_flow
from .repdata_agent import READ_CARDS

PLACES = [("TX", "Texas", "75601"), ("OH", "Ohio", "44114"), ("MI", "Michigan", "48809"), ("PA", "Pennsylvania", "15222"), ("CA", "California", "90012"),
          ("IL", "Illinois", "60601"), ("FL", "Florida", "32801"), ("NC", "North Carolina", "28202"), ("GA", "Georgia", "30303"), ("WA", "Washington", "98101")]
ANSWER = "#locator-results .rep, #locator-results .status"
GATED_FORM = "form[class*='webform-submission-gated-access-form']"
GATED = f"{GATED_FORM} >> visible=true"
LOCK = "a[data-bs-target='#gatedAccessModal'], a.gated-access-trigger"
VIDEO = "a.video-gallery, .video-container iframe, iframe[src*='youtube'], iframe[data-src*='youtube'], iframe[src*='vimeo'], video, .wistia_embed"
LITERATURE = ".literature-item a[download], .literature-downloads a[download], .literature-item a[href$='.pdf']"
LINKS = """l => l.map(a => { const box = a.closest('.literature-item, .literature-downloads'); const label = a.innerText.trim();
  const title = (box?.querySelector('h1,h2,h3,h4,.title,.right > span')?.innerText || label || a.href.split('/').pop()).trim(); return [a.href, title, label]; })"""
FETCH_START = """async (url) => { try {
  const r = await fetch(url, {credentials: 'same-origin'}); const reader = r.body.getReader(); const c = await reader.read(); reader.cancel();
  return [r.status, c.value ? c.value.length : 0]; } catch (e) { return [0, 0]; } }"""


# ------------------------------------------------------------------ rep locator and advisor locator

async def _answer(flow: Flow, what: str) -> int:
    try:
        await flow.page.locator(ANSWER).first.wait_for(timeout=30_000)
    except Exception:
        raise Stop(f"{what}: the page shows neither a result nor a message") from None
    await flow.page.wait_for_timeout(700)      # the cards are drawn one after the other
    return await flow.page.locator("#locator-results .rep").count()


async def _clear(flow: Flow) -> None:
    await flow.page.evaluate("() => { const e = document.querySelector('#locator-results'); if (e) e.innerHTML = ''; }")   # so an old answer is not read as the new one


def rep_locator(path: str):
    async def work(flow: Flow):
        page, bad = flow.page, []

        async def by_state(code):
            await page.wait_for_selector("#locator-state option[value='TX'], #locator-country option[value='USA']", state="attached", timeout=45_000)
            await page.wait_for_timeout(500)
            country = page.locator("#locator-country")
            if await country.count() and await country.is_visible():       # not every site asks for the country
                await country.select_option("USA")
            await page.wait_for_selector(f"#locator-state option[value='{code}']", state="attached", timeout=45_000)
            await page.locator("#locator-state").wait_for(timeout=30_000)
            await page.wait_for_timeout(800)
            await _clear(flow)
            await page.select_option("#locator-state", code)
            return f"{await _answer(flow, code)} rep(s)"

        async def by_zip(zip_code):
            await _clear(flow)
            await flow.do("fill", f"Type the zip code {zip_code}", selector="#locator-zip", value=zip_code)
            await page.wait_for_timeout(1500)
            return f"{await _answer(flow, zip_code)} rep(s)"

        for code, name, zip_code in [PLACES[0], *random.sample(PLACES[1:], 2)]:
            await flow.open(path)
            found = await flow.step(f"Choose the state {name}", by_state(code))
            if code == "TX" and found.startswith("0"):
                raise Stop("No rep is shown for Texas")
            cards = await page.evaluate(READ_CARDS)
            # Re-read once if any card appears to lack an href while still rendering.
            if any((c["email"] and not c["email_link"]) or (c["phone"] and not c["phone_link"]) for c in cards):
                await page.wait_for_timeout(1000)
                cards = await page.evaluate(READ_CARDS)
            for c in cards:
                if c["email"] and c["email_link"].lower() != f"mailto:{c['email']}".lower():
                    bad.append(f"{c['code']}: {c['email_link'] or 'no email link'}")
                if c["phone"] and re.sub(r"\D", "", c["phone_link"]) != re.sub(r"\D", "", c["phone"]):
                    bad.append(f"{c['code']}: {c['phone_link'] or 'no phone link'}")
            if await page.locator("#locator-zip").is_visible():
                found = await flow.step(f"Search the zip code {zip_code} ({name})", by_zip(zip_code))
                if code == "TX" and found.startswith("0"):
                    raise Stop(f"No rep is shown for the zip code {zip_code} in Texas")

        async def links():
            if bad:
                flow.case.severity = "warning"      # the rep is found, only a link is wrong
                raise Stop(f"Wrong links: {'; '.join(dict.fromkeys(bad))}"[:300])
        await flow.step("Phone and email links belong to the shown rep", links())
    return work


def rep_locator_invalid_zip(path: str):
    async def work(flow: Flow):
        await flow.open(path)
        zip_input = flow.page.locator("#locator-zip")
        country = flow.page.locator("#locator-country")
        if await country.count() and await country.is_visible():       # the zip code field appears after the country is chosen
            await flow.page.wait_for_selector("#locator-country option[value='USA']", state="attached", timeout=45_000)
            await country.select_option("USA")
            await _answer(flow, "USA")
        if not await zip_input.count() or not await zip_input.first.is_visible():
            raise Stop("This rep locator has no zip code field", "skipped")
        await _clear(flow)
        await flow.do("fill", "Type alphabetic characters into the zip code field", selector="#locator-zip", value="test", negative=True)
        await flow.page.wait_for_timeout(1500)
        await _answer(flow, "Letters as zip code")
        reps = await flow.page.locator("#locator-results .rep").count()
        if reps:
            raise Stop(f"Invalid zip code 'test' unexpectedly returned {reps} rep card(s)")
    return work


def advisor_locator(path: str):
    async def work(flow: Flow):
        async def choose(code):
            await flow.page.wait_for_selector(f"#advisor-state option[value='{code}']", state="attached", timeout=45_000)
            await _clear(flow)
            await flow.page.select_option("#advisor-state", code)
            return f"{await _answer(flow, code)} advisor(s)"
        await flow.open(path)
        for code, name, _ in [PLACES[0], *random.sample(PLACES[1:], 2)]:
            found = await flow.step(f"Choose the state {name}", choose(code))
            if code == "TX" and found.startswith("0"):
                raise Stop("No advisor is shown for Texas")
    return work


# ------------------------------------------------------------------ literature

MAX_FILES = 40      # so many documents are saved and opened completely; of the others only the start is read


def file_problem(data: bytes, label: str = "") -> tuple[str, str, str]:
    """Opens a downloaded document. Returns (what is wrong or "", what it is, file ending)."""
    head = data[:512].lstrip().lower()
    if not data:
        return "the file is empty", "", ""
    if head.startswith((b"<!doctype html", b"<html")):
        return "a web page comes instead of a file", "", "html"
    try:
        if data.startswith(b"%PDF"):
            pages = len(PdfReader(io.BytesIO(data)).pages)
            wrong, what, kind = ("" if pages else "the PDF has no page"), f"PDF, {pages} page(s)", "pdf"
        elif data.startswith(b"PK"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                broken, names = z.testzip(), z.namelist()
            kind = next((k for k, part in (("xlsx", "xl/"), ("docx", "word/"), ("pptx", "ppt/")) if any(n.startswith(part) for n in names)), "zip")
            wrong, what = (f"{broken} inside the file is damaged" if broken else ""), f"{kind.upper()} file"
        elif data.startswith(b"\xd0\xcf\x11\xe0"):      # Excel and Word before 2007
            kind = "xls" if b"W\0o\0r\0k\0b\0o\0o\0k" in data or b"B\0o\0o\0k" in data else "doc"
            wrong, what = "", "old Office file (XLS or DOC)"
        else:
            return "", "file of another type", ""
    except Exception as exc:
        return f"the file is damaged ({str(exc)[:80] or type(exc).__name__})", "", ""
    said = re.search(r"\b(pdf|xlsx?|docx?|zip)\b", label.lower())
    if not wrong and said and said[1][:3] != kind[:3]:
        wrong = f"the link says {said[1].upper()}, but the file is a {kind.upper()}"
    return wrong, what, kind


def literature(path: str):
    async def work(flow: Flow):
        async def listed():
            await flow.page.locator(".literature-item").first.wait_for(timeout=45_000)
            return f"{await flow.page.locator('.literature-item').count()} document(s)"
        await flow.open(path)
        await flow.step("The library lists documents", listed())
        links = await flow.page.locator(LITERATURE).evaluate_all(LINKS)
        files = list({u: (u, title, label) for u, title, label in reversed(links)}.values())[::-1]
        if not files:
            raise Stop("The documents have no download links")
        slots, missing, saved = asyncio.Semaphore(4), [], []
        folder = Path(flow.session.run_dir) / "downloads"

        async def start_only(url, title):       # the Dev servers are slow
            async with slots:
                for _ in range(2):
                    status, size = await flow.page.evaluate(FETCH_START, url)
                    if status == 200 and size:
                        return
                missing.append(f"{title} ({'no answer' if not status else 'empty' if status == 200 else f'HTTP {status}'})")

        async def complete(n, url, title, label):
            async with slots:
                status, data, reason = 0, b"", "no answer"
                for _ in range(2):
                    try:
                        answer = await flow.session.context.request.get(url, timeout=180_000)
                        status, data = answer.status, await answer.body()
                        break
                    except Exception as exc:
                        reason = str(exc).splitlines()[0][:100]
                wrong, what, kind = await asyncio.to_thread(file_problem, data, label) if status == 200 else (f"HTTP {status}" if status else reason, "", "")
                artifact = None
                if status == 200 and data and kind != "html":
                    name = re.sub(r"[^A-Za-z0-9._-]+", "_", title).strip("_.")[:80] or f"document_{n}"
                    name += f".{kind}" if kind else ""
                    folder.mkdir(parents=True, exist_ok=True)
                    out = folder / f"{flow.session.env}_{n:02d}_{name}"
                    await asyncio.to_thread(out.write_bytes, data)
                    artifact = {"filename": name, "rel_path": f"downloads/{out.name}", "size_bytes": len(data), "is_pdf": kind == "pdf", "label": title}
                if wrong:
                    missing.append(f"{title} ({wrong})")
                saved.append((n, StepResult("download", "failed" if wrong else "passed", wrong or f"{what}, {max(1, len(data) // 1024)} KB", text=f"Download and open “{title}”", artifact=artifact)))

        async def all_files():
            await asyncio.gather(*(complete(n, *f) for n, f in enumerate(files[:MAX_FILES], 1)), *(start_only(u, t) for u, t, _ in files[MAX_FILES:]))
            flow.case.steps += [r for _, r in sorted(saved, key=lambda x: x[0])]
            if missing:
                raise Stop(f"{len(missing)} of {len(files)} files are not in order: {', '.join(missing[:8])}")
            more = f", of the other {len(files) - MAX_FILES} only the start was read" if len(files) > MAX_FILES else ""
            return f"{len(files)} of {len(files)} files are in order ({len(saved)} downloaded and opened{more})"
        try:
            await flow.step("Every download link gives a file that opens", all_files())
        except Stop:
            if len(missing) < len(files):
                flow.case.severity = "warning"      # one missing file is not a broken library
            raise
    return work


# ------------------------------------------------------------------ locked video

def gated_video(path: str, answer_empty: bool = False, bad_email: bool = False):
    async def work(flow: Flow):
        page = flow.page
        await flow.open(path)
        form = page.locator(GATED).first
        for _ in range(16):
            if await form.is_visible() or await page.locator(LOCK).count():
                break
            await page.wait_for_timeout(500)
        if not await form.is_visible():
            if not await page.locator(LOCK).count():
                if await page.locator(VIDEO).count():
                    raise Stop(f"The video on {path} is open for everybody, so there is no form to test", "skipped")
                raise Stop(f"{path} shows neither a video nor the form to unlock it")

            async def unlock():
                # The link itself can be empty: a person clicks the lock picture inside it.
                target = page.locator("a[data-bs-target='#gatedAccessModal'] > *, a.gated-access-trigger > *, a[data-bs-target='#gatedAccessModal']:not(:empty) >> visible=true").first
                await target.scroll_into_view_if_needed(timeout=20_000)
                await target.click(timeout=20_000)
                await form.wait_for(timeout=15_000)
            await flow.step("Click the lock of a video, the form opens", unlock())
        if answer_empty:
            await flow.do("assert_validation", "The empty form is refused", selector=GATED, expect_valid=False)
            return
        if bad_email:
            email_loc = form.locator("input[type='email'], input[name*='mail']").first
            if not await email_loc.count():
                raise Stop("The locked video form has no email field", "skipped")
            await flow.fill_form(GATED)
            email_sel = f"{GATED_FORM} input[type='email'] >> visible=true" if await form.locator("input[type='email']").count() else f"{GATED_FORM} input[name*='mail'] >> visible=true"
            await flow.do("fill", "Type an invalid email address", selector=email_sel, value="tester-not-an-email", negative=True)
            await flow.do("assert_validation", "The form refuses the invalid email address", selector=GATED, expect_valid=False)
            return
        await flow.fill_form(GATED)
        await flow.do("assert_validation", "The form accepts the test data", selector=GATED, expect_valid=True)
        if await flow.send(GATED):
            await flow.do("wait_for", "The video can be watched", selector=f":is({VIDEO}) >> visible=true")
    return work


# ------------------------------------------------------------------ the agent

def feature_list(site) -> list[tuple]:
    """(workflow it belongs to, id, title, kind, what should happen, page, test) for the functions this site has."""
    r, out = site.routes, []
    if r.rep_locator:
        out.append(("rep_locator", "rep", "The rep locator finds reps by state and zip code", "positive", "A visitor who chooses a state or types a zip code sees the rep, with working phone and email links.", r.rep_locator, rep_locator(r.rep_locator)))
        out.append(("rep_locator", "rep-bad-zip", "The rep locator rejects alphabetic zip code input", "negative", "Typing letters into the zip code box does not return misleading rep results.", r.rep_locator, rep_locator_invalid_zip(r.rep_locator)))
    if r.advisor_locator:
        out.append(("advisor_locator", "advisor", "The advisor locator finds advisors by state", "positive", "A visitor who chooses a state sees the advisors.", r.advisor_locator, advisor_locator(r.advisor_locator)))
    if r.literature:
        out.append(("literature_download", "literature", "Every document in the literature library can be downloaded", "positive", "Documents are listed, and every download link gives a file.", r.literature, literature(r.literature)))
    if r.gated_video:
        out.append(("gated_video", "video-empty", "The form of a locked video refuses empty data", "negative", "Required fields must be filled in.", r.gated_video, gated_video(r.gated_video, True)))
        out.append(("gated_video", "video-bad-email", "The form of a locked video refuses an invalid email address", "negative", "An email address in the wrong format is rejected.", r.gated_video, gated_video(r.gated_video, bad_email=True)))
        out.append(("gated_video", "video", "The form of a locked video accepts correct data", "positive", "A visitor can fill in the form. Where it can be sent, the video opens.", r.gated_video, gated_video(r.gated_video)))
    return out


async def features_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="features")
    known = feature_list(ctx.site)
    named = {w.id for w in match_workflows(ctx.focus, ctx.site)} & {f[0] for f in known}
    chosen = [f for f in known if not named or f[0] in named]      # "test the rep locator" tests nothing else
    if not chosen:
        res.status, res.summary = "skipped", f"{ctx.site.name} has none of these functions."
        return res
    for env in ctx.envs:
        session = await ctx.bm.session(ctx.site, env, label="features")
        try:
            for _, number, title, kind, expected, path, work in chosen:
                res.cases.append(await run_flow(ctx, session, "features", number, title, expected, path, work, kind=kind))
        finally:
            await session.close()
    res.findings = case_findings(res.cases)
    counts = {s: sum(c.status == s for c in res.cases) for s in ("passed", "failed", "skipped")}
    res.summary = f"{counts['passed']} passed, {counts['failed']} failed, {counts['skipped']} skipped"
    return res
