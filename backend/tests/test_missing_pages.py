"""404 rule (real problem or guessed address) and one entry per problem."""
import pytest

from backend.app import missing, present
from backend.app.agents.base import AgentResult, case_findings
from backend.app.executor import CaseResult, StepResult
from backend.app.explain import page_problem

R404 = "HTTP status is 404, expected below 400 — The page is not found."
R200 = "HTTP status is 200, expected 404 — soft 404"


def case(title, url, env="dev", reason=R404, source="ai", **k):
    return CaseResult(id=title, title=title, kind="positive", env=env, agent="catalog", status="failed", reason=reason, source=source, url=url, **k)


class Emit:
    async def log(self, *a, **k): ...


class Bm:
    async def session(self, site, env, label=""):
        class S:
            name = env
            async def close(self): ...
        return S()


async def run(monkeypatch, cases, opens, links, envs=("dev", "live"), asked=()):
    async def fake_opens(session, path): return opens
    async def fake_links(session): return links
    monkeypatch.setattr(missing, "opens", fake_opens)
    monkeypatch.setattr(missing, "linked_paths", fake_links)
    res = AgentResult(agent="catalog", cases=cases, findings=case_findings(cases))
    await missing.check_missing_pages(None, Bm(), [res], list(envs), Emit(), list(asked))
    return res


@pytest.mark.parametrize("opens,links,reported", [
    (True, set(), True),              # missing on Dev only
    (False, {"/a/n-series"}, True),   # broken link
    (False, set(), False),            # guessed address
    (None, set(), True),              # Live did not answer: not hidden
    (False, None, True),              # links could not be read: not hidden
])
async def test_rule_for_pages_not_found(monkeypatch, opens, links, reported):
    res = await run(monkeypatch, [case("N-Series", "/a/n-series/")], opens, links)
    assert bool(res.findings) == reported and (res.cases[0].status == "skipped") != reported


async def test_named_clicked_and_single_site_pages_are_never_guessed(monkeypatch):
    assert (await run(monkeypatch, [case("A", "/new")], False, set(), asked=["/new"])).findings
    assert (await run(monkeypatch, [case("A", "/new", steps=[StepResult(action="click", status="passed")])], False, set())).findings
    assert (await run(monkeypatch, [case("A", "/new")], False, set(), envs=["dev"])).findings


async def test_page_only_on_dev_is_new_not_broken(monkeypatch):
    res = await run(monkeypatch, [case("A", "/new", env="live")], True, set())
    assert [(f.severity, f.category) for f in res.findings] == [("info", "not-released")]


def issues(cases, extra=()):
    rep = {"site": {}, "envs": ["dev", "live"], "cases": [c.as_dict() for c in cases], "sweep": {},
           "findings": [f.as_dict() for f in case_findings(cases)] + list(extra)}
    return present._issues(rep)


def test_repeated_problems_are_one_entry():
    routing = {"agent": "routing", "env": "live", "severity": "error", "category": "routing", "title": "/resources (anonymous): HTTP 404",
               "detail": "HTTP 404", "url": "/resources", "screenshot": "", "expected": ""}
    got = issues([case("Resources page loads", "/resources"), case("Resources section", "/resources", "live"), case("Other page", "/other"),
                  case("Unknown product URL returns 404 (not a crash)", "/system/404", reason="HTTP status is 200, expected 404", source="rules"),
                  case("Unknown product page returns 404", "/system/404", "live", R200),
                  case("Non-existent product path", "/system/404", reason="Test needs review: ok. Original: HTTP status is 200, expected 404"), case("Unknown blog page returns 404", "/blog/x", reason=R200)], [routing])
    assert sorted(i["title"] for i in got) == ["A wrong product address does not answer “not found”", "Check failed: Unknown blog page returns 404",
                                               "Page not found: /other", "Page not found: /resources"]
    assert all(i["where"] == "Dev and Live" for i in got if "/resources" in i["title"] or "wrong product" in i["title"])


def test_picture_remarks_about_the_blocked_banner_join_the_banner_entry():
    vision = {"agent": "visual", "env": "dev", "severity": "warning", "category": "vision", "title": "/ [tablet] Header", "url": "/", "screenshot": "",
              "detail": "The bar with 'Leading the Way' is missing on DEV.", "expected": ""}
    blocked = {"agent": "routing", "env": "dev", "severity": "warning", "category": "routing", "url": "/", "screenshot": "", "expected": "",
               "title": "Failed request: https://robroy.com/robroy_banner/public/banner.html (net::ERR_BLOCKED_BY_RESPONSE) — on 2 pages (anonymous)", "detail": "Pages: /, /products"}
    assert [i["title"] for i in issues([], [vision, blocked])] == [page_problem("robroy_banner")["title"]]
    assert len(issues([], [vision])) == 1 and "banner" not in issues([], [vision])[0]["title"]
