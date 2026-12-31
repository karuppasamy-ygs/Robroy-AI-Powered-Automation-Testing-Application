"""Shared Robroy site knowledge base and workflow playbooks.

Loads declarative workflows from `config/workflows.yaml` so EVERY Robroy site (not just one)
can match user requests to real multi-step functional flows, auth requirements, and expected
outputs (such as verified PDF downloads).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .config import Site
from .settings import settings


@dataclass
class Workflow:
    id: str
    title: str
    triggers: str
    subsystems: list[str] = field(default_factory=list)
    route_keys: list[str] = field(default_factory=list)
    replaces: list[str] = field(default_factory=list)   # workflows that are not meant when this one matches
    dev_only_submit: bool = False
    requires_login: bool = False
    expects_download: bool = False
    summary: str = ""
    steps_guide: list[str] = field(default_factory=list)
    negative_checks: list[str] = field(default_factory=list)
    live_policy: str = ""
    dev_only_note: str = ""

    def matches_site(self, site: Site) -> bool:
        if self.subsystems and any(s in site.subsystems for s in self.subsystems):
            return True
        routes = site.routes.model_dump()
        for k in self.route_keys:
            val = routes.get(k)
            if val:
                return True
        return False

    def start_paths(self, site: Site) -> list[str]:
        routes = site.routes.model_dump()
        out: list[str] = []
        for k in self.route_keys:
            val = routes.get(k)
            if isinstance(val, str) and val:
                out.append(val)
            elif isinstance(val, list):
                out.extend([p for p in val if isinstance(p, str) and p])
        # Special route matching for multi-page smoke sites (e.g. /re-certification, /enrollment)
        if self.id == "recertification":
            out = [p for p in out if "certif" in p.lower()] or ["/re-certification"]
        elif self.id == "enrollment":
            out = [p for p in out if "enroll" in p.lower()] or ["/enrollment"]
        elif self.id == "literature_download":
            out = [p for p in out if "literature" in p.lower() or "resource" in p.lower()] or out
        return list(dict.fromkeys(out))[:4]

    def prompt_context(self) -> str:
        bullets = "\n".join(f"  {i}. {s}" for i, s in enumerate(self.steps_guide, 1))
        neg = "\n".join(f"  - {s}" for s in self.negative_checks)
        parts = [
            f"KNOWN ROBROY WORKFLOW: {self.title} (id={self.id})",
            f"Requires login on Dev: {'YES' if self.requires_login else 'no'}",
            f"Expects real file download: {'YES (use click_and_download)' if self.expects_download else 'no'}",
            f"Summary: {self.summary.strip()}",
        ]
        if self.live_policy:
            parts.append(f"Live read-only policy: {self.live_policy}")
        if self.dev_only_note:
            parts.append(f"Dev-only note: {self.dev_only_note}")
        if bullets:
            parts.append(f"Recommended steps:\n{bullets}")
        if neg:
            parts.append(f"Negative checks (run after positive workflow):\n{neg}")
        return "\n".join(parts)


def _workflows_path() -> Path:
    return settings.config_dir / "workflows.yaml"


def load_workflows() -> list[Workflow]:
    path = _workflows_path()
    if not path.is_file():
        return []
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: list[Workflow] = []
    for item in raw.get("workflows") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        out.append(Workflow(
            id=str(item["id"]),
            title=str(item.get("title") or item["id"]),
            triggers=str(item.get("triggers") or ""),
            subsystems=[str(s) for s in (item.get("subsystems") or [])],
            route_keys=[str(k) for k in (item.get("route_keys") or [])],
            replaces=[str(k) for k in (item.get("replaces") or [])],
            dev_only_submit=bool(item.get("dev_only_submit", False)),
            requires_login=bool(item.get("requires_login", False)),
            expects_download=bool(item.get("expects_download", False)),
            summary=str(item.get("summary") or ""),
            steps_guide=[str(s) for s in (item.get("steps_guide") or [])],
            negative_checks=[str(s) for s in (item.get("negative_checks") or [])],
            live_policy=str(item.get("live_policy") or ""),
            dev_only_note=str(item.get("dev_only_note") or ""),
        ))
    return out


def match_workflows(prompt: str, site: Site) -> list[Workflow]:
    """Return all registered workflows that match BOTH the prompt and the site's capabilities."""
    text = (prompt or "").strip()
    if not text:
        return []
    hits: list[Workflow] = []
    for wf in load_workflows():
        if wf.triggers and re.search(wf.triggers, text, re.I) and wf.matches_site(site):
            hits.append(wf)
    replaced = {x for wf in hits for x in wf.replaces}
    return [wf for wf in hits if wf.id not in replaced]


def site_knowledge_brief(site: Site, prompt: str = "") -> str:
    """Compact site-specific workflow knowledge injected into AI prompts."""
    matched = match_workflows(prompt, site)
    if matched:
        return "\n\n".join(w.prompt_context() for w in matched)
    # Otherwise provide a brief overview of all capabilities this site has.
    available = [w for w in load_workflows() if w.matches_site(site)]
    if not available:
        return ""
    lines = [f"- {w.title}: {w.summary.strip().splitlines()[0]}" for w in available]
    return f"Known workflows for {site.name}:\n" + "\n".join(lines)
