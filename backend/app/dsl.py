"""The Playwright Action DSL: the ONLY way an AI agent can drive the browser.

The AI returns JSON test cases made of the actions below. Nothing it writes is ever executed as
code. Each case is validated here before a single step runs:
  * navigation stays on the site under test,
  * the QA test-data convention is enforced (email = dds@encoretma.com, other text starts with
    "test"/"tester"),
  * on LIVE nothing may be submitted.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, field_validator

from .browser import DANGEROUS_GET
from .config import Env

QA_EMAIL = "dds@encoretma.com"
TEST_PREFIX_RE = re.compile(r"^test", re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")
NUMERIC_RE = re.compile(r"^[0-9+\-() .:/]+$")

Selector = Annotated[str, Field(min_length=1, max_length=300)]


class _Base(BaseModel):
    model_config = {"extra": "forbid"}
    note: str = Field(default="", max_length=200, description="Why this step exists (shown in the report)")


def _site_path(v: str) -> str:
    if not v.startswith("/") or v.startswith("//") or "://" in v or "\\" in v:
        raise ValueError("path must be site-relative and start with '/'")
    if len(v) > 600:
        raise ValueError("path too long")
    return v


class Navigate(_Base):
    action: Literal["navigate"]
    path: str = Field(description="Site-relative path starting with '/', e.g. /products?search=x")

    _check = field_validator("path")(_site_path)


class Click(_Base):
    action: Literal["click"]
    selector: Selector


class ClickRandom(_Base):
    """Clicks a random visible element matching `selector` and records its label."""
    action: Literal["click_random"]
    selector: Selector


class ClickAndDownload(_Base):
    """Clicks a button/link and verifies a real browser file download."""
    action: Literal["click_and_download"]
    selector: Selector
    expect_pdf: bool = True
    label: str = Field(default="", max_length=120)


class Fill(_Base):
    action: Literal["fill"]
    selector: Selector
    value: str = Field(max_length=2000)
    negative: bool = Field(default=False, description="True when this is deliberately invalid data")


class Select(_Base):
    action: Literal["select"]
    selector: Selector
    value: str = Field(max_length=200, description="Option value or visible label")


class Check(_Base):
    action: Literal["check"]
    selector: Selector
    checked: bool = True


class Submit(_Base):
    action: Literal["submit"]
    selector: Selector = Field(description="The form, or its submit button")


class WaitFor(_Base):
    action: Literal["wait_for"]
    selector: Selector | None = None
    ms: int = Field(default=0, ge=0, le=5000)


class AssertText(_Base):
    action: Literal["assert_text"]
    text: str = Field(min_length=1, max_length=300)
    selector: Selector | None = None
    present: bool = True


class AssertVisible(_Base):
    action: Literal["assert_visible"]
    selector: Selector
    visible: bool = True


class AssertUrl(_Base):
    action: Literal["assert_url"]
    contains: str = Field(min_length=1, max_length=300)


class AssertStatus(_Base):
    action: Literal["assert_status"]
    equals: int | None = Field(default=None, ge=100, le=599)
    below: int | None = Field(default=400, ge=100, le=600)


class AssertNoConsoleErrors(_Base):
    action: Literal["assert_no_console_errors"]


class AssertValidation(_Base):
    """Browser-side (HTML5) validation of a form, without submitting it."""
    action: Literal["assert_validation"]
    selector: Selector = Field(description="The form")
    expect_valid: bool


class AssertPdf(_Base):
    action: Literal["assert_pdf"]
    path: str

    _check = field_validator("path")(_site_path)


class RememberNumber(_Base):
    action: Literal["remember_number"]
    selector: Selector
    name: str = Field(max_length=40)


class AssertNumber(_Base):
    """Waits until the number shown in an element compares as expected with a remembered one."""
    action: Literal["assert_number"]
    selector: Selector
    name: str = Field(max_length=40)
    compare: Literal["less", "greater", "equal", "different"]


class AssertPdfLink(_Base):
    """The first matching link on the page must download a real PDF."""
    action: Literal["assert_pdf_link"]
    selector: Selector


class AssertHeader(_Base):
    """HTTP response header of the last opened page. `name` may list alternatives: 'a|b'."""
    action: Literal["assert_header"]
    name: str = Field(min_length=1, max_length=200)
    present: bool = True
    equals: str | None = Field(default=None, max_length=6000)


class RememberContent(_Base):
    action: Literal["remember_content"]
    selector: Selector = "main"


class AssertContentChanged(_Base):
    """The text of the element must differ from the remembered text (e.g. after choosing a tab)."""
    action: Literal["assert_content_changed"]
    selector: Selector = "main"


class CaptureScreenshot(_Base):
    action: Literal["capture_screenshot"]
    name: str = Field(default="step", max_length=60)
    full_page: bool = False


class CheckResponsive(_Base):
    action: Literal["check_responsive"]
    viewports: list[Literal["desktop", "tablet", "mobile"]] = Field(default_factory=lambda: ["desktop", "tablet", "mobile"])


Action = Annotated[
    Union[Navigate, Click, ClickRandom, ClickAndDownload, Fill, Select, Check, Submit, WaitFor, AssertText, AssertVisible, AssertUrl,
          AssertStatus, AssertNoConsoleErrors, AssertValidation, AssertPdf, RememberNumber, AssertNumber, AssertPdfLink,
          AssertHeader, RememberContent, AssertContentChanged, CaptureScreenshot, CheckResponsive],
    Field(discriminator="action"),
]
ACTION_NAMES = ["navigate", "click", "click_random", "click_and_download", "fill", "select", "check", "submit", "wait_for", "assert_text",
                "assert_visible", "assert_url", "assert_status", "assert_no_console_errors",
                "assert_validation", "assert_pdf", "remember_number", "assert_number", "assert_pdf_link",
                "assert_header", "remember_content", "assert_content_changed",
                "capture_screenshot", "check_responsive"]


class TestCase(BaseModel):
    __test__ = False  # not a pytest class
    model_config = {"extra": "ignore"}
    id: str = Field(max_length=40)
    title: str = Field(max_length=200)
    kind: Literal["positive", "negative"]
    steps: list[Action] = Field(min_length=1, max_length=40)
    expected: str = Field(default="", max_length=300, description="What should happen, in plain words")
    severity: Literal["error", "warning"] = "error"   # how serious a failure is
    commit: str = ""                                  # commit this case was written for


class PolicyViolation(Exception):
    """A step that the safety rules do not allow. The case is reported as 'blocked'."""


def check_test_value(value: str, negative: bool = False) -> str | None:
    """QA test-data convention for typed values. Returns a problem description or None."""
    v = value.strip()
    if v == "":
        return None  # empty-field (negative) tests
    emails = EMAIL_RE.findall(v)
    if any(e.lower() != QA_EMAIL for e in emails):
        return f"email addresses must be {QA_EMAIL} (got '{emails[0]}')"
    if v.lower() == QA_EMAIL or NUMERIC_RE.match(v):
        return None  # the QA mailbox, or a number / phone / date
    if not TEST_PREFIX_RE.match(v):
        return f"typed text must start with 'test' or 'tester' (got '{v[:40]}')"
    return None


def test_value_for(f: dict) -> str | None:
    """QA test data that fits a field, or None when there is no safe value."""
    t, name = f["type"], (f["name"] + f["label"]).lower()
    if t == "email" or "mail" in name:
        return QA_EMAIL
    if t == "tel" or "phone" in name:
        return "5550100123"
    if t == "number":
        return "1"
    if "zip" in name or "postal" in name:
        return "75701"
    if t == "url":
        return None
    if t == "textarea":
        return "test automation message, please ignore"
    if t in ("text", "search"):
        if "company" in name or "organi" in name:
            return "test Company"
        if "name" in name:
            return "tester QA"
        return "test automation"
    return None


test_value_for.__test__ = False  # not a pytest function


def check_field_value(field_type: str, field_name: str, value: str, negative: bool) -> str | None:
    """Rules that depend on the real field found on the page."""
    ftype, name = (field_type or "").lower(), (field_name or "").lower()
    if ftype in ("password", "file", "hidden"):
        return f"'{ftype}' fields are never filled by tests"
    is_email = ftype == "email" or "mail" in name
    if is_email and value.strip() and value.strip().lower() != QA_EMAIL and not negative:
        return f"email fields must use {QA_EMAIL} (mark the step negative for invalid-format tests)"
    return check_test_value(value, negative)


def validate_case(case: TestCase, env: Env) -> list[str]:
    """Static checks before execution. An empty list means the case may run."""
    problems: list[str] = []
    for i, step in enumerate(case.steps, 1):
        where = f"step {i} ({step.action})"
        path = getattr(step, "path", None)
        if path and DANGEROUS_GET.match(path.split("?")[0]):
            problems.append(f"{where}: {path} changes site state and is never opened")
        sel = getattr(step, "selector", None)
        if sel and re.search(r"javascript:|<script", sel, re.I):
            problems.append(f"{where}: selector is not allowed")
        if isinstance(step, Fill):
            issue = check_test_value(step.value, step.negative)
            if issue:
                problems.append(f"{where}: {issue}")
        if isinstance(step, Select) and EMAIL_RE.search(step.value) and step.value.lower() != QA_EMAIL:
            problems.append(f"{where}: email addresses must be {QA_EMAIL}")
        if isinstance(step, Submit) and env == "live":
            problems.append(f"{where}: LIVE is read-only, forms are only submitted on dev")
    return problems


def describe(step) -> str:
    """One step in plain words, for testers."""
    s = step
    texts = {
        "navigate": lambda: f"Open the page {s.path}",
        "click": lambda: f"Click “{s.selector}”",
        "click_random": lambda: f"Select a random item ({s.selector})",
        "click_and_download": lambda: f"Download {s.label or ('PDF' if s.expect_pdf else 'file')} using “{s.selector}”",
        "fill": lambda: f"Type “{s.value[:60]}” in {s.selector}" if s.value else f"Leave {s.selector} empty",
        "select": lambda: f"Choose “{s.value}” in {s.selector}",
        "check": lambda: f"{'Tick' if s.checked else 'Untick'} {s.selector}",
        "submit": lambda: "Send the form",
        "wait_for": lambda: "Wait until the page is ready",
        "assert_text": lambda: f"Check that the text “{s.text}” is {'shown' if s.present else 'not shown'}",
        "assert_visible": lambda: f"Check that {s.selector} is {'visible' if s.visible else 'hidden'}",
        "assert_url": lambda: f"Check that the address contains “{s.contains}”",
        "assert_status": lambda: f"Check that the server answers {s.equals}" if s.equals else "Check that the page opens without an error",
        "assert_no_console_errors": lambda: "Check that the page has no JavaScript errors",
        "assert_validation": lambda: f"Check that the form {'accepts' if s.expect_valid else 'refuses'} this data",
        "assert_pdf": lambda: f"Check that {s.path} is a real PDF",
        "remember_number": lambda: "Note the number shown on the page",
        "assert_number": lambda: {"less": "Check that the number went down", "greater": "Check that the number went up",
                                  "equal": "Check that the number is back to the first value",
                                  "different": "Check that the number changed"}[s.compare],
        "assert_pdf_link": lambda: "Check that the PDF link gives a real PDF",
        "assert_header": lambda: f"Check that the header {s.name.replace('|', ' or ')} " + (
            "is not sent" if not s.present else "has the value from the commit" if s.equals else "is sent"),
        "remember_content": lambda: "Note what the page shows now",
        "assert_content_changed": lambda: "Check that the page content changed",
        "capture_screenshot": lambda: "Take a screenshot",
        "check_responsive": lambda: "Check the layout on " + ", ".join(s.viewports),
    }
    return s.note or texts[s.action]()


def dsl_reference() -> str:
    """Compact description of the DSL for AI prompts."""
    return (
        "Actions (JSON objects with an 'action' field; optional 'note'):\n"
        "- navigate {path}                      open a site-relative path\n"
        "- click {selector}                     CSS selector (or Playwright text=... / role=...)\n"
        "- click_random {selector}              pick and click a random visible match (records which one)\n"
        "- click_and_download {selector, expect_pdf, label}  click and verify a real browser download (saves file metadata)\n"
        "- fill {selector, value, negative}     type into a field\n"
        "- select {selector, value}             choose a <select> option by value or label\n"
        "- check {selector, checked}            tick/untick a checkbox or radio\n"
        "- submit {selector}                    submit a form (DEV only; skipped if the form has a CAPTCHA)\n"
        "- wait_for {selector?, ms?}            wait for an element or up to 5000 ms\n"
        "- assert_text {text, selector?, present}\n"
        "- assert_visible {selector, visible}\n"
        "- assert_url {contains}\n"
        "- assert_status {equals? | below?}     HTTP status of the last navigation (default: below 400)\n"
        "- assert_no_console_errors {}\n"
        "- assert_validation {selector, expect_valid}  HTML5 validation of a form WITHOUT submitting\n"
        "- assert_pdf {path}                    the URL must return a real PDF\n"
        "- remember_number {selector, name}      store a number shown on the page (e.g. a product total)\n"
        "- assert_number {selector, name, compare}  compare: less|greater|equal|different vs the stored number\n"
        "- assert_pdf_link {selector}           the first matching link must return a real PDF\n"
        "- assert_header {name, present, equals?}  HTTP response header of the last opened page\n"
        "- remember_content {selector}          remember the text of an element (default: main)\n"
        "- assert_content_changed {selector}    that text must be different now\n"
        "- capture_screenshot {name, full_page}\n"
        "- check_responsive {viewports}         layout audit at desktop/tablet/mobile\n"
        f"Test-data rules (enforced, violations are rejected): every email value is exactly {QA_EMAIL}; "
        "every other typed value starts with the separate word 'test' or 'tester', like 'test abc' or 'test-abc', never 'testabc' (numbers, phones and dates are fine); "
        "set negative=true for deliberately invalid values such as 'tester-not-an-email'. "
        "Never type passwords. Never try to solve or bypass a CAPTCHA."
    )
