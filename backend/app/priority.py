"""How serious a problem is, and which category it belongs to (rule of the testers, 2026-12-28).

High priority is only: the site stops with an error, something visitors use does not work, or content cannot
be created, changed or deleted. Everything else is at most medium and is listed under its category."""
from __future__ import annotations

import re

CATEGORIES = {  # in the order of the report
    "crash": "System errors",
    "function": "Functions that do not work",
    "content": "Creating and editing content",
    "reps": "Rep locator data",
    "links": "Pages and links",
    "text": "Texts on the page",
    "files": "Files and scripts",
    "security": "Security settings",
    "system": "Drupal status and logs",
    "design": "Design and layout",
    "review": "Tests to check by hand",
}
CRASH_RE = re.compile(r"HTTP (?:status is )?5\d\d|encountered an unexpected error|PHP (?:fatal |parse )?error|Fatal error|White screen|Page did not load", re.I)
MISSING_RE = re.compile(r"HTTP status is (?:404|410|403),|HTTP status is 200, expected 404")
HEADER_RE = re.compile(r"[\w]+-[\w-]+ (?:\([\w-]+\) )?header|^\w+(?:-[\w-]+)+ (?:is missing|is '|is sent with)", re.I)


def _limit(severity: str) -> str:
    return "warning" if severity == "error" else severity


def classify(f: dict, source: str = "") -> tuple[str, str]:
    """(category, severity) of one finding. source: "ai" or "rules" for a failed test."""
    agent, kind, severity, title, detail = f["agent"], f["category"], f["severity"], f["title"], f["detail"]
    serious = "info" if severity == "info" else "error"
    if agent == "repdata":  # wrong data is a data problem; a search that does not work is a broken function
        return ("function", severity) if kind in ("rep-page", "rep-address", "rep-zip", "rep-zip-missing") else ("reps", _limit(severity))
    if kind in ("agent-error", "git") or title.startswith("Test inconclusive"):
        return "review", _limit(severity)
    if kind == "cleanup":
        return "content", _limit(severity)
    if kind == "routing":
        problem = re.sub(r"^/\S* \(\w+\): ", "", title)
        if CRASH_RE.match(problem):
            return "crash", serious
        if problem.startswith("Anonymous visitors"):
            return "security", severity  # an admin page that is open to everyone stays high
        return ("links" if re.match(r"HTTP \d+", problem) else "files"), _limit(severity)
    if kind == "not-released":
        return "links", severity
    if kind == "test-case":
        if agent == "content":
            return "content", severity
        if CRASH_RE.search(detail.split(" — ")[0]):
            return "crash", serious
        if MISSING_RE.match(detail) or re.search(r"The links on \S+ work", title):
            return "links", _limit(severity)
        if re.search(r"All files of \S+ load", title) or re.search(r"console error|JavaScript error", detail, re.I):
            return "files", _limit(severity)
        if agent == "http" or HEADER_RE.search(detail.split(" — ")[0]) or HEADER_RE.search(title):
            return "security", _limit(severity)
        if re.match(r"text .* (?:was not found|is missing|not shown)", detail):
            return ("review" if source == "ai" else "text"), _limit(severity)  # the AI only guessed the exact words
        if re.search(r"responsive|horizontal|wider than", f"{title} {detail}", re.I):
            return "design", _limit(severity)
        return "function", severity
    if agent == "visual" or kind in ("visual-diff", "style-dom-diff"):
        return "design", _limit(severity)
    return "system", _limit(severity)
