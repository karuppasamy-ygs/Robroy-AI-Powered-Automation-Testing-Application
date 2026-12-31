"""The five specialist tester agents. Each returns an AgentResult; none can raise past its caller."""
from __future__ import annotations

import datetime as dt
import re
import time

from .. import dsl
from ..config import get_credentials
from ..health import Finding, run_health
from ..knowledge import match_workflows
from ..sweep import collect_routes, run_sweep
from ..visual import run_visual
from ..recovery import AI_CALLS
from .base import AgentContext, AgentResult, case_findings, closed_loop, run_and_learn
from .changes_agent import changes_agent
from .content_agent import content_agent
from .http_agent import http_agent
from .quick_submittal import DOWNLOAD, run_quick_submittal
from .catalog_flows import ADDED, catalog_flows, free_products, take_off
from .features import features_agent
from .rewards import rewards_agent
from .flow import run_flow

A = dsl  # short alias for building rule-based cases


def _case(title: str, kind: str, steps: list) -> dsl.TestCase:
    return dsl.TestCase(id="tmp", title=title, kind=kind, steps=steps)


def _nav(path): return A.Navigate(action="navigate", path=path)
def _ok(): return A.AssertStatus(action="assert_status")
def _no_php(): return A.AssertText(action="assert_text", text="unexpected error", present=False,
                                   note="No Drupal error page")
def _shot(name): return A.CaptureScreenshot(action="capture_screenshot", name=name)


def _log_since(changes) -> dt.datetime | None:
    """Log messages since the newest deployed commit (max. 14 days back); None = last 24 hours."""
    if changes is None or not changes.commits:
        return None
    since = dt.datetime.fromisoformat(changes.commits[0]["date"])
    now = dt.datetime.now()
    return min(max(since, now - dt.timedelta(days=14)), now - dt.timedelta(hours=24))


# ------------------------------------------------------------------ 1. Drupal Health & Logs

async def health_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="health", extra={"health": {}})
    changes = ctx.changes
    for env in ctx.envs:
        if env == "live":
            msg = "Live is strictly read-only: admin login is only used on Dev."
            res.findings.append(Finding("health", env, "info", "skipped", f"Admin health checks are Dev-only ({env} skipped)", msg))
            res.extra["health"][env] = {"env": env, "checked": False, "skipped_reason": msg}
            continue
        creds = get_credentials(ctx.site.key, env)
        if not creds.usable:
            msg = f"No admin login is saved for {ctx.site.name} ({env}): status report, modules and logs were not checked. Add it on the Logins page."
            await ctx.emit.log(msg, level="warning")
            res.findings.append(Finding("health", env, "warning", "skipped", f"Drupal status, modules and logs were not checked on {env}", msg))
            res.extra["health"][env] = {"env": env, "checked": False, "skipped_reason": msg}
            continue
        session = await ctx.bm.session(ctx.site, env, label="admin")
        try:
            login = await session.login(creds)
            if not login.ok:
                await ctx.emit.log(f"[{env}] {login.reason}", level="warning")
                res.findings.append(Finding("health", env, "warning", "skipped",
                                            f"Drupal status, modules and logs were not checked on {env}", login.reason, "/user/login",
                                            await session.screenshot("login-failed")))
                res.extra["health"][env] = {"env": env, "checked": False, "skipped_reason": login.reason}
                continue
            await ctx.emit.log(f"[{env}] Logged in as admin")
            expected_core, modules = None, None
            if changes is not None:
                expected_core = changes.expected_core if env == "dev" else (changes.base_core or None)
                if env == "dev":
                    modules = {p.project: p.new for p in changes.contrib_changes if p.new}
            report, findings = await run_health(session, ctx.emit, expected_core=expected_core, expected_modules=modules,
                                                since=_log_since(changes) if env == "dev" else None)
            res.extra["health"][env] = report.as_dict()
            res.findings += findings
            await ctx.emit.log(
                f"[{env}] Drupal {report.core_version or '?'}"
                + (f" (expected {expected_core}: {'match' if report.core_match else 'MISMATCH'})" if expected_core else "")
                + f", {len(report.status_errors)} status error(s), {len(report.status_warnings)} warning(s), "
                  f"{len(report.log_entries)} recent log problem(s)",
                level="error" if report.status_errors or report.core_match is False else "info")
        finally:
            await session.close()
    checked = [e for e, h in res.extra["health"].items() if h.get("checked")]
    res.summary = f"Health checked on: {', '.join(checked) or 'no environment'}"
    return res


# ------------------------------------------------------------------ 2. Routing & Auth

async def routing_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="routing", extra={"sweep": {}})
    max_routes = int(ctx.options.get("max_routes", 40))
    routes: list[str] = []   # both environments get the same list, so their results can be compared
    for env in ctx.envs:
        anon = await ctx.bm.session(ctx.site, env, label="anon")
        try:
            if not routes:
                routes = ctx.paths if ctx.options.get("only_paths") else \
                    list(dict.fromkeys(ctx.paths + await collect_routes(anon, max_routes)))[:max_routes]
            await ctx.emit.log(f"[{env}] Sweeping {len(routes)} pages as anonymous + {len(ctx.site.admin_routes)} admin access checks")
            results, findings = await run_sweep(anon, ctx.emit, routes, "anonymous", ctx.site.admin_routes)
            res.findings += findings
            res.extra["sweep"].setdefault(env, {})["anonymous"] = [r.as_dict() for r in results]
        finally:
            await anon.close()
        if env == "live":
            res.findings.append(Finding("routing", env, "info", "skipped", f"Admin sweep is Dev-only ({env} skipped)",
                                        "Live is strictly read-only: admin login is only used on Dev."))
            continue
        creds = get_credentials(ctx.site.key, env)
        if not creds.usable:
            res.findings.append(Finding("routing", env, "info", "skipped", f"Pages were not checked as admin on {env}",
                                        "No admin login is saved. Add it on the Logins page."))
            continue
        admin = await ctx.bm.session(ctx.site, env, label="admin-sweep")
        try:
            login = await admin.login(creds)
            if not login.ok:
                res.findings.append(Finding("routing", env, "info", "skipped", f"Pages were not checked as admin on {env}", login.reason))
                continue
            await ctx.emit.log(f"[{env}] Sweeping {len(routes)} pages + {len(ctx.site.admin_routes)} admin pages as admin")
            results, findings = await run_sweep(admin, ctx.emit, routes, "admin", ctx.site.admin_routes)
            res.findings += findings
            res.extra["sweep"][env]["admin"] = [r.as_dict() for r in results]
        finally:
            await admin.close()
    _not_released_yet(res)
    total = sum(len(v) for e in res.extra["sweep"].values() for v in e.values())
    bad = sum(1 for e in res.extra["sweep"].values() for v in e.values() for r in v if not r["ok"])
    res.summary = f"{total} page visits, {bad} with problems"
    return res


def _not_released_yet(res: AgentResult) -> None:
    """A page that works on Dev and is 404 on Live is new, not broken."""
    sweep = res.extra["sweep"]
    new_pages = set()
    good = {r["path"] for r in sweep.get("dev", {}).get("anonymous", []) if r["ok"] or (r["status"] or 500) < 400}
    for f in res.findings:
        if f.env == "live" and f.url in good and ": HTTP 404" in f.title:
            f.severity, f.category, f.title = "info", "not-released", f"{f.url} exists on Dev but not on Live yet"
            f.detail = "This page is probably new. Check it again after the release."
            new_pages.add(f.url)
    for r in sweep.get("live", {}).get("anonymous", []):
        if r["path"] in new_pages:
            r["ok"], r["problems"] = True, []


# ------------------------------------------------------------------ 3. Catalog, Search & PDF

def catalog_rules(site):
    def rules(obs: dict, path: str) -> list[dsl.TestCase]:
        r = site.routes
        cases = [_case(f"Page {path} loads without errors", "positive",
                       [_nav(path), _ok(), _no_php(), A.AssertNoConsoleErrors(action="assert_no_console_errors"),
                        _shot("catalog")])]
        if path != r.catalog:
            return cases
        if r.search_url and r.search_term:
            cases.append(_case(f"Search for '{r.search_term}' returns results", "positive",
                               [_nav(r.search_url.format(term=r.search_term)), _ok(), _no_php(),
                                A.AssertText(action="assert_text", text=r.search_term), _shot("search")]))
            cases.append(_case("Search for a nonsense term is handled gracefully", "negative",
                               [_nav(r.search_url.format(term="testzzqxnoresult")), _ok(), _no_php(), _shot("search-empty")]))
        cases.append(_case("Unknown product URL returns 404 (not a crash)", "negative",
                           [_nav(f"{r.catalog.rstrip('/')}/test-this-product-does-not-exist"),
                            A.AssertStatus(action="assert_status", equals=404), _no_php()]))
        cases.append(_case("Catalog layout is responsive", "positive",
                           [_nav(path), A.CheckResponsive(action="check_responsive")]))
        for pdf in r.pdf:
            cases.append(_case(f"PDF is generated: {pdf}", "positive", [A.AssertPdf(action="assert_pdf", path=pdf)]))
        return cases
    return rules


ROW = "tbody tr.catalog-table-row"
PLUS = f"{ROW}:not(:has({ADDED})) .catalog-flag-link a"  # tbody: the same icon in the table head adds every product
TICK = f"{ROW}:not(:has(.catalog-flag-link input:checked)) .catalog-flag-link label.container"
TOTAL = ".total-count"
BUCKET = ".facets label.facet-bucket:not(.empty) >> visible=true"


def _wait(selector, ms=0): return A.WaitFor(action="wait_for", selector=selector, ms=ms)
def _visible(selector): return A.AssertVisible(action="assert_visible", selector=selector)


def _touches(ctx: AgentContext, pattern: str) -> bool:
    """Efficiency rule: in change-aware runs, special features are only tested when the change (or
    the tester's own words) concerns them."""
    if ctx.changes is None or re.search(pattern, ctx.focus, re.I):
        return True
    names = [p.name for p in ctx.changes.packages] + ctx.changes.buckets.get("custom_code", []) \
        + ctx.changes.buckets.get("theme_ui", []) + ctx.changes.buckets.get("routing_config", [])
    return any(re.search(pattern, n, re.I) for n in names)


def _release_hint(ctx: AgentContext) -> str:
    """What the drupal.org release notes say should be re-checked (Workflow B, targeted tests)."""
    areas = [f"{r.project}: {', '.join(r.areas)}" for r in ctx.releases if r.areas and r.areas != [r.project]][:10]
    return f" Areas touched by the installed updates: {'; '.join(areas)}." if areas else ""


def feature_cases(ctx: AgentContext) -> list[dsl.TestCase]:
    """Fixed checks of the Robroy catalog features. They run with and without an AI model."""
    r, cases = ctx.site.routes, []
    if r.catalog:
        ready = [_nav(r.catalog), _wait(ROW, 4000)]   # the Vue app needs a moment before clicks work
        cases.append(_case("Choosing a filter narrows the product list and Reset restores it", "positive",
                           [*ready, A.RememberNumber(action="remember_number", selector=TOTAL, name="all"),
                            A.Click(action="click", selector=BUCKET, note="Click the first filter"),
                            A.AssertNumber(action="assert_number", selector=TOTAL, name="all", compare="less"),
                            _shot("filtered"), _nav(r.catalog), _wait(ROW),
                            A.AssertNumber(action="assert_number", selector=TOTAL, name="all", compare="equal")]))
        cases.append(_case("A product opens from the catalog", "positive",
                           [*ready, A.Click(action="click", selector=f"{ROW} a[href]", note="Click the first product"), _wait("h1"), _ok(), _no_php(), _shot("product")]))
        if r.pdf_link:
            cases.append(_case("The product datasheet PDF is generated", "positive",
                               [*ready, A.Click(action="click", selector=f"{ROW} a[href]", note="Click the first product"), _wait("h1"),
                                A.AssertPdfLink(action="assert_pdf_link", selector=r.pdf_link)]))
    if r.search_result:
        cases.append(_case("A result of the site search opens", "positive",
                           [_nav(r.search_url.format(term=r.search_term)), A.Click(action="click", selector=r.search_result, note="Click the first result"),
                            _wait("h1"), _ok(), _no_php(), _shot("search-result")]))
    if r.cad_product and _touches(ctx, r"3d_?cad|\bcad\b"):
        form = "form.webform-submission-request-3d-cad-download-form"
        cases.append(_case("3D CAD request form opens and refuses empty data", "negative",
                           [_nav(r.cad_product), _wait("h1", 2000),
                            A.Click(action="click", selector="a[data-bs-target^='#cad-drawing-request'] >> visible=true"),
                            _visible(f"{form} >> visible=true"),
                            A.AssertValidation(action="assert_validation", selector=form, expect_valid=False), _shot("cad-form")]))
    if r.revit and _touches(ctx, r"revit"):
        cases.append(_case("Revit files can be selected and a bad email is refused", "negative",
                           [_nav(r.revit), _wait("input[name='node[]']", 2000),
                            A.Check(action="check", selector="input[name='node[]']"),
                            A.Click(action="click", selector="#download-btn >> visible=true"), _visible("#revit-email"),
                            A.Fill(action="fill", selector="#revit-email", value="tester-not-an-email", negative=True),
                            A.AssertValidation(action="assert_validation", selector="#download-revit-captcha", expect_valid=False),
                            _shot("revit-form")]))
    return cases


def catalog_pdf_cases(site, form: dict | None = None, waiting: int = 0) -> list[dsl.TestCase]:
    """Deterministic real-tester suite for the 3-step Robroy MyCatalog PDF/RFQ/Submittal flow
    (based on the actual rr_catalog Vue app). Tests BOTH positive and negative scenarios plus
    the left-side facet filters — without wasting time on nonsense search terms."""
    r = site.routes
    ready = [_nav(r.catalog), _wait(ROW, 4000)]
    facet_case = _case("Left-side facet filter narrows the product list and Reset restores it", "positive", [
        *ready,
        A.RememberNumber(action="remember_number", selector=TOTAL, name="all", note="Note total products before filtering"),
        A.Click(action="click", selector=BUCKET, note="Click a left-side facet filter"),
        A.AssertNumber(action="assert_number", selector=TOTAL, name="all", compare="less", note="Verify product count decreased"),
        _shot("facet-filtered"),
        _nav(r.catalog), _wait(ROW),
        A.AssertNumber(action="assert_number", selector=TOTAL, name="all", compare="equal", note="Verify count resets after clearing filter"),
    ])
    facet_case.expected = "Selecting a left-side facet filter reduces the product count, and clearing restores the full list."

    neg_case = _case("Empty Project Information form is refused on Build RFQ/Submittal", "negative", [
        _nav("/catalog/complete-document"), _wait("input[name='name']", 4000),
        A.AssertValidation(action="assert_validation", selector="form:has(input[name='name'])", expect_valid=False,
                           note="Verify required Project Information fields block empty submission"),
        _shot("doc-empty-validation"),
    ])
    neg_case.expected = "Required Project Information fields prevent submitting an empty RFQ/Submittal form."

    pos_case = _case("3-step MyCatalog flow adds a random product, fills project form, checks options + add-ons, and downloads PDF", "positive", [
        *ready,
        A.ClickRandom(action="click_random", selector=PLUS,
                      note="Step 1: Add a random product to MyCatalog (click '+' icon)"),
        _shot("step1-added"),
        A.Click(action="click", selector="a.my-catalog-nav--link:has-text('Manage MyCatalog')",
                note="Step 2: Open Manage MyCatalog tab"),
        _wait(f"{ROW} .catalog-flag-link label", 4000),
        A.ClickRandom(action="click_random", selector=TICK,
                      note="Step 2: Tick a product checkbox to include it in the RFQ/Submittal"),
        _wait(None, 2500),
        _shot("step2-manage"),
        _nav("/catalog/complete-document"),
        _wait("input.catalog--quantity-field", 4000),
        A.Fill(action="fill", selector="input.catalog--quantity-field", value="-5", negative=True, note="Type a negative quantity"),
        A.AssertVisible(action="assert_visible", selector="input.catalog--quantity-field:invalid", note="The quantity field refuses a negative number"),
        # Products that an earlier, stopped run left on the request need a quantity too, or the site rightly refuses to send it.
        *[A.Fill(action="fill", selector=f"input.catalog--quantity-field >> nth={n}", value="2", note="Update product quantity to 2") for n in range(min(waiting, 6) + 1)],
        A.Fill(action="fill", selector="input[name='name']", value="test-project", note="Fill Project Name"),
        A.Fill(action="fill", selector="input[name='field_project_end_user']", value="test-end-user", note="Fill Project End-User"),
        A.Select(action="select", selector="select[name='field_project_type']", value="Budget", note="Select Project Type"),
        A.Fill(action="fill", selector="input[name='field_project_number']", value="12345", note="Fill Project Number"),
        A.Fill(action="fill", selector="input[name='field_specification_area']", value="test-area", note="Fill Specification Area"),
        A.Fill(action="fill", selector="input[name='field_project_address_1']", value="test-address-123", note="Fill Project Address 1"),
        A.Fill(action="fill", selector="input[name='field_project_city']", value="test-city", note="Fill City"),
        A.Select(action="select", selector="select[name='field_project_state']", value="Texas", note="Select State"),
        A.Fill(action="fill", selector="input[name='field_project_zipcode']", value="75601", note="Fill Zip Code"),
        A.Click(action="click", selector="label[for='document-options.field_request_for_quote.0']",
                note="Check Document Option: Request for Quote"),
        A.Click(action="click", selector="label[for='document-options.field_submittal_guide_product_sh.1']",
                note="Check Document Option: Submittal Guide Product Sheets"),
        A.Click(action="click", selector="label[for='document-options.optionalAddons.field_extra_documents.0']",
                note="Check Optional Add-On 1"),
        A.Click(action="click", selector="label[for='document-options.optionalAddons.field_extra_documents.1']",
                note="Check Optional Add-On 2"),
        _wait(None, 1500),      # the form keeps a typed text only after half a second
        _shot("step3-filled"),
        A.Click(action="click", selector="input[type='submit']:is(.document-submit, .btn-primary)",
                note="Submit RFQ/Submittal form"),
        A.WaitFor(action="wait_for", selector=".entity-quote-confirmation",
                     note="Verify RFQ/Submittal Confirmation page appears"),
        A.CaptureScreenshot(action="capture_screenshot", name="step4-confirmation", full_page=True,
                            note="Capture confirmation page"),
        A.ClickAndDownload(action="click_and_download",
                           selector=DOWNLOAD,
                           expect_pdf=True, label="Submittal PDF (RFQ + Submittal + Add-ons)",
                           note="Click 'Download Submittal PDF' and verify real PDF downloads"),
    ])
    if form:      # the sites do not all have the same project fields and add-ons
        def there(step) -> bool:
            field = re.search(r"\[name='([^']+)'\]", getattr(step, "selector", None) or "")
            box = re.search(r"label\[for='([^']+)'\]", getattr(step, "selector", None) or "")
            return (not field or field[1] in form["fields"]) and (not box or box[1] in form["boxes"])
        pos_case.steps = [s for s in pos_case.steps if there(s)]
    pos_case.expected = "Submitting the filled RFQ/Submittal form opens the RFQ/Submittal Confirmation page, and clicking 'Download Submittal PDF' downloads a valid non-empty PDF."

    return [facet_case, neg_case, pos_case]


async def _document_form(session) -> dict | None:
    """Names of the fields and boxes on the RFQ/Submittal form of this site."""
    try:
        await session.goto("/catalog/complete-document")
        await session.page.locator("input[name='name']").first.wait_for(timeout=30_000)
        await session.page.wait_for_timeout(5000)     # the add-ons are loaded later, and a site without add-ons takes them away again
        return await session.page.evaluate("""() => ({fields: [...document.querySelectorAll('input[name], select[name], textarea[name]')].map(e => e.name),
                                                       boxes: [...document.querySelectorAll('label[for]')].filter(e => e.getClientRects().length).map(e => e.htmlFor)})""")
    except Exception:
        return None


async def _clean_up(session, path: str, free: set[str], ctx: AgentContext) -> None:
    try:
        off, left = await take_off(session, path, free)
        if not off:
            await ctx.emit.log(f"[{session.env}] MyCatalog: no product of this test was found to take off again", level="warning")
        else:
            await ctx.emit.log(f"[{session.env}] Cleaned up: {off - left} test product(s) taken off MyCatalog of the QA account" + (f", {left} could not be removed" if left else ""),
                               level="warning" if left else "info")
    except Exception as exc:
        await ctx.emit.log(f"[{session.env}] The test product could not be taken off MyCatalog: {str(exc).splitlines()[0][:160]}", level="warning")


async def _keep_one_free(session, path: str, ctx: AgentContext) -> None:
    """Every run adds a product to the MyCatalog list of the QA account, and the site shows these products first. When
    they fill the first page, some are taken off again, so that adding one can be tested."""
    page, taken = session.page, 0
    try:
        for _ in range(6):
            await session.goto(path)
            await page.locator(ROW).nth(1).wait_for(timeout=30_000)
            await session.settle(ms=5000)
            await page.wait_for_timeout(2000)          # the list first appears without the marks of this account
            added = page.locator(f"{ROW}:has({ADDED}) .catalog-flag-link a")
            if await page.locator(PLUS).count() or not await added.count():
                break
            await added.last.click()
            await page.wait_for_timeout(1500)
            await session.answered(30)
            taken += 1
        if taken:
            await ctx.emit.log(f"[{session.env}] The first page was full of products that are already in MyCatalog of the QA account: {taken} taken off for this test")
    except Exception as exc:
        await ctx.emit.log(f"[{session.env}] The product list could not be prepared: {str(exc).splitlines()[0][:160]}", level="warning")


async def catalog_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="catalog")
    r = ctx.site.routes
    matched_wfs = match_workflows(ctx.focus, ctx.site)
    known = {w.id for w in matched_wfs}      # the coordinator can reword the request so that the flow is no longer recognised
    matched_wfs += [w for w in match_workflows(ctx.options.get("request") or "", ctx.site)
                    if w.id in ("quick_submittal", "catalog_pdf_download") and w.id not in known]
    if any(w.id == "quick_submittal" for w in matched_wfs):
        res.brain = "rules"
        for env in ctx.envs:
            await run_quick_submittal(ctx, env, res)
        res.findings += case_findings(res.cases)
        res.summary = _case_summary(res.cases)
        return res
    wants_pdf_flow = any(w.id == "catalog_pdf_download" for w in matched_wfs)
    # When testing the specific catalog PDF/submittal workflow, stay on the catalog routes — do NOT wander into /literature or Revit tests.
    if wants_pdf_flow:
        starts = [r.catalog] if r.catalog else list(dict.fromkeys(ctx.paths))[:2]
    else:
        starts = list(dict.fromkeys([p for p in ([r.catalog] + ctx.paths) if p]))[:4]
    if not starts and not r.pdf:
        res.status, res.summary = "skipped", "This site has no catalog, search or PDF routes in its profile."
        return res
    wf_context = "\n\n".join(w.prompt_context() for w in matched_wfs)
    goal = ("Test the product catalog, search and PDF features: the catalog lists products, filters/facets "
            "narrow the list, search finds a known term and handles nonsense terms, product pages open, "
            "unknown products give a 404, and PDF/datasheet links return real PDFs. "
            f"Known search URL pattern: {r.search_url or 'none'}; a term with results: '{r.search_term}'. "
            f"PDF URLs: {r.pdf or 'none'}. Tester focus: {ctx.focus or 'general coverage'}."
            + (f"\n\n{wf_context}" if wf_context else "") + _release_hint(ctx))
    for env in ctx.envs:
        creds = get_credentials(ctx.site.key, env)
        session = await ctx.bm.session(ctx.site, env, label="catalog")
        try:
            if env == "live" and wants_pdf_flow:
                res.findings.append(Finding(
                    "catalog", "live", "info", "skipped",
                    "Product Catalog PDF download flow was not compared with Live",
                    "Tested on Dev only — not compared with Live.",
                    r.catalog or "/products",
                ))
                continue
            if env == "dev" and wants_pdf_flow:
                if not creds.usable:
                    msg = (f"Login is required for the Product Catalog PDF download flow on {ctx.site.name} (Dev), "
                           "but no Dev login is saved. Add it on the Login page to test this flow.")
                    await ctx.emit.log(msg, level="warning")
                    res.findings.append(Finding("catalog", env, "warning", "skipped",
                                                "Product Catalog PDF download flow was not tested (login required)", msg))
                    continue
                login = await session.login(creds)
                if not login.ok:
                    msg = f"Could not log in on {ctx.site.name} (Dev) for the catalog PDF flow: {login.reason}"
                    await ctx.emit.log(msg, level="warning")
                    res.findings.append(Finding("catalog", env, "warning", "skipped",
                                                "Product Catalog PDF download flow was not tested (login failed)", msg))
                    continue
                await ctx.emit.log(f"[{env}] Logged in for catalog PDF download flow")
                res.brain = "rules"
                budget = {"left": AI_CALLS}
                if await session.goto("/catalog/complete-document") == 404:      # Stahlin and AttaBox: products cannot be collected for a request
                    await ctx.emit.log(f"[{env}] This site has no MyCatalog request page, so there is nothing to test")
                    res.findings.append(Finding("catalog", env, "info", "skipped", "MyCatalog request and PDF were not tested",
                                                "This site has no MyCatalog request page (/catalog/complete-document does not exist)."))
                    continue
                await _keep_one_free(session, r.catalog, ctx)
                free = await free_products(session, r.catalog)
                form = await _document_form(session)
                await session.page.wait_for_timeout(4000)
                waiting = await session.page.locator("input.catalog--quantity-field").count()
                for n, case in enumerate(catalog_pdf_cases(ctx.site, form, waiting), 1):
                    case.id = f"catpdf-{env}-{n}"
                    res.cases.append(await run_and_learn(session, case, ctx.emit, agent="catalog", source="rules", workflow="catalog_pdf_download", budget=budget))
                await _clean_up(session, r.catalog, free, ctx)
                continue
            elif env == "dev" and creds.usable and any(w.requires_login for w in matched_wfs):
                login = await session.login(creds)
                if login.ok:
                    await ctx.emit.log(f"[{env}] Logged in for {matched_wfs[0].title}")
            for i, start in enumerate(starts or ["/"], 1):
                cases, brain = await closed_loop(session, ctx.emit, "catalog", goal, start, catalog_rules(ctx.site),
                                                 id_prefix=f"cat-{env}-{i}",
                                                 max_rounds=3, workflow=matched_wfs[0].id if matched_wfs else "")
                res.cases += cases
                res.brain = brain
            for n, case in enumerate(feature_cases(ctx), 1):
                case.id = f"feat-{env}-{n}"
                res.cases.append(await run_and_learn(session, case, ctx.emit, agent="catalog", source="rules"))
            for number, title, kind, expected, path, work in catalog_flows(ctx.site, ctx.options.get("prefer_filter")):
                if number not in ("cad", "revit") or _touches(ctx, {"cad": r"3d_?cad|\bcad\b", "revit": r"revit"}[number]):
                    res.cases.append(await run_flow(ctx, session, "catalog", number, title, expected, path, work, kind=kind))
        finally:
            await session.close()
    if r.catalog and "dev" in ctx.envs and "live" in ctx.envs and not wants_pdf_flow:
        from .catalog_flows import compare_catalog_dev_live
        res.findings += await compare_catalog_dev_live(ctx)
    res.findings += case_findings(res.cases)
    res.summary = _case_summary(res.cases)
    return res


# ------------------------------------------------------------------ 4. Forms & Validation

_SKIP_FORM = ("search", "user-login", "user-pass", "views-exposed", "lang", "newsletter-footer")


_value_for = dsl.test_value_for


def forms_rules(env: str):
    def rules(obs: dict, path: str) -> list[dsl.TestCase]:
        cases: list[dsl.TestCase] = []
        for form in obs.get("forms", []):
            ident = (form["selector"] + form["action"]).lower()
            if form["method"] != "post" or any(s in ident for s in _SKIP_FORM) or not form["fields"]:
                continue
            sel = form["selector"]
            first_case = len(cases)
            required = [f for f in form["fields"] if f["required"]]
            emails = [f for f in form["fields"] if f["type"] == "email" or "mail" in f["name"].lower()]
            if required:
                cases.append(_case(f"{path}: empty required fields are rejected", "negative",
                                   [_nav(path), A.AssertValidation(action="assert_validation", selector=sel, expect_valid=False,
                                                                   note="Nothing filled in: the browser must refuse"),
                                    _shot("empty-form")]))
            fill_steps = []
            for f in form["fields"]:
                if f["type"] in ("checkbox", "radio"):
                    if f["required"]:
                        fill_steps.append(A.Check(action="check", selector=f["selector"]))
                elif f["type"] == "select":
                    opts = [o for o in f.get("options", []) if o and not o.startswith("-")]
                    if opts and f["required"]:
                        fill_steps.append(A.Select(action="select", selector=f["selector"], value=opts[-1]))
                else:
                    v = _value_for(f)
                    if v is not None and (f["required"] or f["type"] in ("text", "email", "textarea", "tel")):
                        fill_steps.append(A.Fill(action="fill", selector=f["selector"], value=v))
            if emails and fill_steps:
                bad = [A.Fill(action="fill", selector=s.selector, value="tester-not-an-email", negative=True)
                       if isinstance(s, A.Fill) and s.selector == emails[0]["selector"] else s for s in fill_steps]
                cases.append(_case(f"{path}: invalid email format is rejected", "negative",
                                   [_nav(path), *bad,
                                    A.AssertValidation(action="assert_validation", selector=sel, expect_valid=False),
                                    _shot("invalid-email")]))
            if fill_steps:
                steps = [_nav(path), *fill_steps,
                         A.AssertValidation(action="assert_validation", selector=sel, expect_valid=True), _shot("filled")]
                title = f"{path}: valid QA test data passes validation"
                if env == "dev":
                    steps += [A.Submit(action="submit", selector=sel, note="Dev only; skipped if a CAPTCHA protects the form"),
                              _no_php(), A.AssertStatus(action="assert_status"), _shot("submitted")]
                    title = f"{path}: form submits with valid QA test data"
                cases.append(_case(title, "positive", steps))
            if first_case:  # several forms on one page: say which one is meant
                for c in cases[first_case:]:
                    c.title += f" ({re.sub(r'^#webform-submission-|-(node|paragraph)-.*$|-add-form$', '', sel)})"
            if len(cases) >= 6:
                break
        return cases
    return rules


async def forms_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="forms")
    starts = list(dict.fromkeys(ctx.site.routes.forms + [p for p in ctx.paths if p]))[:5]
    if not starts:
        res.status, res.summary = "skipped", "No form pages are listed for this site (routes.forms in config/sites.yaml)."
        return res
    for env in ctx.envs:
        goal = ("Find the forms on this page and test them with positive and negative data: empty required "
                "fields, invalid email format, over-long or odd text, then a fully valid submission. Verify the "
                "validation messages and the success/confirmation state. "
                + ("This is LIVE: never submit, only check validation. " if env == "live" else "")
                + f"Tester focus: {ctx.focus or 'general coverage'}." + _release_hint(ctx))
        session = await ctx.bm.session(ctx.site, env, label="forms")
        try:
            for i, start in enumerate(starts, 1):
                cases, brain = await closed_loop(session, ctx.emit, "forms", goal, start, forms_rules(env),
                                                 id_prefix=f"form-{env}-{i}")
                if not cases:
                    await ctx.emit.log(f"[{env}] No testable form found on {start}", level="warning")
                res.cases += cases
                res.brain = brain
            if session.blocked:
                await ctx.emit.log(f"[{env}] Safety guard blocked {len(session.blocked)} request(s): {session.blocked[0]}", level="warning")
                res.extra.setdefault("blocked_requests", {})[env] = sorted(set(session.blocked))[:10]
        finally:
            await session.close()
    res.findings = case_findings(res.cases)
    res.summary = _case_summary(res.cases)
    return res


# ------------------------------------------------------------------ 5. Visual & Responsive

async def visual_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="visual")
    paths = ctx.paths if ctx.options.get("only_paths") else list(dict.fromkeys(ctx.paths + ctx.site.routes.visual))
    comparisons, findings = await run_visual(ctx.bm, ctx.site, ctx.envs, paths, ctx.emit,
                                             use_vision=bool(ctx.options.get("use_vision", True)))
    res.findings = findings
    if not ctx.options.get("only_paths"):  # the admin pages too (DEV ONLY — never log in on Live)
        dev_only = [e for e in ctx.envs if e == "dev"]
        missing = [e for e in dev_only if not get_credentials(ctx.site.key, e).usable]
        if missing:
            res.findings.append(Finding("visual", ",".join(missing), "warning", "skipped", "Design of the admin pages was not checked",
                                        f"No admin login is saved for {ctx.site.name} ({', '.join(missing)}). Add it on the Logins page."))
        admin_envs = [e for e in dev_only if e not in missing]
        if admin_envs:
            more, admin_findings = await run_visual(ctx.bm, ctx.site, admin_envs, ["/admin/content", "/admin/structure", "/admin/config", "/node/add"],
                                                    ctx.emit, viewports=["desktop"], use_vision=False, admin=True)
            comparisons += more
            res.findings += admin_findings
    res.extra["visual"] = [c.as_dict() for c in comparisons]
    res.brain = "ai" if any(c.vision_summary for c in comparisons) else "rules"
    res.summary = f"{len(comparisons)} page/viewport captures" + (" compared Dev vs Live" if len(ctx.envs) == 2 else "")
    return res


def _case_summary(cases) -> str:
    counts: dict[str, int] = {}
    for c in cases:
        counts[c.status] = counts.get(c.status, 0) + 1
    return f"{len(cases)} test cases: " + (", ".join(f"{v} {k}" for k, v in counts.items()) or "none")


from .custom_agent import custom_agent  # noqa: E402  (it uses the form rules above)

from .repdata_agent import repdata_agent  # noqa: E402

REGISTRY = {"custom": custom_agent, "repdata": repdata_agent, "changes": changes_agent, "http": http_agent, "content": content_agent, "health": health_agent, "routing": routing_agent, "catalog": catalog_agent,
            "features": features_agent, "rewards": rewards_agent, "forms": forms_agent, "visual": visual_agent}


async def run_agent(name: str, ctx: AgentContext) -> AgentResult:
    """Never raises: an agent crash becomes an error finding instead of killing the whole run."""
    started = time.time()
    await ctx.emit.emit("agent", "started", data={"state": "running"})
    try:
        result = await REGISTRY[name](ctx)
    except Exception as exc:
        msg = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300] if str(exc) else ''}"
        await ctx.emit.log(f"Agent stopped with an error: {msg}", level="error")
        result = AgentResult(agent=name, status="error", summary=msg,
                             findings=[Finding(name, ",".join(ctx.envs), "error", "agent-error",
                                               f"The {name} agent could not finish", msg)])
    result.seconds = round(time.time() - started, 1)
    await ctx.emit.emit("agent", result.summary, level="error" if result.status == "error" else "info",
                        data={"state": result.status, "seconds": result.seconds, "brain": result.brain})
    return result
