# Robroy Site Functionality Knowledge Base

Compiled directly from the local Robroy Drupal repositories under `/home/ygs0052/youngglobes/robroy/` so the **Robroy QA Platform** tests every site like a senior human QA engineer.

> **Safety policy (non-negotiable):**
> - **Dev only** for admin logins, content creation, and final form/email submissions.
> - **Live is strictly read-only**: never log in, never submit forms, never trigger emails. Fill fields up to the final Submit button, assert validity, and stop.
> - Never bypass CAPTCHA / Turnstile.
> - Use QA test data only (`dds@encoretma.com`, text starting with `test`/`tester`).

---

## 1. Site Matrix & Custom Modules

| Site | Dev Branch | Live Branch | Core Custom Modules / Features |
| :--- | :--- | :--- | :--- |
| **Plasti-Bond** (`plastibond`) | `d11-upgrade` | `main` (`master` is stale D8) | `robroy_products` (`rr_catalog` Vue 2 + Solr `/solr/pbcatalog/select`), `quick_submittal` (`/quick-submittal/traditional`, `/quick-submittal/hygienic`), `entity_print` (`phpwkhtmltopdf` + `libmergepdf`), `plastibond_core` (sales rep REST), `robroy_gated_access`, `video_wistia`, `openai_product_sync`, `robroy_products_metadata`, `county`, `robroy_admin` |
| **Rocket Rack** (`rocketrack`) | `d11-upgrade` | `main` | `robroy_products`, `quick_submittal`, `download_revits`, `rocket_rack_rep_locator`, `rep_county`, `robroy_gated_access`, `rocket_rack_ai_chat`, `splitDistributors`, `robroy_admin` |
| **Stahlin** (`stahlin`) | `d11-upgrade` | `master` | `robroy_products`, `quick_submittal`, `robroy_3d_cad`, `img_annotator`, `rocket_rack_rep_locator` (+ advisor locator `/contact/contact-advisor`), `robroy_gated_access`, `robroy_ai_content`, `robroy_pardot`, `webform_file_access` |
| **Robroy Stainless** (`stainless`) | `d11-upgrade` | `main` | `robroy_products`, `quick_submittal`, `robroy_gated_access`, `webform_spam_words`, `webform_validation`, `robroy_admin` |
| **ECN Korns** (`ecn-korns`) | `d11-upgrade` | `master` | `robroy_products`, `quick_submittal`, `robroy` (no site-wide search; product search only) |
| **AttaBox** (`attabox`) | `d11-upgrade` | `master` | One-page landing site in current Dev/Live profiles (repo holds legacy modules `robroy_products`, `robroy_3d_cad`, `img_annotator`, `robroy_gated_access`, `rocket_rack_rep_locator`) |
| **Robroy Corporate** (`corporate`) | `d11-upgrade` | `master` | `robroy`, `download_literature`, `robroy_registration_gateway` (REST → ECK training/certification), `robroy_banner` (shared top banner) |
| **Robroy Rewards** (`loyalty`) | `d11-upgrade` | `master` | Members-only (`/` returns 403 anonymously). `robroy_rewards_system` (ECK `rewards` entity + Webform `rewards` claim flow at `/appreciations/{uuid}`) |
| **Corrosion College** (`corrosion`) | `d11-upgrade` | `master` | `cc_admin`, `/enrollment`, `/re-certification`, `/resources/white-papers`, Webforms |

---

## 2. Shared Functional Flows & How a Human QA Tester Checks Them

### A. Product Catalog / MyCatalog (`rr_catalog` Vue 2 + `entity_print`)
- **Public (Dev & Live, read-only):**
  - Open `/products` and confirm Vue catalog renders rows (`tbody tr.catalog-table-row`) and total count (`.total-count`).
  - Compare **product listing order** (top rows) and **left-side facet padding/spacing** (`.facets`, `.facets label.facet-bucket`) between Dev and Live.
  - Expand left-side facets, click a filter option, confirm count drops, click **Reset Filters**, confirm full count & default order return.
  - Check sorting (e.g., Catalog #, Trade Size), pagination (`Next page`), rows-per-page selector, and opening a product detail page.
  - Negative: search unknown word (`test-zzqnoresult`) → zero rows cleanly; unknown product URL → HTTP 404.
- **Authenticated 3-step MyCatalog PDF flow (Dev only — not compared with Live):**
  1. Log in on Dev (`#/logins`).
  2. Step 1 (`/products`): click a random un-added product `+` SVG link (`tbody tr.catalog-table-row .catalog-flag-link a:not(.added)`). Never click the table-header `+` (adds all).
  3. Step 2 (`Manage MyCatalog`): tick a product checkbox (`label.container` — actual `<input>` is hidden).
  4. Step 3 (`/catalog/complete-document`): test **negative** (empty submit refused; letters in `input.catalog--quantity-field` refused), then fill valid QA project data, check Document Options + Optional Add-Ons, submit, wait for **RFQ/Submittal Confirmation**, click **Download Submittal PDF**, and verify non-empty `%PDF-` file.
  5. Clean up test products added to the QA account.

### B. Quick Submittal (`/quick-submittal`)
- **No login required.** On Plasti-Bond, families include `/quick-submittal/traditional` and `/quick-submittal/hygienic`.
- Positive: products list, tick checkboxes, **Create** (plain email form) and **Create with Cover** (cover project form).
- Negative: click Create with nothing ticked → message asks to select at least one item; empty/invalid email refused; empty cover form refused.
- Dev vs Live: on **Dev**, submit and verify `RFQ/Submittal Confirmation` + valid PDF download; on **Live**, fill fields up to the final Submit button, verify validity, and **stop without submitting**.

### C. Product Search (Solr) & Site-Wide Search
- Compare Dev vs Live anonymously.
- Known keyword returns matching results; clicking a result opens HTTP 200 without Drupal errors.
- Negative: empty or nonsense term (`testzzqxnoresult`, `test-zzqnoresult`) renders cleanly without crash.
- **Plasti-Bond note:** Solr index prefix `pbcatalog`, proxy endpoint `/solr/pbcatalog/select`, product search `/products?search=conduit`, site search `/search/conduit`.
- **Robroy Stainless note:** Solr index prefix `rrcatalog`, proxy endpoint `/solr/rrcatalog_v2/select`, product search `/products?search=conduit`, site search `/content-search?keys=conduit`, Quick Submittal `/quick-submittal` (dynamic family links), rep locator `/rep-finder`, gated videos `/videos`, literature `/literature`, contact `/contact` (plus custom `webform_spam_words` and `webform_validation`). All 8 core routes verified HTTP 200 on both Dev and Live.
- **ECN Korns note:** Product search only (no site-wide search URL). Known shared bugs across ECN Korns / Stainless / Rocket Rack: Search button does not reset pagination back to page 1 (Plasti-Bond already has the newer fix); shared rep locator drops `href="tel:..."` on some multi-card state searches (e.g., FL 2nd card), Miami zip returns no reps, and Enter in zip field loses the search.
- **Catalog selector warning:** Always use `tbody tr.catalog-table-row` (never bare `tr.catalog-table-row`), because `<thead>` also contains a `.catalog-table-row` header row.

### D. Rep Locator & Advisor Locator
- Safe read-only on both Dev and Live.
- Choose state (e.g., Texas) and zip code (`75601`) → verify rep cards render (`#locator-results .rep`) and `tel:` / `mailto:` links match displayed text.
- Negative: alphabetic characters in `#locator-zip` (`abcde`) must not return misleading rep cards.

### E. Gated Content / Videos (`robroy_gated_access`)
- Click lock trigger (`a.gated-access-trigger` or `a[data-bs-target='#gatedAccessModal']`) unless form is visible.
- Negative: empty submit refused; invalid email (`tester-not-an-email`) refused.
- Positive: fill with QA test data, assert valid; on Live or when CAPTCHA is present, **stop before Submit**.

### F. 3D CAD (`robroy_3d_cad`) & Revit Downloads (`download_revits`)
- Negative: empty form refused; invalid email (`tester-not-an-email`) refused; no files selected refused.
- Positive: select files / open CAD modal, fill QA test data, assert valid; on Dev (no CAPTCHA) verify download/confirmation; on Live, **stop before Submit**.

### G. Literature Library (`download_literature`)
- Verify document items render and PDF links respond HTTP 200 with non-empty content.
- If gated by a registration form, test empty/invalid validation and stop before Submit on Live.

---

## 3. Human QA Testing Principles (AI Brain)

1. **Test broadly, not narrowly:** Even when a user mentions a specific issue or fix, check adjacent features, navigation, filters, sorting, search, forms, and responsive layouts.
2. **Positive → Negative → Boundary:** Always verify the happy path first, then test invalid/empty/alphabetic/boundary inputs.
3. **Dev vs Live parity:** Whenever a feature works anonymously on Live, compare behavior, ordering, layout, and spacing against Dev.
4. **Verify fixes truly hold:** When re-testing a fix, reproduce the exact reported scenario first, then test a sibling variation (e.g., another filter group, another page, another viewport).
5. **Report clearly for non-technical readers:** Include exact steps to reproduce, screen resolution, clickable page URL, what is wrong, what it means, expected behavior, and matching screenshots (`Dev`, `Live`, `Differences in red`).
