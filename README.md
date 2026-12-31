# Robroy AI-Powered QA & Change-Aware Testing Platform

A central web app that tests the 9 maintained Robroy Drupal sites. A tester opens a browser,
picks a site, types what they want tested and presses **Run**. No code, Git access or SSH key
is needed on the tester's computer.

```
Tester browser ──> Dashboard (React) ──> API server (FastAPI)
                                            ├─ Git mirror  ── read-only `git fetch` of EncoreMultimedia/*
                                            ├─ drupal.org  ── release notes + security advisories
                                            ├─ Coordinator ── picks the specialist agents
                                            ├─ 5 agents    ── drive Chromium (Playwright) on Dev / Live
                                            └─ SQLite + screenshots + reports
```

The full design is in [PLAN.md](PLAN.md).

## What it does

Start page, in this order: **1 Site** → **2 Where** (Dev, Live or both) → **3 What to test** (tick one or more) → **4 Text box**.

| Choice | What happens | Text box |
| --- | --- | --- |
| **Latest changes** | Writes and runs test cases for the commits of the newest day (or the day you pick) | optional |
| **Complete site** | Every area, admin pages (with a login), and creating and deleting a test page on Dev | optional |
| **Own request** | Tests what you describe, for example a new page | needed |
| **Rep locator data** | Compares the client's rep sheet (.csv or .xlsx) with the rep locator | optional |

- **Questions back:** when a text is unclear, the tool asks a few questions before it starts. For a flow it knows (`config/workflows.yaml`)
  it only asks for the site when none is named.
- **Rep locator, literature and videos** (`backend/app/agents/features.py`, area `features`): rep locator by state and zip code (no client sheet needed),
  advisor locator, every literature download, the form of a locked video. Taken over from the older `robroy-automation` project. The page addresses are in
  `config/sites.yaml` (`rep_locator`, `advisor_locator`, `literature`, `gated_video`); a site without an address is not tested for that function.
- **More catalog tests** (`backend/app/agents/catalog_flows.py`): a real filter with Reset, product search, 3D CAD and Revit forms with correct data.
  After the MyCatalog test the added product is taken off the list again.
  Forms with a CAPTCHA are filled in and checked, but never sent; the report says so.
- **Quick Submittal** (`backend/app/agents/quick_submittal.py`): tested as a visitor without login, with and without cover page. With a Dev login
  the site's log then proves that the emails were sent; that Drupal saved each request is proven without a login (answer 201 with a number). It is a different feature from the 3-step MyCatalog flow.
- **Rep sheet:** needs County, State Abbr, Rep Code, and a Brand column or one tab per brand. Only brands in the sheet are tested.
  Every place is compared with `replocator.robroy.com`, a sample also on the real pages.
  Zip codes: a zip code of every county is searched (up to three when nobody is found), not all 41,000. The list is `backend/app/reference/zip_county.csv`.
- **Page not found (404):** a page the AI tried is reported when it is missing on one site only, or when a link leads to it.
  A page that is missing on Dev and Live and is not linked was guessed by the AI and is left out (`backend/app/missing.py`).
- **Priority:** high is only for system errors, functions that do not work, and content that cannot be created, changed or deleted
  (and an admin page that is open to everyone). Everything else is listed under its category (`backend/app/priority.py`).
- **Rep data table:** yellow = changed (client's sheet → website), green = new in the sheet, red = on the website but not in the sheet.
  Shown in the report, the PDF, the test cases and the History page. A click on a screenshot opens it in a popup.
- **Client view and Developer view** (switch at the top of a report, also for the PDF). Client: plain words, numbers, screenshots.
  Developer: also hints, test steps, headers, logs and the decisions of the testers. It is a way to read the report, not an access lock.
- **Status and notes** per problem: Confirmed, Known issue, False positive, Fixed, Won't fix. They belong to the site, so later runs know them.
  Known issue, False positive and Won't fix are listed separately and not counted. They are reported again when they appear on another
  environment, or when the rep sheet has new wrong rows. The AI model gets the names of false positives (never the notes) and does not write them again.
- **New or seen before:** every problem says if it is new, seen since an earlier run, or came back after it was marked as fixed.
- **Re-run failed tests only:** repeats the same steps, without new AI tests, and lists what is fixed, still there or not tested.
  Rep data, forms and similar areas without saved steps run again as a whole area.
- **Report:** most important problems first, export as **PDF only**.

### Learning from earlier runs

`step fails -> saved lesson -> fixed rules -> AI model -> question for the tester`

- **Memory** (`backend/app/memory.py`, tables `site_selectors`, `site_lessons`, `site_answers` in `data/qa.db`): buttons and fields that worked,
  how a failed step was solved, and the testers' answers. Kept per site; what is learned in the catalog (`rr_catalog`) is offered to all catalog sites.
  An entry that fails twice in a row is no longer used.
- **Recovery** (`backend/app/recovery.py`): at most 2 other ways per failed step and 8 AI calls per tested page. An AI idea only runs when it passes
  the same safety checks as a test and the button really is on the page. A failed *check* is never repaired, and a button written by people in a fixed test
  is never replaced by another one: when it is gone, that is a finding.
- **Questions for you:** when the tool is stuck it asks in the report instead of guessing. The answer is saved for the site and sent to the AI model
  in later runs, so write no passwords or client data there.
- **Learned knowledge** (Developer view): shows what is saved, with "Forget" for wrong entries.
- **Requested test marked as false positive:** a test you asked for that fails never gives PASS, also when its problem carries that mark.

### Robroy Rewards: gifts, and tests that Claude writes from the code

- **Gifts & rewards** tests the whole flow: `/sendagift` form -> Mail Preview -> email with the private link -> customer picks one product -> link is used up -> stock is one lower.
- **Nothing is sent by accident.** Each gift also emails the client's office (`marketing@robroy.com`). A gift is only sent on Dev, with an admin login, and when the
  office address in `/admin/config/robroy/mails` is a test address (or `gift_office_ok: true` in `config/sites.yaml`). Otherwise the report says "not tested".
- **Written tests** (`agents/code_tests.py`): the smart model reads the code of the feature from the Git copy and writes positive and negative tests in the JSON test language.
  Email addresses and private links are taken out first. The tests can never send a form. They are kept in `data/written_tests` until the code changes.
- A failed written test is checked against the code again: a proven website bug is reported, a wrong test is repaired once, anything unclear is "needs review".

## Safety rules (built in, not optional)

| Rule | How it is enforced |
|---|---|
| **Live is read-only** | A network filter on every browser context aborts any non-GET request to Live (two exceptions: the admin login, and `POST /_s/catalog`, the catalog's Solr search query, which changes nothing). The DSL also rejects `submit` on Live. |
| **No admin changes on Dev** | POSTs under `/admin`, `/node/add`, `*/edit`, `*/delete` are aborted. |
| **No state-changing URLs** | `/cron`, `/update.php`, `/core/rebuild.php` and similar are never requested. |
| **CAPTCHA / Turnstile is never bypassed** | A form with a CAPTCHA is not submitted; the test is reported as *skipped* and validation is checked without submitting. A CAPTCHA on the login form skips the admin checks. |
| **QA test data only** | Every email value must be `dds@encoretma.com`; every other typed value must start with `test` or `tester` (numbers, phones and dates are allowed). Checked in the AI prompt, in the DSL validator and again against the real field before typing. |
| **AI cannot run code** | Agents return JSON in a fixed Action DSL (`navigate`, `click`, `fill`, `select`, `check`, `submit`, `wait_for`, `assert_*`, `capture_screenshot`, `check_responsive`). Nothing a model writes is passed to `eval`/`exec`. Navigation is limited to the site under test. |
| **Secrets stay on the server** | `config/credentials.yaml` and `.env` are gitignored; admin logins are stored encrypted, with the key outside the project (`~/.config/robroy-qa/logins.key`, or `QA_KEY_FILE`); rep sheets are not sent to an AI model; passwords are scrubbed from logs, stored events and AI prompts. |

## Setup (on the server)

Needs Python 3.11+, Node 20+ and Git.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
```

```bash
.venv/bin/playwright install chromium
```

```bash
cp .env.example .env && cp config/credentials.example.yaml config/credentials.yaml && chmod 600 .env config/credentials.yaml
```

```bash
./run.sh
```

Then open `http://<server>:8000`.

1. **`.env`**: add at least one AI key (Gemini, OpenAI or Anthropic) and choose the three models. Default: Claude Opus 5.6 (`anthropic/claude-opus-5-6`) writes the tests, Gemini does the small jobs and is the backup.
   Without a key the platform still runs, with rule-based test cases instead of AI-invented ones.
   Set `DASHBOARD_PASSWORD` unless the server is only reachable on a private network.
2. **`config/credentials.yaml`**: a Drupal admin account per site and environment. Sites left
   empty skip the admin checks (reported as a warning).
3. **`config/sites.yaml`**: all 9 sites have Dev and Live URLs (confirmed 2026-12-28). Sites without a URL for the chosen
   environment cannot be selected in the dashboard.
4. **Git access**: the server user needs read access to `EncoreMultimedia/*` over SSH
   (`GIT_SSH_KEY` in `.env` points at a specific key). Mirrors are kept in `data/mirrors/`.

### Try it without real sites

```bash
.venv/bin/python -m backend.tests.demo_server
```

Starts two fake Drupal sites on localhost and the dashboard on port 8000.

## Development

```bash
.venv/bin/python -m pytest
```

```bash
cd frontend && npm install && npm run dev
```

`npm run dev` serves the dashboard on :5173 and forwards `/api` to the server on :8000.
`npm run build` type-checks and writes `frontend/dist`, which the API server then serves.

| Path | What |
|---|---|
| `backend/app/git_mirror.py` | SSH mirror, diff, `composer.lock` parsing, change buckets |
| `backend/app/drupal_org.py` | Release notes and security advisories |
| `backend/app/browser.py` | Playwright sessions, network guard, admin login |
| `backend/app/dsl.py`, `executor.py` | Action DSL, validation, step runner |
| `backend/app/health.py`, `sweep.py`, `visual.py` | Status/dblog/modules parsers, routing sweep, visual engine |
| `backend/app/agents/` | Closed-loop agent, five specialists, coordinator |
| `backend/app/triage.py`, `rerun.py` | Status, notes and known issues; re-run of failed tests |
| `backend/app/memory.py`, `recovery.py`, `pagejs.py` | Memory of earlier runs, second ways for failed steps, reading of the page |
| `backend/app/orchestrator.py`, `report.py`, `main.py` | Run pipeline, report + PDF, API |
| `backend/app/present.py`, `explain.py` | Plain wording of the report |
| `backend/app/intent.py`, `clarify.py` | Understands the text box, asks questions back |
| `backend/app/vault.py` | Encrypts the logins |
| `backend/app/repsheet.py`, `agents/repdata_agent.py` | Client's rep sheet |
| `backend/tests/` | Unit tests and real-browser tests against a fake Drupal site |
| `frontend/src/` | Dashboard |

## Known limits

- Live of Plasti-Bond and Rocket Rack loads the product list with `POST /solr/<index>/select`. The read-only rule blocks it, so catalog tests that need
  the list are shown as "not tested" there.

- Quick Submittal: each test sends two requests on Dev. The transfer to Pardot (CRM) and the text inside the PDF are not checked.
- Every PDF test on Dev sends one RFQ form with QA test data and adds a product to MyCatalog of the QA account. When that list fills
  the first page of products, the test first takes a few off again.

- The catalog agent searches through the site's search URL (a page visit), so it can use a real
  term such as "conduit". Text typed into any input still follows the `test`/`tester` rule.
- Log entries are read from the first pages of `/admin/reports/dblog` (last 24 hours) because the
  severity filter on that page needs a POST, which is blocked on Live.
- Module versions are matched by drupal.org project name; sub-modules with other names are noted,
  not failed.
