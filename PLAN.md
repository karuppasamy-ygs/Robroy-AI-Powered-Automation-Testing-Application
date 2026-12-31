# Robroy AI-Powered Autonomous QA & Change-Aware Testing Platform — Master Plan

> **Scope:** All **9** active/maintained Robroy Drupal repositories (`robroy-plastibond`, `robroy-stainless`, `ECN-Korns`, `robroy-rocketrack`, `robroy-stahlin`, `robroy-attabox`, `Robroy-Corporate`, `robroy-appreciation`, `Corrosion-College`), **excluding** `Robroy-Perma-Cote`.  
> **Architecture:** Central Web Server + SSH Git Mirror + Python/Playwright + FastAPI + LiteLLM + React/Tailwind Dashboard.

---

## 1. Executive Summary & Optimizations Over the Initial Idea

Your core vision—an **AI assistant tester** that inspects recent changes, understands *why* a Drupal core/contrib update or UI change happened, generates targeted **positive & negative** test cases (instead of wasting time running every test on the whole site), compares **Live vs Dev**, captures screenshots, and produces a senior-tester-ready report—is completely achievable.

In addition, when a tester **wants** to test an entire site (or any custom user journey) with dynamic data and positive/negative flows, the dashboard provides an **Antigravity-style Prompt Input Screen**. The **Coordinator Agent** reads the tester's prompt and spawns **multiple specialized AI tester agents in parallel** (e.g., *Drupal Health Agent*, *Routing & Auth Agent*, *Catalog & Search Agent*, *Forms & Validation Agent*, *Visual & Responsive Agent*) to cover the whole site quickly and thoroughly.

To make this reliable, secure, and production-grade for a tester who has **no local codebase, no GitHub token, and no server SSH access**, this plan introduces **six key architectural optimizations**:

1. **Central Server with Background SSH Git Mirror:**  
   Since your SSH key has read access to `EncoreMultimedia/*` repositories while testers do not, the platform runs as a **central web application** on your server/VM. The backend runs `git fetch` in the background using your read-only SSH key. Testers simply open a browser URL and click **Run**—zero local setup, zero repos on tester laptops, and zero leaked SSH keys or API tokens.
2. **Autonomous Agentic Test Loop + Safe Playwright Action DSL (Instead of Arbitrary `eval` Code):**  
   The AI **autonomously understands the page and creates its own test scenarios** (both positive and negative) by inspecting live DOM snapshots, accessibility trees, screenshots, and Git diffs in a closed loop (**Observe → Invent Scenario → Execute → Verify → Adapt**). Instead of hallucinating fragile raw Python/JS scripts and running `exec()`, the agent conducts each task using a safe, validated **Playwright Action DSL** (`navigate`, `fill`, `click`, `select`, `assert_text`, `assert_status`, `assert_no_console_errors`, `capture_screenshot`, `check_responsive`). This gives the AI full freedom to design and adapt its own test scenarios while guaranteeing deterministic execution, clean retries, and step-by-step screenshots.
3. **Strict Read-Only Guardrail on Live + Standardized QA Test Data:**  
   Robroy sites use **Webform + Pardot + Cloudflare Turnstile**. Submitting forms on Live creates fake CRM leads and triggers anti-bot blocks. The executor enforces a **hard Read-Only Live Policy**: Live only runs `GET` requests, visual/DOM diffs, routing/404 sweeps, and read-only Admin status/log checks. All form submissions and state-mutating negative tests run on **Dev only**.  
   - **Mandatory Test Data Convention:** Whenever any form or input field is filled with dynamic test data, **all email fields must use `dds@encoretma.com`**, and **all other input values must be prefixed with `test` or `tester`** (e.g., `tester John`, `test Company`, `test_automation_note`).
4. **Two-Source Change Discovery (Git Diff + Live Drupal Admin Cross-Check):**  
   Even if a deployment was manual or a branch is out of sync, the platform cross-checks `git diff` (`composer.lock`, `composer.json`, custom modules/themes) *against* the actual running Drupal site (`/admin/reports/status` and `/admin/modules`) to verify the environment truly reflects the expected update.
5. **Robroy Site-Profile Awareness (Handling Module Drift):**  
   Per `AGENTS.md`, shared custom modules (`robroy_products`, `robroy_admin`, `robroy_3d_cad`, `entity_print`) have drifted across the 9 sites. Each site gets a lightweight YAML profile defining its active branch mapping, catalog/Solr routes, PDF endpoints, and custom features so the AI never tests non-existent routes.
6. **Multi-Provider AI via LiteLLM:**  
   Using **LiteLLM** decouples the platform from any single vendor, letting you plug in **Gemini**, **OpenAI**, or **Anthropic Claude** API keys (e.g., fast/cheap models for log parsing and test-plan drafting; multimodal vision models for screenshot UI inspection).

---

## 2. System Architecture

```mermaid
flowchart TB
    Tester["Tester Browser (No local code / no SSH)"] --> UI["React + Tailwind Dashboard"]
    UI <-->|REST + WebSocket/SSE| API["FastAPI Orchestrator"]

    subgraph Server["Central Automation Server"]
        API --> GitSync["SSH Git Mirror Service (EncoreMultimedia/*)"]
        API --> DrupalOrg["Drupal.org Release & SA Fetcher"]
        API --> Coord["AI Coordinator (LiteLLM: Gemini / OpenAI / Claude)"]
        Coord --> Agents["Parallel Specialist AI Tester Agents (Health / Routing / Catalog / Forms / Visual)"]
        Agents --> Runner["Playwright Execution Engine (Action DSL)"]
        Agents --> Vision["Visual Diff & Responsive Analyzer (Pillow + Vision LLM)"]
        API --> Store["SQLite / PostgreSQL + Screenshot & Report Storage"]
    end

    GitSync -->|Read-only SSH git fetch| GitHub["GitHub: EncoreMultimedia/* (9 Repos)"]
    Runner -->|Read-only GET + Admin Check| Live["Live Sites (9 Brands)"]
    Runner -->|Full Positive/Negative Tests| Dev["Dev Sites (9 Brands)"]
```

### Recommended Tech Stack

| Layer | Choice | Why It Fits |
| :--- | :--- | :--- |
| **Browser Automation** | **Python + Playwright** | Reuses patterns/selectors from `robroy-automation`; best async support for parallel Dev vs Live runs, network/console interception, and multi-viewport screenshots. |
| **Backend API** | **FastAPI (Python)** | Native async support, WebSockets/SSE for real-time test progress streaming, Pydantic validation for AI-generated test plans. |
| **AI Orchestration** | **LiteLLM + Pydantic** | Unified interface for Gemini, OpenAI, and Claude; enforces structured JSON output for test cases and reports. |
| **Visual Comparison** | **Pillow / Pixelmatch + Vision LLM** | Pixel-level bounding-box diffs combined with multimodal AI inspection for layout, CSS, and responsiveness bugs. |
| **Frontend Dashboard** | **React + Vite + Tailwind CSS** | Clean, responsive UI with live run logs, side-by-side screenshot slider, and one-click report export. |
| **Storage** | **SQLite (upgradable to Postgres) + Local Disk** | Stores run history, AI-generated test cases, diffs, screenshots, and HTML/PDF reports. |

---

## 3. Target Sites & Configuration Registry

### 3.1 In-Scope Sites (9 Total — Excluding Permacote)

| Site Key | Brand Name | Repo Name (`EncoreMultimedia/*`) | Key Subsystems to Profile |
| :--- | :--- | :--- | :--- |
| `plastibond` | Plasti-Bond | `plastibond` | `rr_catalog` + Solr + `entity_print` PDF + Webforms |
| `stainless` | Robroy Stainless | `robroy-stainless` | `rr_catalog` + Solr + `entity_print` PDF |
| `ecn-korns` | ECN Korns | `ECN-Korns` | `rr_catalog` + Solr + `entity_print` PDF |
| `rocketrack` | Rocket Rack | `robroy-rocketrack` | `rr_catalog` + Solr + PDF + Revits importer + Rep locator |
| `stahlin` | Stahlin | `robroy-stahlin` | `rr_catalog` + Solr + `robroy_3d_cad` + `img_annotator` |
| `attabox` | AttaBox | `robroy-attabox` | `rr_catalog` + Solr + `robroy_3d_cad` + `redirect-landing/` |
| `corporate` | Robroy | `Robroy-Corporate` | `download_literature` + `robroy_registration_gateway` |
| `loyalty` | Robroy Loyalty | `robroy-appreciation` | `robroy_rewards_system` + Barrio subtheme |
| `corrosion` | Corrosion College | `Corrosion-College` | `cc_admin` + `picture_background_formatter` |

### 3.2 Configuration Files (Server-Side Only)
- `config/sites.yaml`: Maps each site key to `dev_url`, `live_url`, `git_repo_ssh`, `dev_branch` (e.g., `d11-upgrade` or `dev`), `live_branch` (e.g., `main` or `master`), and key smoke routes (`/products`, `/contact`, etc.).
- `config/credentials.yaml` *(gitignored & file-permission locked)*: Stores per-site Dev & Live Drupal admin credentials, plus `.env` for LLM API keys.

---

## 4. Core Workflows & AI Decision Pipelines

### Workflow A: Change-Aware Test Trigger ("Test the Recent Changes")
1. **Tester Input:** Tester selects a site (or "All 9 Sites"), environment (`dev`, `live`, or `dev vs live`), and optionally types an instruction (e.g., *"Test the recent Drupal core update"* or *"Check the new landing page"*).
2. **Git Sync & Diff:**
   - Server runs `git fetch --all` on the mirrored repo.
   - Computes `git log` and `git diff` between `live_branch..dev_branch` (or last `N` commits / date range).
   - Classifies changes into buckets:
     - **Core Update:** `drupal/core-*` changed in `composer.lock`.
     - **Contrib Update:** `drupal/*` modules changed in `composer.lock`.
     - **Custom Code:** PHP/module files under `web/modules/custom/*`.
     - **Theme / UI / CSS / JS:** Files under `web/themes/custom/*` or Twig templates.
     - **Routing / Config / Content:** `*.routing.yml`, `config/sync/*`, `views.view.*`.
3. **AI Triage & Test Plan Generation:**
   - AI receives the classified diff summary + site profile + Drupal.org release notes (if core/contrib changed).
   - AI outputs a **Targeted Test Plan** containing:
     - **Verification Checks** (version match, status errors, dblog errors).
     - **Positive Test Cases** (expected behavior works).
     - **Negative Test Cases** (invalid inputs, 404 handling, unauthorized access, empty form validation, broken filter queries).
   - *Efficiency rule:* If only `webform` and `drupal/core` updated, it **does not** waste time running 3D CAD or Revits importer tests unless core routing/files changed.

### Workflow B: Drupal Core & Contrib Update Verification (Primary Use Case)
When `composer.lock` shows a Drupal Core or Contrib module update:
1. **Release Note & Security Advisory Intelligence:**
   - Automatically extracts old → new versions (e.g., `drupal/core 11.3.1 → 11.3.2`, `drupal/views_bulk_operations 4.2.5 → 4.3.0`).
   - Fetches official release notes & Security Advisories from `drupal.org`.
   - AI summarizes: *Why was this released?* (security fix, bugfix, API change) and *What features/subsystems are touched?*
2. **Admin Environment Verification (Dev & Live):**
   - Logs into `/user/login` via Playwright.
   - Navigates to `/admin/reports/status`:
     - Asserts Drupal Core version matches the expected version in `composer.lock`.
     - Extracts **Errors and Warnings only** (ignores green "OK" checks to keep reports concise).
   - Navigates to `/admin/modules` (or `/admin/reports/updates`) to confirm updated contrib modules are enabled and have no schema/update-pending alerts.
   - Navigates to `/admin/reports/dblog`:
     - Filters by severity (`Emergency`, `Alert`, `Critical`, `Error`, `Warning`) for logs generated *after* the deployment/test start time.
3. **Full Site Routing Sweep (Anonymous + Admin):**
   - Collects routes from `/sitemap.xml`, main navigation menus, site profile key URLs, and key `/admin/*` pages (`/admin/content`, `/admin/structure/views`, `/admin/structure/webform`, `/admin/reports/status`).
   - Visits each route in **two browser contexts** (Anonymous user + Authenticated Admin).
   - Flags any HTTP `>= 400` (500 WSOD, unexpected 403/404), PHP fatal/uncaught exception strings in HTML, JavaScript `console.error`, or failed asset/API network requests.
4. **Targeted Feature Tests:**
   - Executes AI-generated positive & negative tests for the specific contrib modules or core subsystems mentioned in the release notes (e.g., if `search_api_solr` or `entity_print` updated, tests `/products` search + PDF datasheet generation).

### Workflow C: New UI Page & Live vs Dev Visual/Responsive Comparison
When a new page, theme change, or CSS/Twig update is detected (or requested):
1. **Multi-Viewport Capture:**
   - Captures full-page + viewport screenshots on both **Dev** and **Live** at:
     - **Desktop:** `1440 × 900`
     - **Tablet:** `768 × 1024`
     - **Mobile:** `390 × 844`
2. **Automated DOM & Layout Audits (Playwright JS Evaluation):**
   - Horizontal overflow check (`document.documentElement.scrollWidth > window.innerWidth`).
   - Broken images (`img.complete && img.naturalWidth === 0`).
   - Failed webfont loads (`document.fonts`).
   - Overlapping/clipped text containers and invisible interactive elements.
   - Computed style & DOM structure diff between Live and Dev.
3. **Multimodal Vision AI Review:**
   - Sends Dev vs Live paired screenshots (and pixel-diff highlights) to the Vision LLM to identify visual regressions, spacing/alignment issues, broken headers/footers, and mobile responsiveness bugs.

### Workflow D: Prompt-Driven Full-Site Multi-Agent Testing (Antigravity Style)
When the tester wants to test the **entire site** (or a broad custom flow) with dynamic data and both positive & negative scenarios:
1. **Prompt Input Screen:** Tester writes a natural-language prompt (e.g., *"Test the entire Stahlin site on Dev: check all product filters, 3D CAD links, contact forms with positive & negative data, and mobile layout"*).
2. **Multi-Agent Fan-Out:** The **Coordinator Agent** splits the goal across parallel **Specialist AI Tester Agents**:
   - **Agent 1 — Drupal Health & Logs:** `/admin/reports/status`, `/admin/reports/dblog`, module versions.
   - **Agent 2 — Routing & Auth:** Anonymous + Admin crawl of `/sitemap.xml` and menus.
   - **Agent 3 — Catalog, Search & PDF:** Dynamic Solr searches, facet filters, `entity_print` PDF checks.
   - **Agent 4 — Forms & Negative Validation (Dev Only):** Dynamically discovers forms, invents positive & negative cases using `dds@encoretma.com` and `test`/`tester`-prefixed inputs, and verifies client/server validation messages.
   - **Agent 5 — Visual & Responsive:** Desktop/Tablet/Mobile layout & screenshot inspection.
3. **Closed-Loop Autonomy & Unified Report:** Each agent observes the live DOM/screenshots, invents and adapts its own test scenarios, executes them via the Action DSL, and merges its findings into one unified senior-tester summary report.

---

## 5. Safety & Compliance Guardrails

- **Live Environment Protection:** Hard-coded middleware in the Playwright runner blocks form submissions (`POST`/`PUT`/`DELETE` on webforms) and admin config mutations when targeting `live_url`.
- **Standardized QA Test Data Policy:** Enforced automatically in both the AI prompt and the Action DSL validator:
  - **Email fields:** Always use `dds@encoretma.com` for valid/positive test inputs.
  - **Text / Name / Company / Message / Search inputs:** Always prefix dynamic input values with `test` or `tester` (e.g., `tester QA`, `test Robroy Inquiry`).
- **CAPTCHA / Turnstile Respect:** Never attempts to bypass Cloudflare Turnstile or reCAPTCHA. On Dev, negative form tests verify client-side validation (empty required fields, invalid email format) without submitting through Turnstile, or test on Dev forms where Turnstile is disabled/test-keyed.
- **Credential Isolation:** `credentials.yaml` and `.env` never leave the server and are never exposed to the React frontend or LLM prompts.

---

## 6. User-Friendly Dashboard Design

1. **Launch & Prompt Command Center (Antigravity-Style Input):**
   - Select **Site** (single or batch), **Mode** (`Recent Changes`, `Core Update Audit`, `UI / Live vs Dev Compare`, `Full-Site Multi-Agent Run`), and a **Prompt Input Screen** where testers describe any goal in plain English (e.g., *"Test the whole site with dynamic data, positive and negative flows"*).
   - Toggle **Multi-Agent Parallel Execution** and click **"Run"** (or **"Auto-Detect Changes & Run"**).
2. **Live Execution Stream:**
   - Real-time progress stepper & per-agent swimlanes (`Git Sync` → `Coordinator` → `Parallel Tester Agents` → `Visual Diff` → `Final Report`) with live log tailing.
3. **Test Results & Senior-Tester Summary Report:**
   - **AI Executive Verdict:** `PASS` / `PASS WITH WARNINGS` / `FAIL` + plain-English summary of what changed, what was tested, and what broke.
   - **Drupal Health Card:** Core version match badge, `/admin/reports/status` errors-only table, and new `dblog` errors.
   - **Test Case Matrix:** Expandable list of Positive & Negative test cases generated by the AI, with step-by-step pass/fail status and attached screenshots.
   - **Visual Comparison Viewer:** Interactive side-by-side / overlay slider for Dev vs Live across Desktop, Tablet, and Mobile.
   - **Export:** Downloadable **HTML / PDF / Markdown** report for sharing with developers or clients.

---

## 7. Phased Implementation Roadmap

| Phase | Deliverable | Key Outcomes |
| :--- | :--- | :--- |
| **Phase 1: Core Infrastructure** | Central server skeleton, `sites.yaml` (9 sites), SSH Git mirror, FastAPI + SQLite + LiteLLM adapter | Backend can pull `EncoreMultimedia/*` diffs on demand without tester local code. |
| **Phase 2: Drupal Core & Health Engine** | Admin login, `/admin/reports/status` parser, `dblog` error extractor, Drupal.org release-note fetcher, Admin+Anon routing sweep | Automates 100% of manual Drupal core update verification & error discovery. |
| **Phase 3: AI Test Brain & Action DSL** | Safe JSON Action DSL + Playwright executor + Positive/Negative test generator + Live Read-Only guardrails | AI dynamically writes and executes targeted smoke & edge-case tests from Git diffs. |
| **Phase 4: Visual & Responsive Engine** | Multi-viewport screenshots, DOM/CSS layout audits, Pixelmatch + Vision LLM Live-vs-Dev analyzer | Catches UI, CSS, and mobile responsiveness regressions on new and updated pages. |
| **Phase 5: Dashboard & Reporting** | React + Tailwind UI, WebSocket live progress, interactive screenshot slider, HTML/PDF report export | Polished, tester-friendly web app ready for daily QA use across all 9 sites. |
