"""Catalog tests that must look at the page first: filter groups, product search, 3D CAD and Revit forms, cleaning up MyCatalog."""
from __future__ import annotations

import random
import re

from .flow import Flow, Stop

ROW = "tbody tr.catalog-table-row"
TOTAL = ".total-count"
OPTION = "label.facet-bucket:not(.empty)"
# The minus sign or the ticked box = the product is on the list. The sites draw these buttons a little differently.
ADDED = ".catalog-flag-link :is(a.added, svg[viewBox^='18.75'], input:checked)"
CAD = "form.webform-submission-request-3d-cad-download-form"
REVIT = "#download-revit-captcha"


async def _total(flow: Flow) -> int:
    digits = re.sub(r"\D", "", await flow.page.locator(TOTAL).first.inner_text(timeout=10_000))
    return int(digits or 0)


async def _until(flow: Flow, good, problem: str) -> int:
    now = -1
    for _ in range(90):       # up to 45 seconds
        try:
            now = await _total(flow)
        except Exception:
            now = -1          # the page is changing
        if now >= 0 and good(now):
            return now
        await flow.page.wait_for_timeout(500)
    raise Stop(f"{problem} (the page shows {now})")


async def _open(flow: Flow, path: str) -> int:
    await flow.open(path)
    await flow.page.locator(ROW).first.wait_for(timeout=60_000)
    await flow.page.wait_for_timeout(4000)      # the rows are there before the app reacts to clicks
    return await _until(flow, lambda n: n > 0, "The catalog shows no products")


async def _idle(flow: Flow) -> None:
    await flow.page.locator(".product-table-container.processing").wait_for(state="detached", timeout=45_000)
    await flow.page.wait_for_timeout(1000)


async def _choose(flow: Flow, group, name: str, before: int, prefer_text: str = "") -> str:
    option = None
    if prefer_text:
        exact = group.locator(OPTION).filter(has_text=re.compile(re.escape(prefer_text), re.I))
        if await exact.count():
            option = exact.first
    if option is None:
        option = group.locator(OPTION).nth(random.randrange(min(await group.locator(OPTION).count(), 8)))
    label = " ".join((await option.inner_text()).split())
    promised = await option.locator(".facet-count").first.inner_text() if await option.locator(".facet-count").count() else ""
    promised = int(re.sub(r"\D", "", promised) or 0)

    async def click():
        await option.click(timeout=15_000)
        after = await _until(flow, lambda n: 0 < n < before, f"“{label}” did not narrow the list of {before} products")
        await _idle(flow)
        after = await _total(flow)
        return f"{before} -> {after}" + (f" (the filter promised {promised})" if promised and promised != after else "")
    await flow.step(f"Choose {name} “{label}”", click())
    return label


def filter_and_reset(path: str, prefer: tuple[str, str] | None = None):
    """A real filter such as material or color. On re-tests, `prefer=(group_name, option_text)` runs the
    exact failing filter FIRST, then checks one more random filter group to confirm the fix holds."""
    async def work(flow: Flow):
        before = await _open(flow, path)
        page = flow.page
        names = [n for n in await page.locator(".facets .facet:not(.product_category)").evaluate_all(
            "l => l.map(e => [...e.classList].find(c => !['facet', 'open'].includes(c)))") if n and re.fullmatch(r"[\w-]+", n)]
        if not names:
            raise Stop("This catalog has no filters besides the product category", "skipped")

        async def run_one(group_name: str, opt_text: str = ""):
            group = page.locator(f".facets .facet.{group_name}").first
            if "open" not in (await group.get_attribute("class") or "").split():
                await group.locator(".facet-label").first.click(timeout=10_000)
                await page.wait_for_timeout(1500)
            if not (await group.locator(OPTION).count() and await group.locator(OPTION).first.is_visible()):
                return False
            await _choose(flow, group, f"the filter {group_name.replace('_', ' ')}", before, opt_text)

            async def reset():
                btn = page.locator(".facets a.reset-link >> visible=true").first
                for attempt in range(2):
                    try:
                        await btn.scroll_into_view_if_needed(timeout=10_000)
                        await btn.click(timeout=30_000)
                        await _until(flow, lambda n: n == before, f"Reset did not bring back all {before} products")
                        if left := await page.locator(".facets label.facet-bucket.active").count():
                            raise Stop(f"{left} filter(s) are still switched on after Reset")
                        return f"{before} products again"
                    except Exception:
                        if attempt == 1:
                            raise
                        await page.wait_for_timeout(2000)
            await flow.step("Click Reset", reset())
            return True

        done_first = None
        if prefer and prefer[0] in names:
            if await run_one(prefer[0], prefer[1]):
                done_first = prefer[0]
        others = [n for n in names if n != done_first]
        random.shuffle(others)
        if not done_first:
            for name in others:
                if await run_one(name):
                    break
            else:
                raise Stop("No filter has an option that can be chosen")
        elif others:
            # Also verify a second filter group after the exact failing filter passed
            for name in others:
                if await run_one(name):
                    break
    return work


def product_search(path: str, results: str):
    """The box gets a test word (0 results). Real results come from the search address, so no real word is typed."""
    async def work(flow: Flow):
        before, page = await _open(flow, path), flow.page

        async def enter():
            await page.locator("#product-search >> visible=true").first.press("Enter")
            await _until(flow, lambda n: n < before, "The product list did not react to the search")
            return f"{before} -> {await _total(flow)} products"
        await flow.do("fill", "Type a test word into the product search", selector="#product-search >> visible=true", value="test-zzqnoresult")
        await flow.step("Press Enter, the list changes", enter())
        if not results:
            return

        async def found():
            await page.locator(ROW).first.wait_for(timeout=60_000)
            try:
                return f"{await _until(flow, lambda n: 0 < n < before, 'The search did not narrow the list')} products"
            except Stop:            # now and then the app starts without the search word
                await flow.session.goto(results)
                await page.locator(ROW).first.wait_for(timeout=60_000)
                return f"{await _until(flow, lambda n: 0 < n < before, 'The search did not narrow the list, also not at the second try')} products (at the second try)"

        async def product():
            link = page.locator(f"{ROW} td.field-title a").first
            href = await link.get_attribute("href") or ""
            await link.click(timeout=20_000)
            await page.wait_for_url(lambda u: href.split("?")[0] in u, timeout=45_000)
            await page.locator("h1").first.wait_for(timeout=30_000)
            if "not found" in (await page.title()).lower():
                raise Stop(f"{href} does not exist")
            return href
        await flow.open(results)
        await flow.step("The search finds products", found())
        await flow.step("The first product opens", product())
    return work


def cad_request(path: str):
    async def work(flow: Flow):
        form = f"{CAD} >> visible=true"
        await flow.open(path)

        async def show():
            await flow.page.wait_for_timeout(3000)
            if not await flow.page.locator(form).count():
                await flow.page.locator("a[data-bs-target^='#cad-drawing-request'] >> visible=true").first.click(timeout=20_000)
            await flow.page.locator(form).first.wait_for(timeout=15_000)
        await flow.step("Open the 3D CAD form", show())
        await flow.fill_form(form)
        await flow.do("assert_validation", "The form accepts the test data", selector=form, expect_valid=True)
        if flow.session.env == "dev" and not await flow.session.has_captcha(form):
            await flow.do("click_and_download", "Send the form, the 3D file downloads", selector=f"{CAD} [type='submit'] >> visible=true", expect_pdf=False, label="3D CAD file")
        else:
            await flow.send(form)      # writes into the report why it is not sent
    return work


def revit_request(path: str):
    async def work(flow: Flow):
        await flow.open(path)
        await flow.do("wait_for", "Revit files are listed", selector="input[name='node[]'] >> visible=true", ms=2000)
        count = await flow.page.locator("input[name='node[]']").count()
        for i in random.sample(range(count), min(2, count)):
            await flow.do("check", f"Tick file {i + 1} of {count}", selector=f"input[name='node[]'] >> nth={i}")
        await flow.do("click", "Click Download", selector="#download-btn >> visible=true")
        await flow.do("fill", "Fill the email address", selector="#revit-email", value="dds@encoretma.com")
        await flow.do("assert_validation", "The form accepts the test data", selector=REVIT, expect_valid=True)
        if await flow.send(REVIT):
            await flow.do("assert_text", "The page says to check the email", text="check your email")
    return work


def catalog_flows(site, prefer_filter: tuple[str, str] | None = None) -> list[tuple]:
    """(id, title, kind, what should happen, page, test)"""
    r, out = site.routes, []
    if r.catalog:
        out += [("filter", "A filter narrows the product list and Reset restores it", "positive", "Fewer products after choosing a filter, all of them again after Reset.", r.catalog, filter_and_reset(r.catalog, prefer_filter)),
                ("search", "The product search works", "positive", "The list changes after a search, and a found product opens.", r.catalog, product_search(r.catalog, r.product_search))]
    if r.cad_product:
        out.append(("cad", "The 3D CAD form accepts correct data", "positive", "A visitor can fill in the form. Where it can be sent, the 3D file downloads.", r.cad_product, cad_request(r.cad_product)))
    if r.revit:
        out.append(("revit", "The Revit form accepts correct data", "positive", "A visitor can choose files and enter an email address. Where it can be sent, a confirmation appears.", r.revit, revit_request(r.revit)))
    return out


# ------------------------------------------------------------------ MyCatalog: the QA account stays as it was

async def _products(session, path: str, state: str) -> set[str]:
    """Reads the whole list, not only its first page: products move between the pages when one is added."""
    page = session.page
    await session.goto(path)
    await page.locator(ROW).first.wait_for(timeout=60_000)
    await session.settle(ms=5000)
    size = page.locator(".catalog-limit-selector select >> visible=true").first
    if await size.count():
        await size.select_option("500")
        await session.settle(ms=5000)
        for _ in range(40):       # until the longer list is there
            if await page.locator(ROW).count() >= min(500, int(re.sub(r"\D", "", await page.locator(TOTAL).first.inner_text()) or 0)):
                break
            await page.wait_for_timeout(500)
    await page.wait_for_timeout(4000)       # the list first appears without the marks of this account
    return set(await page.locator(f"{ROW}{state} td.field-title a").evaluate_all("l => l.map(a => a.getAttribute('href'))"))


async def free_products(session, path: str) -> set[str]:
    """Products that are not on the MyCatalog list. The test adds one of these."""
    return await _products(session, path, f":not(:has({ADDED}))")


async def take_off(session, path: str, free: set[str]) -> tuple[int, int]:
    """Takes off only products that were free before the test.
    Returns (added by the test, still there)."""
    new = await _products(session, path, f":has({ADDED})") & free
    for href in new:
        row = session.page.locator(ROW).filter(has=session.page.locator(f'td.field-title a[href="{href}"]')).first
        await row.locator(".catalog-flag-link a").first.click(timeout=15_000)
        await session.page.wait_for_timeout(1500)
        await session.answered(30)
    return len(new), len(await _products(session, path, f":has({ADDED})") & new) if new else 0


# ------------------------------------------------------------------ Dev vs Live catalog order & facet spacing

_READ_CATALOG_SNAPSHOT = """() => {
  const rows = [...document.querySelectorAll('tbody tr.catalog-table-row')].slice(0, 10).map((tr, i) => {
    const num = tr.querySelector('td.field-catalog-number, td:nth-child(2)');
    const title = tr.querySelector('td.field-title a, td.field-title');
    return {
      pos: i + 1,
      text: ((num && num.innerText) || (title && title.innerText) || tr.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60),
    };
  });
  const facets = document.querySelector('.facets');
  const bucket = document.querySelector('.facets label.facet-bucket');
  const px = (el, prop) => el ? parseFloat(getComputedStyle(el)[prop] || '0') : null;
  const styles = {
    facets_padding_top: px(facets, 'paddingTop'),
    facets_padding_bottom: px(facets, 'paddingBottom'),
    facets_padding_left: px(facets, 'paddingLeft'),
    facets_padding_right: px(facets, 'paddingRight'),
    bucket_padding_top: px(bucket, 'paddingTop'),
    bucket_padding_bottom: px(bucket, 'paddingBottom'),
    bucket_padding_left: px(bucket, 'paddingLeft'),
    bucket_padding_right: px(bucket, 'paddingRight'),
    bucket_margin_bottom: px(bucket, 'marginBottom'),
  };
  return {rows, styles};
}"""


def diff_catalog_snapshots(dev: dict, live: dict, path: str) -> list[tuple[str, str]]:
    """Pure comparison helper: returns list of (title, detail) mismatches between Dev and Live."""
    issues: list[tuple[str, str]] = []
    dev_rows = [r.get("text", "") for r in (dev.get("rows") or [])]
    live_rows = [r.get("text", "") for r in (live.get("rows") or [])]
    if dev_rows and live_rows and dev_rows != live_rows:
        first_diff = next((i for i, (d, l) in enumerate(zip(dev_rows, live_rows)) if d != l), min(len(dev_rows), len(live_rows)))
        dev_sample = dev_rows[first_diff] if first_diff < len(dev_rows) else "(missing)"
        live_sample = live_rows[first_diff] if first_diff < len(live_rows) else "(missing)"
        issues.append((
            f"Product listing order differs between Dev and Live on {path}",
            f"At row #{first_diff + 1}, Dev shows '{dev_sample}' while Live shows '{live_sample}'. "
            f"Dev top 5: {', '.join(dev_rows[:5])}. Live top 5: {', '.join(live_rows[:5])}.",
        ))
    dev_styles = dev.get("styles") or {}
    live_styles = live.get("styles") or {}
    diffs = []
    for k, dv in dev_styles.items():
        lv = live_styles.get(k)
        if dv is None or lv is None:
            continue
        if abs(dv - lv) >= 4:
            label = k.replace("_", " ")
            diffs.append(f"{label}: Dev {dv:.0f}px vs Live {lv:.0f}px")
    if diffs:
        issues.append((
            f"Filter facet padding/spacing differs between Dev and Live on {path}",
            "Differences found: " + "; ".join(diffs) + ".",
        ))
    return issues


async def compare_catalog_dev_live(ctx) -> list:
    """Anonymous read-only Dev vs Live comparison of /products listing order and facet padding/spacing."""
    from ..health import Finding

    path = ctx.site.routes.catalog
    if not path or "dev" not in ctx.envs or "live" not in ctx.envs:
        return []
    snaps: dict[str, dict] = {}
    for env in ("dev", "live"):
        session = await ctx.bm.session(ctx.site, env, label=f"catalog-cmp-{env}")
        try:
            await session.goto(path)
            await session.page.locator(ROW).first.wait_for(timeout=45_000)
            await session.page.wait_for_timeout(2500)
            snaps[env] = await session.page.evaluate(_READ_CATALOG_SNAPSHOT)
        except Exception as exc:
            await ctx.emit.log(f"[{env}] Catalog order/spacing check could not read {path}: {str(exc).splitlines()[0][:140]}", level="warning")
        finally:
            await session.close()
    if "dev" not in snaps or "live" not in snaps:
        return []
    return [
        Finding("catalog", "dev", "warning", "style-dom-diff", title, detail, path)
        for title, detail in diff_catalog_snapshots(snaps["dev"], snaps["live"], path)
    ]
