"""Which problems are high priority, and the red, green and yellow table of the rep sheet."""
import pytest

from backend.app import report
from backend.app.agents.repdata_agent import build_diff
from backend.app.priority import classify
from backend.app.repsheet import Row


@pytest.mark.parametrize("agent,kind,title,detail,source,want", [
    ("routing", "routing", "/x (anonymous): HTTP 500", "", "", ("crash", "error")),
    ("routing", "routing", "/x (anonymous): PHP error on page: boom", "", "", ("crash", "error")),
    ("routing", "routing", "/resources (anonymous): HTTP 404", "", "", ("links", "warning")),
    ("routing", "routing", "/admin (anonymous): Anonymous visitors can open this admin page", "", "", ("security", "error")),
    ("catalog", "test-case", "Positive test failed: Filter works", "number is 5, expected less compared with 5", "rules", ("function", "error")),
    ("catalog", "test-case", "Positive test failed: Search", "text 'No results found' was not found — why", "ai", ("review", "warning")),
    ("catalog", "test-case", "Negative test failed: Unknown product", "HTTP status is 200, expected 404", "rules", ("links", "warning")),
    ("catalog", "test-case", "Positive test failed: Page opens", "HTTP status is 503, expected below 400", "ai", ("crash", "error")),
    ("forms", "test-case", "Negative test failed: Email", "the browser accepts this form although the data is invalid", "ai", ("function", "error")),
    ("forms", "test-case", "Positive test failed: Confirmation email is sent", "the page still shows the same content", "ai", ("function", "error")),
    ("content", "test-case", "Positive test failed: Create new content", "no message", "rules", ("content", "error")),
    ("changes", "test-case", "Positive test failed: Verify Permissions-Policy header is present", "Permissions-Policy is missing — x", "ai", ("security", "warning")),
    ("health", "status-report", "Status report error: Cron", "", "", ("system", "warning")),
    ("visual", "layout", "/ [mobile]: Horizontal", "", "", ("design", "warning")),
    ("repdata", "rep-wrong", "1", "", "", ("reps", "warning")),
    ("repdata", "rep-address", "", "", "", ("function", "error")),
])
def test_only_errors_broken_functions_and_content_are_high(agent, kind, title, detail, source, want):
    assert classify({"agent": agent, "category": kind, "severity": "error", "title": title, "detail": detail}, source) == want


def test_rep_differences_like_git():
    def row(line, county, code, **d):
        return Row(line, "Tab", "ECN", "USA", "NV", county, code, {"agency": "A " + code, "phone": "111"} | d)
    rows = [row(2, "CLARK", "E1"), row(3, "ELKO", "E2", phone="222"), row(4, "NYE", "E1")]
    item = {"tab": "Tab"}
    result = {"wrong": [item | {"line": 2, "place": "Clark, NV", "sheet": "E1", "site": "E9"}], "missing": [item | {"line": 4, "place": "Nye, NV", "sheet": "E1", "site": ""}],
              "not_in_sheet": ["Lyon, NV"], "gone": {"E9": ["NV"]},
              "reps": {"E1": {"agency": "A E1", "phone": "1-11"}, "E2": {"agency": "A E2", "phone": "333"}, "E9": {"agency": "Old", "phone": "9"}}}
    diff = build_diff(rows, result)
    assert [(r["kind"], r["name"]) for r in diff["places"]] == [("modified", "Clark, NV"), ("added", "Nye, NV"), ("removed", "Lyon, NV")]
    assert diff["places"][0]["cells"] == {"code": {"sheet": "E1", "site": "E9"}, "agency": {"sheet": "A E1", "site": "Old"}, "phone": {"sheet": "111", "site": "9"}}
    assert [(r["kind"], r["name"]) for r in diff["reps"]] == [("modified", "E2"), ("removed", "E9")]
    assert diff["reps"][0]["cells"] == {"agency": "A E2", "phone": {"sheet": "222", "site": "333"}}
    assert report._slim(diff["reps"], diff["columns"]) == diff["columns"]


async def test_zip_code_search_one_zip_per_county():
    from backend.app.agents.repdata_agent import compare_zips
    from backend.app.repsheet import county_name, zip_list

    rows = [Row(2, "T", "ECN", "USA", "FL", "DADE", "E1", {"agency": "A"}), Row(3, "T", "ECN", "USA", "FL", "ST LUCIE", "E2", {"agency": "B"}),
            Row(4, "T", "ECN", "USA", "FL", "CLAY", "E3", {"agency": "C"}), Row(5, "T", "ECN", "USA", "FL", "BAY", "E4", {"agency": "D"}), Row(6, "T", "ECN", "USA", "FL", "NOWHERE", "E4")]
    zips = [("33101", "FL", "Miami-Dade County"), ("34944", "FL", "St. Lucie County"), ("33102", "FL", "Miami-Dade County"), ("34945", "FL", "St. Lucie County"), ("32003", "FL", "Clay County"), ("32401", "FL", "Bay County"),
            ("32402", "FL", "Bay County"), ("32401", "FL", "Clay County"), ("33199", "FL", "Miami-Dade County"), ("33199", "FL", "Clay County"), ("90001", "CA", "Los Angeles County")]
    answers = {"33101": [], "33102": [], "34944": [], "34945": [{"rep_code": "E2"}], "32003": [{"rep_code": "E9", "agency": "Z"}], "32402": [{"rep_code": "E8"}]}
    asked = []

    class Fake:
        async def ask(self, what, **p):
            asked.append(p["zip"])
            return answers[p["zip"]]
    result = {"reps": {}, "shown": {r.place: [r.code] for r in rows} | {rows[3].place: ["E8"]}, "wrong": [], "missing": [], "not_in_sheet": [], "gone": {}}
    out = await compare_zips(rows, result, Fake(), zips)
    assert sorted(asked) == ["32003", "32402", "33101", "33102", "34944", "34945"]  # one per county, another one when nobody is found, only states of the sheet, not the shared zip
    assert (out["right"], out["same_as_county"], out["no_zip"]) == (1, 1, ["Dade, FL", "Nowhere, FL"])
    assert [(x["zip"], x["why"]) for x in out["missing"]] == [("33101", "the sheet writes “Dade”")] and [x["place"] for x in out["wrong"]] == ["Clay, FL"]
    table = build_diff(rows, result, out)["zips"]
    assert [(r["kind"], r["cells"]["code"]) for r in table] == [("modified", {"sheet": "E3", "site": "E9"}), ("added", "")]
    assert county_name("St. Lucie County") == county_name("ST LUCIE") and len(zip_list()) > 50_000
