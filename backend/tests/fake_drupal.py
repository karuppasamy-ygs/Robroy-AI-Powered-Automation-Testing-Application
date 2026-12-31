"""A tiny fake Drupal site for integration tests (served on localhost by uvicorn in a thread).

It imitates just enough: login form, status report, dblog, modules page, sitemap, a catalog,
webforms (one with a Turnstile widget), a PDF, a crashing page and a JS-error page.
Every non-GET request is recorded in `app.state.writes` so tests can prove what was (not) sent.
"""
import socket
import threading
import time

import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

ADMIN_USER, ADMIN_PASS = "qa-admin", "Sup3r-Secret-Pw"


def page(title, body, logged_in=False, extra_head=""):
    cls = "user-logged-in" if logged_in else ""
    return HTMLResponse(f"""<!doctype html><html><head><title>{title}</title>
<style>body{{font-family:sans-serif;margin:0}} header nav a{{margin-right:16px}} main{{padding:20px}}</style>{extra_head}</head>
<body class="{cls}"><header><nav><a href="/">Home</a><a href="/products">Products</a><a href="/contact">Contact</a>
<a href="/broken">Broken</a></nav></header><main><h1>{title}</h1>{body}</main><footer><a href="/about">About</a></footer></body></html>""")


def make_app(variant="dev", core="11.3.2", webform_version="6.3.2"):
    app = FastAPI()
    app.state.writes = []
    app.state.submissions = []
    app.state.nodes = {}
    app.state.node_log = []
    app.state.break_edit = False

    @app.middleware("http")
    async def record(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            app.state.writes.append(f"{request.method} {request.url.path}")
        response = await call_next(request)
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin" if variant == "dev" else "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if variant == "live":
            response.headers["X-Generator"] = "Drupal 11"
        return response

    def admin(request):
        return request.cookies.get("SESS") == "admin"

    @app.get("/")
    async def home(request: Request):
        extra = '<div style="background:#c00;color:#fff;padding:40px;margin-top:20px">New dev banner</div>' if variant == "dev" else ""
        return page("Fake Brand", f"<p>Welcome to the fake site for conduit and enclosures.</p>{extra}", admin(request))

    @app.get("/about")
    async def about():
        return page("About", "<p>About us, a long enough paragraph of content.</p>")

    @app.get("/products")
    async def products(search: str = ""):
        items = [p for p in ("Rigid conduit", "Conduit elbow", "Coupling") if search.lower() in p.lower()]
        rows = "".join(f'<li class="product"><a href="/products/{i}">{p}</a></li>' for i, p in enumerate(items))
        return page("Products", f'<form method="get" action="/products" id="catalog-search"><input type="search" name="search">'
                                f'<button type="submit">Search</button></form><ul>{rows or "<li>No products found</li>"}</ul>')

    @app.get("/products/{slug}")
    async def product(slug: str):
        if not slug.isdigit():
            return HTMLResponse("<html><body><h1>Page not found</h1><p>The requested page could not be found.</p></body></html>", 404)
        return page(f"Product {slug}", '<p>Product detail page content.</p><a href="/datasheet.pdf">Datasheet</a>')

    @app.get("/search/{term}")
    async def search(term: str):
        hit = "conduit" in term.lower()
        return page("Search", f"<p>Results for {term}</p>" + ("<p>Rigid conduit</p>" if hit else "<p>No results</p>"))

    def contact_form(captcha=False, error="", path="/contact"):
        widget = '<div class="cf-turnstile"></div>' if captcha else ""
        return page("Contact", f"""{'<div class="messages" role="alert">' + error + '</div>' if error else ''}
<form method="post" action="{path}" id="webform-contact">
<label for="edit-name">Name</label><input id="edit-name" name="name" type="text" required>
<label for="edit-email">Email</label><input id="edit-email" name="email" type="email" required>
<label for="edit-company">Company</label><input id="edit-company" name="company" type="text">
<label for="edit-message">Message</label><textarea id="edit-message" name="message" required></textarea>
{widget}<button type="submit" id="edit-submit">Send</button></form>""")

    @app.get("/contact")
    async def contact():
        return contact_form()

    @app.post("/contact")
    async def contact_post(name: str = Form(""), email: str = Form(""), company: str = Form(""), message: str = Form("")):
        if not name or "@" not in email:
            return contact_form(error="Name and a valid email are required.")
        app.state.submissions.append({"name": name, "email": email, "company": company, "message": message})
        return page("Thank you", "<p>Thank you, your message has been sent.</p>")

    @app.get("/contact-captcha")
    async def contact_captcha():
        return contact_form(captcha=True, path="/contact-captcha")

    @app.post("/contact-captcha")
    async def contact_captcha_post():
        return page("Thank you", "<p>Thank you.</p>")

    @app.get("/broken")
    async def broken():
        return HTMLResponse("<html><body>The website encountered an unexpected error. Try again later.</body></html>", 500)

    @app.get("/js-error")
    async def js_error():
        return page("JS error", "<p>This page has a script problem, with enough text.</p><script>console.error('boom from test')</script>")

    @app.get("/overflow")
    async def overflow():
        return page("Overflow", '<div id="wide" style="width:2400px;height:40px;background:#eee">wide element</div>'
                                '<img src="/missing-image.png" alt="x"><p>Some content on this page.</p>')

    @app.get("/datasheet.pdf")
    async def pdf():
        return Response(b"%PDF-1.4\n% fake pdf for tests\n%%EOF\n", media_type="application/pdf")

    @app.get("/sitemap.xml")
    async def sitemap(request: Request):
        base = str(request.base_url).rstrip("/")
        urls = "".join(f"<url><loc>{base}{p}</loc></url>" for p in ("/", "/about", "/products", "/js-error", "/contact"))
        return Response(f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                        media_type="application/xml")

    @app.get("/user/login")
    async def login_form():
        return page("Log in", '<form method="post" action="/user/login" id="user-login-form"><input name="name" type="text" required>'
                              '<input name="pass" type="password" required><button name="op" type="submit">Log in</button></form>')

    @app.post("/user/login")
    async def login(name: str = Form(""), password: str = Form("", alias="pass")):
        if name == ADMIN_USER and password == ADMIN_PASS:
            resp = RedirectResponse("/user/1", 303)
            resp.set_cookie("SESS", "admin")
            return resp
        return page("Log in", '<div class="messages">Unrecognized username or password.</div>')

    @app.get("/user/1")
    async def account(request: Request):
        return page("qa-admin", "<p>Member for 1 year, account page.</p>", admin(request))

    def guard(request):
        return None if admin(request) else HTMLResponse("<html><body><h1>Access denied</h1><p>You are not authorized.</p></body></html>", 403)

    @app.get("/admin/reports/status")
    async def status(request: Request):
        return guard(request) or page("Status report", f"""
<div class="system-status-general-info__item"><h3 class="system-status-general-info__item-title">Drupal Version</h3>{core}</div>
<div class="system-status-general-info__item"><h3 class="system-status-general-info__item-title">PHP</h3><h4>Version</h4> 8.3.14</div>
<details class="system-status-report__entry"><summary class="system-status-report__status-title system-status-report__status-icon system-status-report__status-icon--error">
<span class="visually-hidden">Error</span> Trusted Host Settings</summary><div class="system-status-report__entry__value">Not enabled</div></details>
<details class="system-status-report__entry"><summary class="system-status-report__status-title system-status-report__status-icon system-status-report__status-icon--warning">
<span class="visually-hidden">Warning</span> Update notifications</summary><div class="system-status-report__entry__value">Not enabled</div></details>
<details class="system-status-report__entry"><summary class="system-status-report__status-title">Cron</summary><div class="system-status-report__entry__value">Last run 5 minutes ago</div></details>
""", True)

    @app.get("/admin/reports/dblog")
    async def dblog(request: Request, page_no: int = 0):
        now = time.strftime("%m/%d/%Y - %H:%M")
        rows = f"""
<tr class="dblog-php dblog-error"><td></td><td>php</td><td>{now}</td><td><a href="/admin/reports/dblog/event/3">TypeError: foo() in robroy_products</a></td><td>Anonymous</td><td></td></tr>
<tr class="dblog-page-not-found dblog-warning"><td></td><td>page not found</td><td>{now}</td><td><a href="/admin/reports/dblog/event/2">/wp-login.php</a></td><td>Anonymous</td><td></td></tr>
<tr class="dblog-user dblog-notice"><td></td><td>user</td><td>{now}</td><td>Session opened for qa-admin.</td><td>qa-admin</td><td></td></tr>
<tr class="dblog-php dblog-error"><td></td><td>php</td><td>01/01/2020 - 10:00</td><td>Very old error</td><td>Anonymous</td><td></td></tr>"""
        return guard(request) or page("Recent log messages", f"<table><thead><tr><th></th><th>Type</th><th>Date</th><th>Message</th><th>User</th><th></th></tr></thead><tbody>{rows}</tbody></table>", True)

    @app.get("/admin/modules")
    async def modules(request: Request):
        return guard(request) or page("Extend", f"""<form method="post" action="/admin/modules" id="system-modules"><table><tbody>
<tr><td><input type="checkbox" name="modules[webform][enable]" checked></td><td>Webform <div>Machine name: webform Version: {webform_version}</div></td></tr>
<tr><td><input type="checkbox" name="modules[devel][enable]"></td><td>Devel <div>Machine name: devel Version: 5.3.0</div></td></tr>
</tbody></table><button type="submit" id="edit-submit-modules">Install</button></form>""", True)

    @app.post("/admin/modules")
    async def modules_post():
        return page("Extend", "<p>Saved.</p>", True)

    # ---- content: one type that cannot be filled in automatically, one that can
    def node_form(action, title=""):
        return page("Create", f'''<form class="node-form" id="node-form" method="post" action="{action}">
<input name="title[0][value]" required value="{title}"><input type="checkbox" name="status[value]" value="1" checked>
<button type="submit" id="edit-submit" data-drupal-selector="edit-submit">Save</button></form>''', True)

    @app.get("/node/add")
    async def node_add(request: Request):
        return guard(request) or page("Add content", '<a href="/node/add/article">Article</a> <a href="/node/add/page">Page</a>', True)

    @app.get("/node/add/{kind}")
    async def node_add_form(request: Request, kind: str):
        if kind == "article":
            return guard(request) or page("Create", '<form class="node-form"><input name="title[0][value]" required><input type="file" name="photo" required></form>', True)
        return guard(request) or node_form("/node/add/page")

    @app.post("/node/add/page")
    async def node_create(request: Request):
        form = await request.form()
        nid = len(app.state.node_log) + 41
        app.state.nodes[nid] = form["title[0][value]"]
        app.state.node_log.append({"title": form["title[0][value]"], "published": "status[value]" in form})
        return RedirectResponse(f"/node/{nid}", 303)

    @app.get("/node/{nid}")
    async def node_view(request: Request, nid: int):
        if nid not in app.state.nodes:
            return HTMLResponse("<html><body><h1>Page not found</h1></body></html>", 404)
        return page(app.state.nodes[nid], f'<script type="application/json" data-drupal-selector="drupal-settings-json">{{"path":{{"currentPath":"node/{nid}"}}}}</script>', True)

    @app.get("/node/{nid}/edit")
    async def node_edit(request: Request, nid: int):
        return guard(request) or node_form(f"/node/{nid}/edit", app.state.nodes[nid])

    @app.post("/node/{nid}/edit")
    async def node_save(request: Request, nid: int):
        if not app.state.break_edit:
            app.state.nodes[nid] = (await request.form())["title[0][value]"]
        return RedirectResponse(f"/node/{nid}", 303)

    @app.get("/node/{nid}/delete")
    async def node_delete(request: Request, nid: int):
        return guard(request) or page(f"Delete {app.state.nodes[nid]}?", f'<form method="post" action="/node/{nid}/delete"><button id="edit-submit" type="submit">Delete</button></form>', True)

    @app.post("/node/{nid}/delete")
    async def node_delete_post(nid: int):
        app.state.nodes.pop(nid, None)
        return RedirectResponse("/", 303)

    @app.get("/admin/{rest:path}")
    async def admin_other(request: Request, rest: str):
        return guard(request) or page(f"Admin {rest}", "<p>Administration page with normal content.</p>", True)

    return app


class FakeSite:
    def __init__(self, **kwargs):
        self.app = make_app(**kwargs)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def start(self):
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("fake site did not start")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=5)
