"""HTTP response headers and network requests, compared with the commits and between Dev and Live."""
from __future__ import annotations

import asyncio
import html
import re
import time
from urllib.parse import urlsplit

import yaml

from .. import dsl
from ..browser import BEACON
from ..executor import CaseResult, StepFailed, StepResult, check_header
from ..git_mirror import GitMirror
from .base import AgentContext, AgentResult, case_findings, record_case
from .changes_agent import HEADER_CONFIG

SECURITY = {  # header (with accepted alternative) -> what it does, for people who do not know it
    "strict-transport-security": "tells browsers to always use https",
    "content-security-policy|content-security-policy-report-only": "limits where scripts and files may come from",
    "x-content-type-options": "stops browsers from guessing file types",
    "x-frame-options|content-security-policy": "stops other sites from showing this site in a frame",
    "referrer-policy": "limits which address is passed to other sites",
    "permissions-policy": "switches off browser features the site does not need",
}
HIDDEN = {"x-generator": "tells attackers that this is Drupal", "x-powered-by": "tells attackers the PHP version"}
COMPARED = ["strict-transport-security", "content-security-policy", "content-security-policy-report-only", "x-content-type-options",
            "x-frame-options", "referrer-policy", "permissions-policy", "x-generator", "x-powered-by", "x-xss-protection",
            "x-drupal-cache", "x-drupal-dynamic-cache", "cache-control", "content-type", "server"]


def page_matches(patterns: str, path: str) -> bool:
    """Drupal's 'pages' setting: one pattern per line, * is a wildcard, <front> is the home page."""
    for p in patterns.splitlines():
        p = p.strip().replace("<front>", "/")
        if p and re.fullmatch(re.escape(p).replace(r"\*", ".*"), path):
            return True
    return False


def header_rules(files: dict[str, str]) -> list[dict]:
    """Drupal header configuration -> [{name, label, value | None (= must not be sent), pages, negate, file}]."""
    rules = []
    for file, text in files.items():
        data = yaml.safe_load(text) if text.strip() else None
        if not isinstance(data, dict):
            continue
        if "remove_http_headers" in file:
            rules += [{"name": h, "label": h, "value": None, "pages": "", "negate": False, "file": file}
                      for h in data.get("headers_to_remove") or []]
        elif data.get("status") and data.get("name"):
            vis = (data.get("visibility") or {}).get("request_path") or {}
            rules.append({"name": data["name"], "label": data.get("label") or data["name"], "value": str(data.get("value") or ""),
                          "pages": vis.get("pages", ""), "negate": bool(vis.get("negate")), "file": file})
    return rules


def pages_for(rule: dict, pages: list[str]) -> list[str]:
    if not rule["pages"]:
        return pages
    if rule["negate"]:
        return [p for p in pages if not page_matches(rule["pages"], p)]
    named = [p.strip() for p in rule["pages"].splitlines() if p.strip().startswith("/") and "*" not in p]
    return [p for p in pages if page_matches(rule["pages"], p)] or sorted(named, key=lambda p: p.startswith("/node/"))[:1]


async def _load(session, path: str) -> dict:
    """Open a page and note its headers and every request it makes (the browser's Network tab)."""
    page = session.page
    requests, bad = [], []
    base = urlsplit(session.base_url).hostname

    def on_response(resp):
        requests.append(resp.url)
        if resp.status >= 400 and "challenges.cloudflare.com" not in resp.url:  # Turnstile probes with a 401 by design
            bad.append({"url": resp.url[:300], "problem": f"HTTP {resp.status}", "own": urlsplit(resp.url).hostname == base})

    def on_failed(req):
        why = req.failure or ""
        if "ERR_ABORTED" not in why and "BLOCKED_BY_CLIENT" not in why.upper() and not BEACON.match(req.url):
            bad.append({"url": req.url[:300], "problem": why, "own": urlsplit(req.url).hostname == base})

    page.on("response", on_response)
    page.on("requestfailed", on_failed)
    started, status, headers, error = time.monotonic(), None, {}, ""
    try:
        for _ in range(2):  # a second try for a slow moment of the server
            requests.clear(), bad.clear()
            try:
                status, error = await session.goto(path), ""
                headers = dict(session.last_headers)
                await session.settle(ms=8000)
                break
            except Exception as exc:
                error = str(exc)
        if status is not None and status == session.site.expected_status.get(path):      # members-only page: this answer is right
            bad[:] = [b for b in bad if urlsplit(b["url"]).path != path]
    finally:
        page.remove_listener("response", on_response)
        page.remove_listener("requestfailed", on_failed)
    return {"status": status, "headers": headers, "requests": len(requests), "bad": list(bad), "error": error,
            "seconds": round(time.monotonic() - started, 1), "screenshot": await session.screenshot(f"network-{path}")}


def _compare(loads: dict[str, dict], rules: dict) -> list[dict]:
    rows = []
    for name in COMPARED + sorted({x["name"].lower() for x in rules.values()} - set(COMPARED)):
        values = {e: x["headers"].get(name) for e, x in loads.items()}
        if not any(values.values()) and name not in SECURITY:
            continue
        result, text = "ok", "Same" if len(loads) > 1 else "Sent"
        if name in HIDDEN and any(values.values()):
            result, text = "exposed", "Should not be sent"
        elif not any(values.values()):
            result, text = "missing", "Missing"
        elif len({" ".join((v or "").split()).lower() if name == "content-type" else " ".join((v or "").split()) for v in values.values()}) > 1:
            result, text = "different", "Different"
        rows.append({"name": name, **values, "result": result, "text": text})
    return rows


def _judge(case: dsl.TestCase, env: str, loaded: dict[str, dict], evidence: dict[str, str]) -> CaseResult:
    """Runs the header steps of a case against the pages that were already opened."""
    r = CaseResult(id=case.id, title=case.title, kind=case.kind, env=env, agent="http", source="rules",
                   expected=case.expected, severity=case.severity, commit=case.commit,
                   replay={"case": case.model_dump(mode="json"), "admin": False})
    path, headers, failed_on = "/", {}, ""
    for step in case.steps:
        sr = StepResult(step.action, "passed", text=dsl.describe(step))
        if isinstance(step, dsl.Navigate):
            path, headers = step.path, loaded[step.path]["headers"]
            if loaded[path]["error"]:
                sr.status, sr.detail = "failed", loaded[path]["error"]
            else:
                sr.detail = f"HTTP {loaded[path]['status']}"
        elif not loaded[path]["error"]:
            try:
                sr.detail = check_header(headers, step)
            except StepFailed as exc:
                sr.status, sr.detail = "failed", str(exc)
        else:
            sr.status = "skipped"
        if sr.status == "failed" and not failed_on:
            failed_on, r.status, r.reason = path, "failed", f"{sr.detail} (page {path})"
        r.steps.append(sr)
    r.url = failed_on or path
    r.screenshot = evidence[r.url]
    r.seconds = loaded[r.url]["seconds"]
    return r


def _evidence_html(site: str, path: str, rows: list[dict], envs: list[str]) -> str:
    color = {"ok": "#15803d", "different": "#b45309", "missing": "#b91c1c", "exposed": "#b91c1c"}
    cell = lambda v: html.escape(v) if v else "<i style='color:#94a3b8'>not sent</i>"
    body = "".join(
        f"<tr style='background:{'#fff' if r['result'] == 'ok' else '#fef2f2'}'><td><b>{html.escape(r['name'])}</b></td>"
        + "".join(f"<td>{cell(r.get(e))}</td>" for e in envs)
        + f"<td style='color:{color[r['result']]};font-weight:700'>{r['text']}</td></tr>" for r in rows)
    return f"""<meta charset=utf-8><style>body{{font:14px system-ui,sans-serif;margin:20px;color:#1e293b}}table{{border-collapse:collapse;width:100%;table-layout:fixed}}
td,th{{border:1px solid #cbd5e1;padding:7px 9px;text-align:left;vertical-align:top;word-wrap:break-word}}th{{background:#e2e8f0}}</style>
<h2 style="margin:0 0 4px">Response headers · {html.escape(site)} · {html.escape(path)}</h2><p style="margin:0 0 12px;color:#64748b">Read by the QA platform from the real server answers</p>
<table><tr><th style="width:21%">Header</th>{''.join(f'<th>{e.upper()}</th>' for e in envs)}<th style="width:15%">Result</th></tr>{body}</table>"""


async def http_agent(ctx: AgentContext) -> AgentResult:
    res = AgentResult(agent="http", extra={"headers": [], "covered_files": []})
    site, r = ctx.site, ctx.site.routes
    pages = list(dict.fromkeys(ctx.paths or [p for p in ["/", r.catalog, *r.forms] if p]))[:3]

    # What the commits say the headers must be, per environment (= per deployed branch).
    files = [f["path"] for f in ctx.changes.files if HEADER_CONFIG.search(f["path"])] if ctx.changes else []
    rules: dict[str, list[dict]] = {}
    mirror = GitMirror(site)
    for env in ctx.envs:
        rules[env] = header_rules({f: await mirror.read(env, f) for f in files})
    all_rules = {(x["file"], x["name"]): x for env in reversed(ctx.envs) for x in rules[env]}
    commit_of = {f: c["hash"] for c in (ctx.changes.commits if ctx.changes else []) for f in c.get("files", [])}
    for rule in all_rules.values():
        for p in pages_for(rule, pages)[:1]:
            if p not in pages:
                pages.append(p)

    def cases(env: str) -> list[dsl.TestCase]:
        out, named = [], set()
        for key, rule in all_rules.items():
            mine = next((x for x in rules[env] if (x["file"], x["name"]) == key), None)
            named.add(rule["name"].lower())
            targets = pages_for(mine or rule, pages)
            if not targets:
                continue
            steps = []
            for p in targets:
                steps += [dsl.Navigate(action="navigate", path=p),
                          dsl.AssertHeader(action="assert_header", name=rule["name"], present=rule["value"] is not None,
                                           equals=(mine or rule)["value"])]
            if rule["value"] is None:
                title, expected = f"{rule['name']} is no longer sent", f"The server does not send {rule['name']}: the commit removes it."
            else:
                title, expected = f"{rule['label']} is sent with the value from the commit", f"{rule['name']}: {rule['value'][:200]}"
            case = dsl.TestCase(id="tmp", title=title, kind="negative" if rule["value"] is None else "positive", steps=steps[:30],
                                expected=expected, commit=commit_of.get(rule["file"], ""))
            case_missing[(env, title)] = mine is None
            out.append(case)
        for name, why in SECURITY.items():
            if named & set(name.split("|")):
                continue
            label = name.split("|")[0]
            out.append(dsl.TestCase(id="tmp", title=f"Security header {label} is sent", kind="positive", severity="warning",
                                    expected=f"Every page sends {label}. It {why}.",
                                    steps=[s for p in pages for s in (dsl.Navigate(action="navigate", path=p),
                                                                      dsl.AssertHeader(action="assert_header", name=name))]))
        for name, why in HIDDEN.items():
            if name in named:
                continue
            out.append(dsl.TestCase(id="tmp", title=f"{name} is not sent", kind="negative", severity="warning",
                                    expected=f"The server does not send {name}. It {why}.",
                                    steps=[s for p in pages for s in (dsl.Navigate(action="navigate", path=p),
                                                                      dsl.AssertHeader(action="assert_header", name=name, present=False))]))
        return out

    case_missing: dict[tuple, bool] = {}
    sessions = {env: await ctx.bm.session(site, env, label="http") for env in ctx.envs}
    try:
        # Every page is opened once per environment; all header tests read from that one answer.
        async def load_all(env: str) -> dict[str, dict]:
            await ctx.emit.log(f"[{env}] Reading the response headers of {', '.join(pages)}")
            return {p: await _load(sessions[env], p) for p in pages}

        loaded = dict(zip(ctx.envs, await asyncio.gather(*(load_all(e) for e in ctx.envs))))
        evidence: dict[str, str] = {}
        tables: dict[str, list[dict]] = {}
        for path in pages:
            tables[path] = _compare({e: loaded[e][path] for e in ctx.envs}, all_rules)
            evidence[path] = await _evidence(ctx, sessions[ctx.envs[0]], path, tables[path])
        for env in ctx.envs:
            for i, case in enumerate(cases(env), 1):
                case.id = f"http-{env}-{i}"
                result = _judge(case, env, loaded[env], evidence)
                if case_missing.get((env, case.title)):
                    result.status, result.reason, result.steps = "skipped", f"This change is not on the {env} branch yet.", []
                await record_case(ctx.emit, result)
                res.cases.append(result)

        for path in pages:  # the network tab of each page, Dev next to Live
            loads, rows, shot = {e: loaded[e][path] for e in ctx.envs}, tables[path], evidence[path]
            res.extra["headers"].append({"path": path, "rows": rows, "screenshot": shot,
                                         "loads": {e: {k: v for k, v in x.items() if k not in ("headers", "error", "screenshot")} for e, x in loads.items()}})
            for env, load in loads.items():
                if load["error"]:
                    continue  # already reported by the header tests
                own = [b for b in load["bad"] if b["own"]]
                other = [b for b in load["bad"] if not b["own"]]
                first = (own or other or [{"url": "", "problem": ""}])[0]
                res.cases.append(CaseResult(
                    id=f"net-{env}-{len(res.cases)}", title=f"All files of {path} load (network tab)", kind="positive", env=env, agent="http",
                    source="rules", severity="error" if own else "warning", status="failed" if load["bad"] else "passed", url=path,
                    reason=f"{len(load['bad'])} of {load['requests']} requests failed, for example {first['url']} ({first['problem']})" if load["bad"] else "",
                    expected="Every request the page makes gets a good answer.", seconds=load["seconds"],
                    screenshot=load["screenshot"],
                    steps=[StepResult("network", "failed" if load["bad"] else "passed", f"{load['requests']} requests, {len(load['bad'])} failed",
                                      text=f"Open {path} and watch every request")]
                    + [StepResult("network", "failed", b["problem"], text=b["url"]) for b in (own + other)[:10]]))
                await record_case(ctx.emit, res.cases[-1])
            if len(ctx.envs) == 2 and not any(x["error"] for x in loads.values()):
                diff = [x for x in rows if x["result"] == "different" and x["name"] != "cache-control"]
                res.cases.append(CaseResult(
                    id=f"same-{len(res.cases)}", title=f"Headers of {path} are the same on Dev and Live", kind="positive", env="dev", agent="http",
                    source="rules", severity="warning", status="failed" if diff else "passed", url=path, screenshot=shot,
                    reason="Different: " + ", ".join(x["name"] for x in diff) if diff else "", expected="Dev and Live send the same headers.",
                    steps=[StepResult("compare_header", "failed" if x in diff else "passed", x["text"], text=f"Compare {x['name']}") for x in rows]))
                await record_case(ctx.emit, res.cases[-1])
    finally:
        for s in sessions.values():
            await s.close()
    res.extra["covered_files"] = files
    res.findings = case_findings(res.cases)
    res.summary = f"{len(res.cases)} test(s) on {len(pages)} page(s)"
    return res


async def _evidence(ctx: AgentContext, session, path: str, rows: list[dict]) -> str:
    page = await session.browser.new_page(viewport={"width": 1200, "height": 600})
    try:
        await page.set_content(_evidence_html(ctx.site.name, path, rows, ctx.envs))
        return await session.screenshot(f"headers-{path}", page=page, full_page=True)
    finally:
        await page.close()
