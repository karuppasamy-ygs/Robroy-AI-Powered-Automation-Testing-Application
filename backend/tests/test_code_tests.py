"""Tests that Claude writes from the code: what it may see, what it may not do, and how a failed one is judged."""
import json
from types import SimpleNamespace as NS

import anthropic
import pytest

from backend.app import dsl, llm
from backend.app.agents import code_tests as ct
from backend.app.agents.base import AgentContext
from backend.app.config import load_sites
from backend.app.executor import CaseResult
from backend.app.settings import settings

SITE = load_sites()["loyalty"]


def case(steps=None, **kw):
    return ct.WrittenTest(**({"id": "code-1", "title": "t", "kind": "negative", "place": "visitor",
                             "steps": steps or [{"action": "navigate", "path": "/x"}, {"action": "assert_status", "equals": 404}]} | kw))


def test_the_model_gets_no_customer_data():
    out = ct.clean("to: marketing@robroy.com dds@encoretma.com /appreciations/4e372a3d-b423-4ab1-91e8-976912e6a7b7")
    assert "robroy.com" not in out and "4e372a3d" not in out and dsl.QA_EMAIL in out


def test_a_written_test_may_not_send_and_must_check_something():
    nav = {"action": "navigate", "path": "/x"}
    assert ct.problems(case(), "dev") == []
    assert ct.problems(case([nav, {"action": "submit", "selector": "form"}, {"action": "assert_status"}]), "dev")
    assert ct.problems(case([nav]), "dev")
    assert ct.problems(case([{"action": "assert_status"}]), "dev")
    assert ct.problems(case([nav, {"action": "fill", "selector": "#a", "value": "John"}, {"action": "assert_status"}]), "dev")


def test_the_gift_link_is_filled_in():
    assert ct.with_link(case([{"action": "navigate", "path": "/appreciations/{gift}"}]), "abc").steps[0].path == "/appreciations/abc"


async def _judge(monkeypatch, tmp_path, verdict, second="passed"):
    results = iter(["failed", second])

    async def run_case(session, c, agent="", source="ai"):
        return CaseResult(id=c.id, title=c.title, kind=c.kind, env="dev", agent=agent, source=source, status=next(results), reason="found 200")

    async def look(session): return {}
    async def answer(*a, **k): return ct.Reviews(reviews=[verdict] if verdict else [])
    async def emit(*a, **k): return None
    monkeypatch.setattr(ct, "run_case", run_case)
    monkeypatch.setattr(ct, "observe", look)
    monkeypatch.setattr(llm, "complete_json", answer)
    ctx = AgentContext(site=SITE, envs=["dev"], bm=None, emit=NS(emit=emit, log=emit))
    ctx.options["written_store"] = tmp_path / "kept.json"
    tests = [case()]
    return (await ct.run_written(ctx, NS(blocked=[], env="dev"), tests, {}, "visitor"))[0], tmp_path / "kept.json"


async def test_a_proven_bug_stays_failed(monkeypatch, tmp_path):
    r, _ = await _judge(monkeypatch, tmp_path, ct.Review(case_id="code-1", verdict="website_bug", explanation="page() redirects"))
    assert r.status == "failed" and "page() redirects" in r.reason


async def test_a_wrong_test_is_repaired_and_kept(monkeypatch, tmp_path):
    r, kept = await _judge(monkeypatch, tmp_path, ct.Review(case_id="code-1", verdict="test_wrong", explanation="x", repaired=case(title="better")))
    assert r.status == "passed" and json.loads(kept.read_text())["tests"][0]["title"] == "better"


@pytest.mark.parametrize("verdict", [None, ct.Review(case_id="code-1", verdict="unclear", explanation="not sure"),
                                     ct.Review(case_id="code-1", verdict="test_wrong", explanation="x", repaired=case())])
async def test_what_is_not_proven_is_never_passed_or_a_defect(monkeypatch, tmp_path, verdict):
    r, _ = await _judge(monkeypatch, tmp_path, verdict, second="failed")
    assert r.status == "failed"


async def test_claude_request(monkeypatch):
    sent = {}
    reply = NS(stop_reason="end_turn", content=[NS(type="thinking"), NS(type="text", text="{}")])

    class Client:
        def __init__(self, **k): self.beta = NS(messages=self)
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None
        def stream(self, **k): sent.update(k); return self
        async def get_final_message(self): return reply
    monkeypatch.setattr(anthropic, "AsyncAnthropic", Client)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
    assert await llm._complete("anthropic/claude-opus-5-6", messages, "high") == "{}"
    assert sent["model"] == "claude-opus-5-6" and sent["output_config"] == {"effort": "high"}
    assert not {"temperature", "thinking"} & set(sent)
    assert sent["messages"][0]["content"][0]["source"] == {"type": "base64", "media_type": "image/png", "data": "QUJD"}
    reply.stop_reason = "refusal"
    with pytest.raises(llm.LLMError):
        await llm._complete("anthropic/claude-opus-5-6", messages)


async def test_github_being_away_does_not_stop_the_tests(monkeypatch):
    async def away(self): raise ct.GitError("ssh: Connection timed out")
    async def read(self, env, path): return "code"
    said = []
    async def log(text, **k): said.append(text)
    monkeypatch.setattr(ct.GitMirror, "sync", away)
    monkeypatch.setattr(ct.GitMirror, "read", read)
    assert await ct.read_code(SITE, "dev", ["a.php"], log) == {"a.php": "code"} and "GitHub could not be reached" in said[0]
