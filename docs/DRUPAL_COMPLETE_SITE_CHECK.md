# Drupal Complete Site Check Standard

Based on Drupal 10/11 upgrade & QA best practices and the Robroy QA Platform's safety rules, every **Complete Site Check** (`full_site`) covers all 7 phases below:

## Phase 1: Anonymous Public Page Sweep (`routing`)
- Crawl public navigation, smoke routes, and internal links as an **anonymous visitor**.
- Verify HTTP status codes (200 for live pages, 404 for unknown URLs — never 500/white screen).
- Confirm **no PHP errors**, no **JavaScript console errors**, and no **failed subresources** (CSS, JS, images, fonts, 3rd-party scripts).
- Confirm **broken links** are caught across header, body, and footer menus.
- Verify anonymous users **cannot access** admin paths (`/admin`, `/node/add`, `/admin/reports/dblog`, etc. must return 403/redirect to login).

## Phase 2: Public Functionality Testing (`catalog`, `features`, `forms`)
- **Dev & Live (read-only on Live, no login, no submit):**
  - Product Catalog `/products` (read-only Solr `/select` allowed on Live): listing loads, **order matches Dev vs Live**, **facet padding/spacing matches Dev vs Live**, filters narrow count, **Reset Filters** restores full list, sorting & pagination work.
  - Product Search (Solr) & Site-Wide Search: known term returns results, clicking a result opens cleanly, nonsense term renders cleanly.
  - Rep Locator & Advisor Locator: state/zip lookup returns valid `tel:` / `mailto:` links; alphabetic zip rejected.
  - Literature Library: PDF links respond HTTP 200 with non-empty content.
  - Multi-step forms (Quick Submittal, Gated Videos, 3D CAD, Revit, Contact): positive + negative validation (empty submit, invalid email, letters in phone/numeric fields). On Live, **stop before final Submit**.
- **Dev only:** full form submissions (if no CAPTCHA) and authenticated MyCatalog 3-step PDF download (always labeled `"Tested on Dev only — not compared with Live."`).

## Phase 3: Visual & Style Comparison — Dev vs Live (`visual`)
- Compare key pages across **Desktop (`1440×900`)**, **Tablet (`768×1024`)**, and **Mobile (`390×844`)**.
- Check horizontal overflow, broken images, clipped text, overlapping interactive elements (excluding intentional inline subscribe forms and Drupal admin chrome).
- Generate side-by-side **`Dev`**, **`Live`**, and **`Differences in red`** screenshots.

## Phase 4: Dev Admin CRUD Lifecycle (`content`)
- Log in as admin on **Dev only** (never on Live).
- **Create** a test node (`test automation ... please ignore`) unpublished/draft where supported.
- **Read** the saved node page and confirm title & HTTP 200.
- **Update** the title, save, and verify the edit persists; confirm empty title is blocked.
- **Delete** the test node and confirm `/node/{nid}` returns 404.

## Phase 5: Dev Admin Routing Sweep (`routing`)
- Visit core admin pages (`/admin/content`, `/admin/structure/views`, `/admin/structure/webform`, `/admin/reports/status`, `/admin/reports/dblog`, `/admin/modules`, `/admin/people`, `/admin/config`).
- Confirm HTTP 200, no PHP/Drupal errors, and no contextual/admin JS 500s.

## Phase 6: Recent Log Messages & Status Report (`health`)
- Read `/admin/reports/status`: verify Drupal core version, PHP version (8.3+ for D11), pending DB updates, and Error/Warning entries.
- Read `/admin/reports/dblog`: capture **emergency, alert, critical, error, warning**, AND **PHP deprecation notices** (`Deprecated` / `Deprecation` even when logged as `notice`/`debug`).
- Flag recurring `page not found` (404) and `access denied` (403) entries as informational.

## Phase 7: Security & HTTP Headers (`http`)
- Verify key security headers (`Content-Security-Policy`, `X-Content-Type-Options`, `Strict-Transport-Security`, `X-Frame-Options`, `Referrer-Policy`) and report missing/misconfigured headers.
