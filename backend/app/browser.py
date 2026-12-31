"""Playwright sessions with the safety guardrails built into the network layer.

Every browser context created here has a request filter (`guard_decision`) that cannot be
switched off by an agent:
  * LIVE is read-only: any non-GET request is aborted (only the admin login POST is let through,
    so read-only status/log pages can be checked).
  * DEV: form posts to public pages are allowed, but admin/config mutations are aborted. The only
    exception is the content test, which may post to its own add/edit/delete page (content_paths).
  * Both: URLs that change state with a plain GET (cron, update.php, ...) are aborted.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from .config import Credentials, Env, Site, get_credentials
from .settings import settings

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
DANGEROUS_GET = re.compile(
    r"^/(cron(/|$)|run-cron|update\.php|core/(install|rebuild|authorize)\.php|admin/flush|devel(/|$)"
    r"|admin/reports/dblog/confirm|admin/modules/(uninstall|update)|admin/config/development/configuration/full/import)",
    re.I,
)
DEV_PROTECTED_POST = re.compile(r"^/(admin(/|$)|node/add|batch|.*/(edit|delete|revisions)(/|$)|user/\d+/)", re.I)
# The product catalog reads its rows with a POST that nginx maps to Solr's /select handler: a
# search query, not a form submission or a config change. Exact path only.
READ_ONLY_POST_PATHS = {"/_s/catalog"}
READ_ONLY_POST_RE = re.compile(r"^/solr/[\w-]+/select$")
OFFLINE = re.compile(r"ERR_(NAME_NOT_RESOLVED|INTERNET_DISCONNECTED|NETWORK_CHANGED|ADDRESS_UNREACHABLE)")
OFFLINE_WAITS = (5, 15, 30)     # seconds before each new try
CONSOLE_NOISE = re.compile(r"^%c|ERR_BLOCKED_BY_CLIENT")  # Turnstile's own debug output; our guard's blocks
BEACON = re.compile(r"^https://(connect\.facebook\.net//?log/|ad\.doubleclick\.net/)")  # Third-party beacons/trackers blocked in test browsers: not a site problem
CAPTCHA_SELECTOR = (
    ".cf-turnstile, [name='cf-turnstile-response'], .g-recaptcha, [name='g-recaptcha-response'], "
    "iframe[src*='challenges.cloudflare.com'], iframe[src*='recaptcha'], .h-captcha, .captcha"
)
VIEWPORTS = {"desktop": (1440, 900), "tablet": (768, 1024), "mobile": (390, 844)}
PHP_ERROR_RE = re.compile(
    r"(The website encountered an unexpected error|Fatal error</b>|PHP Fatal error|Uncaught \w*(Exception|Error)"
    r"|<b>(Warning|Notice|Deprecated)</b>: .{1,300} on line <b>\d+|Symfony\\Component\\\w+\\Exception"
    r"|Drupal\\Core\\\w+\\\w*Exception)",
    re.I,
)


def guard_decision(env: Env, method: str, url: str, base_url: str, login_allowed: bool = False,
                   content_paths: frozenset[str] | set[str] = frozenset()) -> tuple[bool, str]:
    """Pure function: may this request leave the browser? Returns (allow, reason)."""
    method = method.upper()
    target, base = urlsplit(url), urlsplit(base_url)
    same_site = target.hostname == base.hostname
    path = target.path or "/"
    if same_site and DANGEROUS_GET.match(path):
        return False, f"state-changing URL is never requested: {path}"
    if method in SAFE_METHODS:
        return True, ""
    if same_site and method == "POST" and (path in READ_ONLY_POST_PATHS or READ_ONLY_POST_RE.match(path)):
        return True, "read-only catalog search"
    if env == "live":
        if same_site and login_allowed and path.rstrip("/").endswith("/user/login"):
            return True, "admin login"
        return False, f"LIVE is read-only: {method} {path} blocked"
    if same_site and method == "POST" and path in content_paths:
        return True, "the content test's own page"
    if same_site and DEV_PROTECTED_POST.match(path):
        if login_allowed and path.rstrip("/").endswith("/user/login"):
            return True, "admin login"
        return False, f"admin/config changes are not allowed: {method} {path} blocked"
    return True, ""


def gift_blocked(site: Site, method: str, url: str) -> str:
    """Rewards site: sending a gift, or claiming one, emails the office of the client. Only the gift test may do it, after it
    has checked who gets the emails. The email preview is an Ajax request to the same page and sends nothing."""
    target = urlsplit(url)
    if not site.routes.gift or method.upper() in SAFE_METHODS or "_wrapper_format=drupal_ajax" in target.query:
        return ""
    if target.path.rstrip("/") == site.routes.gift or target.path.startswith("/appreciations/"):
        return f"sending gifts emails the client: {method.upper()} {target.path} blocked"
    return ""


def same_origin_path(href: str, base_url: str) -> str | None:
    """Absolute or relative link -> site path ('/x?y'), or None if it leaves the site."""
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return None
    full = urlsplit(urljoin(base_url + "/", href))
    if full.scheme not in ("http", "https") or full.hostname != urlsplit(base_url).hostname:
        return None
    return (full.path or "/") + (f"?{full.query}" if full.query else "")


@dataclass
class LoginResult:
    ok: bool
    reason: str = ""


@dataclass
class SiteSession:
    browser: Browser
    site: Site
    env: Env
    run_dir: Path
    label: str = "anon"
    viewport: str = "desktop"
    context: BrowserContext | None = None
    page: Page | None = None
    console_errors: list[dict] = field(default_factory=list)
    failed_requests: list[dict] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    last_status: int | None = None
    logged_in: bool = False
    memory: dict[str, int] = field(default_factory=dict)   # numbers stored by the remember_number action
    content_memory: dict[str, str] = field(default_factory=dict)
    last_headers: dict[str, str] = field(default_factory=dict)   # response headers of the last page load
    content_paths: set[str] = field(default_factory=set)         # DEV only: pages the content test may save
    sending: set = field(default_factory=set)                    # data sent to this site that is not answered yet
    send_gifts: bool = False             # Rewards site: set by the gift test only, see gift_blocked
    _login_allowed: bool = False
    _shot_counter: int = 0

    @property
    def base_url(self) -> str:
        return self.site.base_url(self.env)

    @property
    def path(self) -> str:
        """The page that is open now, as a site path."""
        return same_origin_path(self.page.url, self.base_url) or ""

    async def start(self) -> "SiteSession":
        w, h = VIEWPORTS[self.viewport]
        self.context = await self.browser.new_context(
            viewport={"width": w, "height": h}, ignore_https_errors=True,
            accept_downloads=True,  # else a downloaded PDF can never be saved and checked
            is_mobile=self.viewport == "mobile", has_touch=self.viewport == "mobile",
        )
        self.context.set_default_timeout(settings.wait_ms)
        self.context.set_default_navigation_timeout(settings.wait_ms)
        await self.context.route("**/*", self._route)
        self.page = await self.new_page()
        return self

    async def new_page(self) -> Page:
        page = await self.context.new_page()
        self.watch(page, self.console_errors, self.failed_requests)
        return page

    def watch(self, page: Page, console: list[dict], failed: list[dict]) -> None:
        base_host = urlsplit(self.base_url).hostname

        def on_console(msg):
            if msg.type != "error" or CONSOLE_NOISE.search(msg.text):
                return
            source = (msg.location or {}).get("url", "")
            host = urlsplit(source).hostname or ""
            if host == "challenges.cloudflare.com":
                return
            text = msg.text[:400]
            load_error = text.startswith("Failed to load resource")
            if load_error and source:
                text += f" [{source[:200]}]"
            # Blocked third-party frames/files are reported by the sweep but are not a page defect.
            refused = re.match(r"Refused to apply style from '([^']+)'", text)
            external = text.startswith("Framing '") or bool(refused and urlsplit(refused[1]).hostname != base_host) or (load_error and bool(host) and host != base_host)
            console.append({"page": page.url, "text": text, "third_party": external})

        def on_pageerror(exc):
            console.append({"page": page.url, "text": f"Uncaught: {str(exc)[:400]}"})

        def on_failed(req):
            failure = req.failure or ""
            if "ERR_ABORTED" in failure or "BLOCKED_BY_CLIENT" in failure.upper() or BEACON.match(req.url):
                return  # navigation aborts and our own guard blocks are not site bugs
            failed.append({"page": page.url, "url": req.url[:300], "error": failure})

        def on_response(resp):
            if page is self.page and resp.request.resource_type == "document" and resp.frame == page.main_frame:
                self.last_headers = {k.lower(): v for k, v in resp.headers.items()}
                self.last_status = resp.status  # also tracks navigations caused by clicks/submits
            if resp.status >= 400 and resp.request.resource_type != "document" \
                    and urlsplit(resp.url).hostname == base_host:
                failed.append({"page": page.url, "url": resp.url[:300], "error": f"HTTP {resp.status}"})

        if page is self.page or self.page is None:
            page.on("request", lambda r: self.sending.add(r) if r.method == "POST" and urlsplit(r.url).hostname == base_host else None)
            page.on("requestfinished", self.sending.discard)
            page.on("requestfailed", self.sending.discard)
        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("requestfailed", on_failed)
        page.on("response", on_response)
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))

    async def _route(self, route):
        req = route.request
        allow, reason = guard_decision(self.env, req.method, req.url, self.base_url, self._login_allowed,
                                       self.content_paths)
        if allow and not self.send_gifts and (reason := gift_blocked(self.site, req.method, req.url)):
            allow = False
        if allow:
            await route.continue_()
        else:
            self.blocked.append(reason)
            await route.abort("blockedbyclient")

    def url(self, path: str) -> str:
        return self.base_url + (path if path.startswith("/") else "/" + path)

    async def goto(self, path: str, page: Page | None = None, wait: str = "domcontentloaded") -> int | None:
        page = page or self.page
        if page is self.page:
            self.sending.clear()   # a new page: open requests of the old one do not matter
        for pause in (*OFFLINE_WAITS, None):
            try:
                resp = await page.goto(self.url(path), wait_until=wait)
                break
            except Exception as exc:
                if pause is not None and OFFLINE.search(str(exc)):
                    await asyncio.sleep(pause)      # our own connection was gone for a moment: no fault of the site
                    continue
                self.last_status = None
                raise NavigationError(f"Could not open {path}: {str(exc).splitlines()[0][:200]}") from exc
        self.last_status = resp.status if resp else None
        return self.last_status

    async def settle(self, page: Page | None = None, ms: int = 8000) -> None:
        """Best-effort wait for the network to go quiet (slow dev servers never block the run)."""
        try:
            await (page or self.page).wait_for_load_state("networkidle", timeout=ms)
        except Exception:
            pass

    async def answered(self, seconds: float = 90) -> None:
        """Waits like a person until the site has answered what was sent, for example a form that takes long to save."""
        end = asyncio.get_running_loop().time() + seconds
        while self.sending and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.25)

    async def screenshot(self, name: str, page: Page | None = None, full_page: bool = False) -> str:
        """Saves a PNG under the run folder and returns its path relative to the run folder."""
        self._shot_counter += 1
        safe = re.sub(r"[^a-zA-Z0-9_.-]+", "-", name).strip("-")[:60] or "shot"
        rel = Path("screenshots") / f"{self.env}-{self.label}-{self._shot_counter:03d}-{safe}.png"
        target = self.run_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            await (page or self.page).screenshot(path=str(target), full_page=full_page, animations="disabled")
        except Exception:
            return ""
        return str(rel)

    async def has_captcha(self, form_selector: str = "form", page: Page | None = None) -> bool:
        page = page or self.page
        try:
            return await page.locator(form_selector).first.locator(CAPTCHA_SELECTOR).count() > 0
        except Exception:
            return False

    async def login(self, creds: Credentials | None = None) -> LoginResult:
        """Log in through the real /user/login form (DEV ONLY — Live is strictly read-only).
        A CAPTCHA is never bypassed: if the login form shows one, the admin checks are reported as skipped."""
        if self.env == "live":
            return LoginResult(False, "Live is strictly read-only: admin login is only used on Dev.")
        creds = creds or get_credentials(self.site.key, self.env)
        if not creds.usable:
            return LoginResult(False, f"No admin credentials configured for {self.site.key}/{self.env}")
        page = self.page
        try:
            await self.goto("/user/login")
            form = page.locator("#user-login-form, form.user-login-form").first
            await form.wait_for(state="visible", timeout=20_000)
        except Exception as exc:
            return LoginResult(False, f"Login form not reachable: {str(exc).splitlines()[0][:160]}")
        if await form.locator(CAPTCHA_SELECTOR).count() > 0:
            return LoginResult(False, "The login form shows a CAPTCHA. It is never bypassed: turn it off for "
                                      "the QA account or use test keys on this environment.")
        # Drupal Antibot only unlocks the form after real mouse/keyboard activity.
        name = form.locator("input[name='name']")
        await name.click()
        await name.press_sequentially(creds.username, delay=20)
        await form.locator("input[name='pass']").fill(creds.password)
        self._login_allowed = True
        try:
            await form.locator("[name='op'], #edit-submit").first.click()
            await page.wait_for_load_state("domcontentloaded")
            await page.wait_for_function("document.body && document.body.classList.contains('user-logged-in')",
                                         timeout=20_000)
        except Exception:
            return LoginResult(False, "Login failed (wrong credentials, or the form was blocked).")
        finally:
            self._login_allowed = False
        self.logged_in = True
        return LoginResult(True)

    async def close(self) -> None:
        if self.context:
            try:
                await self.context.close()
            except Exception:
                pass


class NavigationError(Exception):
    pass


class BrowserManager:
    """One Chromium per run; each agent gets its own isolated context (cookies are not shared)."""

    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self._pw = None
        self.browser: Browser | None = None
        self._sessions: list[SiteSession] = []

    async def __aenter__(self) -> "BrowserManager":
        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.launch(headless=settings.headless)
        return self

    async def session(self, site: Site, env: Env, label: str = "anon", viewport: str = "desktop") -> SiteSession:
        s = await SiteSession(self.browser, site, env, self.run_dir, label=label, viewport=viewport).start()
        self._sessions.append(s)
        return s

    async def __aexit__(self, *exc) -> None:
        for s in self._sessions:
            await s.close()
        if self.browser:
            await self.browser.close()
        if self._pw:
            await self._pw.stop()
