"""Compares the client's rep sheet with what the website shows.

All Robroy sites ask one shared service (replocator.robroy.com) for the sales rep of a place, Dev and Live
alike. So every row of the sheet is compared with that service, and a sample on the real pages.
Only reading requests are sent. The client's data is never sent to an AI model.
"""
from __future__ import annotations

import asyncio
import difflib
import random
import re
import time
from collections import Counter, defaultdict

import httpx

from ..executor import CaseResult, StepResult
from ..health import Finding
from ..repsheet import DETAILS, Row, SheetError, county_key, county_name, load, same, zip_list
from .base import AgentContext, AgentResult, record_case

SERVICE = "https://replocator.robroy.com/api/search/"
PARALLEL, SAMPLE = 6, 8
API_FIELD = {"rep_state": "state"}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s.]+")
READ_CARDS = """() => [...document.querySelectorAll('#locator-results [data-rep]')].map(c => {
  const q = s => c.querySelector(s), t = s => (q(s)?.innerText || '').trim();
  return {code: c.dataset.rep, contact: t('.contact'), agency: t('.agency'), email: t('.email a'), email_link: q('.email a')?.getAttribute('href') || '',
          phone: t('.phone a'), phone_link: q('.phone a')?.getAttribute('href') || ''}; })"""


class Service:
    def __init__(self, brand: str, client: httpx.AsyncClient):
        self.brand, self.client, self.slots, self.count = brand, client, asyncio.Semaphore(PARALLEL), 0

    async def ask(self, what: str, **params) -> list[dict] | None:
        """None = the service gave no usable answer, also not when asked again."""
        async with self.slots:
            for attempt in range(3):
                try:
                    self.count += 1
                    r = await self.client.get(SERVICE + what, params={"brand": self.brand, **{k: v for k, v in params.items() if v}})
                    if r.status_code == 200 and isinstance(data := r.json(), list):
                        return data
                except (httpx.HTTPError, ValueError):
                    pass
                await asyncio.sleep(2 * (attempt + 1))
        return None


async def compare(rows: list[Row], service: Service, log=None) -> dict:
    """Every place of the sheet against the service."""
    places: dict[tuple, list[Row]] = defaultdict(list)
    for r in rows:
        places[r.place].append(r)
    codes_in_sheet = {r.code for r in rows}
    out = {"places": len(places), "right": 0, "unchecked": 0, "wrong": [], "missing": [], "extra": [], "not_offered": [], "gone": {}, "not_in_sheet": [], "reps": {}, "shown": {}}
    offered = await service.ask("countries")
    if offered is None:
        raise SheetError("The rep locator service did not answer, so nothing could be compared.")
    offered = {c.get("country") for c in offered}
    groups: dict[tuple[str, str], list[tuple]] = defaultdict(list)
    for place, found in places.items():
        if place[0] in offered:
            groups[place[:2]].append(place)
        else:
            out["not_offered"].append(found[0].where() or place[0])

    async def group(country: str, state: str, members: list[tuple]):
        reps, counties = await asyncio.gather(service.ask("reps_by_location", country=country, state=state),
                                              service.ask("counties", country=country, state=state) if state else asyncio.sleep(0, []))
        if reps is None or counties is None:
            out["unchecked"] += len(members)
            return
        known = {county_key(c.get("county") or "") for c in counties}
        for r in reps:
            out["reps"][str(r["rep_code"]).upper()] = r
        in_state = {str(r["rep_code"]).upper() for r in reps}
        for code in in_state - codes_in_sheet:
            out["gone"].setdefault(code, []).append(state or country)
        have = {p[2] for p in members}
        if "" not in have:
            out["not_in_sheet"] += [f"{c.title()}, {state}" for c in sorted(known - have) if c]

        async def one(place: tuple):
            county = place[2]
            if not county:
                shown = in_state
            elif len(in_state) <= 1:  # one rep for the whole state: no need to ask for each county
                shown = in_state if any(k.startswith(county) for k in known) else set()
            else:
                answer = await service.ask("reps_by_location", country=country, state=state, county=county)
                if answer is None:
                    out["unchecked"] += 1
                    return
                shown = {str(r["rep_code"]).upper() for r in answer}
            want = {r.code for r in places[place]}
            out["shown"][place] = sorted(shown)
            item = {"place": places[place][0].where(), "line": places[place][0].line, "tab": places[place][0].sheet, "sheet": ", ".join(sorted(want)), "site": ", ".join(sorted(shown))}
            if not shown:
                out["missing"].append(item)
            elif not want & shown:
                out["wrong"].append(item)
            else:
                out["right"] += 1
                if county and shown - want:
                    longer = [k.title() for k in known if k.startswith(county) and k != county]
                    out["extra"].append(item | {"why": f"The search for {county.title()} also finds {', '.join(longer[:3])}" if longer else ""})
        await asyncio.gather(*(one(p) for p in members))

    total, done = len(groups), 0
    for task in asyncio.as_completed([group(c, s, m) for (c, s), m in groups.items()]):
        await task
        done += 1
        if log and (done % 10 == 0 or done == total):
            await log(f"{done} of {total} states compared")
    return out


async def compare_zips(rows: list[Row], result: dict, service: Service, zips: list[tuple[str, str, str]], log=None) -> dict:
    """One zip code per county. The service first looks up the county of the zip code, then the rep of that county, so this
    covers every county and rep without asking for all 41,000 zip codes. For a zip code in several counties, the rep of any of them is right."""
    usa = [r for r in rows if r.country == "USA" and r.county and r.state]
    states, sheet = {r.state for r in usa}, defaultdict(list)
    for r in usa:
        sheet[r.state, county_name(r.county)].append(r)
    counties, shared = defaultdict(list), defaultdict(set)
    label = {}
    for code, state, county in zips:
        shared[code].add((state, county_name(county)))
        if state in states:
            counties[state, county_name(county)].append(code)
            label.setdefault((state, county_name(county)), county)
    out = {"asked": 0, "right": 0, "same_as_county": 0, "unchecked": 0, "missing": [], "wrong": [], "samples": {},
           "no_zip": [found[0].where() for key, found in sheet.items() if key not in counties]}

    async def one(key: tuple[str, str]):
        # Only zip codes of this county alone: a shared one can be answered by the neighbour county and hide the gap.
        fewest = min(len(shared[z]) for z in counties[key])
        best = sorted({z for z in counties[key] if len(shared[z]) == fewest})
        tried = list(dict.fromkeys([best[0], best[len(best) // 2], best[-1]]))
        for code in tried:  # one post office box zip can be missing in the service; three empty answers are a real gap
            answer = await service.ask("reps_by_location", country="USA", zip=code)
            if answer is None:
                out["unchecked"] += 1
                return
            if answer:
                break
        code = code if answer else tried[0]
        want = {r.code for k in shared[code] for r in sheet.get(k, [])}
        out["asked"] += 1
        shown = {str(r["rep_code"]).upper() for r in answer}
        for r in answer:
            result["reps"].setdefault(str(r["rep_code"]).upper(), r)
        own = sheet.get(key, [])
        row = own[0] if own else None
        item = {"zip": code, "place": row.where() if row else f"{label[key]}, {key[0]}", "line": row.line if row else None, "tab": row.sheet if row else "",
                "sheet": ", ".join(sorted(want)), "site": ", ".join(sorted(shown)), "why": ""}
        if row is None:  # only names that are no real county can be a wrong spelling of this one
            odd = [c for s, c in sheet if s == key[0] and (s, c) not in counties]
            near = difflib.get_close_matches(key[1], odd, 1, 0.75) or [c for c in odd if len(c) > 3 and (c in key[1] or key[1] in c)]
            item["why"] = f"the sheet writes “{sheet[key[0], near[0]][0].county.title()}”" if near else "not in the sheet"
        elif not shown:
            item["why"] = f"official name: {label[key]}"
        if not shown:
            if row and not result["shown"].get(row.place):
                out["same_as_county"] += 1
            else:
                out["missing"].append(item)
        elif not want or shown <= want:
            out["right"] += 1
            if row and len(shared[code]) == 1:
                out["samples"][row.place] = code
        elif row and shown <= set(result["shown"].get(row.place, [])):
            out["same_as_county"] += 1  # the county search shows the same wrong rep, so it is already reported
        else:
            out["wrong"].append(item)

    keys, done = sorted(counties), 0
    for task in asyncio.as_completed([one(k) for k in keys]):
        await task
        done += 1
        if log and (done % 500 == 0 or done == len(keys)):
            await log(f"{done} of {len(keys)} zip codes compared")
    for part in ("missing", "wrong"):
        out[part].sort(key=lambda x: (x["place"].rsplit(", ", 1)[-1], x["place"]))
    return out


def detail_differences(rows: list[Row], reps: dict[str, dict]) -> list[dict]:
    """Contact details, once per rep."""
    first, places = {}, Counter(r.code for r in rows)
    for r in rows:
        first.setdefault(r.code, r)
    out = []
    for code, row in first.items():
        shown = reps.get(code)
        for name, label in DETAILS.items():
            if shown is None or name not in row.details:
                continue
            site = str(shown.get(API_FIELD.get(name, name)) or "").strip()
            if not same(name, row.details[name], site):
                out.append({"code": code, "agency": row.details.get("agency", ""), "field": label, "line": row.line, "tab": row.sheet, "sheet": row.details[name] or "empty", "site": site or "empty", "places": places[code]})
    return out


def build_diff(rows: list[Row], result: dict, zips: dict | None = None) -> dict:
    """The differences like in Git: modified (both have it, with other values), added (new in the client's sheet)
    and removed (on the website, no longer in the sheet). A cell is a text, or {sheet, site} when the two differ."""
    names = [n for n in DETAILS if any(n in r.details for r in rows)]
    first: dict[str, Row] = {}
    for r in rows:
        first.setdefault(r.code, r)

    def site_cells(code: str) -> dict:
        shown = result["reps"].get(code) or {}
        return {n: str(shown.get(API_FIELD.get(n, n)) or "").strip() for n in names}

    def both(name: str, sheet: str, site: str):
        return sheet if same(name, sheet, site) else {"sheet": sheet, "site": site}

    at = {(r.sheet, r.line): r for r in rows}
    places, reps, by_zip = [], [], []

    def changed(item: dict, r: Row) -> dict:
        codes = item["site"].split(", ")
        site = site_cells(codes[0]) if len(codes) == 1 else None
        return {"code": {"sheet": item["sheet"], "site": item["site"]}} | {n: both(n, r.details.get(n, ""), site[n]) if site else r.details.get(n, "") for n in names}

    for item in result["wrong"]:
        r = at[item["tab"], item["line"]]
        cells = changed(item, r)
        places.append({"kind": "modified", "tab": r.sheet, "line": r.line, "name": item["place"], "cells": cells})
    for item in result["missing"]:
        r = at[item["tab"], item["line"]]
        places.append({"kind": "added", "tab": r.sheet, "line": r.line, "name": item["place"], "cells": {"code": item["sheet"]} | {n: r.details.get(n, "") for n in names}})
    places.sort(key=lambda x: (x["tab"], x["line"]))
    places += [{"kind": "removed", "tab": "", "line": None, "name": p, "cells": {}} for p in result["not_in_sheet"]]
    for code, r in first.items():
        if code not in result["reps"]:
            continue
        site = site_cells(code)
        cells = {n: both(n, r.details[n], site[n]) if n in r.details else "" for n in names}
        if any(isinstance(c, dict) for c in cells.values()):
            reps.append({"kind": "modified", "tab": r.sheet, "line": r.line, "name": code, "cells": cells})
    reps += [{"kind": "removed", "tab": "", "line": None, "name": code, "cells": site_cells(code)} for code in sorted(result["gone"])]
    for kind, part in (("modified", "wrong"), ("added", "missing")):
        for item in (zips or {}).get(part, []):
            r = at.get((item["tab"], item["line"]))
            cells = changed(item, r) if r and kind == "modified" else {"code": item["sheet"]} | ({n: r.details.get(n, "") for n in names} if r else {})
            by_zip.append({"kind": kind, "tab": item["tab"], "line": item["line"], "name": item["place"], "cells": {"zip_code": item["zip"], "why": item["why"]} | cells})
    return {"columns": {n: DETAILS[n] for n in names}, "places": places, "reps": reps, "zips": by_zip}


def sheet_notes(rows: list[Row]) -> list[str]:
    """Mistakes inside the sheet itself, for the client to correct."""
    out, seen, reps, clash = [], {}, {}, {}
    for r in rows:
        if not r.code:
            out.append(f"Line {r.line} ({r.where()}): no rep code")
        if r.place in seen and seen[r.place].code != r.code:
            out.append(f"{r.where()} has two reps: {seen[r.place].code} (line {seen[r.place].line}) and {r.code} (line {r.line})")
        seen.setdefault(r.place, r)
        if (old := reps.setdefault(r.code, r)) is r:
            if (mail := r.details.get("email")) and not EMAIL.fullmatch(mail):
                out.append(f"Rep {r.code}: “{mail}” is not a valid email address")
            if "phone" in r.details and len(re.sub(r"\D", "", r.details["phone"])) < 10:
                out.append(f"Rep {r.code}: the phone number is {'missing' if not r.details['phone'] else 'too short'}")
        else:
            for f, v in r.details.items():
                if not same(f, v, old.details.get(f, "")):
                    clash.setdefault((r.code, f, v), []).append(r.line)
    for (code, f, v), lines in clash.items():
        old = reps[code]
        out.append(f"Rep {code}: {DETAILS[f].lower()} is “{old.details[f] or 'empty'}” in line {old.line} but “{v or 'empty'}” in " +
                   (f"line {lines[0]}" if len(lines) == 1 else f"{len(lines)} other lines (first: {lines[0]})"))
    return list(dict.fromkeys(out))


def pick_places(rows: list[Row], result: dict, size: int = SAMPLE) -> list[Row]:
    """Different reps first, so that a small sample covers many reps. The same sheet gives the same sample."""
    usable = [r for r in rows if r.county and result["shown"].get(r.place)]
    random.Random(1).shuffle(usable)
    by_rep = {}
    for r in usable:
        by_rep.setdefault(r.code, r)
    first = list(by_rep.values())
    return (first + [r for r in usable if r not in first])[:size]


def _examples(items: list[str], n: int = 4) -> str:
    return "; ".join(items[:n]) + (f"; and {len(items) - n} more" if len(items) > n else "")


async def _codes(page, want: list[str]) -> list[dict]:
    """The rep cards on the page. The page draws the state first and the county a moment later, so wait for the expected reps."""
    cards = []
    for _ in range(24):
        cards = await page.evaluate(READ_CARDS)
        if sorted({c["code"].upper() for c in cards}) == want:
            break
        await page.wait_for_timeout(500)
    return cards


async def _search(page, row: Row, want: list[str]) -> list[dict]:
    """Search like a visitor: choose the country (when there is a choice), then the state, then type the county."""
    # The page loads the countries first and hides the list when there is only one.
    await page.wait_for_function("""c => { const e = document.querySelector('#locator-country'); return !e || !e.offsetParent || [...e.options].some(o => o.value === c); }""",
                                 arg=row.country, timeout=45_000)
    await page.wait_for_timeout(500)
    if await page.locator("#locator-country").is_visible() and await page.input_value("#locator-country") != row.country:
        await page.select_option("#locator-country", row.country)
    await page.fill("#locator-county", "", force=True)
    await page.wait_for_selector(f"#locator-state option[value='{re.sub(r'[^A-Z-]', '', row.state)}']", state="attached", timeout=45_000)
    await page.select_option("#locator-state", row.state)
    await page.wait_for_timeout(1_500)
    await page.fill("#locator-county", row.county)
    return await _codes(page, want)


async def _page_check(ctx: AgentContext, env: str, sample: list[Row], result: dict, zips: dict) -> list[CaseResult]:
    session = await ctx.bm.session(ctx.site, env, label="repdata")
    page, path = session.page, ctx.site.routes.rep_locator

    def new_case(key: str, title: str, expected: str, severity: str = "error") -> CaseResult:
        return CaseResult(id=f"reps-{key}-{env}", title=title, kind="positive", env=env, agent="repdata", source="rules", expected=expected, severity=severity, url=path)

    shows = new_case("page", "The rep locator page shows the right rep after a search", "A visitor who chooses a state and types a county sees that rep.")
    links = new_case("links", "Phone and email links of the reps work", "A click calls the shown number or writes to the shown address.")
    linked = new_case("address", "A link to a county opens the right rep", "Links with a state and a county, for example from the home page search or an email, show the same rep.")
    by_zip = new_case("zip", "The rep locator page shows the right rep for a zip code", "A visitor who types only a zip code sees the rep of that county.")
    started, problems, bad_links = time.monotonic(), [], []

    async def step(case: CaseResult, row: Row, text: str, how) -> list[dict]:
        want, cards, trouble = result["shown"][row.place], [], ""
        for _ in range(2):  # the Dev sites are slow, so one more try before it counts
            try:
                cards, trouble = await how(row, want), ""
                break
            except Exception as exc:
                trouble = str(exc).splitlines()[0][:120]
                await session.goto(path)
        got = sorted({c["code"].upper() for c in cards})
        problem = "" if got == want else f"{row.where()}: the page shows {', '.join(got) or 'no rep'} instead of {', '.join(want)}" + (f" ({trouble})" if trouble else "")
        shot = await session.screenshot(f"rep-{case.id}-{row.state}-{row.county}") if problem or not case.screenshot else ""
        case.screenshot = case.screenshot or shot
        case.steps.append(StepResult("search", "failed" if problem else "passed", problem, shot, text=text))
        if problem:
            case.status, case.reason = "failed", case.reason or problem
            problems.append((case, problem))
        return cards

    async def by_hand(row, want):
        return await _search(page, row, want)

    async def with_zip(row, want):
        await session.goto(path)  # a fresh page: no state or county from the search before
        await page.wait_for_selector("#locator-state option:nth-child(2)", state="attached", timeout=45_000)
        await page.wait_for_timeout(1_500)
        await page.fill("#locator-zip", zips["samples"][row.place], timeout=15_000)
        return await _codes(page, want)

    async def by_link(row, want):
        await session.goto(str(httpx.URL(path, params={"country": row.country, "state": row.state, "county": row.county})))
        return await _codes(page, want)

    try:
        await session.goto(path)
        for row in sample:
            cards = await step(shows, row, f"Choose {row.state} and type {row.county.title()}", by_hand)
            wrong = [f"{c['code']}: {c['email_link'] or 'no email link'}" for c in cards if c["email"] and c["email_link"].lower() != f"mailto:{c['email']}".lower()]
            wrong += [f"{c['code']}: {c['phone_link'] or 'no phone link'}" for c in cards if c["phone"] and re.sub(r"\D", "", c["phone_link"]) != re.sub(r"\D", "", c["phone"])]
            if cards:
                links.steps.append(StepResult("links", "failed" if wrong else "passed", ", ".join(wrong), text=f"Read the links of the rep for {row.where()}"))
            bad_links += [w for w in wrong if w not in bad_links]
        for row in [r for r in sample if zips["samples"].get(r.place)][:3]:
            await step(by_zip, row, f"Type the zip code {zips['samples'][row.place]} ({row.where()})", with_zip)
        for row in sample[:2]:
            await step(linked, row, f"Open a link to {row.where()}", by_link)
    finally:
        await session.close()
    shows.reason = _examples([p for c, p in problems if c is shows])
    links.status, links.reason = ("failed", _examples(bad_links)) if bad_links else ("passed", "") if links.steps else ("skipped", "No rep was shown on the page.")
    if not by_zip.steps:
        by_zip.status, by_zip.reason = "skipped", "No zip code was found for the sample places."
    shows.seconds = round(time.monotonic() - started, 1)
    return [shows, by_zip, links, linked]


async def repdata_agent(ctx: AgentContext) -> AgentResult:
    res, brand, envs = AgentResult(agent="repdata"), ctx.site.rep_brand, ",".join(ctx.envs)
    try:
        name, everything = await asyncio.to_thread(load, ctx.options.get("rep_file", ""))
        rows = [r for r in everything if r.brand == brand and brand]
        if not rows:
            raise SheetError(f"The sheet has no rows for {ctx.site.name}." if brand else f"{ctx.site.name} has no rep locator.")
        await ctx.emit.log(f"{name}: {len(rows)} rows for {ctx.site.name}. Comparing every place with the rep locator service.")
        async with httpx.AsyncClient(timeout=45, headers={"User-Agent": "QA-check"}) as client:
            service = Service(brand, client)
            started = time.monotonic()
            result = await compare(rows, service, ctx.emit.log)
            seconds = round(time.monotonic() - started, 1)
            await ctx.emit.log("Comparing one zip code of every county")
            zips = await compare_zips(rows, result, service, await asyncio.to_thread(zip_list), ctx.emit.log)
            zip_seconds = round(time.monotonic() - started - seconds, 1)
    except SheetError as exc:
        res.status, res.summary = "skipped", str(exc)
        res.findings.append(Finding("repdata", envs, "info", "skipped", "The client's rep sheet", str(exc)))
        return res
    details, notes = detail_differences(rows, result["reps"]), sheet_notes(rows)
    wrong_reps = sorted({d["code"] for d in details})
    gone = [f"{c} ({result['reps'][c].get('agency') or 'no name'}, {', '.join(sorted(s))})" for c, s in sorted(result["gone"].items())]
    line = lambda x: f"{x['place']}: the sheet says {x['sheet']}, the website shows {x['site'] or 'nobody'}"  # noqa: E731

    checks = [  # title, expected, problems, severity, category
        ("Every place shows the rep from the sheet", "A search finds exactly the rep the client wrote down.", [line(x) for x in result["wrong"]], "error", "rep-wrong"),
        ("Every place in the sheet has a rep on the website", "No visitor gets an empty result.", [line(x) for x in result["missing"]], "error", "rep-missing"),
        ("Every zip code search finds a rep", "A visitor who searches with a zip code finds a sales rep.",
         [f"{x['zip']} ({x['place']}): nobody is shown" + (f", {x['why']}" if x["why"] else "") for x in zips["missing"]], "error", "rep-zip-missing"),
        ("Every zip code search shows the rep from the sheet", "The zip code search shows the same rep as the sheet.",
         [f"{x['zip']} ({x['place']}): the sheet says {x['sheet']}, the website shows {x['site']}" for x in zips["wrong"]], "error", "rep-zip-wrong"),
        ("Names, phone numbers and addresses match the sheet", "The website shows the contact details from the sheet.",
         [f"Rep {d['code']}: {d['field'].lower()} is “{d['site']}” on the website and “{d['sheet']}” in the sheet" for d in details], "error", "rep-details"),
        ("No old rep is shown", "Reps who are not in the sheet are not on the website.", gone, "error", "rep-gone"),
        ("Only one rep is shown for a county", "Visitors see one clear contact.", [f"{x['place']} shows {x['site']}" + (f" ({x['why']})" if x["why"] else "") for x in result["extra"]], "warning", "rep-extra"),
        ("The website has no places that are missing in the sheet", "The sheet covers every county.", result["not_in_sheet"], "warning", "rep-uncovered"),
        ("The sheet has no mistakes", "No double places, contradictions or invalid emails.", notes, "warning", "rep-sheet"),
    ]
    for n, (title, expected, problems, severity, category) in enumerate(checks, 1):
        for env in ctx.envs:  # both sites ask the same service, so the answer counts for both
            case = CaseResult(id=f"reps-{env}-{n}", title=title, kind="positive", env=env, agent="repdata", source="rules", status="failed" if problems else "passed",
                              reason=_examples(problems), expected=expected, severity=severity, url=ctx.site.routes.rep_locator, seconds=seconds if n == 1 else zip_seconds if category == "rep-zip-missing" else 0,
                              steps=[StepResult("compare", "failed" if problems else "passed", _examples(problems, 10), text=f"Search a zip code of each of {zips['asked']} counties" if category.startswith("rep-zip") else f"Compare {len(rows)} rows of {name}")])
            res.cases.append(case)
            await record_case(ctx.emit, case)
        if problems:
            count = len(wrong_reps) if category == "rep-details" else len(problems)
            res.findings.append(Finding("repdata", envs, severity, category, str(count), _examples(problems), ctx.site.routes.rep_locator))
    if result["not_offered"]:
        res.findings.append(Finding("repdata", envs, "info", "skipped", f"{len(result['not_offered'])} places in countries the website does not offer", _examples(result["not_offered"], 10)))
    if result["unchecked"]:
        res.findings.append(Finding("repdata", envs, "info", "skipped", f"{result['unchecked']} places of the rep sheet", "The rep locator service did not answer, also not after three tries."))
    if zips["unchecked"]:
        res.findings.append(Finding("repdata", envs, "info", "skipped", f"{zips['unchecked']} zip codes", "The rep locator service did not answer, also not after three tries."))
    if zips["no_zip"]:
        res.findings.append(Finding("repdata", envs, "info", "skipped", f"Zip code search for {len(zips['no_zip'])} places of the sheet",
                                    f"The official zip code list has no county with this name: {_examples(zips['no_zip'], 10)}"))
    sample = pick_places(rows, result)
    for cases in await asyncio.gather(*(_page_check(ctx, env, sample, result, zips) for env in ctx.envs)) if sample else []:
        for case in cases:
            res.cases.append(case)
            await record_case(ctx.emit, case)
            if case.status == "failed":
                res.findings.append(Finding("repdata", case.env, case.severity, "rep-" + case.id.split("-")[1], "", case.reason, case.url, case.screenshot))
    reps = {r.code for r in rows}
    res.extra["rep_data"] = {"file": name, "places": result["places"], "right": result["right"], "reps": len(reps), "reps_right": len(reps - set(wrong_reps)), "details": details, "diff": build_diff(rows, result, zips), "zips": {k: zips[k] for k in ("asked", "right", "same_as_county")} | {"missing": len(zips["missing"]), "wrong": len(zips["wrong"])},
                             "wrong": sorted(result["wrong"] + result["missing"], key=lambda x: (x["tab"], x["line"])), "notes": notes, "sample": [r.where() for r in sample]}
    res.summary = f"{result['right']} of {result['places']} places show the right rep. {zips['right']} of {zips['asked']} zip codes show the right rep. Contact details differ for {len(wrong_reps)} of {len(reps)} reps."
    return res
