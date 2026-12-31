"""Reads the client's rep sheet (Excel or CSV): which sales rep belongs to which county.

The column names are the ones seen in the real client files (ECN Korns, Belding). Contact = "Main Contact"
when the sheet has it. Brand = the Brand column; without one, the name of the tab or of the file. So one
file may hold several brands, in one tab or in several.
"""
from __future__ import annotations

import csv
import io
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .config import ConfigError
from .settings import settings

MAX_BYTES, MAX_ROWS = 15_000_000, 150_000
COLUMNS = {
    "county": ["County", "County Name"], "state": ["State Abbr", "State Abbrev", "State Abbv", "State Abbreviation", "State Code"],
    "country": ["Country", "Country1"], "brand": ["Brand", "Brand Code"], "code": ["Rep Code", "RepAgencyCode", "Agency Code"],
    "agency": ["Agency", "RepAgency"], "contact": ["Main Contact", "Main Contract", "Contact", "Principal"],
    "email": ["MainContactEmail", "Email", "Principal Email"], "phone": ["Phone"], "fax": ["Fax"], "address": ["Address"],
    "city": ["City"], "rep_state": ["Rep State", "State2"], "zip": ["Zip", "Zip Code"],
}
REQUIRED = {"county": "County", "state": "State Abbr", "code": "Rep Code"}
BRAND_WORDS = {"PB": "plasti", "RS": "stainless", "ST": "stahlin", "AT": "atta", "RR": "rocket", "PM": "perma", "ECN": "korns"}
DETAILS = {"agency": "Company", "contact": "Contact person", "email": "Email", "phone": "Phone", "fax": "Fax", "address": "Address",
           "city": "City", "rep_state": "State", "zip": "Zip"}


class SheetError(ConfigError):
    """A message the tester can act on."""


@dataclass
class Row:
    line: int
    sheet: str
    brand: str
    country: str
    state: str
    county: str
    code: str
    details: dict[str, str] = field(default_factory=dict)

    @property
    def place(self) -> tuple[str, str, str]:
        return self.country, self.state, county_key(self.county)

    def where(self) -> str:
        return ", ".join(x for x in (self.county.title(), self.state, "" if self.country == "USA" else self.country) if x)


def _key(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def county_key(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().upper()


def text_of(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\s+", " ", str(value)).strip()


_SUFFIXES = (" CITY AND BOROUGH", " CENSUS AREA", " MUNICIPALITY", " BOROUGH", " COUNTY", " PARISH")


def county_name(name: str) -> str:
    """Same county, other way of writing: "St. Clair County" = "ST CLAIR", "DeKalb" = "DE KALB"."""
    text = re.sub(r"\s+", " ", re.sub(r"[.,']", "", name.upper())).strip()
    text = next((text.removesuffix(s) for s in _SUFFIXES if text.endswith(s) and text != s.strip()), text)
    return re.sub(r"[^A-Z0-9]", "", text)


def zip_list() -> list[tuple[str, str, str]]:
    """(zip, state, county) of the USA, from the client's file "Full Zip Code to County List"."""
    with open(Path(__file__).parent / "reference" / "zip_county.csv", newline="", encoding="utf-8") as f:
        return [(r["zip"], r["state"], r["county"]) for r in csv.DictReader(f)]


def _country(value: str) -> str:
    return "USA" if _key(value) in ("", "us", "usa", "unitedstates", "unitedstatesofamerica") else value


def brand_in(name: str) -> str:
    """ "Stahlin" or "ST reps" -> ST."""
    words = re.split(r"[^A-Z]+", name.upper())
    return next((b for b, w in BRAND_WORDS.items() if w in name.lower() or b in words), "")


def _tables(name: str, data: bytes):
    if name.lower().endswith(".csv"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        first = text.split("\n", 1)[0]
        yield "CSV", csv.reader(io.StringIO(text), delimiter=max(",;\t", key=first.count))
        return
    import openpyxl

    try:
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise SheetError("The file could not be opened. Save it again as .xlsx or .csv and upload it once more.") from exc
    for sheet in book:
        yield sheet.title, sheet.iter_rows(values_only=True)


def read_sheet(name: str, data: bytes) -> list[Row]:
    if not name.lower().endswith((".csv", ".xlsx")):
        raise SheetError("Upload the client's sheet as .csv or .xlsx.")
    rows, almost = [], ""
    for title, table in _tables(name, data):
        columns: dict[str, int] | None = None
        named = brand_in(title) or brand_in(Path(name).stem)
        for line, cells in enumerate(table, 1):
            if line > MAX_ROWS:
                raise SheetError(f"The sheet “{title}” has more than {MAX_ROWS:,} rows.")
            if columns is None:
                if line > 10:
                    break  # a pivot table or a lookup list, not rep data
                heads = [_key(c) for c in cells]
                found = {f: next((heads.index(_key(n)) for n in names if _key(n) in heads), -1) for f, names in COLUMNS.items()}
                missing = [label for f, label in REQUIRED.items() if found[f] < 0]
                if not missing and found["brand"] < 0 and not named:
                    almost = f"The sheet “{title}” does not say which brand it is for. Add a Brand column, or name the tab after the brand (for example Stahlin)."
                elif not missing:
                    columns = {f: i for f, i in found.items() if i >= 0}
                elif len(missing) < 2:
                    almost = f"In the sheet “{title}” these columns were not found: {', '.join(missing)}."
                continue
            get = lambda f: text_of(cells[columns[f]]) if f in columns and columns[f] < len(cells) else ""  # noqa: E731
            if not (get("code") or get("county") or get("state")):
                continue
            details = {f: get(f) for f in DETAILS if f in columns}
            if details.get("zip", "").isdigit():
                details["zip"] = details["zip"].zfill(5)  # Excel drops the first 0 of a zip code
            rows.append(Row(line, title, get("brand").upper() or named, _country(get("country")), get("state").upper(), get("county"), get("code").upper(), details))
    if not rows:
        raise SheetError(almost or "No rep data was found. The sheet needs the columns County, State Abbr and Rep Code, and a Brand column or tabs named after the brand.")
    return rows


def same(name: str, a: str, b: str) -> bool:
    """Formatting is not a difference: 770-367-9880 is the same phone number as (770) 367-9880."""
    if name in ("phone", "fax"):
        a, b = (re.sub(r"\D", "", x) for x in (a, b))
        a, b = (x[1:] if len(x) == 11 and x[0] == "1" else x for x in (a, b))
        return a == b
    if name == "zip":
        a, b = (x[:5] if re.fullmatch(r"\d{5}-\d{4}", x) else x for x in (a, b))
    return text_of(a).lower() == text_of(b).lower()


# ------------------------------------------------------------------------------- uploads
def _folder() -> Path:
    path = settings.data_dir / "uploads"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def save(name: str, data: bytes) -> tuple[str, list[Row]]:
    if len(data) > MAX_BYTES:
        raise SheetError("The file is larger than 15 MB.")
    name = re.sub(r"[^\w .()-]", "_", Path(name.replace("\\", "/")).name)[-100:]
    rows = read_sheet(name, data)
    file_id = uuid.uuid4().hex
    (_folder() / f"{file_id}__{name}").write_bytes(data)
    return file_id, rows


def load(file_id: str) -> tuple[str, list[Row]]:
    found = next(_folder().glob(f"{file_id}__*"), None) if re.fullmatch(r"[0-9a-f]{32}", file_id or "") else None
    if found is None:
        raise SheetError("Upload the client's rep sheet first.")
    return found.name.split("__", 1)[1], read_sheet(found.name, found.read_bytes())
