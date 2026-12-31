"""Quick Submittal is its own flow, and a flow the tool knows needs no questions."""
import pytest

from backend.app import clarify, dsl, llm, orchestrator
from backend.app.agents.quick_submittal import judge_log, judge_saved, log_entries, quick_submittal_cases
from backend.app.config import load_sites
from backend.app.intent import understand
from backend.app.knowledge import match_workflows

REQUEST = "In the rocketrack dev site test the Quick submital functionality backend working flows"


@pytest.mark.parametrize("text", [REQUEST, "test quick submittal", "Quick-Submittal PDF download"])
def test_quick_submittal_is_not_the_mycatalog_flow(text):
    sites = load_sites()
    for key in ("rocketrack", "plastibond", "stainless", "ecn-korns", "stahlin"):
        assert [w.id for w in match_workflows(text, sites[key])] == ["quick_submittal"], key
    assert [w.id for w in match_workflows("test the product catalog PDF download flow", sites["rocketrack"])] == ["catalog_pdf_download"]


async def _ask(monkeypatch, prompt, chosen):
    calls = []

    async def fake(model, system, user, **kw):
        calls.append(user)
        return clarify._AiQuestions(questions=[clarify.Question(id="x", question="What should be in the PDF?")])
    monkeypatch.setattr(llm, "available", lambda *a: True)
    monkeypatch.setattr(llm, "complete_json", fake)
    sites = load_sites()
    return await clarify.questions_for(prompt, understand(prompt, [], sites), sites, chosen, []), calls


async def test_a_known_flow_is_not_questioned(monkeypatch):
    questions, calls = await _ask(monkeypatch, REQUEST, ["rocketrack"])
    assert questions == [] and calls == []                      # the AI model is not even asked
    questions, _ = await _ask(monkeypatch, "test the quick submittal", [])
    assert [q.id for q in questions] == ["site"]                # only what is really missing
    questions, calls = await _ask(monkeypatch, "test the products filter", ["rocketrack"])
    assert calls and questions                                  # other requests may still get questions


def test_the_dashboard_names_the_flow():
    assert "Quick Submittal" in str(orchestrator.interpret(REQUEST, ["rocketrack"], "custom", "dev", ["custom"]))


def test_forms_are_sent_on_dev_only_and_follow_the_safety_rules():
    families = ["/quick-submittal/food-grade", "/quick-submittal/industrial"]
    for env, sending in (("dev", 3), ("live", 0)):     # one of them without an email address: it must be refused
        cases = quick_submittal_cases(families, env, "1")
        assert sum(isinstance(s, dsl.Submit) for c in cases for s in c.steps) == sending
        assert [dsl.validate_case(c, env) for c in cases] == [[]] * len(cases)


ROW = '<tr class="dblog-{}"><td></td><td>{}</td><td>12/29/2026 - 03:03</td><td><a href="/admin/reports/dblog/event/{}">{}</a></td></tr>'


def test_the_log_proves_saving_and_emails():
    rows = [("info", "rest", 1, "Created entity product_document_request with ID 773."),
            ("info", "reroute_email", 2, "An email (ID: robroy_products_admin_notification) was…"),
            ("info", "reroute_email", 3, "An email (ID: robroy_products_quick_submittal) was…")]
    parsed = log_entries("<table><tbody>" + "".join(ROW.format(*r) for r in rows) + "</tbody></table>")
    assert [r["id"] for r in parsed] == [1, 2, 3]
    assert {s.status for s in judge_log(parsed, 1)} == {"passed"}
    assert [s.status for s in judge_log(parsed, 2)] == ["failed", "passed", "failed", "passed"]      # one request is missing
    assert judge_log(parsed[:1], 1)[1].status == "skipped"                                          # no email log: not a pass
    broken = log_entries("<table><tbody>" + ROW.format("error", "php", 4, "Error: x") + "</tbody></table>")
    assert judge_log(broken, 0)[-1].status == "failed"


def test_saving_is_proven_by_the_answer_of_the_site():
    ok = {"status": 201, "id": "7"}
    status = lambda answers, sent: [s.status for s in judge_saved(answers, sent)]
    assert status([ok, ok], 2) == ["passed"]
    assert status([ok], 2) == ["failed"]                                     # one is missing
    assert status([ok, ok], 1) == ["failed"]                                 # one too many, for example the empty email address
    assert status([{"status": 201, "id": ""}], 1) == ["failed", "failed"]    # no number: not proven
    assert status([ok, {"status": 500, "id": ""}], 2) == ["failed", "failed"]


@pytest.mark.parametrize("errors,tries,opens", [(1, 2, True), (9, 4, False)])
async def test_a_short_loss_of_our_own_connection_is_no_fault_of_the_site(monkeypatch, errors, tries, opens):
    from backend.app import browser as b
    monkeypatch.setattr(b, "OFFLINE_WAITS", (0, 0, 0))
    calls = []

    class Page:
        async def goto(self, url, wait_until):
            calls.append(url)
            if len(calls) <= errors:
                raise RuntimeError("Page.goto: net::ERR_NAME_NOT_RESOLVED at " + url)
            return type("R", (), {"status": 200})()
    session = b.SiteSession.__new__(b.SiteSession)
    monkeypatch.setattr(b.SiteSession, "url", lambda self, path: "https://x.test" + path)
    session.page, session.sending = Page(), set()
    if opens:
        assert await session.goto("/a") == 200
    else:
        with pytest.raises(b.NavigationError):
            await session.goto("/a")
    assert len(calls) == tries
