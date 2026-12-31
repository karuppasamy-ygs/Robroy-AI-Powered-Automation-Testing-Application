"""Robroy Rewards: staff send a gift, the customer gets a private link by email and chooses one free product.

    /sendagift (login) -> email with /appreciations/<uuid> -> choose one product -> shipping form -> /reward/<uuid>/status
    -> the link is used up, the stock is one lower

Every sent gift also emails the office of the client, and so does every claim. The address is a setting of the site, so
it is read first: a real mailbox of the client gets no test emails unless `gift_office_ok` is set for the site.
"""
from __future__ import annotations

import random
import re
import uuid
from urllib.parse import urlsplit

from ..config import get_credentials
from ..health import Finding
from ..executor import observe
from ..recovery import for_prompt
from .base import AgentContext, AgentResult, case_findings
from .code_tests import run_written, written_tests
from .flow import Flow, Stop, run_flow
from .quick_submittal import LOG, _read_log

MAILS, REROUTE = "/admin/config/robroy/mails", "/admin/config/development/reroute_email"
OFFICE = "input[name='request_form_mail_to_administrator_email'], input[name='confirmation_mail_to_administrator_email']"
OUR_DOMAINS = ("encoretma.com", "encoremm.com", "encoremultimedia.com")
PICKED = "[name='selected_product']"
GIFT, CLAIM = "#rewards-rewards-form", "form[class*='webform-submission-rewards-add-form']"
LINK = re.compile(r"/appreciations/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", re.I)
REASONS = ("Appreciation", "Recent Order", "Custom")
MODULE, THEME = "web/modules/custom/robroy_rewards_system", "web/themes/custom/robroy_loyalty"
CODE = [f"{MODULE}/robroy_rewards_system.{x}" for x in ("module", "routing.yml", "permissions.yml", "tokens.inc")] + [
    f"{MODULE}/src/Controller/RewardsController.php", f"{MODULE}/src/EventSubscriber/RewardsParameter.php",
    f"{MODULE}/src/Plugin/WebformHandler/RewardsSystemHandler.php", f"{MODULE}/src/Routing/RouteSubscriber.php",
    f"{THEME}/robroy_loyalty.theme", f"{THEME}/assets/vue/js/product.js", f"{THEME}/templates/layout/page--appreciations.html.twig",
    f"{THEME}/templates/form/form--rewards-rewards-form.html.twig", f"{THEME}/templates/eck/eck-entity--rewards--rewards--reward_request.html.twig",
    f"{THEME}/templates/eck/eck-entity--rewards--rewards--reward_confirmation.html.twig",
    "config/sync/webform.webform.rewards.yml", "config/sync/core.entity_form_display.rewards.rewards.default.yml",
    "config/sync/field.storage.rewards.field_reward_type.yml", "config/sync/user.role.anonymous.yml", "config/sync/system.site.yml",
    "web/modules/custom/encore_jsonapi_privacy/encore_jsonapi_privacy.module"]
FIELDS = {"field_sender_name[0][value]": "tester Sender", "title[0][value]": "tester", "field_last_name[0][value]": "tester QA",
          "field_customer_email[0][value]": "dds@encoretma.com", "field_customer_phone[0][value]": "5550100123", "field_customer_company[0][value]": "test Company"}
PRODUCTS = """() => { const app = document.querySelector('#product-app'); const vue = app && app.__vue__;
  return ((vue && vue.items && vue.items.data) || []).map((p, i) => { const a = p.attributes; return {
    index: i, title: (a.title || '').trim(), nid: a.drupal_internal__nid, stock: +a.field_stock_count || 0, limit: +a.field_threshhold_limit || 0,
    choices: (a.field_variations || []).map(v => ({name: v.first, stock: +v.second || 0})) }; }); }"""
COUNT = """async (url) => { const r = await fetch(url, {headers: {Accept: 'application/vnd.api+json'}}); let n = 0;
  try { n = ((await r.json()).data || []).length; } catch (e) {} return [r.status, n]; }"""


def why_not_send(addresses: list[str], rerouted: bool, office_ok: bool) -> str:
    """'' = a gift may be sent. Not knowing who gets the emails is a reason not to send."""
    if rerouted or office_ok:
        return ""
    if not addresses:
        return "The office address of the emails could not be read, so nothing was sent. The login needs the right to open the mail settings."
    real = sorted({a for a in addresses if a.rsplit("@", 1)[-1].lower() not in OUR_DOMAINS})
    return f"Nothing was sent, because every gift also emails {', '.join(real)}. Use a test address there on Dev, or allow it for this site." if real else ""


def pick_product(products: list[dict], office_ok: bool = False) -> tuple[dict, str] | None:
    """(product, size or colour). Taking it must not start the 'low stock' email, which goes to the client."""
    def fine(stock: int, limit: int) -> bool:
        return stock > 0 and (office_ok or stock - 1 > limit)
    simple = [(p, "") for p in products if not p["choices"] and fine(p["stock"], p["limit"])]
    sized = [(p, c["name"]) for p in products for c in p["choices"] if fine(c["stock"], p["limit"])]
    return random.choice(simple or sized) if simple or sized else None


# ------------------------------------------------------------------ without a login (Dev and Live, nothing is sent)

def closed(path: str):
    async def work(flow: Flow):
        for p in (path, "/admin/content/rewards/add/rewards"):
            await flow.do("navigate", f"Open {p} without a login", path=p)

            async def hidden():
                if await flow.page.locator(GIFT).count():
                    raise Stop("Everybody can open the form and send gifts")
            await flow.step("The form is not shown", hidden())
    return work


async def wrong_link(flow: Flow):
    await flow.do("navigate", "Open a gift link that does not exist", path=f"/appreciations/{uuid.uuid4()}")

    async def refused():
        if (flow.session.last_status or 500) >= 500:
            raise Stop(f"The site answers with HTTP {flow.session.last_status}")
        if await flow.page.locator(f"#product-app .product-item, {CLAIM}").count():
            raise Stop("Products or the order form are shown")
        return f"HTTP {flow.session.last_status}"
    await flow.step("No products and no order form are shown", refused())


async def private_lists(flow: Flow):
    await flow.open("/user/login")
    for url, what in (("/jsonapi/node/product", "The product list is closed without a gift link"),
                      ("/jsonapi/rewards/rewards", "The list of gifts (names, emails and private links of customers) is closed")):
        async def check():
            status, count = await flow.page.evaluate(COUNT, url)
            if count:
                raise Stop(f"{url} gives {count} entries to everybody")
            return f"HTTP {status}, no entries"
        await flow.step(what, check())


# ------------------------------------------------------------------ staff: the gift form

async def fill_gift(flow: Flow, path: str, brand: str, reason: str) -> None:
    await flow.open(path)
    if not await flow.page.locator(GIFT).count():
        raise Stop("The gift form is not shown with this login")
    await flow.do("select", f"Choose the brand {brand}", selector=f"{GIFT} [name='field_brand']", value=brand)
    await flow.do("select", f"Choose the reason {reason}", selector=f"{GIFT} [name='field_reward_type']", value=reason)
    for name, value in FIELDS.items():
        await flow.do("fill", f"Fill {name.split('[')[0].removeprefix('field_').replace('_', ' ').replace('title', 'first name')}", selector=f"{GIFT} [name='{name}']", value=value)
    if reason == "Custom":
        async def text():
            box = flow.page.locator(f"{GIFT} .ck-editor__editable, {GIFT} textarea[name='field_custom[0][value]'] >> visible=true").first
            await box.fill("test automation message, please ignore")
        await flow.step("Write the custom message", text())
    await flow.page.keyboard.press("Tab")      # leaving the last field makes the site show the Mail Preview button


def gift_refuses(path: str):
    async def work(flow: Flow):
        await flow.open(path)
        await flow.do("assert_validation", "The empty form is refused", selector=GIFT, expect_valid=False)
        email = f"{GIFT} [name='field_customer_email[0][value]']"
        for name, value in FIELDS.items():
            if "email" not in name:
                await flow.do("fill", "Fill the other fields", selector=f"{GIFT} [name='{name}']", value=value)
        await flow.do("fill", "Type a wrong email address", selector=email, value="tester-not-an-email", negative=True)

        async def refused():
            if await flow.page.locator(email).evaluate("e => e.checkValidity()"):
                raise Stop("The wrong email address is accepted")
        await flow.step("The wrong email address is refused", refused())
    return work


def preview(path: str, brand: str, reason: str):
    async def work(flow: Flow):
        await fill_gift(flow, path, brand, reason)

        async def mail():
            await flow.page.locator("#edit-mail-preview, [id^='edit-mail-preview']").first.click()
            frame = flow.page.locator(".ui-dialog iframe").first
            await frame.wait_for(timeout=40_000)
            html = await frame.get_attribute("srcdoc") or ""
            await flow.page.wait_for_timeout(1000)
            if not LINK.search(html):
                raise Stop("The email has no private gift link")
            hosts = {urlsplit(u).hostname for u in re.findall(r"https?://[^\s\"'<>]+/appreciations/", html)}
            if wrong := hosts - {urlsplit(flow.session.base_url).hostname}:
                raise Stop(f"The gift link opens another website: {', '.join(sorted(wrong))}")
            if left := re.search(r"\[(rewards|robroy_rewards_system|webform_submission):[^\]]+\]", html):
                raise Stop(f"The email shows the placeholder {left[0]} instead of its value")
            if reason == "Custom" and "test automation message" not in html:
                raise Stop("The custom message is missing in the email")
            return "The gift link is in the email"
        await flow.step("Open Mail Preview and read the email", mail())
    return work


def send_gift(path: str, brand: str, shared: dict):
    async def work(flow: Flow):
        await fill_gift(flow, path, brand, REASONS[0])
        if not await flow.send(GIFT, "[data-drupal-selector='edit-submit']"):      # the first button is Mail Preview
            raise Stop(flow.case.steps[-1].detail, "skipped")

        async def created():
            await flow.page.wait_for_url(re.compile(r"/reward/[0-9a-f-]{36}/created"), timeout=60_000)
            found = LINK.search(await flow.page.content())
            if not found:
                raise Stop("The confirmation page shows no gift link")
            shared["uuid"] = found[1]
            if not (await flow.page.inner_text("body")).count("dds@encoretma.com"):
                raise Stop("The confirmation page does not name the email address of the customer")
            return f"Link /appreciations/{found[1]}"
        await flow.step("The confirmation page shows the private gift link", created())

        async def no_error():
            if await flow.page.get_by_text("Unable to send email").count():
                raise Stop("The site says: Unable to send email")
        await flow.step("The site reports no email problem", no_error())
    return work


# ------------------------------------------------------------------ customer: the private link

def claim(shared: dict, office_ok: bool):
    async def work(flow: Flow):
        page = flow.page
        await flow.open(f"/appreciations/{shared['uuid']}")

        async def listed():
            try:
                await page.locator("#product-app .product-item").first.wait_for(timeout=45_000)
            except Exception:
                raise Stop("The gift page shows no products") from None
            products = await page.evaluate(PRODUCTS)
            if empty := [p["title"] for p in products if p["stock"] < 1]:
                raise Stop(f"Sold out products are offered: {', '.join(empty)}")
            shared["products"] = products
            return f"{len(products)} products"
        await flow.step("The customer sees products without a login", listed())
        chosen = pick_product(shared["products"], office_ok)
        if not chosen:
            raise Stop("Every product is close to its stock limit. Taking one would send a stock warning to the client, so none was taken.", "skipped")
        product, size = chosen
        cards = page.locator("#product-app .product-item")
        card = cards.nth(product["index"])

        async def add():
            if size:
                await card.locator("select").select_option(size)
            await card.locator(".card-actions-wrapper .right a").click()
            await page.wait_for_function("() => document.querySelector('.cart-number')?.innerText.trim() === '1'", timeout=10_000)
        await flow.step(f"Put “{product['title']}”{f' ({size})' if size else ''} in the cart", add())
        other = next((p for p in shared["products"] if p["index"] != product["index"] and not p["choices"]), None)
        if other:
            async def only_one():
                await cards.nth(other["index"]).locator(".card-actions-wrapper .right a").click()
                box = page.locator("button:has-text('No. Go Back.')").first
                await box.wait_for(timeout=10_000)
                if (await page.locator(".cart-number").first.inner_text()).strip() != "1":
                    raise Stop("Two products are in the cart")
                await box.click()
                await box.wait_for(state="hidden", timeout=10_000)
            await flow.step("A second product is not added, the site asks first", only_one())

        async def checkout():
            await page.locator(".cart-icon").click()
            await page.locator(".cart-items a:has-text('Check Out')").click()
            await page.locator(CLAIM).first.wait_for(timeout=15_000)
        await flow.step("Click Check Out, the shipping form opens", checkout())
        await flow.do("assert_validation", "The empty shipping form is refused", selector=CLAIM, expect_valid=False)
        shared["open_choice"] = await page.locator(PICKED).first.is_visible()
        await flow.fill_form(CLAIM, leave=("selected_product",))      # the cart fills it; another value orders another product
        await flow.do("select", "Choose the state Texas", selector=f"{CLAIM} [name='address[state_province]']", value="Texas")
        if not await flow.send(CLAIM):
            raise Stop(flow.case.steps[-1].detail, "skipped")

        async def thanks():
            await page.wait_for_url(re.compile(rf"/reward/{shared['uuid']}/status"), timeout=60_000)
            await page.locator(".reward-confirmation").first.wait_for(timeout=15_000)
        await flow.step("The thank-you page opens", thanks())
        shared["claimed"] = {**product, "size": size}
    return work


def no_other_choice(shared: dict):
    async def work(flow: Flow):
        async def hidden():
            if shared["open_choice"]:
                raise Stop("The shipping form shows the internal list “Selected Product” with every product. A customer can change it there: "
                           "the stock of that other product goes down, but the emails still name the product from the cart.")
        await flow.step("The internal list “Selected Product” is hidden at checkout", hidden())
    return work


def used_up(shared: dict):
    async def work(flow: Flow):
        await flow.open(f"/appreciations/{shared['uuid']}")

        async def closed_now():
            if "/status" not in flow.session.path:
                raise Stop("The used link still opens the gift page")
            if await flow.page.locator(f"#product-app .product-item, {CLAIM}").count():
                raise Stop("A second gift can be chosen with the same link")
        await flow.step("The used link shows only the status of the gift", closed_now())
    return work


def stock_and_log(shared: dict, newest: int):
    """Admin: is the product counted down, and did the site write errors to its log?"""
    async def work(flow: Flow):
        taken = shared["claimed"]
        await flow.open(f"/node/{taken['nid']}/edit")

        async def counted():
            now = int(await flow.page.locator("[name='field_stock_count[0][value]']").first.input_value() or 0)
            if now != taken["stock"] - 1:
                raise Stop(f"Stock before {taken['stock']}, now {now}")
            return f"{taken['stock']} → {now}. Dev keeps this lower number."
        await flow.step(f"The stock of “{taken['title']}” is one lower", counted())

        async def log():
            rows = await _read_log(flow.session, newest)
            if rows is None:
                raise Stop("The log could not be opened with this login", "skipped")
            if bad := list(dict.fromkeys(r["message"] for r in rows if r["bad"])):
                raise Stop("; ".join(bad)[:300])
            return f"{len(rows)} new entries, no errors"
        await flow.step("No new errors in the log, also none about emails", log())
        flow.note("Emails in the mailbox", "The site does not list sent emails. Please look into the mailbox dds@encoretma.com: one email with the gift link, one with the order.")
    return work


# ------------------------------------------------------------------ the agent

async def _office(admin) -> tuple[list[str], bool]:
    """(office addresses, are all emails of the site sent to a test address?)"""
    addresses, rerouted = [], False
    if await admin.goto(MAILS) == 200:
        found = await admin.page.locator(OFFICE).evaluate_all("l => l.map(e => e.value.trim())")
        if len(found) == 2 and all(found):      # both must be known: one goes out with the gift, one with the order
            addresses = [a.strip() for f in found for a in f.split(",") if a.strip()]
    if await admin.goto(REROUTE) == 200:
        rerouted = bool(await admin.page.locator("input[name='reroute_email_enable']:checked, input[name='enable']:checked").count())
    return addresses, rerouted


FIXED = ["Visitors cannot open /sendagift", "An unknown gift link shows no products", "/jsonapi/node/product and /jsonapi/rewards/rewards give nothing to visitors",
         "The gift form refuses an empty form and a wrong email address", "Mail Preview shows the gift link for all three reasons",
         "A gift is sent and claimed: one product, cart, second product asks first, empty shipping form refused, thank-you page",
         "The internal list Selected Product is hidden at checkout", "A used link shows only the status", "The stock is one lower, no new errors in the log"]


async def rewards_agent(ctx: AgentContext) -> AgentResult:
    res, r = AgentResult(agent="rewards"), ctx.site.routes
    if not r.gift:
        res.status, res.summary = "skipped", f"{ctx.site.name} has no gifts."
        return res

    async def run(session, number, title, expected, work, kind="positive", path=r.gift, severity="error"):
        case = await run_flow(ctx, session, "rewards", f"rewards-{number}", title, expected, path, work, kind=kind, severity=severity)
        res.cases.append(case)
        return case.status == "passed"

    def not_tested(env, title, why):
        res.findings.append(Finding("rewards", env, "warning", "skipped", title, why))

    async def page_now(session, path: str) -> dict:
        try:
            await session.goto(path)
            await session.settle(ms=5000)
            return {"path": path, "shows": for_prompt(await observe(session), 7000)}
        except Exception as exc:
            return {"path": path, "error": str(exc)[:200]}

    async def from_code(env, place, tests, code, gift="") -> None:
        """Tests that Claude wrote from the code, in a session of their own: it can never send a gift."""
        if not any(t.place == place for t in tests):
            return
        session = await ctx.bm.session(ctx.site, env, label=f"rewards-code-{place}")
        try:
            if place == "staff" and not (await session.login(get_credentials(ctx.site.key, env))).ok:
                return
            res.cases += await run_written(ctx, session, tests, code, place, gift)
            res.brain = "ai"
        finally:
            await session.close()

    notes = []
    for env in ctx.envs:
        visitor = await ctx.bm.session(ctx.site, env, label="rewards")
        admin = None
        try:
            await run(visitor, "closed", "Visitors cannot send a gift", "The form is only for staff.", closed(r.gift), "negative")
            await run(visitor, "wrong-link", "A wrong gift link is refused", "No products, no order form and no crash.", wrong_link, "negative", "/appreciations")
            await run(visitor, "lists", "Products and customers' gifts are not public", "Only a private gift link shows products. The gifts of customers are never shown.", private_lists, "negative", "/jsonapi")
            creds = get_credentials(ctx.site.key, env)
            pages = {"visitor": [await page_now(visitor, p) for p in (r.gift, f"/appreciations/{uuid.uuid4()}", "/user/login")]}
            if env == "dev" and creds.usable:
                admin = await ctx.bm.session(ctx.site, env, label="rewards-admin")
                if (login := await admin.login(creds)).ok:
                    pages["staff"] = [await page_now(admin, r.gift)]
            tests, code = await written_tests(ctx, env, CODE, FIXED, pages)
            await from_code(env, "visitor", tests, code)
            waiting = len([t for t in tests if t.place != "visitor"])
            if waiting and "staff" not in pages:
                not_tested(env, f"{waiting} tests written from the code are waiting", "They need the staff form or a gift link, so they need an admin login on Dev.")
            if env != "dev":
                not_tested(env, "Sending and claiming a gift was not tested on Live", "Live is read-only.")
                continue
            title = "Sending and claiming a gift was not tested"
            if not creds.usable:
                not_tested(env, title, f"No admin login is saved for {ctx.site.name} (Dev). Add it on the Logins page.")
                continue
            if not login.ok:
                not_tested(env, title, login.reason)
                continue
            await run(admin, "form", "The gift form refuses empty and wrong data", "Every required field and a correct email address are needed.", gift_refuses(r.gift), "negative")
            for reason in REASONS:
                await run(admin, f"preview-{reason.split()[0].lower()}", f"The gift email for “{reason}” has the private link", "The email preview shows the finished text and the link of the gift.",
                          preview(r.gift, r.gift_brand, reason))
            await from_code(env, "staff", tests, code)
            stop = why_not_send(*await _office(admin), r.gift_office_ok)
            if stop:
                not_tested(env, title, stop)
                notes.append("no gift was sent")
                continue
            admin.send_gifts = visitor.send_gifts = True      # from here on, see browser.gift_blocked
            log, shared = await _read_log(admin), {}
            newest = log[0]["id"] if log else 0
            await run(admin, "send", "A gift is sent to the customer", "The site saves the gift, emails the customer and shows the private link.", send_gift(r.gift, r.gift_brand, shared))
            if "uuid" not in shared:
                not_tested(env, "Claiming the gift was not tested", "No gift link was created, see the test before.")
                continue
            await from_code(env, "gift", tests, code, shared["uuid"])      # the link is still unused here
            await run(visitor, "claim", "The customer chooses one gift with the private link", "Without a login: choose one product, fill in the address, send, see the thank-you page.", claim(shared, r.gift_office_ok), path="/appreciations")
            if "open_choice" in shared:
                await run(visitor, "choice", "The product cannot be changed at checkout", "The product comes from the cart. The list behind it is not shown.", no_other_choice(shared), "negative", "/appreciations")
            if "claimed" not in shared:
                not_tested(env, "The used link and the stock were not tested", "The gift was not claimed, see the test before.")
                continue
            await run(visitor, "used", "A gift link works only once", "A used link shows the status and no products.", used_up(shared), "negative", "/appreciations")
            await run(admin, "stock", "The stock goes down and the log stays clean", "One product less, no new errors.", stock_and_log(shared, newest), path=LOG)
        finally:
            await visitor.close()
            if admin:
                await admin.close()
    res.findings = case_findings(res.cases) + res.findings
    counts = {s: sum(c.status == s for c in res.cases) for s in ("passed", "failed", "skipped")}
    res.summary = ", ".join([f"{counts['passed']} passed, {counts['failed']} failed, {counts['skipped']} skipped", *notes])
    return res
