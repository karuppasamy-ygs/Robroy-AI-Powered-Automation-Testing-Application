"""Runs validated DSL test cases in a browser session and records step-by-step results."""
from __future__ import annotations

import asyncio
import random
import re
import time
from pathlib import Path
from dataclasses import asdict, dataclass, field

from pypdf import PdfReader

from .settings import settings
from . import dsl
from .browser import DANGEROUS_GET, VIEWPORTS, NavigationError, SiteSession, same_origin_path
from .recovery import NO_DOWNLOAD, Helper
from .pagejs import (DISCOVER_JS, FIELD_INFO_JS, FORM_VALIDITY_JS, LAYOUT_AUDIT_JS, OBSERVE_JS, SUBMIT_INFO_JS,
                     layout_issues)


@dataclass
class StepResult:
    action: str
    status: str            # passed | failed | blocked | skipped
    detail: str = ""
    note: str = ""
    screenshot: str = ""
    params: dict = field(default_factory=dict)
    text: str = ""         # the step in plain words
    artifact: dict | None = None  # downloaded file metadata (click_and_download)
    page: str = ""         # the page the step was done on
    purpose: str = ""      # what the control is for, without words of the AI model
    recovery: bool = False  # a step of the second way, see recovery.py


@dataclass
class CaseResult:
    id: str
    title: str
    kind: str              # positive | negative
    env: str
    agent: str
    status: str = "passed"  # passed | failed | blocked | skipped
    reason: str = ""
    source: str = "ai"      # ai | rules
    steps: list[StepResult] = field(default_factory=list)
    screenshot: str = ""
    expected: str = ""      # plain words
    severity: str = "error"  # error | warning: how serious a failure is
    commit: str = ""
    url: str = ""           # page the case ended on (site path)
    seconds: float = 0.0
    test: dsl.TestCase | None = field(default=None, repr=False)  # set when the test may be repeated later as a visitor
    recovered: list[str] = field(default_factory=list)   # how a failed step was done in another way
    learned: list[str] = field(default_factory=list)     # what was saved for the next runs
    questions: list[dict] = field(default_factory=list)  # what only a tester can answer
    replay: dict | None = field(default=None, repr=False)  # the steps, saved so that "Re-run failed tests" can do the same again

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("test")
        if self.status not in ("failed", "inconclusive"):
            d.pop("replay")
        return d


class StepFailed(Exception):
    pass


class StepSkipped(Exception):
    pass


async def observe(session: SiteSession) -> dict:
    """Compact page description for the agents (structure only, no field values)."""
    page = session.page
    try:
        obs = await page.evaluate(OBSERVE_JS)
    except Exception as exc:
        return {"url": page.url, "error": str(exc).splitlines()[0][:200]}
    obs["status"] = session.last_status
    obs["logged_in"] = session.logged_in
    obs["console_errors"] = [e["text"][:160] for e in session.console_errors[-5:]]
    try:
        obs |= await page.evaluate(DISCOVER_JS)
    except Exception:
        obs |= {"clickables": [], "checkboxes": [], "form_fields": [], "downloads": [], "page_context": {}}
    try:
        tree = await page.locator("body").aria_snapshot(timeout=5000)
        # Field values are dropped: agents see structure, never what was typed into a field.
        tree = re.sub(r'^(\s*- (?:textbox|searchbox|combobox|spinbutton)(?: "(?:[^"\\\n]|\\.)*")?(?: \[[^\]\n]*\])*): .*$',
                      r"\1", tree, flags=re.M)
        obs["accessibility"] = tree[:2500]
    except Exception:
        obs["accessibility"] = ""
    return obs


async def _guard_submit(session: SiteSession, locator) -> None:
    """Safety checks before anything that may submit a form."""
    info = await locator.evaluate(SUBMIT_INFO_JS)
    if not info["is_submit"]:
        return
    posts = info["method"] != "get"
    if session.env == "live" and posts:
        raise dsl.PolicyViolation("LIVE is read-only: this form is only submitted on dev")
    if posts and info["path"].startswith(("/admin", "/node/add", "/user")):
        raise dsl.PolicyViolation(f"forms under {info['path']} are never submitted by tests")
    if posts:
        form = locator.locator("xpath=ancestor-or-self::form[1]")
        from .browser import CAPTCHA_SELECTOR
        if await form.locator(CAPTCHA_SELECTOR).count() > 0:
            raise StepSkipped("form is protected by a CAPTCHA (Turnstile/reCAPTCHA); it is never bypassed, "
                              "so the submission was not attempted")


async def _number(locator) -> int | None:
    digits = re.sub(r"\D", "", await locator.inner_text(timeout=5000))
    return int(digits) if digits else None


def check_header(headers: dict[str, str], step: dsl.AssertHeader) -> str:
    found = next((n for n in (x.strip().lower() for x in step.name.split("|")) if n in headers), None)
    shown = step.name.replace("|", " or ")
    if not step.present:
        if found:
            raise StepFailed(f"{shown} is sent with the value '{headers[found][:120]}'")
        return "not sent"
    if found is None:
        raise StepFailed(f"{shown} is missing")
    value = " ".join(headers[found].split())
    if step.equals is not None and value != " ".join(step.equals.split()):
        raise StepFailed(f"{shown} is '{value[:160]}', expected '{step.equals[:160]}'")
    return value[:200]


async def _check_pdf(session: SiteSession, url: str) -> str:
    resp = await session.context.request.get(url, timeout=90_000)
    body = await resp.body()
    ctype = resp.headers.get("content-type", "")
    if resp.status != 200 or not body.startswith(b"%PDF"):
        raise StepFailed(f"not a PDF: HTTP {resp.status}, content-type '{ctype}', {len(body)} bytes")
    return f"PDF, {len(body) // 1024} KB"


DOWNLOAD_WAIT = 180   # seconds: a PDF with many products takes long on Dev
MOVED_WAIT = 30       # when the click opened another page, a download that did not start by now will not start


async def _content(page, selector: str) -> str:
    """Stahlin and AttaBox have no <main> element: there the whole page is compared."""
    return "body" if selector == "main" and not await page.locator("main").count() else selector


def _pdf_pages(path: Path) -> int:
    try:
        return len(PdfReader(str(path)).pages)
    except Exception:
        return 0


async def _download(session: SiteSession, loc):
    """Clicks and waits for the file, also when it comes from a new tab."""
    page, started = session.page, asyncio.get_running_loop().create_future()

    def on_download(d):
        if not started.done():
            started.set_result(d)

    def on_tab(tab):
        tab.on("download", on_download)
    page.on("download", on_download)
    session.context.on("page", on_tab)
    try:
        before, begin, moved = page.url, time.monotonic(), None
        await loc.click(timeout=settings.wait_ms)
        while not started.done() and time.monotonic() - begin < DOWNLOAD_WAIT:
            await asyncio.wait({started}, timeout=0.5)
            if moved is None and page.url != before:
                moved = time.monotonic()
            if moved is not None and time.monotonic() - moved > MOVED_WAIT:
                break
    finally:
        page.remove_listener("download", on_download)
        session.context.remove_listener("page", on_tab)
    if not started.done():
        raise StepFailed(f"{NO_DOWNLOAD}: the click opened {session.path or 'another page'}" if page.url != before
                         else f"{NO_DOWNLOAD} within {DOWNLOAD_WAIT} seconds")
    return started.result()


async def _run_step(session: SiteSession, step, console_mark: int, sr: StepResult | None = None) -> str:
    page = session.page
    if isinstance(step, dsl.Navigate):
        status = await session.goto(step.path)
        await session.settle(ms=4000)
        return f"HTTP {status}"
    if isinstance(step, dsl.Click):
        loc = page.locator(step.selector).first
        await loc.wait_for(state="visible")
        await _guard_submit(session, loc)
        await loc.click(timeout=settings.wait_ms)  # includes the page load a click may start: dev servers can be slow
        await session.settle(ms=4000)
        await session.answered()
        return ""
    if isinstance(step, dsl.ClickRandom):
        all_loc = page.locator(step.selector)
        count = await all_loc.count()
        visible_idx = []
        for i in range(min(count, 40)):
            item = all_loc.nth(i)
            try:
                if await item.is_visible():
                    visible_idx.append(i)
            except Exception:
                continue
        if not visible_idx:
            raise StepFailed(f"no visible element matched '{step.selector}'")
        pick_i = random.choice(visible_idx)
        target = all_loc.nth(pick_i)
        label = ""
        try:
            label = (await target.inner_text(timeout=3000)).strip()
            if not label:
                label = (await target.get_attribute("aria-label") or await target.get_attribute("title") or await target.get_attribute("value") or "").strip()
        except Exception:
            pass
        await _guard_submit(session, target)
        await target.click(timeout=settings.wait_ms)
        await session.settle(ms=3000)
        label = " ".join(label.split())[:100]
        return f"Selected item #{pick_i + 1}" + (f": {label}" if label else "")
    if isinstance(step, dsl.ClickAndDownload):
        loc = page.locator(step.selector).first
        await loc.wait_for(state="visible", timeout=settings.wait_ms)
        await _guard_submit(session, loc)
        downloads_dir = Path(session.run_dir) / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        download = await _download(session, loc)
        suggested = re.sub(r"[^A-Za-z0-9._-]+", "_", download.suggested_filename or "download.pdf").strip("_") or "download.pdf"
        out_path = downloads_dir / f"{int(time.time() * 1000)}_{suggested}"
        await download.save_as(str(out_path))
        data = out_path.read_bytes()
        is_pdf = data.startswith(b"%PDF")
        size_bytes = len(data)
        rel_path = f"downloads/{out_path.name}"
        artifact = {
            "filename": download.suggested_filename or suggested,
            "rel_path": rel_path,
            "size_bytes": size_bytes,
            "is_pdf": is_pdf,
            "label": step.label or ("PDF download" if step.expect_pdf else "File download"),
        }
        if sr is not None:
            sr.artifact = artifact
        if size_bytes == 0:
            raise StepFailed(f"downloaded file '{artifact['filename']}' is empty (0 bytes)")
        if step.expect_pdf and not is_pdf:
            raise StepFailed(f"downloaded file '{artifact['filename']}' is not a valid PDF ({size_bytes} bytes)")
        size_kb = max(1, size_bytes // 1024)
        pages = await asyncio.to_thread(_pdf_pages, out_path) if is_pdf else 0
        if is_pdf and not pages:
            raise StepFailed(f"downloaded file '{artifact['filename']}' is damaged: it has no readable page")
        return f"Downloaded {artifact['filename']} ({f'valid PDF, {pages} page(s), ' if is_pdf else ''}{size_kb} KB)"
    if isinstance(step, dsl.Fill):
        loc = page.locator(step.selector).first
        await loc.wait_for(state="visible")
        info = await loc.evaluate(FIELD_INFO_JS)
        issue = dsl.check_field_value(info["type"], info["name"], step.value, step.negative)
        if issue:
            raise dsl.PolicyViolation(issue)
        await loc.fill(step.value)
        return f"typed '{step.value[:60]}'"
    if isinstance(step, dsl.Select):
        loc = page.locator(step.selector).first
        try:
            await loc.select_option(value=step.value, timeout=3000)
        except Exception:
            await loc.select_option(label=step.value)
        return ""
    if isinstance(step, dsl.Check):
        loc = page.locator(step.selector).first
        await loc.set_checked(step.checked)
        await session.settle(ms=3000)
        return ""
    if isinstance(step, dsl.Submit):
        loc = page.locator(step.selector).first
        await loc.wait_for(state="attached")
        await _guard_submit(session, loc)
        tag = await loc.evaluate("el => el.tagName")
        target = loc.locator("[type=submit], button:not([type=button])").first if tag == "FORM" else loc
        await target.click()
        await session.settle(ms=6000)
        await session.answered()
        return "submitted"
    if isinstance(step, dsl.WaitFor):
        if step.selector:
            await page.locator(step.selector).first.wait_for(state="visible", timeout=settings.wait_ms)
        if step.ms:
            await page.wait_for_timeout(step.ms)
        return ""
    if isinstance(step, dsl.AssertText):
        scope = page.locator(step.selector).first if step.selector else page.locator("body")
        for left in range(10 if step.present else 0, -1, -1):  # an app may need a moment to show the next page
            try:
                text = await scope.inner_text(timeout=6000)
            except Exception:
                text = ""
            found = step.text.lower() in text.lower()
            if found or not left:
                break
            await page.wait_for_timeout(500)
        if found != step.present:
            raise StepFailed(f"text '{step.text}' was {'not found' if step.present else 'found but should be absent'}")
        return ""
    if isinstance(step, dsl.AssertVisible):
        loc = page.locator(step.selector).first
        try:
            await loc.wait_for(state="visible" if step.visible else "hidden", timeout=8000)
        except Exception:
            raise StepFailed(f"'{step.selector}' is {'not visible' if step.visible else 'still visible'}")
        return ""
    if isinstance(step, dsl.AssertUrl):
        if step.contains not in page.url:
            raise StepFailed(f"URL is {page.url}, expected it to contain '{step.contains}'")
        return page.url
    if isinstance(step, dsl.AssertStatus):
        status = session.last_status
        if step.equals is not None:
            if status != step.equals:
                raise StepFailed(f"HTTP status is {status}, expected {step.equals}")
        elif status is None or status >= (step.below or 400):
            raise StepFailed(f"HTTP status is {status}, expected below {step.below}")
        return f"HTTP {status}"
    if isinstance(step, dsl.AssertNoConsoleErrors):
        new = [e for e in session.console_errors[console_mark:] if not e.get("third_party")]
        if new:
            raise StepFailed(f"{len(new)} JavaScript error(s): {new[0]['text'][:200]}")
        return ""
    if isinstance(step, dsl.AssertValidation):
        loc = page.locator(step.selector).first
        res = await loc.evaluate(FORM_VALIDITY_JS)
        if not res["found"]:
            raise StepFailed("no form found for the selector")
        if res["valid"] != step.expect_valid:
            if step.expect_valid:
                bad = ", ".join(f"{i['name']}: {i['message']}" for i in res["invalid"][:4])
                raise StepFailed(f"form is invalid but should be valid ({bad})")
            raise StepFailed("the browser accepts this form although the data is invalid (no client-side validation)")
        return "; ".join(f"{i['name']}: {i['message']}" for i in res["invalid"][:4])
    if isinstance(step, dsl.AssertPdf):
        return await _check_pdf(session, session.url(step.path))
    if isinstance(step, dsl.AssertPdfLink):
        href = await page.locator(step.selector).first.get_attribute("href", timeout=settings.wait_ms)
        path = same_origin_path(href or "", session.base_url)
        if not path or DANGEROUS_GET.match(path.split("?")[0]):
            raise StepFailed(f"no usable PDF link on this site (found '{href}')")
        return f"{path[:100]}: {await _check_pdf(session, session.url(path))}"
    if isinstance(step, dsl.RememberNumber):
        value = await _number(page.locator(step.selector).first)
        if value is None:
            raise StepFailed(f"'{step.selector}' shows no number")
        session.memory[step.name] = value
        return f"{step.name} = {value}"
    if isinstance(step, dsl.AssertNumber):
        if step.name not in session.memory:
            raise StepFailed(f"no number was remembered as '{step.name}'")
        before, now = session.memory[step.name], None
        ok = {"less": lambda n: n < before, "greater": lambda n: n > before,
              "equal": lambda n: n == before, "different": lambda n: n != before}[step.compare]
        for _ in range(60):  # slow dev servers: poll for up to 30 s
            try:
                now = await _number(page.locator(step.selector).first)
            except Exception:
                now = None  # the page is reloading
            if now is not None and ok(now):
                return f"{before} -> {now}"
            await page.wait_for_timeout(500)
        raise StepFailed(f"number is {now}, expected {step.compare} compared with {before}")
    if isinstance(step, dsl.AssertHeader):
        return check_header(session.last_headers, step)
    if isinstance(step, dsl.RememberContent):
        session.content_memory[step.selector] = await page.locator(await _content(page, step.selector)).first.inner_text(timeout=8000)
        return ""
    if isinstance(step, dsl.AssertContentChanged):
        before, where = session.content_memory.get(step.selector), await _content(page, step.selector)
        for _ in range(30):
            try:
                if await page.locator(where).first.inner_text(timeout=5000) != before:
                    return "changed"
            except Exception:
                pass  # the page is reloading
            await page.wait_for_timeout(500)
        raise StepFailed("the page still shows the same content after 15 seconds")
    if isinstance(step, dsl.CaptureScreenshot):
        return ""  # the screenshot itself is taken by run_case
    if isinstance(step, dsl.CheckResponsive):
        original = page.viewport_size
        problems = []
        fail_shot = ""
        try:
            for name in step.viewports:
                w, h = VIEWPORTS[name]
                await page.set_viewport_size({"width": w, "height": h})
                await page.wait_for_timeout(400)
                audit = await page.evaluate(LAYOUT_AUDIT_JS)
                found = layout_issues(audit)
                if found:
                    if not fail_shot:
                        # Capture the screenshot AT the failing viewport (mobile/tablet), NOT after restoring desktop!
                        fail_shot = await session.screenshot(f"responsive-failed-{name}")
                    problems += [f"[{name}] {i}" for i in found]
        finally:
            if original:
                await page.set_viewport_size(original)
        if problems:
            if sr is not None and fail_shot:
                sr.screenshot = fail_shot
            raise StepFailed("; ".join(problems[:6]))
        return "no layout problems"
    raise StepFailed(f"unknown action {step.action}")


async def run_case(session: SiteSession, case: dsl.TestCase, agent: str = "", source: str = "ai", helper: Helper | None = None) -> CaseResult:
    """A fixed (rule-based) case that times out gets one more try, so a slow moment on the dev
    server is not reported as a defect. With a `helper`, a step that cannot be done is tried in another way."""
    started = time.monotonic()
    result = await _run_once(session, case, agent, source, helper)
    if source == "rules" and result.status == "failed" and "Timeout" in result.reason and not (helper and helper.attempted):
        result = await _run_once(session, case, agent, source, helper)
        if result.status == "passed":
            result.reason = "Passed on the second try: the first try timed out."
    result.seconds = round(time.monotonic() - started, 1)
    if source == "rules" and not session.logged_in and not any(isinstance(s, dsl.Submit) for s in case.steps):
        result.test = case
    result.replay = {"case": case.model_dump(mode="json"), "admin": session.logged_in}
    return result


async def _attempt(session: SiteSession, case: dsl.TestCase, step, console_mark: int, source: str) -> StepResult:
    """One step. The status says how it went; nothing is raised."""
    sr = StepResult(action=step.action, status="passed", note=step.note, params=step.model_dump(exclude={"action", "note"}, exclude_defaults=True),
                    text=dsl.describe(step), page=session.path,
                    purpose=dsl.describe(step if source == "rules" else step.model_copy(update={"note": ""})))
    try:
        sr.detail = await _run_step(session, step, console_mark, sr)
        if isinstance(step, dsl.CaptureScreenshot):
            sr.screenshot = await session.screenshot(f"{case.id}-{step.name}", full_page=step.full_page)
    except dsl.PolicyViolation as exc:
        sr.status, sr.detail = "blocked", str(exc)
    except StepSkipped as exc:
        sr.status, sr.detail = "skipped", str(exc)
    except (StepFailed, NavigationError) as exc:
        sr.status, sr.detail = "failed", str(exc)
    except Exception as exc:  # Playwright timeout, missing element, ...
        sr.status, sr.detail = "failed", str(exc).splitlines()[0][:240]
    if sr.status == "failed" and not sr.screenshot:
        sr.screenshot = await session.screenshot(f"{case.id}-failed")
    return sr


async def _run_once(session: SiteSession, case: dsl.TestCase, agent: str, source: str, helper: Helper | None = None) -> CaseResult:
    result = CaseResult(id=case.id, title=case.title, kind=case.kind, env=session.env, agent=agent, source=source,
                        expected=case.expected, severity=case.severity, commit=case.commit)
    problems = dsl.validate_case(case, session.env)
    if problems:
        result.status, result.reason = "blocked", "; ".join(problems)
        return result
    console_mark = len(session.console_errors)

    async def run(step) -> StepResult:
        return await _attempt(session, case, step, console_mark, source)
    for index, step in enumerate(case.steps):
        if result.status != "passed":
            result.steps.append(StepResult(action=step.action, status="skipped", note=step.note, text=dsl.describe(step),
                                           params=step.model_dump(exclude={"action", "note"}, exclude_defaults=True)))
            continue
        if helper:
            if await helper.known_way(session, case, step, result, run):
                continue
            await helper.before(session, step)
        sr = await run(step)
        result.steps.append(sr)
        if sr.status == "passed":
            continue
        result.status, result.reason = sr.status, sr.detail
        if sr.status == "failed" and helper and await helper.recover(session, case, index, sr, result, run):
            sr.status = "recovered"
            result.status, result.reason = "passed", ""
    if helper:
        await helper.finish(result)
    if result.status == "passed":
        for sr in result.steps:   # a first try that failed is part of the story, not a problem
            sr.status = "recovered" if sr.status == "failed" else sr.status
    result.screenshot = await session.screenshot(f"{case.id}-end")
    result.url = same_origin_path(session.page.url, session.base_url) or ""
    return result
