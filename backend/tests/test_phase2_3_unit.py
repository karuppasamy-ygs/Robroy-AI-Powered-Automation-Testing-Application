"""Guardrails, DSL validation, Drupal page parsers and planning rules (no browser needed)."""
import datetime as dt

import pytest
from pydantic import ValidationError

from backend.app import dsl, health, sweep
from backend.app.agents import coordinator
from backend.app.browser import PHP_ERROR_RE, guard_decision, same_origin_path
from backend.app.config import Routes, Site
from backend.app.git_mirror import ChangeSet, PackageChange

LIVE, DEV = "https://www.example.com", "https://dev.example.com"


# ---------------------------------------------------------------- network guard
@pytest.mark.parametrize("method,path", [("POST", "/contact"), ("POST", "/webform/contact"), ("PUT", "/x"),
                                         ("DELETE", "/node/1"), ("PATCH", "/api"), ("POST", "/admin/config/system/site-information")])
def test_live_blocks_every_write(method, path):
    allow, reason = guard_decision("live", method, LIVE + path, LIVE)
    assert not allow and "read-only" in reason


def test_live_allows_reads_and_only_the_login_post():
    assert guard_decision("live", "GET", LIVE + "/products?x=1", LIVE)[0]
    assert not guard_decision("live", "POST", LIVE + "/user/login", LIVE)[0]
    assert guard_decision("live", "POST", LIVE + "/user/login", LIVE, login_allowed=True)[0]
    assert not guard_decision("live", "POST", LIVE + "/contact", LIVE, login_allowed=True)[0]
    assert not guard_decision("live", "POST", "https://tracker.example.net/collect", LIVE)[0]


def test_dev_allows_public_form_posts_but_not_admin_changes():
    assert guard_decision("dev", "POST", DEV + "/contact", DEV)[0]
    for path in ("/admin/modules", "/admin/config/x", "/node/add/page", "/node/5/edit", "/node/5/delete", "/user/3/edit"):
        assert not guard_decision("dev", "POST", DEV + path, DEV)[0], path


@pytest.mark.parametrize("path", ["/cron/abc", "/update.php", "/core/rebuild.php", "/admin/modules/uninstall", "/run-cron"])
def test_state_changing_get_urls_never_requested(path):
    for env, base in (("dev", DEV), ("live", LIVE)):
        assert not guard_decision(env, "GET", base + path, base)[0]


def test_same_origin_path():
    assert same_origin_path("/a?b=1", DEV) == "/a?b=1"
    assert same_origin_path(DEV + "/x", DEV) == "/x"
    assert same_origin_path("https://evil.com/x", DEV) is None
    assert same_origin_path("mailto:a@b.c", DEV) is None


def test_php_error_detection():
    assert PHP_ERROR_RE.search("The website encountered an unexpected error. Try again later.")
    assert PHP_ERROR_RE.search("<b>Warning</b>: Undefined variable $x in /var/www/a.php on line <b>12</b>")
    assert not PHP_ERROR_RE.search("<p>Warning: hot surface. Notice the fatal attraction.</p>")


# ---------------------------------------------------------------- test-data convention
@pytest.mark.parametrize("value", ["dds@encoretma.com", "DDS@encoretma.com", "tester John", "test Company", "Test inquiry",
                                   "test_automation_note", "tester-not-an-email", "", "5550100123", "2026-12-26", "(903) 555-0100"])
def test_allowed_test_values(value):
    assert dsl.check_test_value(value) is None


@pytest.mark.parametrize("value", ["john@gmail.com", "John Smith", "Acme Corp", "hello", "testing@x.io", "tester a@b.com", "contest entry"])
def test_rejected_test_values(value):
    assert dsl.check_test_value(value) is not None


def test_email_field_rules():
    assert dsl.check_field_value("email", "email", "dds@encoretma.com", False) is None
    assert "must use dds@encoretma.com" in dsl.check_field_value("email", "email", "tester-not-an-email", False)
    assert dsl.check_field_value("email", "email", "tester-not-an-email", True) is None
    assert dsl.check_field_value("email", "email", "someone@else.com", True) is not None
    assert dsl.check_field_value("text", "contact_mail", "tester Bob", False) is not None  # email field by name
    assert "never filled" in dsl.check_field_value("password", "pass", "test123", False)


def _case(steps, kind="positive"):
    return dsl.TestCase.model_validate({"id": "c1", "title": "t", "kind": kind, "steps": steps})


def test_dsl_rejects_unknown_actions_code_and_offsite_urls():
    for bad in ([{"action": "evaluate", "script": "alert(1)"}],
                [{"action": "navigate", "path": "https://evil.example/x"}],
                [{"action": "navigate", "path": "//evil.example/x"}],
                [{"action": "click", "selector": "a", "script": "x"}],
                [{"action": "wait_for", "ms": 999999}],
                []):
        with pytest.raises(ValidationError):
            _case(bad)


def test_validate_case_enforces_policies():
    ok = _case([{"action": "navigate", "path": "/contact"}, {"action": "fill", "selector": "#n", "value": "tester QA"},
                {"action": "submit", "selector": "form"}])
    assert dsl.validate_case(ok, "dev") == []
    assert any("LIVE is read-only" in p for p in dsl.validate_case(ok, "live"))
    bad = _case([{"action": "fill", "selector": "#e", "value": "real.person@gmail.com"},
                 {"action": "fill", "selector": "#n", "value": "John"},
                 {"action": "navigate", "path": "/cron/secret"}])
    problems = dsl.validate_case(bad, "dev")
    assert len(problems) == 3 and "dds@encoretma.com" in problems[0] and "test" in problems[1] and "never opened" in problems[2]


def test_dsl_reference_mentions_every_action_and_the_rules():
    ref = dsl.dsl_reference()
    for name in dsl.ACTION_NAMES:
        assert f"- {name} " in ref
    assert "dds@encoretma.com" in ref and "CAPTCHA" in ref


# ---------------------------------------------------------------- Drupal page parsers
STATUS = """
<div class="system-status-general-info__item"><h3 class="system-status-general-info__item-title">Drupal Version</h3> 11.3.2 </div>
<div class="system-status-general-info__item"><h3 class="system-status-general-info__item-title">PHP</h3><h4>Version</h4> 8.3.14 (<a>more</a>)</div>
<details class="system-status-report__entry"><summary class="system-status-report__status-title system-status-report__status-icon--error"><span>Error</span> Database updates</summary>
 <div class="system-status-report__entry__value">Out of date. Some modules have database schema updates to install.</div></details>
<details class="system-status-report__entry system-status-report__entry--warning"><summary class="system-status-report__status-title"><span>Warning</span> Cron</summary>
 <div class="system-status-report__entry__value">Last run 3 days ago</div></details>
<details class="system-status-report__entry"><summary class="system-status-report__status-title">Access to update.php</summary><div class="system-status-report__entry__value">Protected</div></details>
"""


def test_status_report_parser_keeps_errors_and_warnings_only():
    out = health.parse_status_report(STATUS)
    assert out["core_version"] == "11.3.2" and out["php_version"] == "8.3.14"
    assert [e["title"] for e in out["errors"]] == ["Database updates"]
    assert [w["title"] for w in out["warnings"]] == ["Cron"]
    assert "Out of date" in out["errors"][0]["detail"]


def test_dblog_parser_filters_severity():
    html = """<table><tbody>
    <tr class="dblog-php dblog-error"><td></td><td>php</td><td>12/26/2026 - 10:42</td><td><a href="/admin/reports/dblog/event/9">TypeError x</a></td><td>u</td><td></td></tr>
    <tr class="dblog-cron dblog-notice"><td></td><td>cron</td><td>12/26/2026 - 10:40</td><td>Cron run completed.</td><td>u</td><td></td></tr>
    <tr class="dblog-system dblog-critical"><td></td><td>system</td><td>12/25/2026 - 09:00</td><td>Boom</td><td>u</td><td></td></tr></tbody></table>"""
    rows, any_rows = health.parse_dblog(html)
    assert any_rows and [r["severity"] for r in rows] == ["error", "", "critical"]
    assert rows[0]["_when"] == dt.datetime(2026, 12, 26, 10, 42) and rows[0]["link"].endswith("/9")
    assert health.parse_dblog("<p>No log messages available.</p>") == ([], False)


def test_modules_parser():
    html = """<table><tr><td><input type="checkbox" name="modules[webform][enable]" checked="checked"></td><td>Webform Machine name: webform Version: 6.3.2</td></tr>
    <tr><td><input type="checkbox" name="modules[devel][enable]"></td><td>Devel Version: 8.x-5.3</td></tr></table>"""
    assert health.parse_modules(html) == {"webform": {"enabled": True, "version": "6.3.2"}, "devel": {"enabled": False, "version": "8.x-5.3"}}


def test_sitemap_parser_and_sampling():
    urlset = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://x/a</loc></url><url><loc>https://x/b</loc></url></urlset>'
    index = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://x/sitemap.xml?page=1</loc></sitemap></sitemapindex>'
    assert sweep.parse_sitemap(urlset) == (["https://x/a", "https://x/b"], [])
    assert sweep.parse_sitemap(index) == ([], ["https://x/sitemap.xml?page=1"])
    assert sweep.parse_sitemap("not xml") == ([], [])
    picked = sweep.sample([str(i) for i in range(100)], 10)
    assert len(picked) == 10 and picked[0] == "0" and picked[-1] == "90"


# ---------------------------------------------------------------- coordinator rules
def _site(**routes):
    return Site(key="demo", name="Demo", git_repo_ssh="g", dev_branch="dev", live_branch="main",
                dev_url=DEV, live_url=LIVE, subsystems=["rr_catalog", "webform"],
                routes=Routes(catalog="/products", forms=["/contact"], **routes))


def _changes(packages=(), **buckets):
    cs = ChangeSet(site="demo", base_ref="main", head_ref="dev", packages=list(packages))
    cs.buckets = {b: [] for b in ("core_update", "contrib_update", "custom_code", "theme_ui", "routing_config", "other")} | buckets
    return cs


def test_prompt_rules_pick_agents_by_keyword_and_extract_paths():
    plan = coordinator.rules_from_prompt("Check the contact form validation on /contact and /about-us", _site())
    assert [a.agent for a in plan.assignments] == ["forms"]
    assert plan.assignments[0].paths == ["/contact", "/about-us"]
    assert [a.agent for a in coordinator.rules_from_prompt("Test the entire site", _site()).assignments] == \
        ["http", "health", "routing", "catalog", "forms", "content", "visual"]


def test_agents_skipped_when_site_lacks_the_feature():
    bare = Site(key="x", name="X", git_repo_ssh="g", dev_branch="d", live_branch="m")
    assert [a.agent for a in coordinator.rules_from_prompt("Test everything", bare).assignments] == ["http", "health", "routing", "content", "visual"]


def test_theme_only_change_runs_visual_and_routing_not_forms_or_health():
    plan = coordinator.rules_from_changes(_changes(theme_ui=["web/themes/custom/main/app.scss"]), _site(), "recent_changes")
    assert [a.agent for a in plan.assignments] == ["routing", "visual"]


def test_webform_update_targets_forms_and_skips_catalog_and_visual():
    cs = _changes([PackageChange("drupal/webform", "6.3.0", "6.3.2", "contrib")])
    plan = coordinator.rules_from_changes(cs, _site(), "recent_changes")
    assert [a.agent for a in plan.assignments] == ["health", "routing", "forms"]
    assert "Not needed" in plan.understanding and "Products, search" in plan.understanding


def test_core_update_runs_health_routing_catalog_forms():
    cs = _changes([PackageChange("drupal/core", "11.3.1", "11.3.2", "core")])
    plan = coordinator.rules_from_changes(cs, _site(), "core_update")
    assert [a.agent for a in plan.assignments] == ["health", "routing", "catalog", "forms"]
    assert "11.3.1 → 11.3.2" in plan.assignments[0].focus


async def test_make_plan_without_ai_uses_rules():
    plan, brain = await coordinator.make_plan(_site(), "visual_compare", "Compare /products please")
    assert brain == "rules" and [a.agent for a in plan.assignments] == ["visual"] and plan.assignments[0].paths == ["/products"]


# ---------------------------------------------------------------- regressions found on the real sites (2026-12-28)
def test_live_allows_only_the_exact_catalog_search_post():
    assert guard_decision("live", "POST", LIVE + "/_s/catalog?wt=json", LIVE)[0]
    for method, url in (("POST", LIVE + "/_s/catalog/update"), ("POST", LIVE + "/_s/other"), ("DELETE", LIVE + "/_s/catalog"),
                        ("POST", "https://other.example.net/_s/catalog"), ("POST", LIVE + "/solr/x/update")):
        assert not guard_decision("live", method, url, LIVE)[0], url


def test_sample_with_no_room_left_does_not_crash():
    assert sweep.sample(["a", "b"], 0) == [] and sweep.sample(["a"], -3) == []


def test_snapshot_diff_reports_style_and_structure():
    from backend.app.pagejs import snapshot_diff
    live = {"styles": {"h1": {"color": "red"}, "footer": {"color": "x"}}, "counts": {"links": 5}, "headings": ["A", "B"]}
    dev = {"styles": {"h1": {"color": "blue"}, "footer": None}, "counts": {"links": 7}, "headings": ["A", "C"]}
    styles, dom = snapshot_diff(dev, live)
    assert styles == ["h1: color red → blue"]
    assert dom == ["footer: missing on dev", "links: 5 on live, 7 on dev", "headings missing on dev: B", "headings only on dev: C"]
    assert snapshot_diff(live, live) == ([], [])


def test_cad_and_revit_only_run_when_the_change_concerns_them():
    from types import SimpleNamespace as NS

    from backend.app.agents.specialists import feature_cases
    site = _site(cad_product="/p", revit="/r")
    titles = lambda ch, focus="": " ".join(c.title for c in feature_cases(NS(site=site, changes=ch, focus=focus)))
    core = _changes([PackageChange("drupal/core", "1", "2", "core"), PackageChange("drupal/webform", "1", "2", "contrib")])
    assert "CAD" not in titles(core) and "Revit" not in titles(core) and "filter" in titles(core)
    assert "CAD" in titles(None) and "Revit" in titles(None)
    assert "CAD" in titles(_changes(custom_code=["web/modules/custom/robroy_3d_cad/src/A.php"]))
