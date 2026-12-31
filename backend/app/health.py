"""Drupal admin health checks: status report, modules page and recent log entries.

All three are plain page reads (GET), so they are safe on LIVE. The parsers work on HTML text
and are unit-tested without a browser.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import asdict, dataclass, field

from bs4 import BeautifulSoup

from .browser import SiteSession
from .drupal_org import versions_match

BAD_SEVERITIES = ("emergency", "alert", "critical", "error", "warning")
DEPRECATION_RE = re.compile(r"\b(deprecated|deprecation)\b", re.I)
_DATE_FORMATS = ("%m/%d/%Y - %H:%M", "%d/%m/%Y - %H:%M", "%Y-%m-%d %H:%M", "%m/%d/%Y - %I:%M%p",
                 "%a, %m/%d/%Y - %H:%M", "%Y-%m-%d - %H:%M")


@dataclass
class Finding:
    agent: str
    env: str
    severity: str          # error | warning | info
    category: str
    title: str
    detail: str = ""
    url: str = ""
    screenshot: str = ""
    other_screenshot: str = ""   # the same page on the other environment
    expected: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class HealthReport:
    env: str
    checked: bool = False
    skipped_reason: str = ""
    core_version: str = ""
    expected_core: str = ""
    core_match: bool | None = None
    status_errors: list[dict] = field(default_factory=list)
    status_warnings: list[dict] = field(default_factory=list)
    php_version: str = ""
    db_updates_pending: bool = False
    modules: list[dict] = field(default_factory=list)     # {name, expected, installed, enabled, ok}
    log_entries: list[dict] = field(default_factory=list)
    log_since: str = ""
    screenshots: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)) if node else ""


def parse_status_report(html: str) -> dict:
    """/admin/reports/status -> {core_version, php_version, errors: [...], warnings: [...]}.
    Green "OK" rows are deliberately ignored."""
    soup = BeautifulSoup(html, "html.parser")
    out = {"core_version": "", "php_version": "", "errors": [], "warnings": []}
    for item in soup.select(".system-status-general-info__item"):
        title = _text(item.select_one(".system-status-general-info__item-title")).lower()
        body = _text(item)
        m = re.search(r"\d+\.\d+(\.\d+)?(-[a-z]+\d*)?", body)
        if not m:
            continue
        if "drupal version" in title:
            out["core_version"] = m.group(0)
        elif title.startswith("php"):
            out["php_version"] = m.group(0)
    for entry in soup.select(".system-status-report__entry"):
        classes = " ".join(entry.get("class", []))
        title_node = entry.select_one(".system-status-report__status-title")
        title_classes = " ".join(title_node.get("class", [])) if title_node else ""
        severity = "error" if "--error" in classes + title_classes else \
            "warning" if "--warning" in classes + title_classes else ""
        if not severity:
            continue
        title = re.sub(r"^(Error|Warning)\s+", "", _text(title_node))
        value = _text(entry.select_one(".system-status-report__entry__value"))[:600]
        out["errors" if severity == "error" else "warnings"].append({"title": title, "detail": value})
    if not out["core_version"]:  # older admin themes: plain table
        for row in soup.select("table tr"):
            if "drupal" in _text(row).lower()[:40]:
                m = re.search(r"\b\d+\.\d+\.\d+\b", _text(row))
                if m:
                    out["core_version"] = m.group(0)
                    break
    return out


def parse_log_date(text: str) -> dt.datetime | None:
    text = text.strip()
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_dblog(html: str) -> tuple[list[dict], bool]:
    """/admin/reports/dblog -> (rows with severity warning or worse, page_has_rows).
    Drupal marks each row with a class such as dblog-error / dblog-warning."""
    soup = BeautifulSoup(html, "html.parser")
    rows, any_rows = [], False
    for tr in soup.select("table tbody tr"):
        classes = [c for c in tr.get("class", []) if c.startswith("dblog-")]
        cells = tr.find_all("td")
        if not classes or len(cells) < 4:
            continue
        any_rows = True
        severity = next((s for s in BAD_SEVERITIES if f"dblog-{s}" in classes), "")
        message = _text(cells[3])[:400]
        if not severity and DEPRECATION_RE.search(message):
            severity = "warning"
        date_text = _text(cells[2])
        row = {"severity": severity, "type": _text(cells[1]), "date": date_text,
               "message": message, "_when": parse_log_date(date_text)}
        link = cells[3].find("a")
        row["link"] = link.get("href", "") if link else ""
        rows.append(row)
    return rows, any_rows


def parse_modules(html: str) -> dict[str, dict]:
    """/admin/modules -> {machine_name: {enabled, version}}."""
    soup = BeautifulSoup(html, "html.parser")
    out: dict[str, dict] = {}
    for box in soup.select("input[name^='modules[']"):
        m = re.match(r"modules\[([^\]]+)\]\[enable\]", box.get("name", ""))
        if not m:
            continue
        row = box.find_parent("tr")
        text = _text(row) if row else ""
        v = re.search(r"Version:\s*([^\s]+)", text)
        out[m.group(1)] = {"enabled": box.has_attr("checked"), "version": v.group(1) if v else ""}
    return out


async def run_health(session: SiteSession, emit, *, expected_core: str | None = None,
                     expected_modules: dict[str, str] | None = None,
                     since: dt.datetime | None = None, max_log_pages: int = 4) -> tuple[HealthReport, list[Finding]]:
    """Needs a logged-in admin session. `expected_modules` = {machine_name: composer version}."""
    env, agent = session.env, "health"
    report = HealthReport(env=env, expected_core=expected_core or "")
    findings: list[Finding] = []
    page = session.page

    # ---- status report
    await emit.log(f"[{env}] Reading /admin/reports/status")
    status = await session.goto("/admin/reports/status")
    if status != 200:
        report.skipped_reason = f"/admin/reports/status returned HTTP {status}"
        findings.append(Finding(agent, env, "error", "health", "Status report is not reachable",
                                report.skipped_reason, "/admin/reports/status"))
        return report, findings
    parsed = parse_status_report(await page.content())
    report.checked = True
    report.core_version, report.php_version = parsed["core_version"], parsed["php_version"]
    report.status_errors, report.status_warnings = parsed["errors"], parsed["warnings"]
    report.screenshots["status"] = await session.screenshot("status-report", full_page=True)
    report.db_updates_pending = any("database update" in e["title"].lower() for e in parsed["errors"] + parsed["warnings"])
    if expected_core:
        report.core_match = versions_match(report.core_version, expected_core)
        if not report.core_match:
            findings.append(Finding(agent, env, "error", "core-version",
                                    f"Drupal core is {report.core_version or 'unknown'}, expected {expected_core}",
                                    "The running site does not match composer.lock on the deployed branch. "
                                    "The deployment may be incomplete or the branch is out of sync.",
                                    "/admin/reports/status", report.screenshots["status"]))
    for e in report.status_errors:
        findings.append(Finding(agent, env, "error", "status-report", f"Status report error: {e['title']}",
                                e["detail"], "/admin/reports/status", report.screenshots["status"]))
    for w in report.status_warnings:
        findings.append(Finding(agent, env, "warning", "status-report", f"Status report warning: {w['title']}",
                                w["detail"], "/admin/reports/status"))

    # ---- modules
    if expected_modules:
        await emit.log(f"[{env}] Checking {len(expected_modules)} updated module(s) on /admin/modules")
        if await session.goto("/admin/modules") == 200:
            installed = parse_modules(await page.content())
            for name, expected in expected_modules.items():
                found = installed.get(name)
                row = {"name": name, "expected": expected, "installed": found["version"] if found else "",
                       "enabled": bool(found and found["enabled"]), "ok": True, "note": ""}
                if found is None:
                    row["note"] = "not listed on the Extend page (may be a sub-module or library only)"
                elif found["version"] and not versions_match(found["version"], expected):
                    row["ok"] = False
                    findings.append(Finding(agent, env, "error", "module-version",
                                            f"Module {name} is {found['version']}, expected {expected}",
                                            "The module code on the server does not match composer.lock.",
                                            "/admin/modules"))
                elif not found["enabled"]:
                    row["note"] = "installed in code but not enabled"
                report.modules.append(row)
        else:
            findings.append(Finding(agent, env, "warning", "health", "Could not open /admin/modules",
                                    f"HTTP {session.last_status}", "/admin/modules"))

    # ---- recent log messages (dblog)
    since = since or (dt.datetime.now() - dt.timedelta(hours=24))
    report.log_since = since.strftime("%Y-%m-%d %H:%M")
    await emit.log(f"[{env}] Reading recent log messages since {report.log_since}")
    for page_no in range(max_log_pages):
        if await session.goto(f"/admin/reports/dblog?page={page_no}") != 200:
            if page_no == 0:
                findings.append(Finding(agent, env, "info", "health", "Recent log messages are not available",
                                        f"/admin/reports/dblog returned HTTP {session.last_status} "
                                        "(the Database Logging module may be off).", "/admin/reports/dblog"))
            break
        if page_no == 0:
            report.screenshots["dblog"] = await session.screenshot("dblog")
        rows, any_rows = parse_dblog(await page.content())
        if not any_rows:
            break
        older = False
        for r in rows:
            when = r.pop("_when")
            if when is not None and when < since:
                older = True
                continue
            if r["severity"]:
                report.log_entries.append(r)
        if older:
            break
    grouped: dict[tuple, int] = {}
    for r in report.log_entries:
        grouped[(r["severity"], r["type"], r["message"][:160])] = grouped.get((r["severity"], r["type"], r["message"][:160]), 0) + 1
    for (sev, typ, msg), count in list(grouped.items())[:40]:
        findings.append(Finding(agent, env, "warning" if sev == "warning" else "error", "dblog",
                                f"Log {sev} ({typ})" + (f" ×{count}" if count > 1 else ""), msg,
                                "/admin/reports/dblog", report.screenshots.get("dblog", "")))
    return report, findings
