"""Fixed tests that must look at the page before they decide what to do next (a list that only some sites show, a
video that is locked or not). Everything typed or sent still goes through the same safety checks as the JSON tests."""
from __future__ import annotations

import time

from .. import dsl
from ..browser import CAPTCHA_SELECTOR
from ..executor import CaseResult, StepResult, _attempt, observe
from .base import AgentContext, own_block, record_case


class Stop(Exception):
    """Ends the test. status: failed | skipped | blocked."""
    def __init__(self, reason: str, status: str = "failed"):
        super().__init__(reason)
        self.status = status


class Flow:
    def __init__(self, session, case: CaseResult):
        self.session, self.case, self.page = session, case, session.page

    async def step(self, text: str, work):
        """`work` is something to wait for. Its answer is shown as the detail when it is a text."""
        try:
            value = await work
        except Exception as exc:
            reason = str(exc).splitlines()[0][:240] or type(exc).__name__
            status = exc.status if isinstance(exc, Stop) else "failed"
            shot = await self.session.screenshot(f"{self.case.id}-{status}") if status == "failed" else ""
            self.case.steps.append(StepResult("flow", status, reason, screenshot=shot, text=text))
            raise exc if isinstance(exc, Stop) else Stop(f"{text}: {reason}") from exc
        self.case.steps.append(StepResult("flow", "passed", value if isinstance(value, str) else "", text=text))
        return value

    async def do(self, action: str, note: str, **values) -> None:
        """One step of the normal test language, with its safety checks."""
        case = dsl.TestCase.model_validate({"id": self.case.id, "title": self.case.title, "kind": self.case.kind, "steps": [{"action": action, "note": note, **values}]})
        if problems := dsl.validate_case(case, self.session.env):
            raise Stop("; ".join(problems), "blocked")
        result = await _attempt(self.session, case, case.steps[0], len(self.session.console_errors), "rules")
        self.case.steps.append(result)
        if result.status != "passed":
            raise Stop(f"{result.text}: {result.detail}", result.status)

    def note(self, text: str, detail: str = "") -> None:
        self.case.steps.append(StepResult("flow", "skipped", detail, text=text))

    async def open(self, path: str) -> None:
        try:
            await self.do("navigate", f"Open the page {path}", path=path)
        except Stop:            # one slow moment of the server is not a fault of the page
            await self.page.wait_for_timeout(8000)
            self.case.steps.pop()
            await self.do("navigate", f"Open the page {path}", path=path)
        if (self.session.last_status or 500) >= 400:
            raise Stop(f"{path} answers with HTTP {self.session.last_status}")

    async def fill_form(self, form: str, leave: tuple[str, ...] = ()) -> None:
        """Fills every visible field of the form with QA test data. `leave`: names of fields the site fills by itself."""
        found = None
        for f in (await observe(self.session)).get("forms", []):
            if await self._same(f["selector"], form):
                found = f
                break
        if not found:
            raise Stop(f"The fields of the form {form} could not be read")
        for f in found["fields"]:
            if f["name"] in leave or not await self.page.locator(f["selector"]).first.is_visible():
                continue
            label = f.get("label") or f["name"]
            if f["type"] in ("checkbox", "radio"):
                if f["required"]:
                    await self.do("check", f"Tick {label}", selector=f["selector"])
            elif f["type"] == "select":
                options = [o for o in f.get("options", []) if o and not o.startswith("-")]
                if options and f["required"]:
                    await self.do("select", f"Choose {label}", selector=f["selector"], value=options[-1])
            elif (value := dsl.test_value_for(f)) is not None:
                await self.do("fill", f"Fill {label}", selector=f["selector"], value=value)

    async def _same(self, a: str, b: str) -> bool:
        try:
            other = await self.page.locator(b).first.element_handle(timeout=3000)
            return await self.page.locator(a).first.evaluate("(x, y) => x === y", other, timeout=3000)
        except Exception:
            return False

    async def send(self, form: str, button: str = "") -> bool:
        """Sends the form on Dev. `button`: for forms with several buttons. False = not sent, because of Live or a CAPTCHA, and the report says so."""
        if self.session.env != "dev":
            self.note("The form is not sent on Live", "Live is read-only.")
            return False
        if await self.page.locator(form).first.locator(CAPTCHA_SELECTOR).count():
            self.note("The form is not sent", "It is protected by a CAPTCHA, which is never bypassed. Please send it once by hand.")
            return False
        await self.do("submit", "Send the form", selector=f"{form} {button}" if button else form)
        return True


async def run_flow(ctx: AgentContext, session, agent: str, number: str, title: str, expected: str, path: str, work, *, kind: str = "positive", severity: str = "error") -> CaseResult:
    """work(flow) does the test. A text as its answer = passed with a remark."""
    started, mark = time.monotonic(), len(session.blocked)
    case = CaseResult(id=f"{number}-{session.env}", title=title, kind=kind, env=session.env, agent=agent, source="rules", expected=expected, severity=severity, url=path)
    try:
        await work(Flow(session, case))
    except Stop as stop:
        case.status, case.reason = stop.status, str(stop)[:400]
    except Exception as exc:
        case.status, case.reason = "failed", str(exc).splitlines()[0][:300]
    own_block(session, mark, case)
    failed = next((s.screenshot for s in case.steps if s.status == "failed" and s.screenshot), "")
    case.screenshot = failed or await session.screenshot(case.id)
    case.seconds = round(time.monotonic() - started, 1)
    await record_case(ctx.emit, case)
    return case
