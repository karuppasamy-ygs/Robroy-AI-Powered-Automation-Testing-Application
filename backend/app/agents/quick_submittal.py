"""Quick Submittal: a visitor ticks product families and gets one combined PDF. No login, no product list.

    /quick-submittal -> choose a family -> tick products -> "Create" (email) or "Create with Cover" (project details)
    -> confirmation page -> PDF -> request saved in Drupal -> emails

It is NOT the 3-step MyCatalog flow. Saving is proven with the answer of the site,
emails with its log and list (needs a login).
"""
from __future__ import annotations

import datetime as dt
import re
import time

from bs4 import BeautifulSoup

from .. import dsl
from ..browser import NavigationError, same_origin_path
from ..config import get_credentials
from ..executor import CaseResult, StepResult
from ..health import Finding
from ..recovery import AI_CALLS
from .base import AgentContext, AgentResult, record_case, run_and_learn

START, LIST, LOG = "/quick-submittal", "/admin/structure/product_document_request", "/admin/reports/dblog"
SAVE = "/entity/product_document_request"
# The label has the name of the product. "Select all" and the headings are no products.
PRODUCT = "#submittal-form label:has(input[type='checkbox']:not([disabled])):not(:has(#check-all)):not(.check-item--heading) >> visible=true"
PLAIN, COVER = "#quick-submittal-form-plain form", "#quick-submittal-form-cover form"
DOWNLOAD = ("a:has-text('Download Submittal PDF'), button:has-text('Download Submittal PDF'), "
            ".entity-quote-confirmation :is(a[href*='.pdf'], a[download], a.download)")      # the sites write this link differently
A = dsl


def _case(title: str, kind: str, expected: str, steps: list) -> dsl.TestCase:
    return dsl.TestCase(id="tmp", title=title, kind=kind, expected=expected, steps=steps)


def quick_submittal_cases(families: list[str], env: str, stamp: str) -> list[dsl.TestCase]:
    """The first family is tested with the short form, the second (or the same one) with the cover form."""
    def click(selector, note): return A.Click(action="click", selector=selector, note=note)
    def fill(model, value, note): return A.Fill(action="fill", selector=f"{COVER} [name='{model}']", value=value, note=note)
    def shot(name): return A.CaptureScreenshot(action="capture_screenshot", name=name)
    def opened(path): return [A.Navigate(action="navigate", path=path), A.WaitFor(action="wait_for", selector="#submit", ms=1500)]
    pick = A.ClickRandom(action="click_random", selector=PRODUCT, note="Tick a random product")
    def refused(form, note): return A.AssertValidation(action="assert_validation", selector=form, expect_valid=False, note=note)

    out = [_case(f"Quick Submittal {p.rsplit('/', 1)[-1]} lists its products", "positive", "The page shows products to tick and both Create buttons.",
                 [*opened(p), A.AssertVisible(action="assert_visible", selector=PRODUCT, note="Products can be ticked"),
                  A.AssertVisible(action="assert_visible", selector="#submit_cover", note="“Create with Cover” is there"), shot("products")]) for p in families]
    # Some sites check the empty address only after the click, so the browser's own check says nothing. Live is never sent anything.
    no_email = [] if env != "dev" else [
        A.Submit(action="submit", selector=PLAIN, note="Send the form without an email address"), A.WaitFor(action="wait_for", ms=3000),
        A.AssertVisible(action="assert_visible", selector=PLAIN, note="The form stays open"),
        A.AssertVisible(action="assert_visible", selector=".entity-quote-confirmation", visible=False, note="Nothing was sent")]
    first, second = families[0], families[1] if len(families) > 1 else families[0]
    out += [
        _case("Quick Submittal without a product is refused", "negative", "A message asks to select at least one item, and no form opens.",
              [*opened(first), click("#submit", "Click Create with nothing ticked"),
               A.AssertText(action="assert_text", text="select at least one", note="The message is shown"),
               A.AssertVisible(action="assert_visible", selector=PLAIN, visible=False, note="The email form does not open"), shot("nothing-ticked")]),
        _case("Quick Submittal refuses an empty and a wrong email address", "negative", "The form cannot be sent without a correct email address.",
              [*opened(first), pick, click("#submit", "Click Create"), A.WaitFor(action="wait_for", selector=PLAIN),
               *no_email,
               A.Fill(action="fill", selector=f"{PLAIN} input[type='email']", value="tester-not-an-email", negative=True, note="Type a wrong email address"),
               refused(PLAIN, "Wrong email address"), shot("wrong-email")]),
        _case("Quick Submittal cover form refuses missing required fields", "negative", "Name, email and project name must be filled in.",
              [*opened(second), pick, click("#submit_cover", "Click Create with Cover"), A.WaitFor(action="wait_for", selector=COVER),
               refused(COVER, "Nothing filled in"), shot("empty-cover")]),
    ]
    if env != "dev":
        return out      # Live is read-only: nothing is sent there

    def sent(form, label):
        return [A.Submit(action="submit", selector=form, note="Send the form"),
                A.WaitFor(action="wait_for", selector=".entity-quote-confirmation", note="The confirmation page opens"), shot("confirmation"),
                A.ClickAndDownload(action="click_and_download", selector=DOWNLOAD, expect_pdf=True, label=label, note="Download the PDF")]
    return out + [
        _case("Quick Submittal with the short form creates the PDF", "positive", "The confirmation page opens and gives a real PDF.",
              [*opened(first), pick, click("#submit", "Click Create"), A.WaitFor(action="wait_for", selector=PLAIN),
               A.Fill(action="fill", selector=f"{PLAIN} input[type='email']", value=dsl.QA_EMAIL, note="Fill the email address"),
               *sent(PLAIN, "Quick Submittal PDF (without cover)")]),
        _case("Quick Submittal with a cover page creates the PDF", "positive", "The confirmation page opens and gives a real PDF with a cover page.",
              [*opened(second), pick, click("#submit_cover", "Click Create with Cover"), A.WaitFor(action="wait_for", selector=COVER),
               fill("field_first_name", "tester", "Fill First Name"), fill("field_last_name", "tester QA", "Fill Last Name"),
               fill("field_customer_email", dsl.QA_EMAIL, "Fill Email"), fill("field_customer_company", "test Company", "Fill Company"),
               fill("name", f"test quick submittal {stamp}", "Fill Project Name"),
               A.WaitFor(action="wait_for", ms=1500, note="The form keeps a typed text only after half a second"), shot("cover-filled"), *sent(COVER, "Quick Submittal PDF (with cover)")]),
    ]


def log_entries(html: str) -> list[dict]:
    """/admin/reports/dblog -> newest first: number, type, message, error yes/no."""
    out = []
    for tr in BeautifulSoup(html, "html.parser").select("table tbody tr"):
        link = tr.select_one("a[href*='dblog/event/']")
        cells = tr.find_all("td")
        if link and len(cells) > 3 and (m := re.search(r"event/(\d+)", link["href"])):
            out.append({"id": int(m[1]), "type": cells[1].get_text(strip=True), "message": cells[3].get_text(" ", strip=True),
                        "bad": bool({"dblog-error", "dblog-critical", "dblog-alert", "dblog-emergency"} & set(tr.get("class", [])))})
    return out


def judge_log(rows: list[dict], sent: int) -> list[StepResult]:
    """What the site wrote in its log while the forms were sent."""
    saved = [r for r in rows if "Created entity product_document_request" in r["message"]]
    mails = [r for r in rows if r["type"] == "reroute_email"]
    office = [r for r in mails if "admin_notification" in r["message"]]
    visitor = [r for r in mails if "quick_submittal" in r["message"]]
    errors = [r for r in rows if r["bad"]]

    def step(text, good, detail): return StepResult("log", "passed" if good else "failed", detail, text=text)
    out = [step("The requests are saved in Drupal", len(saved) >= sent, f"{len(saved)} of {sent} saved")]
    if mails:
        missing_email = [r["message"] for r in rows if "This email can not found" in r["message"]]
        visitor_detail = f"{len(visitor)} of {sent} email(s)" + (f" ({'; '.join(missing_email)[:120]})" if missing_email else "")
        out += [step("The office gets an email", bool(office), f"{len(office)} email(s)"),
                step("The visitor gets an email with the link", len(visitor) >= sent, visitor_detail)]
    else:   # only the Reroute Email module (Dev) writes emails to the log
        out.append(StepResult("log", "skipped", "This site does not write emails to its log.", text="Emails are sent"))
    out.append(step("No new errors in the log", not errors, "; ".join(dict.fromkeys(r["message"] for r in errors))[:300]))
    return out


def judge_saved(answers: list[dict], sent: int) -> list[StepResult]:
    """What Drupal answered to the browser: 201 and a number for every saved request. This needs no login."""
    saved = [a for a in answers if a["status"] == 201 and a["id"]]
    refused = [a for a in answers if a not in saved]
    out = [StepResult("save", "passed" if len(saved) == sent else "failed", f"{len(saved)} of {sent} saved" + (f" (ID {', '.join(a['id'] for a in saved)})" if saved else ""),
                      text="Drupal saves every sent request")]
    if refused:
        out.append(StepResult("save", "failed", ", ".join(f"HTTP {a['status']}" for a in refused), text="Drupal accepts the requests"))
    return out


async def _read_log(admin, after: int = 0) -> list[dict] | None:
    out: list[dict] = []
    for page in range(4):
        if await admin.goto(f"{LOG}?page={page}") != 200:
            return None if page == 0 else out
        rows = log_entries(await admin.page.content())
        out += [r for r in rows if r["id"] > after]
        if not after or not rows or rows[-1]["id"] <= after:
            break
    return out


async def _own_case(ctx: AgentContext, admin, env: str, number: str, title: str, expected: str, path: str, steps: list[StepResult], started: float) -> CaseResult:
    bad = [s for s in steps if s.status == "failed"]
    result = CaseResult(id=f"quick-{env}-{number}", title=title, kind="positive", env=env, agent="catalog", source="rules", expected=expected, url=path,
                        status="failed" if bad else "passed", reason="; ".join(f"{s.text}: {s.detail}" for s in bad)[:400],
                        screenshot=await admin.screenshot(f"quick-{number}"), seconds=round(time.monotonic() - started, 1), steps=steps)
    await record_case(ctx.emit, result)
    return result


async def run_quick_submittal(ctx: AgentContext, env: str, res: AgentResult) -> None:
    visitor = await ctx.bm.session(ctx.site, env, label="quick")
    admin, answers = None, []

    def saved(response) -> None:      # the page moves on at once, so the body is gone; the header with the address stays
        if response.request.method == "POST" and SAVE in response.url:
            number = re.search(r"/(\d+)/?$", response.headers.get("location", ""))
            answers.append({"status": response.status, "id": number[1] if number else ""})
    visitor.page.on("response", saved)
    try:
        await visitor.goto(START)
        hrefs = await visitor.page.evaluate("() => [...document.querySelectorAll('a[href*=\"/quick-submittal/\"]')].map(a => a.getAttribute('href'))")
        families, skipped = [], []
        for path in dict.fromkeys(p for p in (same_origin_path(h, visitor.base_url) for h in hrefs) if p):
            await visitor.goto(path)                    # a link may also lead to an information page without products
            try:
                await visitor.page.locator("#submit").first.wait_for(timeout=12_000)
                families.append(path)
            except Exception:
                skipped.append(path)
        if skipped:
            await ctx.emit.log(f"[{env}] Linked from {START}, but without a product form: {', '.join(skipped)}")
        if not families:
            res.findings.append(Finding("catalog", env, "error", "test-case", "Quick Submittal shows no product families", f"No link to a product family was found on {START}.", START))
            return
        await ctx.emit.log(f"[{env}] Quick Submittal, tested as a visitor without login: {', '.join(families)}")

        last = None
        if env == "dev" and get_credentials(ctx.site.key, env).usable:
            admin = await ctx.bm.session(ctx.site, env, label="quick-admin")
            login = await admin.login()
            rows = await _read_log(admin) if login.ok else None
            last = rows[0]["id"] if rows else None
        budget, sent = {"left": AI_CALLS}, 0
        for n, case in enumerate(quick_submittal_cases(families[:3], env, f"{dt.datetime.now():%Y%m%d%H%M%S}"), 1):
            case.id = f"quick-{env}-{n}"
            result = await run_and_learn(visitor, case, ctx.emit, agent="catalog", source="rules", workflow="quick_submittal", budget=budget)
            res.cases.append(result)
            sent += case.kind == "positive" and any(s.action == "submit" and s.status == "passed" for s in result.steps)
        if env != "dev":
            return
        if sent:
            res.cases.append(await _own_case(ctx, visitor, env, "saved", "Quick Submittal requests are saved in Drupal",
                                             "Drupal confirms every sent request with a number.", START, judge_saved(answers, sent), time.monotonic()))
        if admin is None or not admin.logged_in:
            res.findings.append(Finding("catalog", env, "warning", "skipped", "Quick Submittal: emails and the admin list were not checked (login required)",
                                        f"This is read from the admin pages of {ctx.site.name} (Dev). Add a working Dev login on the Login page.", LOG))
            return
        if sent and last:
            started = time.monotonic()
            await visitor.page.wait_for_timeout(3000)
            rows = await _read_log(admin, last)
            res.cases.append(await _own_case(ctx, admin, env, "log", "Quick Submittal requests are saved and the emails are sent",
                                             "Every request is saved in Drupal, and the office and the visitor get an email.", LOG, judge_log(rows or [], sent), started))
        else:
            res.findings.append(Finding("catalog", env, "warning", "skipped", "Quick Submittal: saving and emails were not checked",
                                        "No form was sent." if not sent else "The log page of the site could not be read.", LOG))
        started = time.monotonic()
        try:
            status = await admin.goto(LIST)
        except NavigationError as exc:
            status = str(exc)
        res.cases.append(await _own_case(ctx, admin, env, "list", "The list of submittals opens in the admin area", "Editors can open the list and see the requests.", LIST,
                                         [StepResult("navigate", "passed" if status == 200 else "failed", f"HTTP {status}" if isinstance(status, int) else str(status or "no answer"), text=f"Open the page {LIST}")], started))
    finally:
        await visitor.close()
        if admin:
            await admin.close()
