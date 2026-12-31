"""Every problem in words a tester understands: what is wrong, why it matters, how to see it, how to fix it."""
from __future__ import annotations

import re


def _e(title: str, what: str, why: str = "", check: str = "", fix: str = "") -> dict:
    return {"title": title, "what": what, "why": why, "check": check, "hint": fix, "known": True}


HEADER_WHY = {
    "strict-transport-security": "It tells browsers to always use the safe https address.",
    "content-security-policy": "It limits where scripts and files may come from, which stops injected code.",
    "x-content-type-options": "It stops browsers from guessing file types, which attackers can misuse.",
    "x-frame-options": "It stops other websites from showing this site inside their own page to trick visitors.",
    "referrer-policy": "It limits which page address is passed on to other sites.",
    "permissions-policy": "It switches off browser features such as camera and location that the site does not need.",
    "x-generator": "It tells attackers that the site runs on Drupal.",
    "x-powered-by": "It tells attackers which PHP version is used.",
}
F12 = "Open the page, press F12 and open the {tab} tab, then reload the page."


def page_problem(problem: str, envs: list[str] | None = None) -> dict:
    """A problem of the page sweep or the network check. `{pages}` stands for the page names."""
    network = F12.format(tab="Network")
    console = F12.format(tab="Console")
    if "robroy_banner" in problem or ("robroy.com" in problem and "Framing" in problem):
        if "Refused to apply style" in problem or "styles.css" in problem:
            return _e("A style file of the shared Robroy top banner is missing",
                      "The top banner is loaded from robroy.com. It asks for the file css/styles.css, but robroy.com answers “not found” (404).",
                      "The banner is still shown, but styling from that file is lost, and every page reports an error in the browser.",
                      console + " A red line names styles.css.",
                      "On robroy.com: put css/styles.css back in robroy_banner/public, or remove its line from banner.html.")
        return _e("The shared Robroy top banner is not shown",
                  "The black bar at the very top of the page is loaded from robroy.com. robroy.com only allows the public brand addresses to show it, so the browser blocks it here and leaves the space empty.",
                  "On a Dev address this is expected and visitors are not affected. On Live it would mean the bar is missing for everyone.",
                  "Compare the top of the two screenshots: Live shows the bar, Dev shows an empty strip.",
                  "Nothing to do for Dev. To see the bar on Dev too, add the Dev address to the frame-ancestors list on robroy.com.")
    if m := re.match(r"HTTP (\d+)", problem):
        code = int(m[1])
        if code == 404:
            return _e("Page not found: {pages}", "The page address is linked on the site (menu, footer or sitemap), but the server answers “not found” (404).",
                      "Visitors who follow the link reach a dead end.", "Open the page address in a browser.",
                      "Restore the page, add a redirect to the right page, or remove the link.")
        if code == 403:
            return _e("Visitors may not open {pages}", "The server answers “access denied” (403).", "Visitors who follow a link to it see an error.",
                      "Open the page in a private browser window.", "If visitors should see it: publish the page or give the permission to anonymous users.")
        if code >= 500:
            return _e("The page crashes: {pages}", f"The server fails while it builds the page (error {code}).", "Nobody can use this page.",
                      "Open the page address in a browser.", "Open Reports → Recent log messages in Drupal. The newest PHP error names the file and line.")
    if problem.startswith("PHP error"):
        return _e("A PHP error is shown on {pages}", problem.split(": ", 1)[-1], "Visitors see technical text, and part of the page may be missing.",
                  "Open the page and look for the error text.", "Fix the code in the file the error names, and switch off error display on public sites.")
    if problem.startswith("White screen"):
        return _e("The page is empty: {pages}", "The page opens, but it shows almost no text.", "Visitors see nothing useful.", "Open the page address in a browser.",
                  "Look in Reports → Recent log messages for a fatal error.")
    if problem.startswith("Anonymous visitors"):
        return _e("An admin page is open to everyone: {pages}", "This admin page opens without a login.", "Anyone on the internet can see or change site data.",
                  "Open the address in a private browser window.", "Remove the matching permission from the “Anonymous user” role.")
    if problem.startswith("Page did not load"):
        return _e("The page is too slow or does not answer: {pages}", "The page did not open within 60 seconds, also when it was tried again.", "Visitors would give up.",
                  "Open the page address and count the seconds.", "Check the load of the server, and Reports → Recent log messages for the time of this test.")
    if problem.startswith("Failed request") or "Failed to load resource" in problem or "Refused to apply style" in problem:
        m = re.search(r"(https?://[^\s\])'\"]+)", problem)
        url = (m[1] if m else "").split("?")[0]
        host = re.sub(r"^https?://([^/]+).*", r"\1", url)
        return _e(f"A file does not load: {url[-90:] or 'unknown file'}", f"The page asks for a file from {host or 'a server'}, but it does not get it ({_code(problem)}).",
                  "A picture, style or function that needs this file can be missing. If it is a tracking service, only statistics are affected.",
                  network + " The failed file is red.", "Open the file address in a browser. Correct the address, or remove the file if it is no longer needed.")
    if problem.startswith("JavaScript error"):
        text = re.sub(r"^(JavaScript error: )?(Uncaught:? )?", "", problem)
        return _e("A script on the page stops with an error", f"The browser reports: {text[:220]}", "The part of the page that this script runs (menu, slider, form, filter) may not work.",
                  console + " The error is red.", "Give this message to a developer. The file name in the console shows which script it is.")
    return {"title": problem[:140], "what": problem, "why": "", "check": "", "hint": "", "known": False}


def _code(problem: str) -> str:
    if m := re.search(r"status of (\d+)|HTTP (\d+)", problem):
        return "error " + (m[1] or m[2])
    return "the browser refused it" if "BLOCKED" in problem or "Refused" in problem else "no answer"


def reason(text: str) -> str:
    """The technical reason of a failed step in plain words."""
    if m := re.search(r"Timeout (\d+)ms exceeded", text):
        return f"The page did not react within {int(m[1]) // 1000} seconds."
    if m := re.match(r"HTTP status is (\w+), expected (\d+)", text):
        return f"The server answers {m[1]}, but {m[2]} is expected."
    if m := re.match(r"number is (\S+), expected (\w+) compared with (\S+)", text):
        want = {"less": "a lower number", "greater": "a higher number", "equal": "the same number", "different": "another number"}.get(m[2], m[2])
        return f"The number of results was {m[3]} before and {m[1]} after. Expected: {want}."
    return text


def test_problem(title: str, why_failed: str, case: dict | None) -> dict:
    """A failed test case."""
    said = reason(why_failed)
    if m := re.match(r"Headers of (\S+) are the same", title):
        names = why_failed.removeprefix("Different: ")
        return _e("Dev and Live send different headers", f"For the page {m[1]} these headers are not the same: {names}. Headers are small instructions the server sends with a page.",
                  "What you test on Dev is not exactly what visitors get on Live.", "See the table “HTTP headers” below: different values are yellow.",
                  "If the change on Dev is planned, release it. If not, correct the header settings.")
    if m := re.match(r"Security header (\S+)(?: or \S+)? is sent", title):
        name = m[1].split("|")[0]
        return _e(f"A security header is missing: {name}", "The server does not send this security instruction to the browser.", HEADER_WHY.get(name, ""),
                  F12.format(tab="Network") + " Click the first line and look at “Response headers”.", "Add the header in Drupal (HTTP Response Headers module) or in the web server.")
    if m := re.match(r"(\S+) is (?:not sent|no longer sent)", title):
        return _e(f"The header {m[1]} should not be sent", said, HEADER_WHY.get(m[1].lower(), "The commit removed this header."),
                  F12.format(tab="Network") + " Click the first line and look at “Response headers”.", "Add the header to the list of the “Remove HTTP headers” module and clear the cache.")
    if m := re.match(r"(.+) is sent with the value from the commit", title):
        return _e(f"The header {m[1]} is not what the commit says", said, "The change from the commit is not active on the server.",
                  "See the table “HTTP headers” below.", "Import the configuration on this server and clear the cache.")
    if title.startswith("Unknown product URL returns 404"):
        return _e("A wrong product address does not answer “not found”", "The test opened a product address that does not exist. The page says it is not found, but the server reports “200, everything is fine”.",
                  "Google can list pages that do not exist, and broken links are not noticed by monitoring tools.",
                  "Open /products/test-does-not-exist with the Network tab (F12) open: the status should be 404.",
                  "Set the “not found” page under Configuration → Basic site settings so that it answers with status 404.")
    if title == "Create new content":
        return _e("New content could not be saved", said, "Editors may not be able to add pages.", "Log in as admin, open Content → Add content, fill in a title and press Save.",
                  "Look in Reports → Recent log messages for the time of this test.")
    if m := re.match(r"The links on (\S+) work", title):
        return _e(f"Links on {m[1]} do not work", said, "Visitors who click them reach an error page.", "Open the page and click these links.", "Correct the address of the link, or add a redirect.")
    if m := re.match(r"The page (\S+) shows (“.+”)", title):
        return _e(f"The text {m[2]} is missing on {m[1]}", said, "Visitors do not see what was planned for this page.", "Open the page and search for the text.", "Check that the newest content is published on this site.")
    title = f"Check failed: {title}"
    done = ""
    if case:
        steps = [s.get("text") or s["action"] for s in case["steps"]]
        bad = next((i for i, s in enumerate(case["steps"]) if s["status"] == "failed"), None)
        if bad is not None:
            done = f"The test did this: {'; '.join(steps[:bad + 1])[:300]}. The last step failed. "
    return {"title": title, "what": done + said, "why": "", "check": "Repeat the steps of the test “" + title.removeprefix("Check failed: ") + "” in the list below.", "hint": "", "known": False}


def health_problem(category: str, title: str, detail: str) -> dict | None:
    where = "Open Reports → Recent log messages."
    if category == "dblog":
        low = title.lower()
        if "page not found" in low:
            return _e("Somebody opened addresses that do not exist", detail[:80], "Usually harmless (search robots, old links). Important only if the site itself links to it.",
                      where, "If the address was a real page, add a redirect.")
        if "access denied" in low:
            return _e("Somebody tried to open pages that are closed for visitors", detail.removeprefix("Path: ").split(". ")[0][:80], "Normal for visitors without a login. This platform also does it on purpose to test that admin pages are closed.",
                      where, "Nothing to do, unless this person should have access.")
        if "stage_file_proxy" in low:
            return _e("Dev could not copy some pictures or files from Live", detail, "On Dev some images or downloads can be missing. Live is not affected.", where,
                      "Open the log entry to see the file name, and check that the file still exists on Live.")
        count = m[0] if (m := re.search(r"×\d+", title)) else ""
        kind = m[1] if (m := re.search(r"\((.+?)\)", title)) else "Drupal"
        return _e(f"Drupal logged a problem in “{kind}” {count}".strip(), detail, "Something went wrong in the background, even if the page looked fine.", where, "Open the entry for the full text and give it to a developer.")
    if category == "status-report":
        return _e(f"Drupal status report: {title.split(': ', 1)[-1]}", detail, "Drupal itself marks this as a problem of the installation.", "Open Reports → Status report.", "Follow the advice in the status report.")
    if category in ("core-version", "module-version"):
        return _e(title, detail, "The server does not run the version that is in the code.", "Open Reports → Available updates.", "Deploy again: composer install, then database updates (drush updb).")
    return None


def layout_problem(title: str) -> dict | None:
    m = re.match(r"(?P<page>/\S*) \[(?P<view>\w+)\]: (?P<x>.*)", title, re.S)
    if not m:
        return None
    page, view, x = m["page"], m["view"], m["x"]
    look = f"Open {page} on a {view} screen (F12 → device button)."
    if x.startswith("Horizontal"):
        return _e(f"The page {page} is wider than the {view} screen", x, "Visitors must scroll sideways.", look, "Find the element that is too wide and limit its width.")
    if x.startswith("Elements overlap"):
        return _e(f"Two parts of {page} lie on top of each other ({view})", x.replace("Elements overlap: ", "These elements overlap: "), "Text can be hard to read, or a button cannot be clicked.", look, "Correct the position or spacing of the two elements.")
    if x.startswith("Broken image"):
        return _e(f"A picture is missing on {page}", x, "Visitors see an empty box.", look, "Upload the picture again or correct its address.")
    return _e(f"Layout problem on {page} ({view})", x, "The page may look wrong to visitors.", look, "Compare the screenshots and correct the style.")


REP_LOADED = "Check whether the client's newest sheet was already imported into the rep locator service. If not, import it and run this test again."


def rep_problem(category: str, count: str, detail: str) -> dict:
    """Differences between the client's rep sheet and the website. Both Dev and Live read the same service."""
    n = int(count) if count.isdigit() else 0
    many = lambda one, more: f"{n} {one if n == 1 else more}"  # noqa: E731
    title, why, fix = {
        "rep-wrong": (f"{many('place shows', 'places show')} a different sales rep than the client's sheet", "Customers contact the wrong sales rep.", REP_LOADED),
        "rep-missing": (f"{many('place has', 'places have')} no sales rep on the website", "Customers from there find nobody to contact.", REP_LOADED),
        "rep-details": (f"The contact details of {many('sales rep', 'sales reps')} are not the ones in the client's sheet", "Customers may call or write to the wrong person.", REP_LOADED),
        "rep-gone": (f"{many('sales rep is', 'sales reps are')} still on the website but not in the client's sheet", "Customers may contact somebody who no longer works for the brand.",
                     "Ask the client whether these reps left. If yes, remove them from the rep locator service."),
        "rep-extra": (f"{many('place shows', 'places show')} more than one sales rep", "Customers do not know whom to contact.", "The service searches for all counties that begin with the typed name. Search for the exact name."),
        "rep-uncovered": (f"{many('county is', 'counties are')} on the website but not in the client's sheet", "Nobody can say whether the rep shown there is still right.", "Ask the client which rep is responsible there."),
        "rep-sheet": (f"The client's sheet has {many('point', 'points')} to correct", "A mistake in the sheet becomes a mistake on the website.", "Send the list below to the client."),
        "rep-zip-missing": (f"The zip code search finds nobody for {many('county', 'counties')}", "Customers who search with their zip code think there is no sales rep for them.",
                            "The service only finds a zip code when the county has exactly the same name in its zip code table and in the rep data (“St. Clair” is not “ST CLAIR”). Use the same names in both, and add the places that are not in the sheet."),
        "rep-zip-wrong": (f"The zip code search shows a different sales rep for {many('county', 'counties')}", "Customers contact the wrong sales rep.", "Compare the county of this zip code in the zip code table of the service with the sheet."),
        "rep-zip": ("The rep locator page does not show the right rep for a zip code", "Customers do not see the right contact.", "Open the page with the browser console (F12), type the zip code and check the request to replocator.robroy.com."),
        "rep-page": ("The rep locator page does not show the rep the service returns", "Customers do not see the right contact.", "Open the page with the browser console (F12) and check the request to replocator.robroy.com."),
        "rep-address": ("A link to the rep locator does not open the right rep", "Visitors who come from a link with a state and a county see reps of other states too.",
                        "The page ignores “state” in the address (?state=LA&county=Vernon). Fill the state list before the address is read."),
        "rep-links": ("A phone or email link of a sales rep is wrong", "A click calls or writes to the wrong address.", "Correct the link in the result template of the rep locator."),
    }.get(category, (count, "", ""))
    return _e(title, detail, why, "Open the rep locator page, choose the state and type the county." if category != "rep-sheet" else "", fix)
