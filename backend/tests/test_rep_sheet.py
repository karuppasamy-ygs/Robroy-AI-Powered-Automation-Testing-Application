"""The client's rep sheet: reading it and comparing it with the rep locator service (a fake one)."""
import httpx
import pytest

from backend.app import orchestrator, repsheet
from backend.app.agents import repdata_agent as agent
from backend.app.agents.coordinator import rules_from_scopes
from backend.app.config import ConfigError, load_sites
from backend.app.intent import understand

SHEET = """County Name,State Abbrev.,Country,Brand,RepAgencyCode,RepAgency,Principal,Main Contact,Phone,MainContactEmail,Zip
TRAVIS,TX,USA,ST,2090,TEC Sales,Boss,Mike M,888-470-2444,sales@tec-sales.com,07043
LEE,TX,USA,ST,2090,TEC Sales,Boss,Mike M,888-470-2444,sales@tec-sales.com,07043
WILL,IL,USA,ST,3016,Rep Co,Boss,Ann,(312) 555-0100,ann@rep.co,60601
COOK,IL,USA,ST,3042,Other Co,Boss,New Person,312 555 0199,new@other.co,60602
,,Mexico,ST,6045,South Co,Boss,Bill,888-470-2444,bill@south.co,1
AUTAUGA,AL,USA,AT,AT00,AttaBox,Boss,Box,616-794-0700,csr@x.com,48809
"""
REPS = {"2090": {"rep_code": "2090", "agency": "TEC Sales", "contact": "Mike M", "phone": "(888) 470-2444", "email": "Sales@tec-sales.com", "zip": "07043"},
        "3016": {"rep_code": "3016", "agency": "Rep Co", "contact": "Ann", "phone": "3125550100", "email": "ann@rep.co", "zip": "60601"},
        "3042": {"rep_code": "3042", "agency": "Other Co", "contact": "Old Person", "phone": "3125550199", "email": "new@other.co", "zip": "60602"},
        "3099": {"rep_code": "3099", "agency": "Left Co", "contact": "Gone", "phone": "", "email": "", "zip": ""}}
MAP = {("TX", "TRAVIS"): "2090", ("IL", "WILL"): "3016", ("IL", "WILLIAMSON"): "3042", ("IL", "COOK"): "3099"}  # LEE is missing


def fake(request: httpx.Request) -> httpx.Response:
    q, what = request.url.params, request.url.path.rsplit("/", 1)[1]
    assert request.method == "GET" and q["brand"] == "ST"
    if what == "countries":
        return httpx.Response(200, json=[{"country": "USA"}])
    if what == "counties":
        return httpx.Response(200, json=[{"county": c} for s, c in MAP if s == q["state"]])
    codes = {r for (s, c), r in MAP.items() if s == q["state"] and c.startswith(q.get("county", ""))}
    return httpx.Response(200, json=[REPS[c] for c in sorted(codes)])


def test_columns_of_the_client_files_are_understood():
    rows = repsheet.read_sheet("reps.csv", SHEET.encode())
    assert len(rows) == 6 and rows[0].details["contact"] == "Mike M" and rows[0].details["zip"] == "07043"
    assert repsheet.read_sheet("reps.csv", SHEET.replace(",", ";").encode())[3].code == "3042"
    with pytest.raises(repsheet.SheetError, match="which brand"):
        repsheet.read_sheet("reps.csv", SHEET.replace("Brand", "Label").encode())
    assert {r.brand for r in repsheet.read_sheet("Stahlin reps.csv", SHEET.replace("Brand", "Label").encode())} == {"ST"}
    with pytest.raises(repsheet.SheetError):
        repsheet.read_sheet("reps.exe", b"")


async def test_differences_are_found():
    rows = [r for r in repsheet.read_sheet("reps.csv", SHEET.encode()) if r.brand == "ST"]
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
        out = await agent.compare(rows, agent.Service("ST", client))
    assert out["places"] == 5 and out["right"] == 2 and out["not_offered"] == ["Mexico"]
    assert [w["place"] for w in out["wrong"]] == ["Cook, IL"] and [m["place"] for m in out["missing"]] == ["Lee, TX"]
    assert list(out["gone"]) == ["3099"] and "Williamson" in out["extra"][0]["why"] and out["not_in_sheet"] == ["Williamson, IL"]
    # another way to write a phone number or email is no difference
    assert [(d["code"], d["field"], d["site"]) for d in agent.detail_differences(rows, out["reps"])] == [("3042", "Contact person", "Old Person")]


def test_mistakes_in_the_sheet():
    more = SHEET + "TRAVIS,TX,USA,ST,3016,Rep Co,Boss,Anna,(312) 555-0100,ann@rep.co,60601\nX,TX,USA,ST,7,Y,Z,Z,12,no-mail,1\n"
    notes = " | ".join(agent.sheet_notes(repsheet.read_sheet("r.csv", more.encode())))
    assert "Travis, TX has two reps" in notes and "“Ann” in line 4 but “Anna” in line 8" in notes and "“no-mail” is not a valid email" in notes and "too short" in notes


def test_upload_is_checked_before_the_run(client):
    bad = client.post("/api/rep-sheet", files={"file": ("a.txt", b"x")})
    assert bad.status_code == 400
    got = client.post("/api/rep-sheet", files={"file": ("../../reps.csv", SHEET.encode())}).json()
    assert [(s["site"], s["places"], s["reps"]) for s in got["sites"]] == [("stahlin", 5, 4)] and got["other"] == [{"brand": "AT", "rows": 1}]
    assert client.post("/api/runs", json={"sites": ["stahlin"], "scopes": ["reps"]}).status_code == 400
    assert client.post("/api/runs", json={"sites": ["ecn-korns"], "scopes": ["reps"], "rep_file": got["id"]}).status_code == 400
    with pytest.raises(ConfigError):
        repsheet.load("../../etc/passwd")


def test_the_note_is_used_for_every_choice():
    sites = load_sites()
    plan = orchestrator.interpret("look at /literature on stahlin", [], "", "both", ["complete"])
    assert plan["sites"] == ["stahlin"] and "/literature" in plan["what"] and "complete site" in plan["what"]
    note = "also look at /literature"
    agents = [a.agent for a in rules_from_scopes(["complete", "reps"], note, sites["stahlin"], understand(note, [], sites), None).assignments]
    assert {"custom", "repdata", "routing", "visual"} <= set(agents)
    assert "custom" not in [a.agent for a in rules_from_scopes(["complete"], "be careful", sites["stahlin"], understand("be careful", [], sites), None).assignments]


def test_a_workbook_with_one_tab_per_brand():
    import io

    import openpyxl
    book = openpyxl.Workbook()
    for n, name in enumerate(("Stahlin", "ECN Korns", "Zip list")):
        tab = book.active if n == 0 else book.create_sheet()
        tab.title = name
        tab.append(["Zip"] if n == 2 else ["County", "State Abbr", "Rep Code"])
        tab.append([78701] if n == 2 else ["TRAVIS", "TX", 2090 + n])
    data = io.BytesIO()
    book.save(data)
    assert [(r.brand, r.sheet, r.code) for r in repsheet.read_sheet("all.xlsx", data.getvalue())] == [("ST", "Stahlin", "2090"), ("ECN", "ECN Korns", "2091")]


async def test_the_sheet_decides_which_sites_are_compared(database, monkeypatch):
    monkeypatch.setattr(orchestrator, "start", lambda run_id: None)
    file_id, _ = repsheet.save("reps.csv", SHEET.encode())
    go = lambda sites, scopes: orchestrator.create_runs(sites, "full_site", "both", "", {"scopes": scopes, "rep_file": file_id})  # noqa: E731
    assert [r.site for r in await go([], ["reps"])] == ["stahlin"]
    assert [r.site for r in await go(["ecn-korns", "stahlin"], ["reps"])] == ["stahlin"]
    both = {r.site: r.options["scopes"] for r in await go(["ecn-korns", "stahlin"], ["complete", "reps"])}
    assert both == {"stahlin": ["complete", "reps"], "ecn-korns": ["complete"]}
