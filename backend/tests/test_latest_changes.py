"""Prompt reading, commits of one day, header rules, tester-facing report, logins and the content test."""
import datetime as dt
import os
import stat
import subprocess

import pytest
import yaml

from backend.app import config, intent, orchestrator, present
from backend.app.agents import coordinator
from backend.app.agents.base import AgentContext
from backend.app.agents.changes_agent import admin_paths_for, changed_controls, matching_routes, words_of
from backend.app.agents.content_agent import content_agent
from backend.app.agents.http_agent import header_rules, http_agent, pages_for
from backend.app.browser import BrowserManager, guard_decision
from backend.app.config import Routes, Site
from backend.app.git_mirror import GitMirror
from backend.tests.fake_drupal import ADMIN_PASS, ADMIN_USER, FakeSite

SITES = config.load_sites()


# ------------------------------------------------------------------ prompt
@pytest.mark.parametrize("prompt,sites,env,topics", [
    ("check the network tab request headers", [], "", ["http"]),
    ("check the stahlin site", ["stahlin"], "", []),
    ("chek stalhin contact form on live", ["stahlin"], "live", ["forms"]),
    ("Check HTTP headers of robroy stainless and compare live with dev", ["stainless"], "both", ["http"]),
    ("header and footer look wrong on Robroy Rewards", ["loyalty"], "", ["visual"]),
    ("create and delete content on plasti bond dev", ["plastibond"], "dev", ["content"]),
    ("Test the entire Stahlin site on Dev: check all product filters, contact forms and mobile layout", ["stahlin"], "dev", []),
])
def test_prompt_gives_site_environment_and_area(prompt, sites, env, topics):
    got = intent.read_prompt(prompt, SITES)
    assert (got.sites, got.env, got.topics) == (sites, env, topics)


def test_selected_site_wins_and_conflict_is_shown():
    got = orchestrator.interpret("check the headers of stahlin", ["attabox"], "full_site", "both")
    assert got["sites"] == ["attabox"] and "Stahlin" in got["notes"][0]
    assert orchestrator.interpret("check the headers of stahlin", [], "full_site", "both")["sites"] == ["stahlin"]
    assert orchestrator.interpret("check the headers", [], "full_site", "both")["sites"] == []


def test_dates_in_prompts():
    today = dt.date(2026, 12, 28)
    for text in ("commits of dec 21", "21 December changes", "changes of 2026-12-21", "December 21st, 2026"):
        assert intent.find_day(text, today) == "2026-12-21", text
    assert intent.find_day("yesterday's commits", today) == "2026-12-27"
    assert intent.find_day("dec 30", today) == "2025-12-30" and intent.find_day("test it", today) == ""


DAYS = [{"day": "2026-12-25", "commits": [{"subject": "Fix Industries tabs"}]},
        {"day": "2026-12-21", "commits": [{"subject": "Add HTTP security headers"}]}]


def test_choose_day_newest_chosen_or_matching_the_prompt():
    pick = lambda prompt, wanted="": intent.choose_day(DAYS, intent.read_prompt(prompt, {}), wanted)
    assert pick("")[0]["day"] == "2026-12-25"
    assert pick("check the request headers")[0]["day"] == "2026-12-21"
    assert pick("", "2026-12-21")[0]["day"] == "2026-12-21"
    day, why = pick("", "2026-12-24")
    assert day["day"] == "2026-12-25" and "no commits on 2026-12-24" in why


# ------------------------------------------------------------------ git: one day only
def _commit(repo, day, message, files):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    env = os.environ | {"GIT_AUTHOR_DATE": f"{day}T10:00:00", "GIT_COMMITTER_DATE": f"{day}T10:00:00"}
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", message], cwd=repo, check=True, env=env)


HEADER_FILE = "config/sync/http_response_headers.response_header.referrer_policy.yml"
REMOVE_FILE = "config/sync/remove_http_headers.settings.yml"
HEADER = {"status": True, "label": "Referrer-Policy", "name": "Referrer-Policy", "value": "strict-origin-when-cross-origin", "visibility": {}}
MODULE = "web/modules/custom/shop"


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    _commit(path, "2026-12-01", "Start", {"composer.lock": "{}", "a.txt": "1"})
    subprocess.run(["git", "checkout", "-qb", "dev"], cwd=path, check=True)
    _commit(path, "2026-12-20", "Old theme work", {"web/themes/custom/main/old.css": "a{}"})
    _commit(path, "2026-12-21", "Add HTTP headers", {HEADER_FILE: yaml.safe_dump(HEADER), REMOVE_FILE: yaml.safe_dump({"headers_to_remove": ["X-Generator"]})})
    _commit(path, "2026-12-25", "Fix request list", {
        f"{MODULE}/src/RequestListBuilder.php": "<?php class RequestListBuilder {}",
        f"{MODULE}/src/Entity/Request.php": '"list_builder" = "Drupal\\shop\\RequestListBuilder", "collection" = "/admin/structure/request",'})
    return path


def _site(repo, dev="", live="", **routes):
    return Site(key="fake", name="Fake Brand", git_repo_ssh=str(repo), dev_branch="dev", live_branch="main", dev_url=dev, live_url=live,
                routes=Routes(**routes))


async def test_only_the_commits_of_one_day_are_read(repo, tmp_path):
    mirror = GitMirror(_site(repo), tmp_path / "m")
    await mirror.sync()
    days = await mirror.commit_days()
    assert [d["day"] for d in days] == ["2026-12-25", "2026-12-21", "2026-12-20", "2026-12-01"]
    assert days[0]["commits"][0]["branches"] == ["dev"] and days[-1]["commits"][0]["branches"] == ["dev", "live"]
    cs = await mirror.changes_on(days[1])
    assert cs.day == "2026-12-21" and sorted(f["path"] for f in cs.files) == [HEADER_FILE, REMOVE_FILE]
    plan = coordinator.rules_from_latest(cs, _site(repo))
    assert [a.agent for a in plan.assignments] == ["changes", "http"]
    assert await admin_paths_for(mirror, f"{MODULE}/src/RequestListBuilder.php") == ["/admin/structure/request"]


async def test_prompt_about_headers_runs_nothing_else(repo, tmp_path):
    mirror = GitMirror(_site(repo), tmp_path / "m")
    await mirror.sync()
    cs = await mirror.changes_on((await mirror.commit_days())[1], "why")
    plan, _ = await coordinator.make_plan(_site(repo, catalog="/products", forms=["/contact"]), "recent_changes", "check the request headers", cs)
    assert [a.agent for a in plan.assignments] == ["http"]


def test_commit_words_find_the_page():
    commit = {"subject": "Fix Industries category tabs with Better Exposed Filters 8", "files": ["web/themes/custom/x/js/global.js"]}
    routes = ["/", "/industries", "/blogs/robroy-industries-two-category-wins", "/products"]
    assert matching_routes(words_of(commit), routes) == ["/industries"]


def test_changed_click_handler_gives_the_list_to_click():
    source = "\n".join(["x"] * 5 + ["const $list = $('<ul class=\"custom-filter-list\"></ul>');", "$list.on('click', 'a', function (e) {", "  go();", "});"])
    assert changed_controls(source, "@@ -8,1 +8,1 @@\n-old\n+  go();") == ["custom-filter-list"]
    assert changed_controls("a\nb\nc", "@@ -2 +2 @@") == []


def test_header_rules_and_their_pages():
    rules = header_rules({HEADER_FILE: yaml.safe_dump(HEADER | {"visibility": {"request_path": {"negate": True, "pages": "/literature\n/node/7"}}}),
                          REMOVE_FILE: "headers_to_remove: [X-Generator]", "gone.yml": ""})
    assert [(r["name"], r["value"]) for r in rules] == [("Referrer-Policy", "strict-origin-when-cross-origin"), ("X-Generator", None)]
    assert pages_for(rules[0], ["/", "/literature"]) == ["/"]
    assert pages_for(rules[0] | {"negate": False}, ["/"]) == ["/literature"]


# ------------------------------------------------------------------ report for testers
def test_report_groups_problems_and_says_where():
    def f(env, title, sev="error", cat="routing", detail="", **kw):
        return {"agent": "routing", "env": env, "severity": sev, "category": cat, "title": title, "detail": detail, "url": "/x", "screenshot": f"{env}.png"} | kw
    rep = {"site": {"dev_url": "https://dev.x", "live_url": "https://live.x"}, "envs": ["dev", "live"], "cases": [], "sweep": {}, "health": {}, "visual": [],
           "agents": [{"agent": "routing", "title": "", "status": "done", "summary": "", "seconds": 5}],
           "findings": [f("dev", "/x (anonymous): HTTP 500", other_screenshot="same.png"),
                        f("dev", "JavaScript error: boom — on 3 pages (anonymous)", "warning", detail="Pages: /a, /b, /c"),
                        f("live", "JavaScript error: boom — on 2 pages (anonymous)", "warning", detail="Pages: /a, /b"),
                        f("dev", "Pages were not checked as admin on dev", "info", "skipped", "No admin login")],
           "timing": {"started": "2026-12-28T10:00:00+00:00", "finished": "2026-12-28T10:02:05+00:00"}}
    v = present.present(rep)["view"]
    assert [(i["title"], i["where"], i["new"]) for i in v["issues"]] == [
        ("The page crashes: /x", "Only on Dev", True), ("A script on the page stops with an error", "Dev and Live", False)]
    assert all(i["what"] and i["why"] and i["check"] and i["hint"] for i in v["issues"])  # every problem is fully explained
    assert v["issues"][0]["shots"] == {"dev": "dev.png", "live": "same.png"} and v["issues"][1]["pages"] == ["/a", "/b", "/c"]
    assert v["not_tested"][0]["envs"] == ["dev"] and v["timing"]["text"] == "2 min 5 sec"
    assert present.verdict(v) == "FAIL"


# ------------------------------------------------------------------ logins
async def test_logins_are_write_only_and_local_only(tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from backend.app import main
    from backend.app.settings import settings

    (tmp_path / "sites.yaml").write_text(yaml.safe_dump({"sites": {"fake": _site("g", "http://127.0.0.1:1").model_dump(exclude={"key"})}}))
    monkeypatch.setattr(settings, "config_dir", tmp_path)
    async with AsyncClient(transport=ASGITransport(app=main.app, client=("127.0.0.1", 1)), base_url="http://127.0.0.1") as c:
        assert (await c.put("/api/logins/fake/dev", json={"username": "qa", "password": "Sup3r!"})).json() == {"saved": True}
        meta = await c.get("/api/meta")
        assert meta.json()["sites"][0]["admin_dev"] is True and "Sup3r!" not in meta.text
        assert stat.S_IMODE((tmp_path / "credentials.yaml").stat().st_mode) == 0o600
        assert (await c.put("/api/logins/nope/dev", json={"username": "a", "password": "b"})).status_code == 404
        await c.delete("/api/logins/fake/dev")
        assert not config.get_credentials("fake", "dev").usable
    async with AsyncClient(transport=ASGITransport(app=main.app, client=("10.0.0.9", 1)), base_url="http://127.0.0.1") as c:
        assert (await c.put("/api/logins/fake/dev", json={"username": "a", "password": "b"})).status_code == 403


# ------------------------------------------------------------------ content test and headers in a real browser
def test_guard_opens_only_the_content_tests_own_pages():
    base, own = "https://d.x", {"/node/add/page", "/node/41/edit"}
    assert guard_decision("dev", "POST", base + "/node/41/edit", base, content_paths=own)[0]
    for env, path in (("dev", "/node/42/edit"), ("dev", "/node/41/delete"), ("dev", "/admin/modules"), ("live", "/node/41/edit"), ("live", "/node/add/page")):
        assert not guard_decision(env, "POST", base + path, base, content_paths=own)[0], (env, path)


class _Quiet:
    async def log(self, *a, **k): pass
    async def emit(self, *a, **k): pass


@pytest.fixture
def fakes(repo, tmp_path, monkeypatch):
    from backend.app.settings import settings

    dev, live = FakeSite(variant="dev").start(), FakeSite(variant="live").start()
    monkeypatch.setattr(settings, "config_dir", tmp_path)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    (tmp_path / "credentials.yaml").write_text(yaml.safe_dump({"fake": {"dev": {"username": ADMIN_USER, "password": ADMIN_PASS}}}))
    yield dev, live, _site(repo, dev.url, live.url)
    dev.stop(); live.stop()


@pytest.mark.browser
async def test_content_is_created_edited_and_always_deleted(fakes, tmp_path):
    dev, live, site = fakes
    async with BrowserManager(tmp_path / "run") as bm:
        ctx = AgentContext(site=site, envs=["dev", "live"], bm=bm, emit=_Quiet())
        res = await content_agent(ctx)
        assert [(c.title, c.status) for c in res.cases] == [("Create new content", "passed"), ("Edit the content", "passed"),
                                                            ("An empty title is refused", "passed"), ("Delete the content", "passed")]
        assert dev.app.state.nodes == {} and dev.app.state.node_log[0]["title"].startswith("test ") and not dev.app.state.node_log[0]["published"]
        dev.app.state.break_edit = True  # a failing check must not leave the test page behind
        res = await content_agent(ctx)
        assert [c.status for c in res.cases] == ["passed", "failed", "passed", "passed"] and dev.app.state.nodes == {}
        only_live = await content_agent(AgentContext(site=site, envs=["live"], bm=bm, emit=_Quiet()))
        assert only_live.status == "skipped"
    assert live.app.state.writes == []


@pytest.mark.browser
async def test_headers_are_checked_against_the_commit_and_live(fakes, tmp_path):
    dev, live, site = fakes
    mirror = GitMirror(site)
    await mirror.sync()
    cs = await mirror.changes_on((await mirror.commit_days())[1])
    async with BrowserManager(tmp_path / "run") as bm:
        res = await http_agent(AgentContext(site=site, envs=["dev", "live"], bm=bm, emit=_Quiet(), changes=cs))
    got = {(c.title, c.env): c.status for c in res.cases}
    assert got[("Referrer-Policy is sent with the value from the commit", "dev")] == "passed"
    assert got[("Referrer-Policy is sent with the value from the commit", "live")] == "skipped"  # not on the live branch yet
    assert got[("X-Generator is no longer sent", "dev")] == "passed"
    assert got[("Security header strict-transport-security is sent", "dev")] == "failed"
    assert got[("Headers of / are the same on Dev and Live", "dev")] == "failed"
    rows = {r["name"]: r["result"] for r in res.extra["headers"][0]["rows"]}
    assert rows["referrer-policy"] == "different" and rows["x-generator"] == "exposed" and rows["x-content-type-options"] == "ok"
    assert (tmp_path / "run" / res.extra["headers"][0]["screenshot"]).is_file()


@pytest.mark.browser
async def test_failed_tests_are_repeated_when_the_site_is_quiet(fakes, tmp_path):
    from backend.app.agents.base import AgentResult, case_findings
    from backend.app.agents.specialists import _case, _nav, _visible
    from backend.app.executor import CaseResult

    _, _, site = fakes

    def failed(title, selector):
        case = _case(title, "positive", [_nav("/"), _visible(selector)])
        case.id = title
        return CaseResult(id=title, title=title, kind="positive", env="dev", agent="catalog", status="failed", reason="slow", source="rules", test=case)

    class Emit(_Quiet):
        def child(self, *a): return self

    res = AgentResult("catalog", cases=[failed("was slow", "body"), failed("really broken", "#not-there")])
    res.findings = case_findings(res.cases)
    async with BrowserManager(tmp_path / "run") as bm:
        await orchestrator.recheck_failed(site, bm, [res], Emit())
    assert [c.status for c in res.cases] == ["passed", "failed"]
    assert [f.title for f in res.findings] == ["Positive test failed: really broken"] and "test" not in res.cases[1].as_dict()


async def test_ai_falls_back_to_the_next_model_when_one_is_overloaded(monkeypatch):
    from backend.app import llm
    from backend.app.settings import settings

    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(settings, "model_fast", "gemini/a")
    monkeypatch.setattr(settings, "model_fallback", ["gemini/b"])
    monkeypatch.setattr(llm, "_busy_until", {})
    asked = []

    async def fake(model, messages):
        asked.append(model)
        if model == "gemini/a":
            raise RuntimeError("503 high demand")
        return '{"problems": []}'

    monkeypatch.setattr(llm, "_complete", fake)
    from backend.app.report import _Explanations
    await llm.complete_json(_Explanations, "s", "u", tier="fast")
    await llm.complete_json(_Explanations, "s", "u", tier="fast")
    assert asked == ["gemini/a", "gemini/b", "gemini/b"]  # the busy model is skipped for a while
