"""Coordinator: decides which specialist agents run, and what each should focus on.

Two inputs: the tester's plain-English prompt and (for change-aware modes) the classified Git
changes. Rules give a safe baseline; an AI model, when configured, refines it.
"""
from __future__ import annotations

import dataclasses
import json
import re
from typing import Literal

from pydantic import BaseModel, Field

from .. import llm
from ..config import ConfigError, Site
from ..dsl import _site_path
from ..intent import NEW_PAGE, Intent, read_prompt
from ..knowledge import match_workflows
from .base import AGENT_NAMES, AGENT_TITLES
from .changes_agent import HEADER_CONFIG
from .features import feature_list

AgentName = Literal["custom", "repdata", "changes", "http", "health", "routing", "catalog", "features", "rewards", "forms", "content", "visual"]


class Assignment(BaseModel):
    agent: AgentName
    focus: str = Field(default="", max_length=400)
    paths: list[str] = Field(default_factory=list, max_length=8)
    reason: str = Field(default="", max_length=300)


class CoordinatorPlan(BaseModel):
    understanding: str = Field(default="", max_length=600)
    assignments: list[Assignment]


FORM_MODULES = re.compile(r"webform|turnstile|captcha|antibot|pardot|honeypot|mail|smtp|gated", re.I)
FEATURE_CODE = re.compile(r"rep_?(finder|locator|county)|locator|advisor|literature|gated|video", re.I)
REWARDS_CODE = re.compile(r"rewards|robroy_loyalty", re.I)
CATALOG_MODULES = re.compile(r"search_api|facets?|solr|entity_print|flag|rr_catalog|robroy_products|importer|pdf|3d_cad|revit|views", re.I)
UI_MODULES = re.compile(r"bootstrap|barrio|theme|paragraphs|layout|slick|colorbox|media|image|ckeditor|twig|blazy", re.I)


def _safe_paths(paths: list[str]) -> list[str]:
    out = []
    for p in paths:
        try:
            out.append(_site_path(p))
        except ValueError:
            continue
    return out[:8]


def site_supports(site: Site, agent: str) -> bool:
    if agent == "catalog":
        return bool(site.routes.catalog or site.routes.pdf)
    if agent == "forms":
        return bool(site.routes.forms)
    if agent == "rewards":
        return bool(site.routes.gift)
    if agent == "features":
        r = site.routes
        return bool(r.rep_locator or r.advisor_locator or r.literature or r.gated_video)
    return True


def rules_from_prompt(prompt: str, site: Site, intent: Intent | None = None) -> CoordinatorPlan:
    """The prompt decides: areas it names are tested and nothing else. No area named = whole site,
    or only the named pages when the prompt lists pages."""
    intent = intent or read_prompt(prompt, {})
    workflows = match_workflows(prompt, site)
    if workflows:
        wf = workflows[0]
        target_agent = "catalog" if wf.id in ("quick_submittal", "catalog_pdf_download", "revit_download", "cad_request") and site_supports(site, "catalog") else "custom"
        if wf.id in {f[0] for f in feature_list(site)}:
            target_agent = "features"
        if wf.id == "send_a_gift":
            target_agent = "rewards"
        paths = intent.paths or wf.start_paths(site)
        return CoordinatorPlan(
            understanding=f"Workflow test: {wf.title}." + (" (Uses saved Dev login.)" if wf.requires_login else ""),
            assignments=[Assignment(agent=target_agent, focus=prompt[:400], paths=paths, reason=f"matched workflow: {wf.title}")],
        )
    if intent.topics:
        chosen, why = intent.topics, "you asked for it"
        text = "Only what you asked for: " + ", ".join(AGENT_TITLES[a] for a in AGENT_NAMES if a in chosen) + "."
    elif intent.paths and not intent.whole:
        chosen, why = ["routing", "visual"], "you named these pages"
        text = "Only the pages you named: " + ", ".join(intent.paths) + "."
    else:
        chosen, why = [a for a in AGENT_NAMES if a not in ("changes", "custom", "repdata")], "complete site test"
        text = "Complete site test: every area is checked."
    assignments = [Assignment(agent=a, focus=prompt[:400], paths=intent.paths, reason=why)
                   for a in AGENT_NAMES if a in chosen and site_supports(site, a)]
    missing = [AGENT_TITLES[a] for a in intent.topics if not site_supports(site, a)]
    if missing:
        text += f" {site.name} has no pages for: {', '.join(missing)}."
    return CoordinatorPlan(understanding=text, assignments=assignments)


def rules_from_request(prompt: str, site: Site, intent: Intent) -> CoordinatorPlan:
    """The tester's own request. A page (named, or just built) is tested in depth by the custom agent."""
    if intent.whole:
        return rules_from_prompt(prompt, site, intent)
    own = bool(intent.paths or NEW_PAGE.search(prompt) or not intent.topics)
    topics = [t for t in intent.topics if not own or t in ("http", "health", "content")]  # the rest is part of testing the page
    plan = CoordinatorPlan(understanding="Your own request.", assignments=[])
    if topics:
        plan = rules_from_prompt(prompt, site, dataclasses.replace(intent, topics=topics))
    if own:
        plan.assignments.insert(0, Assignment(agent="custom", focus=prompt[:400], paths=intent.paths, reason="you asked for it"))
        plan.understanding = "Your own request" + (f" on {', '.join(intent.paths)}" if intent.paths else "") + "." + (f" {plan.understanding}" if topics else "")
    return plan


def rules_from_scopes(scopes: list[str], prompt: str, site: Site, intent: Intent, changes) -> CoordinatorPlan:
    """The boxes the tester ticked, put together into one plan."""
    parts = []
    if "latest" in scopes and changes is not None and changes.day:
        parts.append(rules_from_latest(changes, site))
    if "complete" in scopes:
        parts.append(rules_from_prompt("", site, Intent(whole=True)))
    if "reps" in scopes:
        parts.append(CoordinatorPlan(understanding="The client's rep sheet is compared with the rep locator.",
                                     assignments=[Assignment(agent="repdata", focus="Every row of the client's sheet", paths=[], reason="you uploaded a sheet")]))
    if "custom" not in scopes and prompt.strip() and (intent.paths or intent.topics or NEW_PAGE.search(prompt)):
        parts.append(rules_from_request(prompt, site, dataclasses.replace(intent, whole=False)))  # the optional note names something extra
    if "custom" in scopes and prompt.strip():
        parts.append(rules_from_request(prompt, site, intent))
        if changes is not None and changes.day and "latest" not in scopes:
            parts[-1].understanding += f" Compared with the commits of {changes.day} ({changes.day_reason})."
    merged: dict[str, Assignment] = {}
    for a in (a for p in parts for a in p.assignments):
        if a.agent in merged:
            old = merged[a.agent]
            old.focus = "; ".join(dict.fromkeys(x for x in (old.focus, a.focus) if x))[:400]
            old.paths = list(dict.fromkeys(old.paths + a.paths))[:8]
        else:
            merged[a.agent] = a
    if prompt.strip() and "custom" not in scopes:
        for a in merged.values():
            a.focus = f"{a.focus}. Note from the tester: {prompt.strip()}"[:400]
    return CoordinatorPlan(understanding=" ".join(p.understanding for p in parts)[:600], assignments=[merged[a] for a in AGENT_NAMES if a in merged])


def rules_from_latest(changes, site: Site) -> CoordinatorPlan:
    """Plan for one commit day: tests written for the commits, plus an area only if they touch it."""
    day = changes.day
    picked = {"changes": f"tests written for the commits of {day}"}
    files = [f["path"] for f in changes.files]
    if any(HEADER_CONFIG.search(f) for f in files):
        picked["http"] = "the commits change HTTP headers"
    if changes.core_changed:
        picked["health"] = picked["routing"] = "the commits update Drupal core"
    names = [p.name for p in changes.contrib_changes if p.old and p.new]
    if any(FORM_MODULES.search(n) for n in names) or any("webform.webform." in f for f in files):
        picked["forms"] = "the commits change forms"
    if any(CATALOG_MODULES.search(n) for n in names) or any(re.search(r"rr_catalog/|search_api\.|facets\.facet", f) for f in files):
        picked["catalog"] = "the commits change the product catalog or search"
    if any(FEATURE_CODE.search(f) for f in files):
        picked["features"] = "the commits change the rep locator, literature or videos"
    if any(REWARDS_CODE.search(f) for f in files):
        picked["rewards"] = "the commits change the gifts"
    subjects = "; ".join(c["subject"] for c in changes.commits)
    return CoordinatorPlan(
        understanding=f"Only the commits of {day} are tested ({changes.day_reason}).",
        assignments=[Assignment(agent=a, focus=subjects[:400], reason=picked[a]) for a in AGENT_NAMES if a in picked and site_supports(site, a)])


def rules_from_changes(changes, site: Site, mode: str) -> CoordinatorPlan:
    """Targeted plan from classified changes: only test what the change can affect."""
    picked: dict[str, list[str]] = {}

    def add(agent: str, why: str):
        picked.setdefault(agent, []).append(why)

    b = changes.buckets
    if changes.core_changed:
        core = next(p for p in changes.packages if p.kind == "core")
        why = f"Drupal core {core.old} → {core.new}"
        for a in ("health", "routing", "forms", "catalog"):
            add(a, why)
    for pkg in changes.contrib_changes:
        why = f"{pkg.name} {pkg.old or 'new'} → {pkg.new or 'removed'}"
        add("health", why)
        add("routing", why)
        if FORM_MODULES.search(pkg.name):
            add("forms", why)
        if CATALOG_MODULES.search(pkg.name):
            add("catalog", why)
        if UI_MODULES.search(pkg.name):
            add("visual", why)
    for path in b.get("custom_code", []):
        add("routing", "custom module code changed")
        add("health", "custom module code changed")
        if CATALOG_MODULES.search(path):
            add("catalog", f"changed {path.split('/custom/')[-1].split('/')[0]}")
        if FEATURE_CODE.search(path):
            add("features", f"changed {path.split('/custom/')[-1].split('/')[0]}")
        if REWARDS_CODE.search(path):
            add("rewards", f"changed {path.split('/custom/')[-1].split('/')[0]}")
        if FORM_MODULES.search(path):
            add("forms", f"changed {path.split('/custom/')[-1].split('/')[0]}")
    if b.get("theme_ui"):
        add("visual", f"{len(b['theme_ui'])} theme/template/CSS/JS file(s) changed")
        add("routing", "front-end files changed (JS errors, missing assets)")
        if any(CATALOG_MODULES.search(p) for p in b["theme_ui"]):
            add("catalog", "catalog front-end changed")
    for path in b.get("routing_config", []):
        add("routing", "routing/config changed")
        if "webform" in path:
            add("forms", "webform configuration changed")
        if re.search(r"views\.view|search_api|facets", path):
            add("catalog", "views/search configuration changed")
    if mode == "core_update":
        for a in ("health", "routing"):
            add(a, "core/contrib update audit")
    if not picked:
        add("health", "no code changes found: basic health check")
        add("routing", "no code changes found: smoke sweep")
    assignments = [Assignment(agent=a, focus="; ".join(dict.fromkeys(whys))[:400], reason="; ".join(dict.fromkeys(whys))[:300])
                   for a, whys in picked.items() if site_supports(site, a)]
    assignments.sort(key=lambda x: AGENT_NAMES.index(x.agent))
    skipped = [AGENT_TITLES[a] for a in AGENT_NAMES if a not in picked and a not in ("custom", "repdata")]
    return CoordinatorPlan(
        understanding="Targeted plan from the Git changes." + (f" Not needed for this change: {', '.join(skipped)}." if skipped else ""),
        assignments=assignments)


SYSTEM = (
    "You coordinate a team of specialist QA agents for a Drupal website:\n"
    "- custom: tests the page or feature the tester describes in their own words\n"
    "- changes: tests written for the latest commits only\n"
    "- http: HTTP response headers and network requests, Dev next to Live\n"
    "- content: creates, edits and deletes one test page as admin (DEV only)\n"
    "- health: admin status report, module versions, recent log errors\n"
    "- routing: anonymous + admin sweep of sitemap/menu/admin pages for HTTP errors, PHP errors, JS errors\n"
    "- catalog: product catalog, search/filters, PDF datasheets\n"
    "- features: rep locator, advisor locator, literature library, locked videos\n"
    "- rewards: Robroy Rewards only: staff send a gift, the customer claims it with a private link\n"
    "- forms: webforms with positive and negative data (submissions on DEV only)\n"
    "- visual: screenshots at desktop/tablet/mobile, layout audit, Dev vs Live comparison\n"
    "Given the tester's request, the site profile, optional Git changes and a rule-based draft plan, return "
    "the final assignments. Be efficient: only include agents whose area can be affected or was asked for; "
    "do not test features the site does not have. Give each agent a concrete focus and, where useful, up to "
    "8 site-relative paths taken from the profile or the changes. Never invent URLs."
)


async def make_plan(site: Site, mode: str, prompt: str, changes=None, releases: list | None = None,
                    *, scopes: list[str] | None = None, intent: Intent | None = None) -> tuple[CoordinatorPlan, str]:
    """Returns (plan, 'ai' | 'rules')."""
    intent = intent or read_prompt(prompt, {site.key: site})
    # The tester or the commits set the limits: the AI may sharpen the focus, not add areas.
    fixed = bool(scopes or mode == "full_site" or intent.topics or intent.paths or (changes is not None and changes.day))
    if scopes:
        draft = rules_from_scopes(scopes, prompt, site, intent, changes)
    elif mode == "visual_compare":
        draft = CoordinatorPlan(understanding="Visual comparison run.",
                                assignments=[Assignment(agent="visual", focus=prompt[:400],
                                                        paths=_safe_paths(re.findall(r"(?<![\w:/])(/[a-z0-9][\w\-/.?=&%]*)", prompt, re.I)))])
    elif changes is not None and mode == "core_update":
        draft = rules_from_changes(changes, site, mode)
    elif intent.topics:
        draft = rules_from_prompt(prompt, site, intent)
        if changes is not None and changes.day:
            draft.understanding += f" Compared with the commits of {changes.day} ({changes.day_reason})."
    elif changes is not None and changes.day:
        draft = rules_from_latest(changes, site)
    else:
        draft = rules_from_prompt(prompt, site, intent)
    if not draft.assignments:
        raise ConfigError(f"{draft.understanding} There is nothing to test.")
    if not llm.available("fast"):
        return draft, "rules"
    payload = {
        "mode": mode, "tester_request": prompt,
        "site": {"name": site.name, "subsystems": site.subsystems, "routes": site.routes.model_dump()},
        "changes": None if changes is None else {
            "commits": [c["subject"] for c in changes.commits[:25]],
            "packages": [f"{p.name} {p.old}->{p.new}" for p in changes.packages if p.kind != "library"][:40],
            "files": {k: v[:25] for k, v in changes.buckets.items() if v},
        },
        "release_notes": [{"project": r.project, "why": r.summary, "areas": r.areas} for r in (releases or [])][:15],
        "draft_plan": draft.model_dump(),
    }
    try:
        plan = await llm.complete_json(CoordinatorPlan, SYSTEM, json.dumps(payload, default=str)[:14000], tier="fast")
    except (llm.LLMError, llm.LLMUnavailable):
        return draft, "rules"
    allowed = {a.agent for a in draft.assignments} if fixed else set(AGENT_NAMES) - {"custom", "changes", "repdata"}
    seen, final = set(), []
    for a in plan.assignments:
        if a.agent in seen or a.agent not in allowed or not site_supports(site, a.agent):
            continue
        seen.add(a.agent)
        a.paths = intent.paths or _safe_paths(a.paths)
        final.append(a)
    if fixed:  # nothing that was asked for may be dropped
        final += [a for a in draft.assignments if a.agent not in seen]
        seen |= allowed
    # Safety net: an update audit always includes the health check.
    if changes is not None and changes.core_changed and "health" not in seen and "health" in allowed:
        final.insert(0, Assignment(agent="health", focus="Verify the update is really deployed", reason="core/contrib update"))
    plan.understanding = draft.understanding  # written in plain words for the tester
    plan.assignments = sorted(final, key=lambda x: AGENT_NAMES.index(x.agent)) or draft.assignments
    return plan, "ai"
