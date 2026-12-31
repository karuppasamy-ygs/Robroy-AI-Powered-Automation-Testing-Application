"""Functions taken over from the older robroy-automation runner."""
import time
from types import SimpleNamespace as NS

import pytest

from backend.app import intent, rerun
from backend.app.agents import base, catalog_flows, coordinator, features, flow, specialists
from backend.app.browser import guard_decision
from backend.app.config import load_sites
from backend.app.executor import CaseResult, _pdf_pages

SITES = load_sites()
CATALOG_SITES = ("plastibond", "stainless", "ecn-korns", "rocketrack", "stahlin")


@pytest.mark.parametrize("key", CATALOG_SITES)
def test_every_site_gets_only_the_functions_it_has(key):
    ids = {f[1] for f in features.feature_list(SITES[key])}
    assert {"rep", "literature"} <= ids
    assert ("advisor" in ids) == (key == "stahlin")
    assert ("video" in ids) == (key in ("plastibond", "stainless", "rocketrack"))
    more = {f[0] for f in catalog_flows.catalog_flows(SITES[key])}
    assert {"filter", "search"} <= more and ("cad" in more) == (key == "stahlin") and ("revit" in more) == (key == "rocketrack")


def test_the_area_is_known_everywhere():
    assert "features" in base.AGENT_NAMES and "features" in base.AGENT_TITLES and "features" in specialists.REGISTRY and "features" in rerun.WHOLE
    assert coordinator.site_supports(SITES["stahlin"], "features")


@pytest.mark.parametrize("words", ["test the rep locator", "check the literature downloads", "test the locked videos", "sales rep finder"])
def test_the_words_of_a_tester_find_the_area(words):
    import re
    assert re.search(intent.TOPICS["features"], words, re.I)


async def test_asking_for_one_function_tests_only_that_one(monkeypatch):
    ran = []

    async def fake(ctx, session, agent, number, title, expected, path, work, **kw):
        ran.append(number)
        return CaseResult(id=number, title=title, kind="positive", env="dev", agent=agent)

    class Session:
        async def close(self): pass

    async def session(*a, **k):
        return Session()
    monkeypatch.setattr(features, "run_flow", fake)
    ctx = NS(site=SITES["stahlin"], envs=["dev"], focus="test the advisor locator", bm=NS(session=session), emit=None)
    await features.features_agent(ctx)
    assert ran == ["advisor"]
    ran.clear()
    ctx.focus = ""
    await features.features_agent(ctx)
    assert set(ran) == {"rep", "rep-bad-zip", "advisor", "literature"}


def test_a_list_blocked_by_our_own_rule_is_no_fault_of_the_site():
    def result(env, blocked, mark=0, status="failed"):
        case = CaseResult(id="x", title="x", kind="positive", env=env, agent="catalog", status=status)
        base.own_block(NS(env=env, blocked=blocked), mark, case)
        return case.status
    hit = "LIVE is read-only: POST /solr/pbcatalog/select blocked"
    assert result("live", [hit]) == "skipped"
    assert result("live", [hit], mark=1) == "failed"              # blocked in an earlier test
    assert result("live", ["LIVE is read-only: POST /g/collect blocked"]) == "failed"
    assert result("dev", [hit]) == "failed" and result("live", [hit], status="passed") == "passed"
    assert guard_decision("live", "POST", "https://a.test/solr/pbcatalog/select", "https://a.test")[0]      # read-only Solr select is allowed on Live
    assert not guard_decision("live", "POST", "https://a.test/solr/pbcatalog/update", "https://a.test")[0]  # Solr write endpoints remain blocked on Live


class _Page:
    def __init__(self, captcha): self.captcha = captcha
    def locator(self, *_): return self
    @property
    def first(self): return self
    async def count(self): return self.captcha


@pytest.mark.parametrize("env,captcha", [("live", 0), ("dev", 1)])
async def test_a_form_is_never_sent_on_live_or_with_a_captcha(env, captcha):
    case = CaseResult(id="x", title="x", kind="positive", env=env, agent="features")
    f = flow.Flow(NS(env=env, page=_Page(captcha)), case)

    async def do(*a, **k):
        raise AssertionError("the form was sent")
    f.do = do
    assert await f.send("form") is False
    assert case.steps[0].status == "skipped" and case.steps[0].detail


def test_a_damaged_pdf_has_no_pages(tmp_path):
    from pypdf import PdfWriter
    bad, good = tmp_path / "bad.pdf", tmp_path / "good.pdf"
    bad.write_bytes(b"%PDF-1.4 cut off")
    w = PdfWriter(); w.add_blank_page(100, 100); w.write(str(good))
    assert _pdf_pages(bad) == 0 and _pdf_pages(good) == 1


def test_only_the_fields_of_the_site_are_filled():
    all_steps = specialists.catalog_pdf_cases(SITES["rocketrack"])
    fewer = specialists.catalog_pdf_cases(SITES["rocketrack"], {"fields": ["name", "mail"], "boxes": []})
    assert sum(len(c.steps) for c in fewer) < sum(len(c.steps) for c in all_steps)


@pytest.mark.parametrize("pages,clicked,answer", [
    ([{"/old", "/moved", "/new"}, {"/old", "/moved"}], ["/new"], (1, 0)),      # "/moved" was not free before: not ours, stays
    ([{"/old", "/moved"}], [], (0, 0)),
    ([{"/new"}, {"/new"}], ["/new"], (1, 1)),                                   # the site did not take it off: said openly
])
async def test_only_the_product_of_the_test_is_taken_off(monkeypatch, pages, clicked, answer):
    done, turn = [], iter(pages)

    async def products(*a):
        return next(turn)

    class Loc:
        def __init__(self, sel=""): self.sel = sel
        def locator(self, sel): return Loc(self.sel or sel)
        def filter(self, has): return Loc(has.sel)
        @property
        def first(self): return self
        async def click(self, timeout=0): done.append(self.sel.split('"')[1])

    class Page:
        def locator(self, sel): return Loc("" if sel == catalog_flows.ROW else sel)
        async def wait_for_timeout(self, ms): pass

    async def answered(*a): pass
    monkeypatch.setattr(catalog_flows, "_products", products)
    assert await catalog_flows.take_off(NS(page=Page(), answered=answered), "/products", {"/new", "/free"}) == answer
    assert done == clicked


def test_downloaded_documents_are_really_opened():
    import io
    import zipfile
    from pypdf import PdfWriter
    from backend.app.agents.features import file_problem
    out = io.BytesIO(); w = PdfWriter(); w.add_blank_page(100, 100); w.write(out); pdf = out.getvalue()
    box = io.BytesIO()
    with zipfile.ZipFile(box, "w") as z:
        z.writestr("xl/workbook.xml", "<a/>")
    assert file_problem(pdf, "PDF") == ("", "PDF, 1 page(s)", "pdf")
    assert file_problem(box.getvalue(), "XLS")[0] == "" and file_problem(box.getvalue())[2] == "xlsx"
    assert file_problem(b"")[0] and file_problem(b"<!DOCTYPE html><p>Page not found")[0]
    assert "damaged" in file_problem(b"%PDF-1.5 cut off")[0]
    assert "says XLS" in file_problem(pdf, "XLS")[0]
