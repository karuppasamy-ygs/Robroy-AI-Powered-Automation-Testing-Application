"""Turns the raw results of a run into what a tester reads: plain titles, one entry per problem
(not one per page and environment), Dev next to Live, and a clear list of what was not tested."""
from __future__ import annotations

import datetime as dt
import re

from . import explain
from .db import run_label
from .agents.base import AGENT_NAMES, AGENT_TITLES, case_fingerprint
from .priority import CATEGORIES, classify
from .sweep import _severity

AREA_TEXT = {
    "custom": "Exactly what you described, for example a new page",
    "repdata": "Does the website show the sales reps from the client's sheet?",
    "changes": "The newest changes the developers made",
    "http": "Are the safety settings in place, and does every part of the page load?",
    "health": "Does the website system report problems, and is it up to date?",
    "routing": "Does every page open, and are the admin pages closed for visitors?",
    "catalog": "Do the product list, filters, search and PDF datasheets work?",
    "features": "Can visitors find their rep, download documents and unlock videos?",
    "rewards": "Can staff send a gift, and can the customer claim it once with the private link?",
    "forms": "Do the forms accept good data and refuse bad data?",
    "content": "Can an editor create, change and delete a page?",
    "visual": "Does the site look right on desktop, tablet and mobile?",
}
ORDER = {"error": 0, "warning": 1, "info": 2}
NOT_TESTED = ("skipped", "guardrail")
REP_DIFF = {  # test -> which rows of the red, green and yellow table belong to it
    "Every place shows the rep from the sheet": "places:modified",
    "Every place in the sheet has a rep on the website": "places:added",
    "The website has no places that are missing in the sheet": "places:removed",
    "Every zip code search finds a rep": "zips:added",
    "Every zip code search shows the rep from the sheet": "zips:modified",
    "Names, phone numbers and addresses match the sheet": "reps:modified",
    "No old rep is shown": "reps:removed",
}
WRONG_ADDRESS = "Unknown product URL returns 404"  # title of the fixed test; the AI often writes the same test again
BANNER_LINKS_RE = re.compile(r"Leading the Way|Growth Initiative", re.I)  # only the shared Robroy top banner has these links


def _clean(text: str, rep: dict) -> str:
    for url in (rep["site"].get("dev_url"), rep["site"].get("live_url")):
        if url:
            text = text.replace(url.rstrip("/"), "")
    return text


def _explained(f: dict, rep: dict) -> list[tuple[dict, list[str]]]:
    """One finding as [(explanation, pages)]. A page with several files that do not load gives one entry per file."""
    title, detail, pages = f["title"], f["detail"], [f["url"]] if f["url"] else []
    if f["agent"] == "repdata":
        return [(explain.rep_problem(f["category"], title, detail), pages)]
    if f["category"] == "routing":
        m = re.match(r"(?P<p>/\S*) \((?P<r>\w+)\): (?P<x>.*)", title, re.S)
        raw = m["x"] if m else re.sub(r" — on \d+ pages \(\w+\)$", "", title)
        if detail.startswith("Pages: "):
            pages = detail[7:].split(", ")
        return [(explain.page_problem(raw), pages)]
    if f["category"] == "test-case":
        title = re.sub(r"^(?:(?:Positive|Negative) test failed|Test inconclusive): ", "", title)
        if m := re.match(r"All files of (\S+) load", title):
            load = next((h["loads"].get(f["env"], {}) for h in rep.get("headers") or [] if h["path"] == m[1]), {})
            bad = [f"Failed request: {b['url']} ({b['problem']})" for b in load.get("bad", []) if "challenges.cloudflare.com" not in b["url"]]
            if not bad and (one := re.search(r"for example (\S+) \((.*)\)", detail)):
                bad = [f"Failed request: {one[1]} ({one[2]})"]
            return [(explain.page_problem(b), [m[1]]) for b in bad]
        # the same problem found by several tests gets the same words, so it becomes one entry
        if pages and re.match(r"HTTP status is (?:404|410), expected (?:below|2\d\d)", detail):
            x = explain.page_problem("HTTP 404")
            if m := re.search(r"The same address opens on (Dev|Live)", detail):
                x["what"] = f"The page opens on {m[1]}, but here the server answers “not found” (404)."
            elif not any(r["path"] == pages[0] for roles in rep["sweep"].values() for rows in roles.values() for r in rows):
                x["what"] = "The server answers “not found” (404) for this address."
            return [(x, pages)]
        if re.search(r"(?:^|Original: )HTTP status is 200, expected 404", detail) and re.search(r"product", f"{title} {f.get('expected', '')}", re.I):
            return [(explain.test_problem(WRONG_ADDRESS, detail, None), pages)]
        if f["agent"] != "http" and (m := re.match(r"([\w-]+-[\w-]+) is missing", detail)):  # the header check found the same
            twin = next((o["title"] for o in rep["findings"] if o["agent"] == "http" and o["env"] == f["env"] and o["detail"].startswith(m[0]) and " is sent" in o["title"]), "")
            if twin:
                return [(explain.test_problem(twin.split(" test failed: ", 1)[-1], detail, None), pages)]
        case = next((c for c in rep["cases"] if c["title"] == title and c["env"] == f["env"]), None)
        return [(explain.test_problem(title, detail, case), pages)]
    if f["category"] in ("visual-diff", "style-dom-diff") and pages:
        return [({"title": f"{pages[0]} looks different on Dev and Live", "what": title.removeprefix(pages[0]).strip(" :") + (f" ({detail})" if f["category"] == "style-dom-diff" else ""),
                  "why": "This is normal after a planned design change. If nothing was planned, it is a mistake.",
                  "check": "Use the slider under “Dev and Live screenshots”.", "hint": "", "known": True, "join": True}, pages)]
    if f["category"] == "vision" and BANNER_LINKS_RE.search(detail) and re.search(r"missing|removed|not (?:shown|visible|present|render)|failed to|absent", detail, re.I) \
            and any("robroy_banner" in o["title"] + o["detail"] and "BLOCKED" in o["title"] + o["detail"] and o["env"] == f["env"] for o in rep["findings"]):
        return [(explain.page_problem("robroy_banner"), pages)]
    known = explain.health_problem(f["category"], title, detail) or (explain.layout_problem(title) if f["agent"] == "visual" else None)
    return [(known or {"title": title, "what": detail, "why": "", "check": "", "hint": "", "known": False}, pages)]


def _key(f: dict, x: dict, rep: dict) -> str:
    """The name of a problem that stays the same from run to run: no counts, no wording of the AI model."""
    if f["agent"] == "repdata":
        return f"repdata {f['category']}"
    title = _clean(x["title"], rep) + (f" {f['url']}" if "{pages}" in x["title"] else "")
    if not x["known"]:
        title = f"{f['agent']} " + (case_fingerprint(re.sub(r"^(?:(?:Positive|Negative) test failed|Test inconclusive): ", "", x["title"])) if f["category"] == "test-case" else title)
    return re.sub(r"(?<!HTTP )(?<!Error )\b\d+ (?=[a-z])", "# ", title)


_VP_SIZES = {"desktop": "Desktop (1440×900)", "tablet": "Tablet (768×1024)", "mobile": "Mobile (390×844)"}
_RAW_SEL_RE = re.compile(r"\s*in\s+(?:#|\.|tbody|input|select|textarea|button|label|a\[)[^\n]+$|\s*>>\s*visible=true", re.I)


def _clean_step_text(text: str) -> str:
    """Turn dense selector-heavy step text into crisp plain English."""
    t = (text or "").strip()
    t = t.replace(">> visible=true", "").strip()
    if t.startswith("Check that ") and ("#" in t or "." in t or "[" in t) and " is visible" in t:
        return "Check that the expected element is visible on the page"
    t = re.sub(r"(#[\w-]+(?:\s*>\s*[\w:-]+(?:\([^)]*\))?)+)", "the dropdown", t)
    t = re.sub(r"tbody\s+tr\.[\w-]+\s+a:has-text\(\"([^\"]+)\"\)", r'the product link "\1"', t)
    t = re.sub(r"label\.[\w-]+:has-text\(\"([^\"]+)\"\)", r'the "\1" filter', t)
    t = re.sub(r"a\.[\w-]+:has-text\(\"([^\"]+)\"\)", r'"\1"', t)
    t = re.sub(r"input\[[^\]]*value=\"([^\"]+)\"[^\]]*\]", r'the "\1" button', t)
    t = re.sub(r"in #[a-z0-9_-]+", "", t, flags=re.I)
    return " ".join(t.split()).strip(" .")


def _viewport_from_finding(f: dict) -> str:
    m = re.search(r"\[(desktop|tablet|mobile)\]", f"{f.get('title', '')} {f.get('detail', '')}", re.I)
    if m:
        return _VP_SIZES[m[1].lower()]
    return ""


def _case_steps_for(rep: dict, f: dict) -> list[str]:
    if f.get("category") != "test-case":
        return []
    raw = re.sub(r"^(?:(?:Positive|Negative) test failed|Test inconclusive): ", "", f.get("title", ""))
    case = next((c for c in (rep.get("cases") or []) if c.get("title") == raw and c.get("env") == f.get("env")), None)
    if not case:
        return []
    out = []
    for s in case.get("steps") or []:
        if s.get("action") in ("wait_for", "capture_screenshot", "assert_no_console_errors"):
            continue
        if s.get("action") == "assert_text" and (s.get("note") or "") == "No Drupal error page":
            continue
        t = _clean_step_text(s.get("text") or s.get("action") or "")
        if t and t not in out:
            out.append(t)
    return out[:10]


def _issues(rep: dict) -> list[dict]:
    grouped: dict[tuple, dict] = {}
    for f in rep["findings"]:
        if f["category"] in NOT_TESTED or (f["severity"] == "info" and f["title"].startswith("Test skipped")):
            continue
        test = re.sub(r"^(?:Positive|Negative) test failed: ", "", f["title"])
        source = next((c["source"] for c in rep["cases"] if f["category"] == "test-case" and c["title"] == test and c["env"] == f["env"]), "")
        vp_label = _viewport_from_finding(f)
        for x, pages in _explained(f, rep):
            category, severity = classify(f, source)
            if f["category"] == "dblog" and x["title"].startswith("Somebody"):
                severity, x["join"] = "info", True
            elif x["title"].startswith("Dev could not copy"):
                severity = min(severity, "warning", key=lambda v: -ORDER[v])  # a Dev-only helper, never a fault of the public site
            # Deduplicate identical/overlapping AI vision findings on the same page + viewport screenshot
            # (keep known explanations like the blocked shared banner keyed by title so they merge with routing findings).
            if f["category"] == "vision" and not x["known"] and pages and vp_label:
                key = f"vision {pages[0]} {vp_label}"
                x["join"] = True
            else:
                # the same problem found by two areas (page sweep and network check) is one entry
                key = (x["title"] if x["known"] else f"{f['agent']} {_clean(x['title'], rep)}") + (f["url"] if "{pages}" in x["title"] else "")
            g = grouped.get(key)
            if g is None:
                g = grouped[key] = {"severity": severity, "agent": f["agent"], "area": AGENT_TITLES.get(f["agent"], f["agent"]),
                                    "category": category, "title": x["title"], "what": x["what"], "why": x["why"], "check": x["check"], "hint": x["hint"], "known": x["known"],
                                    "expected": f.get("expected", "") if not x["known"] else "", "pages": [], "envs": [],
                                    "key": _key(f, x, rep), "agents": [], "sources": [], "ai_tests": [], "shots": {}, "diff": "", "test": f["category"] == "test-case",
                                    "steps": _case_steps_for(rep, f), "viewport": vp_label}
            elif x.get("join") and x["what"] not in g["what"] and len(g["what"]) < 420:
                g["what"] += "; " + x["what"]
            if vp_label and not g.get("viewport"):
                g["viewport"] = vp_label
            if not g.get("steps"):
                g["steps"] = _case_steps_for(rep, f)
            if ORDER[severity] < ORDER[g["severity"]]:
                g["severity"], g["category"] = severity, category
            raw = re.sub(r"^(?:(?:Positive|Negative) test failed|Test inconclusive): ", "", f["title"]) if f["category"] == "test-case" else ""
            if f["agent"] not in g["agents"]:
                g["agents"].append(f["agent"])
            if [f["agent"], raw] not in g["sources"]:
                g["sources"].append([f["agent"], raw])
            if raw and raw not in g["ai_tests"] and any(c["source"] == "ai" and c["title"] == raw and c["env"] == f["env"] for c in rep["cases"]):
                g["ai_tests"].append(raw)
            if f["category"] == "vision" and f["title"] not in g["ai_tests"]:
                g["ai_tests"].append(f["title"])
            for e in f["env"].split(","):
                if e and e not in g["envs"]:
                    g["envs"].append(e)
                if f["screenshot"].rsplit("/", 1)[-1].startswith("diff-"):
                    g["diff"] = g["diff"] or f["screenshot"]
                elif f["screenshot"]:
                    g["shots"].setdefault(e, f["screenshot"])
            if f.get("other_screenshot"):
                g.setdefault("_other", {})["live" if f["env"] == "dev" else "dev"] = f["other_screenshot"]
            g["pages"] += [p for p in pages if p and p not in g["pages"]]
    out = []
    both = len(rep["envs"]) == 2
    for g in grouped.values():
        for e, shot in g.pop("_other", {}).items():
            g["shots"].setdefault(e, shot)
        shown = ", ".join(g["pages"][:3]) + (f" and {len(g['pages']) - 3} more" if len(g["pages"]) > 3 else "")
        g["title"] = _clean(g["title"].replace("{pages}", shown), rep)
        g["what"] = _clean(g["what"], rep) if g["what"] != g["title"] else ""
        g["envs"].sort()
        # admin-only checks run where a login exists, so "only on Dev" would be a wrong promise for them
        compared = both and g["agent"] not in ("health", "content") and not any(p.startswith("/admin") for p in g["pages"])
        g["where"] = "Dev and Live" if len(g["envs"]) == 2 else ("Only on " if compared else "On ") + (g["envs"][0].capitalize() if g["envs"] else "the site")
        g["category_title"] = CATEGORIES[g["category"]]
        g["new"] = compared and g["envs"] == ["dev"] and g["severity"] != "info"
        out.append(g)
    # high priority first, then category by category; what visitors of the public site notice comes first
    order = list(CATEGORIES)
    out.sort(key=lambda g: (g["severity"] != "error", order.index(g["category"]), ORDER[g["severity"]], "live" not in g["envs"], not g["new"], AGENT_NAMES.index(g["agent"]) if g["agent"] in AGENT_NAMES else 99))
    return out


def _tests(rep: dict) -> list[dict]:
    rows: dict[tuple, dict] = {}
    for c in rep["cases"]:
        row = rows.setdefault((c["agent"], c["title"]), {
            "title": c["title"], "kind": c["kind"], "agent": c["agent"], "area": AGENT_TITLES.get(c["agent"], c["agent"]),
            "expected": c.get("expected", ""), "diff": REP_DIFF.get(c["title"], "") if c["agent"] == "repdata" else "", "commit": c.get("commit", ""), "source": c["source"], "results": {}})
        raw_status = c["status"]
        if raw_status == "inconclusive":
            raw_status = "passed" if (c.get("reason") or "").startswith("Test needs review") else "failed"
        row["results"][c["env"]] = {
            "status": "warning" if raw_status == "failed" and c.get("severity") == "warning" else raw_status,
            "reason": explain.reason(c["reason"]), "seconds": c.get("seconds", 0), "screenshot": c["screenshot"],
            "steps": [{"text": s.get("text") or s["action"], "status": s["status"], "detail": s["detail"], "screenshot": s["screenshot"]} for s in c["steps"]]}
    rank = {"failed": 0, "warning": 1, "inconclusive": 2, "blocked": 3, "skipped": 3, "passed": 4}
    return sorted(rows.values(), key=lambda r: (min(rank.get(x["status"], 3) for x in r["results"].values()),
                                                AGENT_NAMES.index(r["agent"]) if r["agent"] in AGENT_NAMES else 99))


def _areas(rep: dict, issues: list[dict]) -> list[dict]:
    out = []
    for a in rep["agents"]:
        name = a["agent"]
        n = {"passed": 0, "failed": 0, "warning": 0, "not_tested": 0}
        for c in rep["cases"]:
            if c["agent"] == name:
                key = {"passed": "passed", "failed": "warning" if c.get("severity") == "warning" else "failed", "inconclusive": "warning"}.get(c["status"], "not_tested")
                n[key] += 1
        unit = "tests"
        if name == "routing":
            unit = "pages"
            for roles in rep["sweep"].values():
                for r in (r for rows in roles.values() for r in rows):
                    own = [p for p in r["problems"] if "robroy_banner" not in p and "Framing 'https://robroy.com" not in p]  # one shared banner, not a fault of each page
                    n["passed" if r["ok"] or not own else "failed" if _severity(own) == "error" else "warning"] += 1
        elif name == "visual":
            unit = "screens"
            for v in rep["visual"]:
                caps = [c for c in (v["dev"], v["live"]) if c]
                n["not_tested" if all(c["error"] for c in caps) else "warning" if v["new_on_dev"] or any(c["issues"] for c in caps) else "passed"] += 1
        elif name == "health":
            unit = "checks"
            for h in rep["health"].values():
                if not h.get("checked"):
                    n["not_tested"] += 1
                    continue
                n["failed"] += (h.get("core_match") is False) + bool(h["status_errors"]) + any(not m["ok"] for m in h["modules"])
                n["warning"] += bool(h["status_warnings"]) + bool(h["log_entries"])
                n["passed"] += 5 - (h.get("core_match") is False) - bool(h["status_errors"]) - bool(h["status_warnings"]) - bool(h["log_entries"]) - any(not m["ok"] for m in h["modules"])
        done = n["passed"] + n["failed"] + n["warning"]
        mine = [i for i in issues if i["agent"] == name]
        status = "error" if a["status"] == "error" or n["failed"] or any(i["severity"] == "error" for i in mine) else "not_tested" if not done \
            else "warning" if n["warning"] or any(i["severity"] == "warning" for i in mine) else "passed"
        out.append({"agent": name, "title": AGENT_TITLES.get(name, a["title"]), "text": AREA_TEXT.get(name, ""), "unit": unit, "status": status,
                    "done": done, "seconds": a["seconds"], "summary": a["summary"], **n})
    return sorted(out, key=lambda a: AGENT_NAMES.index(a["agent"]) if a["agent"] in AGENT_NAMES else 99)


def _not_tested(rep: dict) -> list[dict]:
    out: dict[str, dict] = {}

    def add(title, why, env):
        item = out.setdefault(title, {"title": title, "why": why, "envs": []})
        item["envs"] += [e for e in env.split(",") if e and e not in item["envs"]]

    for f in rep["findings"]:
        if f["category"] in NOT_TESTED or f["title"].startswith("Test skipped"):
            title = re.sub(r"^(Test skipped|Blocked by safety rules): ", "", f["title"])
            if f.get("env") == "live" and "admin pages" in title.lower():
                continue
            add(re.sub(r" on (dev|live)$", "", title), explain.reason(f["detail"]), f["env"])
    for a in rep["agents"]:
        if a["status"] == "skipped" and not any(f["agent"] == a["agent"] for f in rep["findings"]):
            add(AGENT_TITLES.get(a["agent"], a["title"]), a["summary"], "")
    return list(out.values())


def duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    s = int(round(seconds))
    return f"{s} sec" if s < 60 else f"{s // 60} min {s % 60} sec" if s < 3600 else f"{s // 3600} h {s % 3600 // 60} min"


def _artifacts(rep: dict) -> list[dict]:
    """All files downloaded or generated during test cases (e.g. verified PDFs)."""
    out: list[dict] = []
    for c in rep.get("cases") or []:
        for s in c.get("steps") or []:
            art = s.get("artifact")
            if not isinstance(art, dict) or not art.get("rel_path"):
                continue
            size_bytes = int(art.get("size_bytes") or 0)
            size_text = f"{max(1, size_bytes // 1024)} KB" if size_bytes else "0 KB"
            out.append({
                "filename": art.get("filename") or "file",
                "rel_path": art["rel_path"],
                "size_bytes": size_bytes,
                "size_text": size_text,
                "is_pdf": bool(art.get("is_pdf")),
                "label": art.get("label") or ("PDF download" if art.get("is_pdf") else "Downloaded file"),
                "env": c.get("env", ""),
                "case_title": c.get("title", ""),
                "status": s.get("status", "passed"),
            })
    return out


def _flow_summary(rep: dict) -> list[dict]:
    """Plain-English summary of what was tested, inputs used, and outputs produced (always shown in Client view)."""
    rows: list[dict] = []
    seen_load_pages: set[tuple[str, str]] = set()
    # First mark pages that already have a more specific passing/failing functional check
    for c in rep.get("cases") or []:
        t = (c.get("title") or "").lower()
        u = c.get("url") or ""
        if u and not re.match(r"^page /\S* loads without errors$", t):
            seen_load_pages.add((c.get("env", ""), u))
    seen_keys: set[tuple[str, str]] = set()
    for c in rep.get("cases") or []:
        title = (c.get("title") or "").strip()
        env = c.get("env", "")
        low = title.lower()
        # Skip redundant generic "Page /x loads without errors" when deeper checks already tested /x
        if (m := re.match(r"^page (/\S*) loads without errors$", low)) and (env, m[1]) in seen_load_pages and c.get("status") == "passed":
            continue
        norm_key = (env, re.sub(r"[^a-z0-9]+", " ", low).strip())
        if norm_key in seen_keys and c.get("status") == "passed":
            continue
        seen_keys.add(norm_key)
        steps = c.get("steps") or []
        step_list = list(dict.fromkeys(
            _clean_step_text(s.get("text") or s.get("action") or "")
            for s in steps
            if s.get("action") not in ("wait_for", "capture_screenshot", "assert_no_console_errors")
            and not (s.get("action") == "assert_text" and (s.get("note") or "") == "No Drupal error page")
        ))
        step_list = [x for x in step_list if x]
        what = ""
        for p in step_list:
            nxt = f"{what} → {p}" if what else p
            if len(nxt) > 360 and what:
                what += " → …"
                break
            what = nxt
        inputs = []
        arts = []
        for s in steps:
            d = (s.get("detail") or "").strip()
            if s.get("status") == "passed" and s.get("action") == "click_random" and d:
                inputs.append(d)
            elif s.get("status") == "passed" and s.get("action") == "fill" and d.startswith("typed "):
                inputs.append(d)
            elif s.get("status") == "passed" and s.get("action") == "remember_number" and d:
                inputs.append(d)
            if isinstance(s.get("artifact"), dict) and s["artifact"].get("filename"):
                a = s["artifact"]
                kb = max(1, int(a.get("size_bytes") or 0) // 1024)
                arts.append(f"{a.get('label') or 'File'}: {a['filename']} ({'valid PDF, ' if a.get('is_pdf') else ''}{kb} KB)")
        status = "warning" if c.get("status") == "failed" and c.get("severity") == "warning" else c.get("status", "passed")
        if status == "inconclusive":
            status = "passed" if (c.get("reason") or "").startswith("Test needs review") else "failed"
        shot = next((s.get("screenshot") for s in reversed(steps) if s.get("screenshot")), c.get("screenshot") or "")
        dev_only_note = ""
        cid = c.get("id") or ""
        if env == "dev" and "live" in (rep.get("envs") or []) and (
            cid.startswith("catpdf-") or "mycatalog flow" in low or "build rfq/submittal" in low
        ):
            dev_only_note = "Tested on Dev only — not compared with Live."
        rows.append({
            "title": title,
            "area": AGENT_TITLES.get(c.get("agent", ""), c.get("agent", "")),
            "env": env,
            "status": status,
            "what": what or (c.get("expected") or ""),
            "steps": step_list[:10],
            "inputs": inputs[:6],
            "outputs": arts,
            "outcome": explain.reason(c.get("reason") or "") if status != "passed" else (c.get("expected") or "Worked as expected."),
            "note": dev_only_note,
            "screenshot": "" if status in ("skipped", "blocked") else shot,
        })
    return rows


def _questions(rep: dict) -> list[dict]:
    """What only a tester can answer: one entry per question, not one per test."""
    out: dict[str, dict] = {}
    for c in rep.get("cases") or []:
        for q in c.get("questions") or []:
            entry = out.setdefault(q["key"], q | {"envs": [], "screenshot": next((s["screenshot"] for s in reversed(c["steps"]) if s["screenshot"]), c["screenshot"])})
            if c["env"] not in entry["envs"]:
                entry["envs"].append(c["env"])
    return list(out.values())


def _learned(rep: dict) -> list[dict]:
    """Steps that were done in another way, and what was saved for the next runs."""
    return [{"test": c["title"], "env": c["env"], "recovered": c["recovered"], "learned": c.get("learned") or []} for c in rep.get("cases") or [] if c.get("recovered")]


VIEW_VERSION = 6  # bump when the report wording or grouping changes so saved reports rebuild cleanly


def _with_keys(rep: dict) -> dict:
    """Reports saved before 28 Dec 2026 have no names for their problems. Their texts, also those by the AI model, stay as they are."""
    view = rep["view"]
    listed = [*view["issues"], *(view.get("tests_to_review") or [])]
    if all("key" in i for i in listed):
        return rep
    fresh = _issues(rep)
    fresh = [i for i in fresh if i["category"] != "review"] + [i for i in fresh if i["category"] == "review"]
    same = len(fresh) == len(listed)
    named = [i | ({k: f[k] for k in ("key", "agents", "sources", "ai_tests")} if same and f["severity"] == i["severity"] and f["agent"] == i["agent"]
                  else {"key": f"{i['agent']} {i['title']}", "agents": [i["agent"]], "sources": [[i["agent"], ""]], "ai_tests": []})
             for i, f in zip(listed, fresh if same else listed)]
    n = len(view["issues"])
    return rep | {"view": view | {"issues": named[:n], "tests_to_review": named[n:]}}


def present(rep: dict, brief: dict | None = None) -> dict:
    """Adds rep['view']. Rebuilds older saved reports when VIEW_VERSION changes."""
    old_view = rep.get("view") or {}
    if old_view.get("result") and old_view.get("version") == VIEW_VERSION:
        return _with_keys(rep)
    rep = dict(rep)
    all_issues, tests = _issues(rep), _tests(rep)
    # Inconclusive AI test scripts / selector bugs are NOT website defects: keep them separate
    # so they never inflate Medium priority counts for the client.
    tests_to_review = [i for i in all_issues if i["category"] == "review"]
    issues = [i for i in all_issues if i["category"] != "review"]
    areas = _areas(rep, issues)
    timing = rep.get("timing") or {"started": (brief or {}).get("started_at"), "finished": (brief or {}).get("finished_at")}
    seconds = None
    if timing.get("started") and timing.get("finished"):
        seconds = (dt.datetime.fromisoformat(timing["finished"]) - dt.datetime.fromisoformat(timing["started"])).total_seconds()
    counts = {k: sum(i["severity"] == k for i in issues) for k in ORDER}
    counts |= {k: sum(a[k] for a in areas) for k in ("passed", "failed", "warning", "not_tested")} | {
        "warnings": counts["warning"],
        "review": len(tests_to_review),
    }
    for i in issues:
        i["priority"] = PRIORITY[i["severity"]]
    for i in tests_to_review:
        i["priority"] = "Needs test review"
    rep["view"] = {"version": VIEW_VERSION, "issues": issues, "tests_to_review": tests_to_review, "tests": tests, "areas": areas,
                   "not_tested": _not_tested(rep), "flow_summary": _flow_summary(rep), "artifacts": _artifacts(rep),
                   "questions_for_tester": _questions(rep), "learned": _learned(rep),
                   "counts": counts, "timing": timing | {"seconds": seconds, "text": duration(seconds)}}
    rep["view"]["result"] = RESULT[verdict(rep["view"])]
    rep["view"]["what"] = run_label(rep.get("mode", ""), {"scopes": rep.get("scopes") or [], "rerun_of": rep.get("rerun_of")})
    rep["verdict"] = verdict(rep["view"])
    rep["summary"] = headline(rep)
    return rep


def verdict(view: dict) -> str:
    if any(i["severity"] == "error" for i in view["issues"]):
        return "FAIL"
    if not any(a["done"] for a in view["areas"]):
        return "NOT TESTED"
    if view["counts"]["warnings"] or view["counts"]["failed"]:
        return "PASS WITH WARNINGS"
    # Honest guard: if a requested workflow could not run (e.g. login required) or an automated test needs review,
    # do not claim "Everything works".
    if any("login" in (n.get("title", "") + " " + n.get("why", "")).lower() for n in (view.get("not_tested") or [])):
        return "PASS WITH WARNINGS"
    if view.get("tests_to_review") or view.get("questions_for_tester"):
        return "PASS WITH WARNINGS"
    return "PASS"


RESULT = {  # what the reader sees instead of PASS / FAIL
    "FAIL": "Needs fixing",
    "PASS WITH WARNINGS": "Works, with points to check",
    "PASS": "Everything works",
    "NOT TESTED": "Not tested",
}
PRIORITY = {"error": "High priority", "warning": "Medium priority", "info": "Good to know"}


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def headline(rep: dict) -> str:
    """The result in a few plain-English sentences written for a non-technical client."""
    v, c = rep["view"], rep["view"]["counts"]
    done = c["passed"] + c["failed"] + c["warning"]
    places = {"dev": "the test website (Dev)", "live": "the public website (Live)"}
    text = f"We checked {rep['site'].get('name', 'the website')} on {' and '.join(places[e] for e in rep['envs'])}. "
    if rep.get("update"):
        text += f"The update {rep['update']} was tested. "
    errors = [i for i in v["issues"] if i["severity"] == "error"]
    if errors:
        on_live = sum("live" in i["envs"] for i in errors)
        text += f"{_count(len(errors), 'high priority issue needs', 'high priority issues need')} to be fixed"
        if c["warnings"]:
            text += f", plus {_count(c['warnings'], 'other point', 'other points')} to review. "
        else:
            text += ". "
        if "live" in rep["envs"]:
            text += (f"{_count(on_live, 'high priority issue is', 'high priority issues are')} visible to visitors right now. " if on_live else "Visitors on the public website are not affected by the high priority issue. ")
        text += f"Most important: {errors[0]['title'].rstrip('.')}. "
    elif c["warnings"]:
        text += f"No high priority issues were found. {_count(c['warnings'], 'point', 'points')} should be checked. "
    elif done:
        text += "No website issues were found. "
    if done:
        text += f"{c['passed']} of {done} checks passed."
    if c.get("review"):
        text += f" {_count(c['review'], 'automated test needs', 'automated tests need')} a manual look (not counted as website issues)."
    if v["not_tested"]:
        text += f" {_count(len(v['not_tested']), 'area', 'areas')} could not be tested (see “Not tested”)."
    return text.strip()
