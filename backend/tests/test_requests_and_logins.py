"""Encrypted logins, protection against other websites, own requests and the questions back."""
import yaml

from backend.app import config, orchestrator, vault
from backend.app.agents.coordinator import rules_from_request
from backend.app.clarify import fixed_questions
from backend.app.config import Credentials, load_sites
from backend.app.intent import understand
from backend.app.settings import settings


def test_logins_are_encrypted_and_plain_ones_get_locked(tmp_path):
    path = tmp_path / "credentials.yaml"
    path.write_text(yaml.safe_dump({"stahlin": {"dev": {"username": "editor", "password": "plain-secret"}}}))
    assert config.lock_plain_credentials(path) == 1
    text = path.read_text()
    assert "plain-secret" not in text and "editor" not in text
    assert path.stat().st_mode & 0o077 == 0 and settings.key_file.stat().st_mode & 0o077 == 0
    token = yaml.safe_load(text)["stahlin"]["dev"]["locked"]
    assert vault.unlock(token) == ("editor", "plain-secret")
    assert vault.unlock("not-a-token") == ("", "")
    assert config.lock_plain_credentials(path) == 0


def test_requests_from_other_websites_are_refused(client):
    body = {"prompt": "", "sites": ["stahlin"], "scopes": ["latest"]}
    assert client.post("/api/interpret", json=body).status_code == 200
    assert client.post("/api/interpret", json=body, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/interpret", json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/meta", headers={"Host": "evil.example"}).status_code == 403
    ok = client.get("/api/meta")
    assert ok.headers["cache-control"] == "no-store" and ok.headers["x-frame-options"] == "DENY"


def test_questions_until_the_request_is_clear(client):
    ask = {"prompt": "We built a new page with a form", "sites": [], "scopes": ["custom"]}
    ids = [q["id"] for q in client.post("/api/clarify", json=ask).json()["questions"]]
    assert ids == ["site", "page", "content", "form"]
    ask["answers"] = [{"id": i, "question": i, "answer": a, "round": 1} for i, a in
                      zip(ids, ["Stahlin", "/request-a-demo", '"Request a demo"', "A thank-you message is shown"])]
    assert client.post("/api/clarify", json=ask).json()["questions"] == []
    plan = client.post("/api/interpret", json=ask).json()
    assert plan["sites"] == ["stahlin"] and "/request-a-demo" in plan["what"]


def test_clear_requests_get_no_fixed_questions():
    sites = load_sites()
    prompt = "check the request headers of stahlin"
    assert fixed_questions(prompt, understand(prompt, [], sites), sites, ["stahlin"], set()) == []


def test_boxes_can_be_combined():
    both = orchestrator.interpret("", ["stahlin"], "", "both", ["latest", "complete"])
    assert both["mode"] == "full_site" and both["scopes"] == ["latest", "complete"]
    prompt = "new page /request-a-demo"
    plan = rules_from_request(prompt, load_sites()["stahlin"], understand(prompt, [], load_sites()))
    assert [a.agent for a in plan.assignments] == ["custom"] and plan.assignments[0].paths == ["/request-a-demo"]


def test_export_is_pdf_only_and_test_cases_are_listed(client):
    assert isinstance(client.get("/api/testcases").json()["runs"], list)
    paths = [r.path for r in client.app.routes if "export" in getattr(r, "path", "")]
    assert paths == ["/api/runs/{run_id}/export"]


async def test_ai_does_not_repeat_a_fixed_question(monkeypatch):
    from backend.app import clarify
    from backend.app.clarify import Question

    async def fake(model, *a, **k):
        return model(questions=[Question(id="x", question="What is the web address (URL) of the page?"), Question(id="y", question="Who may order samples?")])
    monkeypatch.setattr(clarify.llm, "available", lambda *a: True)
    monkeypatch.setattr(clarify.llm, "complete_json", fake)
    prompt, sites = "We built a new page on Stahlin", load_sites()
    got = [q.question for q in await clarify.questions_for(prompt, understand(prompt, [], sites), sites, ["stahlin"], [])]
    assert "Who may order samples?" in got and not any("URL" in q for q in got)


def test_a_request_without_a_login_stays_logged_out():
    from backend.app.agents.custom_agent import NO_LOGIN, page_rules
    for text in ("Do not log in.", "a visitor who is not logged in", "access without a login", "don't sign in", "as an anonymous visitor"):
        assert NO_LOGIN.search(text), text
    for text in ("log in and open the submittals", "MyCatalog as a logged in user", "the login page"):
        assert not NO_LOGIN.search(text), text
    closed = page_rules("live", [], closed=True)({}, "/admin/content")
    assert [c.kind for c in closed] == ["negative"] and closed[0].steps[1].equals == 403
