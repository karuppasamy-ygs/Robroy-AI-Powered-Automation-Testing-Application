"""Reads the tester's prompt: which site, which environment, which area, which pages, which date.

The prompt is an instruction, not a hint: "check the request headers" runs the header checks and
nothing else. The dashboard shows this reading before the run starts, so a wrong guess is visible.
"""
from __future__ import annotations

import datetime as dt
import difflib
import re
from dataclasses import asdict, dataclass, field

from .config import Site
from .dsl import _site_path

# area (agent name) -> words in a prompt that ask for it
TOPICS = {
    "http": r"\bheaders\b|(http|https|request|response|security|network)\W+(\w+\W+){0,2}header|network|http request|\bcsp\b|\bhsts\b",
    "health": r"status report|dblog|\blogs?\b|core (version|update)|drupal (version|update|core)|module versions?",
    "routing": r"\blinks?\b|\b40[34]\b|broken|redirect|sitemap|\bmenu\b|navigation|all pages|page errors?",
    "catalog": r"catalog|products?\b|\bsearch\b|solr|facet|filter|\bpdfs?\b|datasheet|submit+al|\bcad\b|revit",
    "features": r"rep\W?(locator|finder)|sales\W?reps?\b|advisors?\b|literature|brochures?|(locked|gated)\W+(\w+\W+)?videos?|gated.?access",
    "rewards": r"send\W?a\W?gift|\bgifts?\b|magic\W?links?|appreciations?\b|claim\w*\b.{0,20}\breward|\brewards?\W+(flow|form|links?|emails?|claims?|process)\b",
    "forms": r"\bforms?\b|webform|\bcontact\b|validation|captcha",
    "content": r"\bcrud\b|(create|add|edit|delete|creation)\b.{0,30}\b(content|nodes?|articles?)\b|content (creation|crud)",
    "visual": r"visual|responsive|mobile|tablet|layout|\bcss\b|screenshots?|design|\bstyles?\b|styling|theme|footer|\blogo\b|\bui\b|look and feel",
}
# the same areas in commit subjects
COMMIT_TOPICS = {
    "http": r"header|\bcsp\b|\bhsts\b|content.security",
    "health": r"\bcore\b|update|upgrade|module",
    "routing": r"routing|redirect|\blinks?\b|menu",
    "catalog": r"catalog|product|search|solr|facet|filter|pdf|cad|revit",
    "features": r"rep\W?(locator|finder)|sales\W?reps?\b|advisors?\b|literature|brochures?|(locked|gated)\W+(\w+\W+)?videos?|gated.?access",
    "rewards": r"send\W?a\W?gift|\bgifts?\b|magic\W?links?|appreciations?\b|claim\w*\b.{0,20}\breward|\brewards?\W+(flow|form|links?|emails?|claims?|process)\b",
    "forms": r"webform|\bforms?\b|captcha|turnstile",
    "content": r"content|field",
    "visual": r"css|style|theme|layout|design|template",
}
WHOLE = re.compile(
    r"\b(entire|whole|full|complete)\b[\w ]{0,25}\b(site|website|test|testing|check)\b"
    r"|\b(test|check) everything\b|\beverything\b"
    r"|\ball (?:the )?(?:functionality|functions|features|flows)\b",
    re.I,
)
PATH_RE = re.compile(r"(?<![\w:/.])(/[a-z0-9][\w\-/.?=&%]*)", re.I)
NEW_PAGE = re.compile(r"\bnew(ly)?\b.{0,30}\b(page|section|feature|form|banner|block|component|menu|slider)s?\b|\bimplement(ed|ation)?\b|\b(added|built|created) (a|the|an)\b", re.I)
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


@dataclass
class Intent:
    sites: list[str] = field(default_factory=list)      # named in the prompt
    all_sites: bool = False
    env: str = ""                                       # dev | live | both | "" (not said)
    topics: list[str] = field(default_factory=list)     # [] = no special area named
    whole: bool = False
    paths: list[str] = field(default_factory=list)
    day: str = ""                                       # YYYY-MM-DD named in the prompt
    core_update: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def _find_sites(text: str, sites: dict[str, Site]) -> list[str]:
    norm = " " + re.sub(r"[^a-z0-9.]+", " ", text.lower()) + " "
    names = [(re.sub(r"[^a-z0-9.]+", " ", n.lower()).strip(), s.key)
             for s in sites.values() for n in (s.name, s.key, *s.aliases)]
    found = []
    for name, key in sorted(names, key=lambda n: -len(n[0])):  # longest first: "robroy stainless" before "stainless"
        if f" {name} " in norm or f" {name}. " in norm:
            norm = norm.replace(f" {name}", "  ")
            if key not in found:
                found.append(key)
    if not found:  # typing mistakes: "stalhin", "plastibnd"
        single = {n: k for n, k in names if " " not in n and len(n) >= 6}
        for word in norm.split():
            hit = difflib.get_close_matches(word, single, n=1, cutoff=0.8) if len(word) >= 6 else []
            if hit and single[hit[0]] not in found:
                found.append(single[hit[0]])
    return [k for k in sites if k in found]


def find_day(text: str, today: dt.date | None = None) -> str:
    today = today or dt.date.today()
    t = text.lower()
    if m := re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t):
        parts = (int(m[1]), int(m[2]), int(m[3]))
    elif m := re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (\d{1,2})(?:st|nd|rd|th)?\b(?:,? (\d{4}))?", t):
        parts = (int(m[3] or 0), MONTHS[m[1]], int(m[2]))
    elif m := re.search(r"\b(\d{1,2})(?:st|nd|rd|th)? (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:,? (\d{4}))?", t):
        parts = (int(m[3] or 0), MONTHS[m[2]], int(m[1]))
    elif re.search(r"\byesterday\b", t):
        return (today - dt.timedelta(days=1)).isoformat()
    elif re.search(r"\btoday\b", t):
        return today.isoformat()
    else:
        return ""
    try:
        day = dt.date(parts[0] or today.year, parts[1], parts[2])
    except ValueError:
        return ""
    if not parts[0] and day > today:
        day = day.replace(year=day.year - 1)
    return day.isoformat()


def read_prompt(prompt: str, sites: dict[str, Site]) -> Intent:
    text = prompt.lower()
    out = Intent(sites=_find_sites(prompt, sites), day=find_day(prompt))
    out.all_sites = bool(re.search(r"\b(all|every|each)( the)?( \d+)?( robroy)? (web)?sites?\b", text))
    live, dev = re.search(r"\blive\b|\bproduction\b", text), re.search(r"\bdev(elopment)?\b", text)
    out.env = "both" if live and dev else "live" if live else "dev" if dev else ""
    # Paths and site names must not count as topics ("/contact", "stahlin.com/products").
    plain = PATH_RE.sub(" ", text)
    out.whole = bool(WHOLE.search(plain))
    out.topics = [] if out.whole else [k for k, pattern in TOPICS.items() if re.search(pattern, plain)]
    out.core_update = bool(re.search(r"core (module )?updates?|updated? (the )?(drupal )?core|drupal updates?", plain))
    for p in PATH_RE.findall(prompt):
        try:
            out.paths.append(_site_path(p.rstrip(".,")))
        except ValueError:
            continue
    out.paths = list(dict.fromkeys(out.paths))[:8]
    return out


def quoted(text: str) -> list[str]:
    """Texts in quotes: the tester expects to see exactly these on the page."""
    found = re.findall(r"[\"“”]([^\"“”\n]{2,80})[\"“”]", text)
    return list(dict.fromkeys(t.strip() for t in found if t.strip() and not t.strip().startswith("/")))[:6]


def with_answers(prompt: str, answers: list[dict]) -> str:
    """The request together with what the tester answered."""
    lines = [f"- {a['question']} {a['answer']}" for a in answers if a.get("answer")]
    return prompt.strip() + ("\n\nMore details from the tester:\n" + "\n".join(lines) if lines else "")


def understand(prompt: str, answers: list[dict], sites: dict[str, Site]) -> Intent:
    """Areas come from the request itself; site and page addresses also from the answers."""
    from .clarify import AREA_OPTIONS

    out = read_prompt(prompt, sites)
    extra = read_prompt("\n".join(a["answer"] for a in answers), sites)
    out.sites = out.sites or extra.sites
    out.paths = list(dict.fromkeys(out.paths + extra.paths))[:8]
    for a in answers:
        if a["id"] == "area":
            picked = AREA_OPTIONS.get(a["answer"])
            topics = [picked] if picked else read_prompt(a["answer"], {}).topics
            out.whole = out.whole or picked == "whole"
            out.topics += [t for t in topics if t != "whole" and t not in out.topics]
    return out


def choose_day(days: list[dict], intent: Intent, wanted: str = "") -> tuple[dict, str]:
    """Which commit day to test, and why. Default: the newest day that has commits."""
    newest = days[0]
    wanted = wanted or intent.day
    if wanted:
        for d in days:
            if d["day"] == wanted:
                return d, "the day you chose"
        return newest, f"there are no commits on {wanted}, so the newest day is used"
    if intent.topics:
        for d in days:
            for c in d["commits"]:
                if any(re.search(COMMIT_TOPICS[t], c["subject"], re.I) for t in intent.topics):
                    return d, "the newest day with commits about what you asked" if d is not newest else "the newest day with commits"
        return newest, "the newest day with commits (none of the recent commits is about what you asked)"
    return newest, "the newest day with commits"
