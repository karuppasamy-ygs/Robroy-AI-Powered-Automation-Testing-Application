"""Create, open, edit and delete one test page as an admin. DEV only.

Safety: the network guard keeps blocking every admin change except the add page of the chosen
content type and the edit/delete pages of the node this test created itself. The node is saved
unpublished where the site allows it, and it is deleted even when a check in between fails.
"""
from __future__ import annotations

import re
import time

from .. import dsl
from ..config import get_credentials
from ..executor import CaseResult, StepResult
from ..health import Finding
from .base import AgentContext, AgentResult, case_findings, record_case

PREFERRED = ("page", "basic_page", "article", "news", "blog", "blog_post", "landing_page")
REQUIRED_JS = r"""() => { const f = document.querySelector("form.node-form, form[id^='node-']"); if (!f) return null;
  return [...f.querySelectorAll("[required], [aria-required='true']")].filter(e => /^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName) && e.name !== "title[0][value]" && !e.value)
    .map(e => ({name: e.name, type: e.tagName === "INPUT" ? e.type : e.tagName.toLowerCase(), auto: e.classList.contains("form-autocomplete"),
                visible: !!(e.offsetWidth || e.offsetHeight)})); }"""
NODE_ID_JS = r"""() => { const s = document.querySelector("script[data-drupal-selector='drupal-settings-json']"); let p = "";
  try { p = JSON.parse(s.textContent).path.currentPath || ""; } catch (e) {} const m = p.match(/^node\/(\d+)$/); return m ? m[1] : ""; }"""
# The Gin admin theme shows its own Save button at the top and keeps the normal one hidden below it.
SAVE = ("[data-drupal-selector='gin-sticky-edit-submit']:visible", "[data-drupal-selector='edit-submit']:visible", "#edit-submit:visible")


class CrudError(Exception):
    pass


async def _message(page) -> str:
    try:
        return " ".join((await page.locator(".messages--error, [data-drupal-messages] .messages.error, .form-item--error-message").first.inner_text(timeout=1500)).split())[:250]
    except Exception:
        return ""


async def _save(session) -> None:
    page = session.page
    before_url = page.url
    chosen = SAVE[-1]
    for selector in SAVE:
        if await page.locator(selector).count():
            chosen = selector
            break
    # Check HTML5 validity before clicking Save so hidden required fields produce a clear reason.
    invalid = await page.evaluate("""() => {
      const f = document.querySelector("form.node-form, form[id^='node-']");
      if (!f || f.checkValidity()) return "";
      const bad = f.querySelector(":invalid");
      return bad ? (bad.name || bad.id || bad.tagName) : "unknown field";
    }""")
    if invalid:
        raise CrudError(f"Browser validation blocked saving because required field '{invalid}' is empty or invalid.")
    try:
        async with page.expect_navigation(wait_until="domcontentloaded", timeout=30_000):
            await page.locator(chosen).first.click(timeout=30_000)
    except Exception:
        # Fallback: click non-sticky submit if Gin sticky button didn't submit.
        if page.url == before_url and chosen != "#edit-submit:visible" and await page.locator("#edit-submit:visible").count():
            try:
                async with page.expect_navigation(wait_until="domcontentloaded", timeout=30_000):
                    await page.locator("#edit-submit:visible").first.click(timeout=30_000)
            except Exception:
                pass
    await session.settle(ms=8000)


async def _find_node(session, title: str) -> str:
    """Node id by its exact title on the content overview."""
    await session.goto("/admin/content?title=" + title.replace(" ", "+"))
    row = session.page.locator("tr", has=session.page.get_by_role("link", name=title, exact=True)).first
    try:
        hrefs = await row.locator("a[href*='/node/']").evaluate_all("els => els.map(e => e.getAttribute('href'))", timeout=4000)
    except Exception:
        return ""
    return next((m[1] for h in hrefs if (m := re.search(r"/node/(\d+)", h or ""))), "")


async def _open_form(session) -> str:
    """Opens the add form of the first content type the test can fill in. Returns its path."""
    await session.goto("/node/add")
    links = await session.page.locator("a[href*='/node/add/']").evaluate_all("els => els.map(e => new URL(e.href).pathname)")
    types = list(dict.fromkeys(p for p in links if re.fullmatch(r"/node/add/[\w-]+", p)))
    here = re.search(r"(/node/add/[\w-]+)", session.page.url)
    if here:
        types.insert(0, here[1])
    if not types:
        raise CrudError("This login may not create content (no content type is offered on /node/add).")
    types.sort(key=lambda p: PREFERRED.index(p.rsplit("/", 1)[-1]) if p.rsplit("/", 1)[-1] in PREFERRED else 99)
    reasons = []
    for path in types[:6]:
        await session.goto(path)
        await session.settle(ms=5000)
        required = await session.page.evaluate(REQUIRED_JS)
        if required is None:
            continue
        blocked = [f["name"] for f in required if f["auto"] or not f["visible"] or f["type"] in ("file", "hidden", "radio", "checkbox")]
        if not blocked:
            return path
        reasons.append(f"{path.rsplit('/', 1)[-1]} needs {blocked[0]}")
    raise CrudError("No content type can be filled in automatically: " + "; ".join(reasons)[:220])


async def _fill(session, title: str) -> None:
    page = session.page
    await page.locator("[name='title[0][value]']").fill(title)
    for f in await page.evaluate(REQUIRED_JS) or []:
        field = page.locator(f"[name='{f['name']}']").first
        if f["type"] == "select":
            values = await field.locator("option").evaluate_all("els => els.map(e => e.value).filter(v => v && v !== '_none')")
            if values:
                await field.select_option(values[0])
        elif f["type"] == "email":
            await field.fill(dsl.QA_EMAIL)
        elif f["type"] in ("number", "tel"):
            await field.fill("1")
        elif f["type"] in ("text", "textarea"):
            await field.fill("test automation")
    editor = page.locator(".ck-editor__editable:visible").first
    if await editor.count():
        await editor.click()
        await page.keyboard.type("test text written by the QA platform")
        # Trigger blur so CKEditor 5 flushes its HTML into the underlying Drupal textarea before Save.
        await page.evaluate("""() => {
          const ed = document.querySelector('.ck-editor__editable');
          if (ed && ed.ckeditorInstance) ed.ckeditorInstance.updateSourceElement();
          if (document.activeElement) document.activeElement.blur();
        }""")
        await page.wait_for_timeout(300)
    published = page.locator("input[name='status[value]']")
    state = page.locator("select[name='moderation_state[0][state]']")
    if await published.count():
        await published.first.set_checked(False, force=True)  # keep it away from visitors
    elif await state.count() and await state.locator("option[value='draft']").count():
        await state.select_option("draft")


async def content_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="content")
    if "dev" not in ctx.envs:
        res.status, res.summary = "skipped", "Creating and deleting content is only tested on Dev: Live is never changed."
        return res
    creds = get_credentials(ctx.site.key, "dev")
    if not creds.usable:
        msg = f"No admin login is saved for {ctx.site.name} (Dev). Add it on the Logins page."
        res.status, res.summary = "skipped", msg
        res.findings.append(Finding("content", "dev", "warning", "skipped", "Creating, editing and deleting content was not tested", msg))
        return res
    session = await ctx.bm.session(ctx.site, "dev", label="content")
    title = f"test automation {time.strftime('%Y%m%d %H%M%S')} please ignore"
    edited = title + " edited"
    nid = ""

    async def check(name: str, expected: str, steps: list[str], action, kind="positive") -> bool:
        started = time.monotonic()
        problem = ""
        try:
            await action()
        except CrudError as exc:
            problem = str(exc)
        except Exception as exc:
            problem = str(exc).splitlines()[0][:240]
        r = CaseResult(id=f"content-{len(res.cases) + 1}", title=name, kind=kind, env="dev", agent="content", source="rules",
                       status="failed" if problem else "passed", reason=problem, expected=expected,
                       screenshot=await session.screenshot(name), seconds=round(time.monotonic() - started, 1),
                       steps=[StepResult("content", "passed", text=s) for s in steps])
        if problem:
            r.steps[-1].status, r.steps[-1].detail = "failed", problem
        await record_case(ctx.emit, r)
        res.cases.append(r)
        return not problem

    async def opened(expected_title: str) -> None:
        status = await session.goto(f"/node/{nid}")
        text = await session.page.locator("body").inner_text()
        if status != 200 or expected_title.lower() not in text.lower():
            raise CrudError(f"/node/{nid} answers {status} and does not show the title “{expected_title}”.")

    async def create() -> None:
        nonlocal nid
        path = await _open_form(session)
        await ctx.emit.log(f"[dev] Creating test content with {path}")
        session.content_paths.add(path)
        await _fill(session, title)
        try:
            await _save(session)
        finally:
            session.content_paths.discard(path)
        error = await _message(session.page)
        nid = await session.page.evaluate(NODE_ID_JS) or await _find_node(session, title)
        if not nid:
            raise CrudError(f"The content was not saved. {error or 'Drupal gave no message.'}")
        await opened(title)

    async def edit() -> None:
        path = f"/node/{nid}/edit"
        await session.goto(path)
        field = session.page.locator("[name='title[0][value]']")
        if await field.input_value() != title:
            raise CrudError("The edit form does not show the title that was saved.")
        await field.fill(edited)
        session.content_paths.add(path)
        await _save(session)
        await opened(edited)

    async def empty_title() -> None:
        await session.goto(f"/node/{nid}/edit")
        field = session.page.locator("[name='title[0][value]']")
        await field.fill("")
        if await field.evaluate("e => e.checkValidity()"):
            raise CrudError("The form accepts an empty title.")

    async def delete() -> None:
        path = f"/node/{nid}/delete"
        await session.goto(path)
        heading = await session.page.locator("body").inner_text()
        if title.lower() not in heading.lower():  # never delete anything but our own test node
            raise CrudError("The delete page does not show the title of the test content, so nothing was deleted.")
        session.content_paths.add(path)
        await _save(session)
        status = await session.goto(f"/node/{nid}")
        if status != 404:
            raise CrudError(f"/node/{nid} still answers {status} after deleting.")

    try:
        login = await session.login(creds)
        if not login.ok:
            res.status, res.summary = "skipped", login.reason
            res.findings.append(Finding("content", "dev", "warning", "skipped", "Creating, editing and deleting content was not tested",
                                        login.reason, "/user/login", await session.screenshot("login-failed")))
            return res
        if await check("Create new content", "The content is saved and opens with its title.",
                       ["Log in as admin", "Open Content → Add content", "Fill in the test title and required fields", "Save and open the new page"], create):
            await check("Edit the content", "The new title is saved and shown.", ["Open the edit form", "Change the title", "Save and open the page"], edit)
            await check("An empty title is refused", "The form does not accept an empty title.", ["Open the edit form", "Empty the title", "Check that the form refuses it"], empty_title, "negative")
        if not nid:  # saved after all, although the check failed?
            nid = await _find_node(session, title)
        if nid:
            deleted = await check("Delete the content", "The content is gone: its page answers “Not found” (404).",
                                  ["Open the delete page", "Confirm", "Check that the page is gone"], delete)
            if not deleted:
                res.findings.append(Finding("content", "dev", "error", "cleanup", "Test content is still on Dev: please delete it by hand",
                                            f"Title: {title}", f"/node/{nid}"))
    finally:
        session.content_paths.clear()
        await session.close()
    res.findings += case_findings(res.cases)
    res.summary = f"{sum(c.status == 'passed' for c in res.cases)} of {len(res.cases)} steps passed"
    return res
