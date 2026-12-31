"""Unit tests for the shared Robroy workflow knowledge base, DSL download/random actions,
and plain-English Client view flow summary & artifacts."""
from __future__ import annotations

from backend.app import dsl, knowledge
from backend.app.agents.coordinator import rules_from_prompt
from backend.app.config import load_sites
from backend.app.present import present, verdict


def test_match_workflows_across_multiple_robroy_sites():
    sites = load_sites()

    rr_wfs = knowledge.match_workflows(
        "test the product catalog PDF download flow with random input data on dev site only",
        sites["rocketrack"],
    )
    assert any(w.id == "catalog_pdf_download" for w in rr_wfs)

    st_wfs = knowledge.match_workflows("test catalog submittal PDF download", sites["stahlin"])
    assert any(w.id == "catalog_pdf_download" for w in st_wfs)

    cc_wfs = knowledge.match_workflows("test the recertification flow on dev", sites["corrosion"])
    assert any(w.id == "recertification" for w in cc_wfs)
    assert cc_wfs[0].start_paths(sites["corrosion"]) == ["/re-certification"]

    corp_wfs = knowledge.match_workflows("test literature download", sites["corporate"])
    assert any(w.id == "literature_download" for w in corp_wfs)

    rew_wfs = knowledge.match_workflows("test rewards portal login", sites["loyalty"])
    assert any(w.id == "send_a_gift" for w in rew_wfs)
    assert rew_wfs[0].requires_login is True


def test_coordinator_routes_catalog_pdf_and_recertification_workflows():
    sites = load_sites()

    plan_rr = rules_from_prompt("test the product catalog PDF download flow", sites["rocketrack"])
    assert plan_rr.assignments[0].agent == "catalog"
    assert "Product Catalog PDF" in plan_rr.understanding
    assert "/products" in plan_rr.assignments[0].paths

    plan_cc = rules_from_prompt("test recertification", sites["corrosion"])
    assert plan_cc.assignments[0].agent == "custom"
    assert "Recertification" in plan_cc.understanding
    assert "/re-certification" in plan_cc.assignments[0].paths


def test_dsl_supports_click_random_and_click_and_download():
    case = dsl.TestCase(
        id="wf-1",
        title="Catalog PDF download",
        kind="positive",
        steps=[
            dsl.Navigate(action="navigate", path="/products"),
            dsl.ClickRandom(action="click_random", selector="tr.catalog-table-row input[type='checkbox']"),
            dsl.ClickAndDownload(action="click_and_download", selector="button.download-pdf", expect_pdf=True, label="Cover PDF"),
        ],
    )
    assert dsl.validate_case(case, "dev") == []
    assert "random" in dsl.describe(case.steps[1]).lower()
    assert "Cover PDF" in dsl.describe(case.steps[2])


def test_present_builds_flow_summary_artifacts_and_honest_verdict():
    rep = {
        "run_id": 99,
        "site": {"key": "rocketrack", "name": "Rocket Rack"},
        "mode": "custom",
        "envs": ["dev"],
        "scopes": ["custom"],
        "agents": [{"agent": "catalog", "title": "Products, search & PDF", "status": "done", "summary": "ok", "seconds": 12}],
        "cases": [
            {
                "id": "c1",
                "title": "Download cover catalog PDF",
                "kind": "positive",
                "env": "dev",
                "agent": "catalog",
                "status": "passed",
                "reason": "",
                "source": "ai",
                "expected": "Cover PDF downloads cleanly.",
                "url": "/products",
                "seconds": 10,
                "screenshot": "screenshots/c1.png",
                "steps": [
                    {"action": "navigate", "status": "passed", "text": "Open the page /products", "detail": "HTTP 200", "screenshot": ""},
                    {"action": "click_random", "status": "passed", "text": "Select a random product", "detail": "Selected item #3: Rack Rail", "screenshot": ""},
                    {
                        "action": "click_and_download",
                        "status": "passed",
                        "text": "Download Catalog PDF (with cover)",
                        "detail": "Downloaded catalog-cover.pdf (valid PDF, 420 KB)",
                        "screenshot": "",
                        "artifact": {
                            "filename": "catalog-cover.pdf",
                            "rel_path": "downloads/123_catalog-cover.pdf",
                            "size_bytes": 430080,
                            "is_pdf": True,
                            "label": "Catalog PDF (with cover)",
                        },
                    },
                ],
            }
        ],
        "findings": [],
        "sweep": {},
        "visual": [],
        "health": {},
    }
    out = present(rep)
    v = out["view"]
    assert v["version"] == 6
    assert len(v["artifacts"]) == 1
    assert v["artifacts"][0]["filename"] == "catalog-cover.pdf"
    assert v["artifacts"][0]["is_pdf"] is True
    assert len(v["flow_summary"]) == 1
    assert "Selected item #3: Rack Rail" in v["flow_summary"][0]["inputs"]
    assert any("catalog-cover.pdf" in x for x in v["flow_summary"][0]["outputs"])

    # Honest verdict: missing required login prevents "PASS" / "Everything works".
    rep_no_login = dict(rep)
    rep_no_login["findings"] = [
        {"agent": "catalog", "env": "dev", "severity": "warning", "category": "skipped",
         "title": "Product Catalog PDF download flow was not tested (login required)",
         "detail": "No Dev login is saved.", "url": "", "screenshot": ""}
    ]
    out_nl = present(rep_no_login)
    assert verdict(out_nl["view"]) == "PASS WITH WARNINGS"


def test_workflows_include_negative_checks_and_live_policy():
    from backend.app.knowledge import load_workflows
    by_id = {w.id: w for w in load_workflows()}
    for required in ("rep_locator", "advisor_locator", "catalog_pdf_download", "quick_submittal", "product_search", "site_search", "gated_video", "revit_download", "cad_request"):
        assert required in by_id, f"missing workflow {required}"
    assert by_id["catalog_pdf_download"].dev_only_note
    assert by_id["quick_submittal"].negative_checks
    assert by_id["quick_submittal"].live_policy
    assert by_id["product_search"].negative_checks
    assert by_id["site_search"].negative_checks


def test_diff_catalog_snapshots_detects_order_and_facet_spacing():
    from backend.app.agents.catalog_flows import diff_catalog_snapshots
    dev = {
        "rows": [{"pos": 1, "text": "PB-100"}, {"pos": 2, "text": "PB-200"}],
        "styles": {"facets_padding_left": 12.0, "bucket_padding_top": 4.0},
    }
    live = {
        "rows": [{"pos": 1, "text": "PB-200"}, {"pos": 2, "text": "PB-100"}],
        "styles": {"facets_padding_left": 24.0, "bucket_padding_top": 4.0},
    }
    issues = diff_catalog_snapshots(dev, live, "/products")
    titles = [t for t, _ in issues]
    assert any("listing order differs" in t for t in titles)
    assert any("padding/spacing differs" in t for t in titles)


def test_pdf_html_includes_diff_image_skips_empty_appendix_and_live_admin_note(tmp_path):
    from PIL import Image
    from backend.app.report import to_html

    shot_dir = tmp_path / "screenshots"
    shot_dir.mkdir()
    for name in ("dev.png", "live.png", "diff.png"):
        Image.new("RGB", (40, 30), (200, 10, 10)).save(shot_dir / name)

    rep = {
        "run_id": 28,
        "site": {"key": "plastibond", "name": "Plasti-Bond", "dev_url": "https://plastibond.s1.encoremm.com", "live_url": "https://plastibond.com"},
        "envs": ["dev", "live"],
        "verdict": "PASS WITH WARNINGS",
        "summary": "1 medium issue found.",
        "visual": [],
        "commits": [],
        "headers": [],
        "view": {
            "result": "Points to check",
            "what": "Dev and Live",
            "timing": {"started": "2026-12-30T05:00:00+00:00", "text": "1 min"},
            "counts": {"error": 0, "warnings": 1, "info": 0, "passed": 2},
            "issues": [{
                "severity": "warning",
                "priority": "Medium priority",
                "category_title": "Design and layout",
                "where": "Only on Dev",
                "title": "The filter list is cut off on the product search page",
                "what": "Filter panel clipped.",
                "why": "Visitors may miss filters.",
                "expected": "All filter groups are visible.",
                "steps": ["Open /products?search=conduit", "Scroll down to Trade Sizes"],
                "viewport": "Desktop (1440×900)",
                "pages": ["/products?search=conduit"],
                "envs": ["dev", "live"],
                "shots": {"dev": "screenshots/dev.png", "live": "screenshots/live.png"},
                "diff": "screenshots/diff.png",
                "status": "",
                "track": "",
                "track_text": "",
                "new": False,
                "check": "Compare sidebar height",
                "hint": "Remove fixed overflow clipping.",
                "technical": "Filter panel clipped at 900px.",
            }],
            "known": [],
            "areas": [],
            "artifacts": [],
            "flow_summary": [{
                "title": "3-step MyCatalog flow",
                "area": "Products, search & PDF",
                "env": "dev",
                "status": "passed",
                "what": "Open /products",
                "steps": ["Open /products", "Add random product"],
                "inputs": ["Selected item #1"],
                "outputs": ["catalog.pdf (valid PDF, 120 KB)"],
                "outcome": "Worked.",
                "note": "Tested on Dev only — not compared with Live.",
            }],
            "tests_to_review": [],
            "questions_for_tester": [],
            "learned": [],
            "not_tested": [{
                "title": "Design of the admin pages was not checked",
                "why": "Admin pages are Dev only.",
                "envs": ["live"],
            }],
            "tests": [],
        },
    }
    html = to_html(rep, tmp_path, client=False)
    assert "Differences in red" in html
    assert "Steps to reproduce:" in html
    assert "Scroll down to Trade Sizes" in html
    assert "Desktop (1440×900)" in html
    assert "What is wrong:" in html
    assert "Original message:" in html
    assert "Add random product" in html
    assert "Details for the technical team" not in html
    assert "Design of the admin pages was not checked" not in html
    assert "Tested on Dev only — not compared with Live." in html
