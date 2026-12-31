"""Robroy Rewards: send a gift, claim it with the private link. The office of the client must not get test emails by accident."""
from types import SimpleNamespace as NS

import pytest

from backend.app import intent
from backend.app.agents import base, coordinator, rewards, specialists
from backend.app.agents.rewards import pick_product, why_not_send
from backend.app.browser import LoginResult, gift_blocked
from backend.app.config import load_sites
from backend.app.executor import CaseResult
from backend.app.knowledge import match_workflows

SITES = load_sites()
SITE = SITES["loyalty"]
HOST = SITE.dev_url


def test_only_the_rewards_site_has_the_area():
    assert "rewards" in base.AGENT_NAMES and "rewards" in base.AGENT_TITLES and "rewards" in specialists.REGISTRY
    assert [k for k, s in SITES.items() if coordinator.site_supports(s, "rewards")] == ["loyalty"]
    assert SITE.routes.gift_office_ok is False
    assert "rewards" in {a.agent for a in coordinator.rules_from_prompt("", SITE, intent.Intent(whole=True)).assignments}


@pytest.mark.parametrize("words", ["test /sendagift", "test the send a gift form", "check the magic link of the customer", "test the reward emails"])
def test_the_words_of_a_tester_find_the_flow(words):
    assert [w.id for w in match_workflows(words, SITE)][:1] == ["send_a_gift"]
    assert [a.agent for a in coordinator.rules_from_prompt(words, SITE).assignments] == ["rewards"]
    assert "send_a_gift" not in [w.id for w in match_workflows(words, SITES["stahlin"])]


def test_the_name_of_the_site_alone_is_not_the_gift_flow():
    assert not match_workflows("test robroy rewards", SITE)


def test_no_test_gift_reaches_a_real_mailbox():
    assert "marketing@robroy.com" in why_not_send(["marketing@robroy.com", "dds@encoretma.com"], False, False)
    assert "could not be read" in why_not_send([], False, False)             # not knowing is a reason not to send
    assert why_not_send(["x@notencoretma.com"], False, False)                # only the exact domain counts
    assert why_not_send(["dds@encoretma.com"], False, False) == ""
    assert why_not_send(["marketing@robroy.com"], True, False) == why_not_send(["marketing@robroy.com"], False, True) == ""


@pytest.mark.parametrize("method,url,blocked", [
    ("POST", f"{HOST}/sendagift", True), ("POST", f"{HOST}/sendagift/?x=1", True), ("POST", f"{HOST}/appreciations/abc", True),
    ("POST", f"{HOST}/sendagift?ajax_form=1&_wrapper_format=drupal_ajax", False), ("GET", f"{HOST}/sendagift", False), ("POST", f"{HOST}/user/login", False)])
def test_no_other_test_can_send_a_gift(method, url, blocked):
    assert bool(gift_blocked(SITE, method, url)) is blocked
    assert gift_blocked(SITES["stahlin"], method, url) == ""


def test_no_product_is_taken_that_starts_the_stock_warning():
    def p(title, stock, limit, choices=()): return {"title": title, "stock": stock, "limit": limit, "choices": [{"name": n, "stock": s} for n, s in choices]}
    assert pick_product([p("a", 6, 5), p("b", 0, 0)]) is None                # 6 - 1 = 5 is the limit: the warning goes out
    assert pick_product([p("a", 6, 5), p("c", 7, 5)])[0]["title"] == "c"
    assert pick_product([p("shirt", 20, 5, [("S", 6), ("M", 7)])])[1] == "M"  # the size counts, not the sum
    assert pick_product([p("a", 6, 5)], office_ok=True)[0]["title"] == "a"


async def _run(monkeypatch, env="dev", login=True, office=("marketing@robroy.com",)):
    ran, sessions = [], []

    async def fake(ctx, session, agent, number, title, expected, path, work, **kw):
        ran.append(number.removeprefix("rewards-"))
        return CaseResult(id=number, title=title, kind="positive", env=env, agent=agent, status="passed")

    async def session(*a, **k):
        async def nothing(*a): return LoginResult(True)
        sessions.append(NS(login=nothing, close=nothing, send_gifts=False))
        return sessions[-1]

    async def found(admin): return list(office), False
    async def log(admin, after=0): return []
    monkeypatch.setattr(rewards, "run_flow", fake)
    monkeypatch.setattr(rewards, "_office", found)
    monkeypatch.setattr(rewards, "_read_log", log)
    monkeypatch.setattr(rewards, "get_credentials", lambda *a: NS(usable=login))
    res = await rewards.rewards_agent(NS(site=SITE, envs=[env], focus="", bm=NS(session=session), emit=None))
    return ran, sessions, [f.title + f.detail for f in res.findings]


async def test_nothing_is_sent_on_live_without_login_or_to_the_client(monkeypatch):
    public = ["closed", "wrong-link", "lists"]
    ran, sessions, notes = await _run(monkeypatch, env="live")
    assert ran == public and "read-only" in notes[0]
    ran, sessions, notes = await _run(monkeypatch, login=False)
    assert ran == public and "No admin login" in notes[0]
    ran, sessions, notes = await _run(monkeypatch)
    assert ran == public + ["form", "preview-appreciation", "preview-recent", "preview-custom"] and "marketing@robroy.com" in notes[0]
    assert not any(s.send_gifts for s in sessions)


async def test_the_gift_is_sent_when_only_we_get_the_emails(monkeypatch):
    ran, sessions, notes = await _run(monkeypatch, office=("dds@encoretma.com",))
    assert ran[-1] == "send" and all(s.send_gifts for s in sessions)
    assert "Claiming the gift was not tested" in notes[0]                    # no link came back: said, not guessed
