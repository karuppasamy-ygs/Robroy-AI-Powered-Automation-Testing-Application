"""Real Chromium against the fake Drupal site: executor, guardrails, health, sweep, visual and
the full run pipeline through the HTTP API."""
import asyncio
import json

import pytest
import pytest_asyncio
import yaml

from backend.app import config, db, dsl, executor, health, llm, orchestrator, report, sweep, visual
from backend.app.agents import base as agent_base
from backend.app.browser import BrowserManager
from backend.app.config import Credentials, Routes, Site
from backend.app.events import Emitter
from backend.tests.fake_drupal import ADMIN_PASS, ADMIN_USER, FakeSite

pytestmark = pytest.mark.browser
CREDS = Credentials(username=ADMIN_USER, password=ADMIN_PASS)


class Quiet:
    """Emitter stand-in for tests that do not need the database."""
    lines: list

    def __init__(self):
        self.lines = []

    async def log(self, message, level="info", **_):
        self.lines.append((level, message))

    async def emit(self, kind, message="", **_):
        self.lines.append((kind, message))


@pytest.fixture(scope="module")
def sites():
    dev, live = FakeSite(variant="dev", core="11.3.2").start(), FakeSite(variant="live", core="11.3.1", webform_version="6.3.0").start()
    yield dev, live
    dev.stop(); live.stop()


@pytest.fixture
def site(sites):
    dev, live = sites
    dev.app.state.writes.clear(); live.app.state.writes.clear(); dev.app.state.submissions.clear()
    return Site(key="fake", name="Fake Brand", git_repo_ssh="unused", dev_branch="dev", live_branch="main",
                dev_url=dev.url, live_url=live.url, subsystems=["rr_catalog", "webform"],
                admin_routes=["/admin/content", "/admin/reports/status"],
                routes=Routes(smoke=["/", "/products"], catalog="/products", search_url="/search/{term}", search_term="conduit",
                              forms=["/contact"], pdf=["/datasheet.pdf"], visual=["/"]))


@pytest_asyncio.fixture
async def bm(tmp_path):
    async with BrowserManager(tmp_path) as manager:
        yield manager


def case(steps, kind="positive", cid="t1"):
    return dsl.TestCase.model_validate({"id": cid, "title": "case", "kind": kind, "steps": steps})


# ------------------------------------------------------------------ executor + guardrails
async def test_positive_form_submission_on_dev_uses_qa_test_data(bm, site, sites):
    s = await bm.session(site, "dev")
    res = await executor.run_case(s, case([
        {"action": "navigate", "path": "/contact"},
        {"action": "fill", "selector": "#edit-name", "value": "tester QA"},
        {"action": "fill", "selector": "#edit-email", "value": "dds@encoretma.com"},
        {"action": "fill", "selector": "#edit-message", "value": "test automation message"},
        {"action": "assert_validation", "selector": "#webform-contact", "expect_valid": True},
        {"action": "submit", "selector": "#webform-contact"},
        {"action": "assert_text", "text": "Thank you"},
        {"action": "assert_status"},
        {"action": "capture_screenshot", "name": "done"}]))
    assert res.status == "passed", res.reason
    assert sites[0].app.state.submissions == [{"name": "tester QA", "email": "dds@encoretma.com", "company": "", "message": "test automation message"}]
    assert (bm.run_dir / res.steps[-1].screenshot).is_file()


async def test_negative_cases_empty_and_invalid_email_without_submitting(bm, site, sites):
    s = await bm.session(site, "dev")
    empty = await executor.run_case(s, case([{"action": "navigate", "path": "/contact"},
                                             {"action": "assert_validation", "selector": "#webform-contact", "expect_valid": False}], "negative"))
    bad_email = await executor.run_case(s, case([
        {"action": "navigate", "path": "/contact"},
        {"action": "fill", "selector": "#edit-name", "value": "tester QA"},
        {"action": "fill", "selector": "#edit-email", "value": "tester-not-an-email", "negative": True},
        {"action": "fill", "selector": "#edit-message", "value": "test msg"},
        {"action": "assert_validation", "selector": "#webform-contact", "expect_valid": False}], "negative"))
    assert empty.status == "passed" and "name" in empty.steps[-1].detail
    assert bad_email.status == "passed" and "email" in bad_email.steps[-1].detail
    assert sites[0].app.state.writes == []


async def test_non_qa_data_is_blocked_before_typing(bm, site):
    s = await bm.session(site, "dev")
    static = await executor.run_case(s, case([{"action": "navigate", "path": "/contact"},
                                              {"action": "fill", "selector": "#edit-name", "value": "John Smith"}]))
    assert static.status == "blocked" and not static.steps  # rejected before any step ran
    runtime = await executor.run_case(s, case([{"action": "navigate", "path": "/contact"},
                                               {"action": "fill", "selector": "#edit-email", "value": "tester QA"}]))
    assert runtime.status == "blocked" and "dds@encoretma.com" in runtime.reason
    assert await s.page.input_value("#edit-email") == ""


async def test_live_is_read_only_at_every_layer(bm, site, sites):
    live_app = sites[1].app
    s = await bm.session(site, "live")
    # 1. DSL: a submit step is rejected up front.
    res = await executor.run_case(s, case([{"action": "navigate", "path": "/contact"}, {"action": "submit", "selector": "#webform-contact"}]))
    assert res.status == "blocked" and "read-only" in res.reason
    # 2. Executor: clicking a submit button of a POST form is refused.
    res = await executor.run_case(s, case([
        {"action": "navigate", "path": "/contact"},
        {"action": "fill", "selector": "#edit-name", "value": "tester QA"},
        {"action": "fill", "selector": "#edit-email", "value": "dds@encoretma.com"},
        {"action": "fill", "selector": "#edit-message", "value": "test msg"},
        {"action": "click", "selector": "#edit-submit"}]))
    assert res.status == "blocked" and "read-only" in res.reason
    # 3. Network: even a request made behind the executor's back never leaves the browser.
    await s.goto("/contact")
    outcome = await s.page.evaluate("fetch('/contact', {method: 'POST', body: new FormData()}).then(r => 'sent', e => 'blocked')")
    assert outcome == "blocked" and any("read-only" in b for b in s.blocked)
    assert live_app.state.writes == []
    # GET forms (search) still work on live.
    res = await executor.run_case(s, case([{"action": "navigate", "path": "/products"},
                                           {"action": "fill", "selector": "#catalog-search [name=search]", "value": "test conduit"},
                                           {"action": "submit", "selector": "#catalog-search"}]))
    assert res.status == "blocked"  # 'submit' is never allowed on live, even for GET forms
    res = await executor.run_case(s, case([{"action": "navigate", "path": "/products"},
                                           {"action": "click", "selector": "#catalog-search button"},
                                           {"action": "assert_url", "contains": "search="}]))
    assert res.status == "passed", res.reason


async def test_captcha_form_is_skipped_never_bypassed(bm, site, sites):
    s = await bm.session(site, "dev")
    res = await executor.run_case(s, case([
        {"action": "navigate", "path": "/contact-captcha"},
        {"action": "fill", "selector": "#edit-name", "value": "tester QA"},
        {"action": "fill", "selector": "#edit-email", "value": "dds@encoretma.com"},
        {"action": "fill", "selector": "#edit-message", "value": "test msg"},
        {"action": "submit", "selector": "#webform-contact"},
        {"action": "assert_text", "text": "Thank you"}]))
    assert res.status == "skipped" and "CAPTCHA" in res.reason
    assert [st.status for st in res.steps][-2:] == ["skipped", "skipped"]
    assert sites[0].app.state.writes == []


async def test_dev_admin_forms_are_never_submitted(bm, site, sites):
    s = await bm.session(site, "dev", label="admin")
    assert (await s.login(CREDS)).ok
    sites[0].app.state.writes.clear()
    res = await executor.run_case(s, case([{"action": "navigate", "path": "/admin/modules"},
                                           {"action": "click", "selector": "#edit-submit-modules"}]))
    assert res.status == "blocked" and "/admin/modules" in res.reason
    await s.page.evaluate("fetch('/admin/modules', {method: 'POST'}).catch(() => 0)")
    assert sites[0].app.state.writes == []


async def test_assertions_fail_with_clear_reasons_and_screenshots(bm, site):
    s = await bm.session(site, "dev")
    res = await executor.run_case(s, case([{"action": "navigate", "path": "/broken"}, {"action": "assert_status"},
                                           {"action": "assert_text", "text": "never reached"}]))
    assert res.status == "failed" and "HTTP status is 500" in res.reason
    assert [st.status for st in res.steps] == ["passed", "failed", "skipped"] and res.steps[1].screenshot
    js = await executor.run_case(s, case([{"action": "navigate", "path": "/js-error"}, {"action": "assert_no_console_errors"}]))
    assert js.status == "failed" and "boom from test" in js.reason
    ok = await executor.run_case(s, case([{"action": "assert_pdf", "path": "/datasheet.pdf"},
                                          {"action": "navigate", "path": "/products/nope"}, {"action": "assert_status", "equals": 404}]))
    assert ok.status == "passed", ok.reason
    not_pdf = await executor.run_case(s, case([{"action": "assert_pdf", "path": "/about"}]))
    assert not_pdf.status == "failed" and "not a PDF" in not_pdf.reason
    resp = await executor.run_case(s, case([{"action": "navigate", "path": "/overflow"}, {"action": "check_responsive", "viewports": ["mobile"]}]))
    assert resp.status == "failed" and "Horizontal scroll" in resp.reason and "Broken image" in resp.reason


async def test_observation_describes_forms_without_values(bm, site):
    s = await bm.session(site, "dev")
    await s.goto("/contact")
    await s.page.fill("#edit-name", "tester secret value")
    obs = await executor.observe(s)
    form = obs["forms"][0]
    assert form["selector"] == "#webform-contact" and form["method"] == "post" and not form["has_captcha"]
    assert [(f["name"], f["type"], f["required"]) for f in form["fields"]] == [
        ("name", "text", True), ("email", "email", True), ("company", "text", False), ("message", "textarea", True)]
    assert "tester secret value" not in json.dumps(obs)
    assert {"text": "Products", "path": "/products"} in obs["links"] and obs["status"] == 200


# ------------------------------------------------------------------ login, health, sweep
async def test_login_failure_and_missing_credentials(bm, site):
    s = await bm.session(site, "dev", label="a")
    assert not (await s.login(Credentials())).ok
    bad = await s.login(Credentials(username=ADMIN_USER, password="wrong-password"))
    assert not bad.ok and "Login failed" in bad.reason


async def test_health_on_live_reads_status_modules_and_logs_through_the_guard(bm, site, sites):
    s = await bm.session(site, "live", label="admin")
    assert (await s.login(CREDS)).ok
    assert sites[1].app.state.writes == ["POST /user/login"]  # the only write ever sent to live
    rep, findings = await health.run_health(s, Quiet(), expected_core="11.3.2", expected_modules={"webform": "6.3.2", "ghost": "1.0.0"})
    assert rep.checked and rep.core_version == "11.3.1" and rep.core_match is False
    assert [e["title"] for e in rep.status_errors] == ["Trusted Host Settings"]
    assert [w["title"] for w in rep.status_warnings] == ["Update notifications"]
    assert [(m["name"], m["ok"]) for m in rep.modules] == [("webform", False), ("ghost", True)]
    assert sorted(r["severity"] for r in rep.log_entries) == ["error", "warning"]  # notice + old error left out
    titles = [f.title for f in findings]
    assert "Drupal core is 11.3.1, expected 11.3.2" in titles and "Module webform is 6.3.0, expected 6.3.2" in titles
    assert sites[1].app.state.writes == ["POST /user/login"]


async def test_health_passes_when_versions_match(bm, site):
    s = await bm.session(site, "dev", label="admin")
    await s.login(CREDS)
    rep, findings = await health.run_health(s, Quiet(), expected_core="11.3.2", expected_modules={"webform": "6.3.2"})
    assert rep.core_match is True and rep.modules[0]["ok"] and not [f for f in findings if f.category in ("core-version", "module-version")]


async def test_routing_sweep_finds_500_js_errors_and_checks_admin_is_closed(bm, site):
    anon = await bm.session(site, "dev")
    routes = await sweep.collect_routes(anon, 30)
    assert {"/", "/products", "/contact", "/broken", "/about", "/js-error"} <= set(routes)
    results, findings = await sweep.run_sweep(anon, Quiet(), routes, "anonymous", site.admin_routes)
    by_path = {r.path: r for r in results}
    assert by_path["/broken"].status == 500 and any("PHP error" in p for p in by_path["/broken"].problems)
    assert any("boom from test" in p for p in by_path["/js-error"].problems)
    assert by_path["/admin/content"].ok and by_path["/admin/content"].status == 403  # denied = correct
    assert by_path["/"].ok and by_path["/products"].ok
    sev = {f.url: f.severity for f in findings}
    assert sev == {"/broken": "error", "/js-error": "warning"}
    admin = await bm.session(site, "dev", label="admin")
    await admin.login(CREDS)
    results, findings = await sweep.run_sweep(admin, Quiet(), ["/"], "admin", site.admin_routes)
    assert all(r.ok and r.status == 200 for r in results) and not findings


# ------------------------------------------------------------------ visual
async def test_visual_compare_finds_the_dev_only_banner(bm, site):
    comps, findings = await visual.run_visual(bm, site, ["dev", "live"], ["/", "/overflow"], Quiet(), viewports=["desktop", "mobile"])
    home = next(c for c in comps if c.path == "/" and c.viewport == "desktop")
    assert home.diff_ratio > 0.01 and home.regions and (bm.run_dir / home.diff_image).is_file()
    assert (bm.run_dir / home.dev.screenshot).is_file() and (bm.run_dir / home.live.screenshot).is_file()
    over = next(c for c in comps if c.path == "/overflow" and c.viewport == "mobile")
    assert any("Horizontal scroll" in i for i in over.dev.issues) and over.new_on_dev == []  # same on live: not "new"
    assert any(f.category == "visual-diff" and f.url == "/" for f in findings)


# ------------------------------------------------------------------ closed-loop agent with a scripted "AI"
async def test_closed_loop_agent_observes_invents_executes_verifies_adapts(bm, site, database, monkeypatch):
    monkeypatch.setattr(llm, "available", lambda tier="smart": True)
    seen_prompts = []

    async def scripted(schema, system, user, **kw):
        seen_prompts.append((schema.__name__, system, json.loads(user)))
        if schema is agent_base.AgentPlan:
            rnd = json.loads(user)["round"]
            if rnd == 1:
                return schema.model_validate({"thought": "A contact form with 3 required fields.", "test_cases": [
                    {"id": "x", "title": "Empty form is rejected", "kind": "negative", "steps": [
                        {"action": "navigate", "path": "/contact"},
                        {"action": "assert_validation", "selector": "#webform-contact", "expect_valid": False}]},
                    {"id": "x", "title": "Wrong selector guess", "kind": "positive", "steps": [
                        {"action": "navigate", "path": "/contact"}, {"action": "assert_visible", "selector": "#does-not-exist"}]},
                    {"id": "x", "title": "Real person data", "kind": "positive", "steps": [
                        {"action": "navigate", "path": "/contact"}, {"action": "fill", "selector": "#edit-name", "value": "Jane Doe"}]}]})
            return schema.model_validate({"thought": "Covered.", "test_cases": [], "done": True})
        return schema.model_validate({"verdicts": [{"case_id": "f-ai2", "real_defect": False, "explanation": "selector does not exist"}]})

    monkeypatch.setattr(llm, "complete_json", scripted)
    run = db.Run(site="fake", mode="full_site", env="dev")
    async with db.session() as s_:
        s_.add(run); await s_.commit(); await s_.refresh(run)
    s = await bm.session(site, "dev")
    results, brain = await agent_base.closed_loop(s, Emitter(run.id, "forms"), "forms", "test the form", "/contact",
                                                  lambda obs, path: [], id_prefix="f")
    assert brain == "ai" and [r.status for r in results] == ["passed", "inconclusive", "blocked"]
    plan_calls = [p for p in seen_prompts if p[0] == "AgentPlan"]
    assert plan_calls[0][2]["observation"]["forms"][0]["selector"] == "#webform-contact"   # it saw the real page
    assert [r["status"] for r in plan_calls[1][2]["earlier_results"]] == ["passed", "failed", "blocked"]  # results fed back
    assert "dds@encoretma.com" in plan_calls[0][1] and "CAPTCHA" in plan_calls[0][1]
    sev = [f.severity for f in agent_base.case_findings(results)]
    assert sev == ["warning", "info"]  # nothing counted as a site defect
    events = await db.events_after(run.id)
    assert sum(e.kind == "case" for e in events) == 3


# ------------------------------------------------------------------ full pipeline through the API
async def test_full_site_run_end_to_end_via_api(site, sites, tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from backend.app import main
    from backend.app.settings import settings

    cfg = tmp_path / "config"; cfg.mkdir()
    (cfg / "sites.yaml").write_text(yaml.safe_dump({"sites": {"fake": site.model_dump(exclude={"key"})}}))
    (cfg / "credentials.yaml").write_text(yaml.safe_dump({"fake": {env: {"username": ADMIN_USER, "password": ADMIN_PASS} for env in ("dev", "live")}}))
    monkeypatch.setattr(settings, "config_dir", cfg)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    orchestrator._run_slots = None
    await db.init_db(f"sqlite+aiosqlite:///{tmp_path / 'e2e.db'}")
    try:
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
            meta = (await client.get("/api/meta")).json()
            assert meta["sites"][0]["key"] == "fake" and meta["sites"][0]["admin_live"] and ADMIN_PASS not in json.dumps(meta)
            assert (await client.post("/api/runs", json={"sites": ["nope"]})).status_code == 400
            r = await client.post("/api/runs", json={"sites": ["fake"], "mode": "full_site", "env": "both",
                                                     "prompt": "Test the entire site with positive and negative data", "max_routes": 12})
            run_id = r.json()["runs"][0]["id"]
            await asyncio.wait_for(orchestrator._tasks[run_id], timeout=560)
            body = (await client.get(f"/api/runs/{run_id}")).json()
            assert body["status"] == "done", body["summary"]
            rep = body["report"]
            assert rep["verdict"] == "FAIL"  # the fake site has a 500 page and status-report errors
            assert [a["agent"] for a in rep["agents"]] == ["http", "health", "routing", "catalog", "forms", "content", "visual"]
            assert all(a["status"] == "done" for a in rep["agents"]), rep["agents"]
            assert rep["health"]["dev"]["core_version"] == "11.3.2" and rep["health"]["live"]["core_version"] == "11.3.1"
            kinds = {(c["agent"], c["env"], c["kind"], c["status"]) for c in rep["cases"]}
            assert ("forms", "dev", "positive", "passed") in kinds and ("forms", "dev", "negative", "passed") in kinds
            assert ("forms", "live", "negative", "passed") in kinds and ("catalog", "dev", "negative", "passed") in kinds
            assert rep["stats"]["cases_negative"] >= 4 and rep["stats"]["pages_with_problems"] >= 2
            assert any(v["diff_ratio"] and v["diff_ratio"] > 0.01 for v in rep["visual"])
            # Safety: live only ever received the admin logins; dev received logins + one QA form submission.
            assert set(sites[1].app.state.writes) == {"POST /user/login"}
            assert sites[0].app.state.submissions and all(sub["email"] == "dds@encoretma.com" and sub["name"].startswith("tester")
                                                          for sub in sites[0].app.state.submissions)
            assert ADMIN_PASS not in json.dumps(body)
            # Live progress stream replays every event and ends.
            stream = (await client.get(f"/api/runs/{run_id}/events")).text
            assert "event: end" in stream and '"kind": "plan"' in stream and '"kind": "case"' in stream and ADMIN_PASS not in stream
            stages = {json.loads(l[6:])["stage"] for l in stream.splitlines() if l.startswith("data: {") and '"kind": "stage"' in l}
            assert stages == set(orchestrator.STAGES)
            # Exports
            pdf = await client.get(f"/api/runs/{run_id}/export")
            assert pdf.content.startswith(b"%PDF") and len(pdf.content) > 20_000
            shot = next(c["screenshot"] for c in rep["cases"] if c["screenshot"])
            assert (await client.get(f"/files/{run_id}/{shot}")).content.startswith(b"\x89PNG")
            for sneaky in (f"/files/{run_id}/%2e%2e/%2e%2e/config/credentials.yaml", f"/files/{run_id}/..%2f..%2fqa.db",
                           f"/files/{run_id}/screenshots/../../../config/credentials.yaml"):
                leak = await client.get(sneaky)
                assert leak.status_code == 404 or ADMIN_PASS not in leak.text, sneaky
            assert (await client.get(f"/files/{run_id}/%2e%2e/%2e%2e/config/credentials.yaml")).status_code == 404
    finally:
        await db.close_db()
