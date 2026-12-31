"""Fixed, hand-written page scripts. These are the only scripts the platform evaluates in a
page: nothing an AI model writes is ever passed to evaluate()."""

# The Drupal admin toolbar and its helpers: only editors see them, so they are never part of a test.
ADMIN_CHROME = ("#toolbar-administration, .toolbar-bar, .toolbar-tray, .gin-secondary-toolbar, .gin-breadcrumb, "
                ".contextual, .contextual-links")

# What an agent "sees": a compact description of the page (never field values or cookies).
OBSERVE_JS = r"""
() => {
  const clean = (s, n) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const visible = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : s;
  const chrome = (el) => !!el.closest('__CHROME__');
  const captchaSel = ".cf-turnstile, [name='cf-turnstile-response'], .g-recaptcha, [name='g-recaptcha-response'], iframe[src*='challenges.cloudflare.com'], iframe[src*='recaptcha'], .h-captcha, .captcha";
  const forms = [...document.querySelectorAll('form')].filter(f => visible(f) && !chrome(f)).slice(0, 8).map((f, i) => {
    const fsel = f.id ? '#' + esc(f.id) : `form:nth-of-type(${i + 1})`;
    const fields = [...f.querySelectorAll('input, select, textarea')]
      .filter(el => !['hidden', 'submit', 'button', 'image', 'reset'].includes(el.type) && visible(el))
      .slice(0, 25).map(el => {
        const label = el.labels && el.labels[0] ? el.labels[0].innerText : (el.getAttribute('aria-label') || el.placeholder || '');
        const o = { selector: el.id ? '#' + esc(el.id) : `${fsel} [name="${el.name}"]`, name: el.name || '',
                    type: el.tagName === 'SELECT' ? 'select' : (el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text')),
                    required: !!el.required || el.getAttribute('aria-required') === 'true', label: clean(label, 60) };
        if (el.tagName === 'SELECT') o.options = [...el.options].slice(0, 8).map(x => clean(x.text, 30));
        return o;
      });
    const btn = f.querySelector('[type=submit], button:not([type=button])');
    return { selector: fsel, method: (f.getAttribute('method') || 'get').toLowerCase(),
             action: clean(f.getAttribute('action'), 120), has_captcha: !!f.querySelector(captchaSel),
             submit: btn ? (btn.id ? '#' + esc(btn.id) : fsel + ' [type=submit]') : '', fields };
  });
  const seen = new Set();
  const links = [...document.querySelectorAll('a[href]')].filter(a => visible(a) && !chrome(a)).map(a => {
    try { const u = new URL(a.href, location.href);
      if (u.origin !== location.origin) return null;
      const p = u.pathname + u.search; if (seen.has(p)) return null; seen.add(p);
      return { text: clean(a.innerText || a.getAttribute('aria-label'), 50), path: p };
    } catch (e) { return null; }
  }).filter(Boolean).slice(0, 40);
  return {
    url: location.pathname + location.search,
    title: clean(document.title, 120),
    headings: [...document.querySelectorAll('h1, h2, h3')].filter(visible).slice(0, 15).map(h => h.tagName + ': ' + clean(h.innerText, 80)),
    messages: [...document.querySelectorAll('.messages, [role=alert], .form-item--error-message, .error')].filter(visible).slice(0, 6).map(m => clean(m.innerText, 200)),
    forms, links,
    text: clean(document.body ? document.body.innerText : '', 900),
  };
}
""".replace("__CHROME__", ADMIN_CHROME)

# The real controls of the page with selectors that were tried on the page itself: a selector is only
# listed when its first match is exactly this element (the executor always uses the first match).
DISCOVER_JS = r"""
() => {
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const cut = (s, n) => norm(s).slice(0, n);
  const chrome = (el) => !!el.closest('__CHROME__');
  const visible = (el) => { const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2 && !el.closest('.visually-hidden, .sr-only') && el.checkVisibility({ opacityProperty: true, visibilityProperty: true }); };
  const quote = (v) => '"' + v.replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"';
  const esc = (s) => CSS.escape(s);
  const firstIs = (sel, el) => { try { return document.querySelector(sel) === el; } catch (e) { return false; } };
  const STATE = /^(added|active|is-active|selected|checked|open|collapsed|disabled|show|flagged|focus|hover|router-link.*)$/;
  const classes = (el, n) => [...el.classList].filter(c => /^[a-zA-Z][\w-]*$/.test(c) && !STATE.test(c)).slice(0, n).map(c => '.' + esc(c)).join('');
  const stableId = (id) => id && !/--[\w-]{8,}$|\d{6,}|^(ember|react|radix|headlessui)/.test(id);
  const pathOf = (el) => {            // last resort: the position below the nearest element with an id
    const parts = [];
    for (let n = el; n && n !== document.documentElement; n = n.parentElement) {
      if (n !== el && stableId(n.id)) { parts.unshift('#' + esc(n.id)); break; }
      const same = n.parentElement ? [...n.parentElement.children].filter(x => x.tagName === n.tagName) : [n];
      parts.unshift(n.tagName.toLowerCase() + (same.length > 1 ? `:nth-of-type(${same.indexOf(n) + 1})` : ''));
    }
    return parts.join(' > ');
  };
  const words = (el) => cut(el.innerText || el.value || el.getAttribute('aria-label') || el.title || '', 80);
  const rowOf = (el) => { const r = el.parentElement && el.parentElement.closest('tr, li, article, [class*=row], [class*=card]');
    if (!r) return '';
    const part = r.tagName === 'TR' && r.closest('tbody, thead');    // an icon in the table head is for ALL rows
    return (part ? part.tagName.toLowerCase() + ' ' : '') + r.tagName.toLowerCase() + classes(r, 1); };
  const selectorOf = (el) => {
    const tag = el.tagName.toLowerCase(), out = [];
    if (stableId(el.id)) out.push('#' + esc(el.id));
    if (el.name) { out.push(`${tag}[name=${quote(el.name)}]`);
      if (el.value && /^(checkbox|radio|submit|button)$/.test(el.type)) out.push(`${tag}[name=${quote(el.name)}][value=${quote(el.value)}]`); }
    if (tag === 'label' && el.htmlFor) out.push(`label[for=${quote(el.htmlFor)}]`);
    if (tag === 'input' && /^(submit|button)$/.test(el.type)) out.push(`input[type=${quote(el.type)}][value=${quote(el.value)}]`);
    for (const a of ['aria-label', 'title']) if (el.getAttribute(a)) out.push(`${tag}[${a}=${quote(el.getAttribute(a))}]`);
    for (const sel of out) if (firstIs(sel, el)) return sel;
    if (tag !== 'input') {   // same meaning as Playwright's :has-text()
      // a counter such as "Racks (76)" or a badge changes all the time: the words without it come first
      const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), leaves = [];
      while (walk.nextNode()) leaves.push(cut(walk.currentNode.data, 60).replace(/\s*\(\d+\)$/, ''));
      leaves.sort((a, b) => b.length - a.length);
      const texts = [leaves.find(t => /[a-z]{2}/i.test(t)), cut(el.innerText, 60)].filter(t => t && t.length > 1);
      for (const text of texts) for (const base of [tag + classes(el, 1), tag]) {
        let list = []; try { list = [...document.querySelectorAll(base)]; } catch (e) {}
        if (list.find(e => norm(e.textContent).toLowerCase().includes(text.toLowerCase())) === el) return `${base}:has-text(${quote(text)})`;
      }
    }
    const href = el.getAttribute('href');
    if (href && href.length < 160 && firstIs(`${tag}[href=${quote(href)}]`, el)) return `${tag}[href=${quote(href)}]`;
    const sig = `${rowOf(el)} ${tag}${classes(el, 3)}`.trim();
    if (el.classList.length && firstIs(sig, el)) return sig;
    return pathOf(el);
  };
  const site = (el) => { try { const u = new URL(el.href, location.href); return u.origin === location.origin ? (u.pathname + u.search).slice(0, 80) : u.origin; } catch (e) { return ''; } };

  // ---- clickable controls
  const main = document.querySelector('main, [role=main], #main-content');
  const inFrame = (el) => !!el.closest('header, footer, nav[role=navigation]') && !(main && main.contains(el));
  const controls = [...document.querySelectorAll("a[href], a[class], button, [role=button], [role=tab], summary, input[type=submit], input[type=button]")]
    .filter(el => !chrome(el) && visible(el) && !(el.tagName === 'A' && inFrame(el)));
  const clickables = [], groups = new Map();
  for (const el of controls) {
    const text = words(el), icon = !norm(el.innerText) && !el.value && !!el.querySelector('svg, img, i') || (!text && el.classList.length > 0);
    const kind = el.getAttribute('role') === 'tab' || /(^|[-_ ])(tab|step|wizard)|nav--link/i.test(el.className && el.className.baseVal === undefined ? el.className : '') ? 'tab'
      : icon ? 'icon' : el.tagName === 'A' ? 'link' : 'button';
    const base = `${rowOf(el)} ${el.tagName.toLowerCase()}${classes(el, 3)}`.trim();
    if (icon && el.classList.length) {        // the same icon in every row is one entry
      const g = groups.get(base) || { base, all: [], text };
      if (!groups.has(base)) { groups.set(base, g); clickables.push(g); }
      g.all.push(el); continue;
    }
    clickables.push({ el, kind, text });
  }
  const list = clickables.map(c => {
    if (c.el) return { selector: selectorOf(c.el), kind: c.kind, text: c.text, ...(c.el.tagName === 'A' && c.el.href ? { href: site(c.el) } : {}),
                       ...(c.kind === 'tab' ? { active: /\bactive\b|router-link-exact/.test(c.el.className) || c.el.getAttribute('aria-selected') === 'true' } : {}) };
    const free = c.all.filter(e => !e.classList.contains('added')), use = free.length ? free : c.all;
    let sel = c.base + (free.length ? ':not(.added)' : '');
    const hit = document.querySelector(sel);
    if (hit && (!visible(hit) || chrome(hit))) sel += ' >> visible=true';
    return { selector: sel, kind: 'icon', text: c.text, count: free.length, already_added: c.all.length - free.length, ...(use[0].closest('thead') ? { for_all_rows: true } : {}), ...(use[0].href ? { href: site(use[0]) } : {}) };
  });
  const rank = { tab: 0, button: 1, icon: 1, link: 2 };
  const shown = list.map((c, i) => [c, i]).sort((a, b) => rank[a[0].kind] - rank[b[0].kind] || a[1] - b[1]).map(x => x[0]);

  // ---- checkboxes and radios: what a person really clicks is often the label
  const forms = [...document.forms];
  const boxes = [...document.querySelectorAll('input[type=checkbox], input[type=radio]')];
  const checkboxes = boxes.map((el, n) => {
    if (chrome(el)) return null;
    const label = [...(el.labels || [])].find(visible), hidden = !visible(el) || el.offsetParent === null;
    if (hidden && !label) return null;
    const input = selectorOf(el);
    let click = input;
    if (hidden) click = label.htmlFor && firstIs(`label[for=${quote(label.htmlFor)}]`, label) ? `label[for=${quote(label.htmlFor)}]` : selectorOf(label);
    return { n, input, click, hidden, type: el.type, name: el.name || '', label: cut(label ? label.innerText : el.getAttribute('aria-label'), 80), checked: el.checked,
             required: !!el.required, missing: el.willValidate && !el.checkValidity(), form: forms.indexOf(el.form) };
  }).filter(Boolean).sort((a, b) => (a.form < 0) - (b.form < 0));   // boxes of a form before the filters of a list

  // ---- fields, also those outside of a <form> (the catalog app)
  const form_fields = [...document.querySelectorAll('input, select, textarea')]
    .filter(el => !['hidden', 'submit', 'button', 'image', 'reset', 'checkbox', 'radio', 'password', 'file'].includes(el.type) && !chrome(el) && visible(el))
    .map(el => {
      const required = !!el.required || el.getAttribute('aria-required') === 'true';
      const o = { selector: selectorOf(el), name: el.name || '', id: el.id || '', type: el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : el.type,
                  required, label: cut((el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('aria-label') || el.placeholder, 60),
                  missing: (el.willValidate && !el.checkValidity()) || (required && !el.value), form: forms.indexOf(el.form) };
      if (el.tagName === 'SELECT') o.options = [...el.options].filter(x => x.value).slice(0, 8).map(x => cut(x.text, 30));
      return o;
    });

  const isFile = (c) => /download|\bpdf\b|submittal|\brfq\b/i.test(c.text) || /\.pdf(\?|$)|\/download\//i.test(c.href || '');
  const tabs = shown.filter(c => c.kind === 'tab').slice(0, 10);
  const say = norm([...document.querySelectorAll('h1, h2, h3, .messages, [role=alert], [role=status]')].filter(visible).map(e => e.innerText).join(' '));
  const sent = /confirm(ed|ation)|thank you|has been (sent|submitted)|submitted successfully|success/i.test(say);
  const cls = [...document.body.classList], nodeType = cls.find(c => c.startsWith('page-node-type-')) || '';
  return {
    clickables: shown.slice(0, 45), checkboxes: checkboxes.slice(0, 30), form_fields: form_fields.slice(0, 40), downloads: shown.filter(isFile).slice(0, 12),
    page_context: { node_type: nodeType.replace('page-node-type-', ''), logged_in: cls.includes('user-logged-in'), url_path: location.pathname,
      step_tabs: tabs, has_vue_catalog: !!document.querySelector('tr.catalog-table-row, .facets, .catalog-table'),
      download_hints: [...new Set(shown.filter(c => isFile(c) || /manage product|cover|catalog|revit|\bcad\b/i.test(c.text)).map(c => c.text).filter(Boolean))].slice(0, 15),
      post_submit_buttons: sent ? shown.filter(c => c.kind !== 'tab' && (c.kind === 'button' || isFile(c) || /btn|button/.test(c.selector))).slice(0, 8) : [] },
  };
}
""".replace("__CHROME__", ADMIN_CHROME)

PLACE_JS = "(el) => ({ chrome: !!el.closest('__CHROME__, thead'), href: (el.closest('a[href]') || {}).href || '' })".replace("__CHROME__", ADMIN_CHROME)

# Which form, and which checkbox of DISCOVER_JS, an element is.
ELEMENT_INFO_JS = """(el) => ({ form: [...document.forms].indexOf(el.tagName === 'FORM' ? el : (el.form || el.closest('form'))),
  box: [...document.querySelectorAll('input[type=checkbox], input[type=radio]')].indexOf(el) })"""

# HTML5 constraint validation of one form, without submitting it.
FORM_VALIDITY_JS = r"""
(form) => {
  const f = form.tagName === 'FORM' ? form : form.closest('form');
  if (!f) return { found: false, valid: true, invalid: [] };
  const invalid = [...f.elements].filter(el => el.willValidate && !el.checkValidity())
    .map(el => ({ name: el.name || el.id, message: el.validationMessage }));
  return { found: true, valid: invalid.length === 0, invalid: invalid.slice(0, 15) };
}
"""

# Info about an element that is about to be clicked/submitted, used by the safety checks.
SUBMIT_INFO_JS = r"""
(el) => {
  const form = el.tagName === 'FORM' ? el : el.closest('form');
  const isSubmit = el.tagName === 'FORM' || el.type === 'submit' || el.type === 'image' ||
    (el.tagName === 'BUTTON' && el.type !== 'button' && el.type !== 'reset' && !!form);
  return { is_submit: !!(isSubmit && form), method: form ? (form.getAttribute('method') || 'get').toLowerCase() : '',
           path: form ? new URL(form.getAttribute('action') || location.href, location.href).pathname : location.pathname };
}
"""

FIELD_INFO_JS = "(el) => ({ type: el.tagName === 'INPUT' ? (el.type || 'text') : el.tagName.toLowerCase(), name: (el.name || '') + ' ' + (el.id || '') })"

# Layout audit: horizontal overflow, broken images, failed fonts, clipped text, overlapping or
# invisible interactive elements. Returns plain data.
LAYOUT_AUDIT_JS = r"""
() => {
  const vw = window.innerWidth;
  const doc = document.documentElement;
  const desc = (el) => { let s = el.tagName.toLowerCase(); if (el.id) s += '#' + el.id;
    else if (el.classList.length) s += '.' + [...el.classList].slice(0, 2).join('.');
    return s + (el.innerText ? ' "' + el.innerText.replace(/\s+/g, ' ').trim().slice(0, 40) + '"' : ''); };
  // Screen-reader-only text (1x1 px, "visually-hidden") and closed/transparent panels are not visible.
  const shown = (el) => { const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2 && !el.closest('.visually-hidden, .sr-only')
      && el.checkVisibility({ opacityProperty: true, visibilityProperty: true }); };
  const out = { viewport_width: vw, scroll_width: doc.scrollWidth, horizontal_overflow: doc.scrollWidth > vw + 1,
                overflow_culprits: [], broken_images: [], failed_fonts: [], clipped_text: [], overlaps: [], offscreen_controls: [] };
  if (out.horizontal_overflow) {
    for (const el of document.querySelectorAll('body *')) {
      if (out.overflow_culprits.length >= 5) break;
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > vw + 1 && shown(el) && getComputedStyle(el).position !== 'fixed') out.overflow_culprits.push(desc(el));
    }
  }
  for (const img of document.images) {
    if (img.complete && img.naturalWidth === 0 && (img.currentSrc || img.src)) {
      // same-site images are reported by path so Dev and Live results can be compared
      let src = img.currentSrc || img.src;
      try { const u = new URL(src, location.href); if (u.origin === location.origin) src = u.pathname; } catch (e) {}
      out.broken_images.push(src.slice(0, 200));
    }
  }
  out.broken_images = [...new Set(out.broken_images)].slice(0, 10);
  if (document.fonts) for (const f of document.fonts) if (f.status === 'error') out.failed_fonts.push(f.family);
  out.failed_fonts = [...new Set(out.failed_fonts)];
  for (const el of document.querySelectorAll('h1, h2, h3, a, button, li, p, span, label')) {
    if (out.clipped_text.length >= 8) break;
    if (!el.childElementCount && el.innerText && shown(el)) {
      const cs = getComputedStyle(el);
      if (cs.overflowX === 'hidden' && cs.textOverflow !== 'ellipsis' && cs.whiteSpace === 'nowrap' && el.scrollWidth > el.clientWidth + 2)
        out.clipped_text.push(desc(el));
    }
  }
  // Exclude Drupal admin toolbar/gin chrome (only visible to logged-in admins, never to site visitors).
  const isAdminChrome = (el) => Boolean(el.closest('#toolbar-administration, .toolbar-bar, .toolbar-tray, .gin-secondary-toolbar, .gin-breadcrumb, .contextual, .contextual-links'));
  const controls = [...document.querySelectorAll('header a, nav a, header button, nav button, form input:not([type=hidden]), form button')].filter(el => shown(el) && !isAdminChrome(el)).slice(0, 150);
  for (const el of controls) {
    const r = el.getBoundingClientRect();
    if ((r.right < 0 || r.left > vw) && out.offscreen_controls.length < 6) {
      // off-canvas mobile menus are intentional: only report elements that are not in a transformed/hidden drawer
      if (!el.closest('[aria-hidden=true], .offcanvas, .mm-menu, [class*=mobile-menu], [class*=off-canvas]')) out.offscreen_controls.push(desc(el));
    }
  }
  const boxes = controls.map(el => ({ el, r: el.getBoundingClientRect() })).filter(b => b.r.top < 2000);
  for (let i = 0; i < boxes.length && out.overlaps.length < 6; i++) {
    for (let j = i + 1; j < boxes.length && out.overlaps.length < 6; j++) {
      const a = boxes[i], b = boxes[j];
      if (a.el.contains(b.el) || b.el.contains(a.el) || (a.el.type === 'checkbox' && b.el.type === 'checkbox')) continue;  // a sticky table header has a copy of the checkbox
      // Intentional inline email + submit button inside the same newsletter/subscribe form.
      const pairIds = `${a.el.id || ''} ${b.el.id || ''}`.toLowerCase();
      if (pairIds.includes('subscribe') && (a.el.form && a.el.form === b.el.form) && (a.el.type === 'email' || b.el.type === 'email')) continue;
      const w = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
      const h = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
      if (w > 4 && h > 4) {
        const share = (w * h) / Math.min(a.r.width * a.r.height, b.r.width * b.r.height);
        if (share > 0.4) out.overlaps.push(desc(a.el) + '  <->  ' + desc(b.el));
      }
    }
  }
  return out;
}
"""


# Computed styles of the main page parts and element counts, to compare Dev with Live.
STYLE_SNAPSHOT_JS = r"""
() => {
  const props = ['display', 'fontFamily', 'fontSize', 'fontWeight', 'lineHeight', 'color', 'backgroundColor',
                 'textAlign', 'textTransform', 'paddingTop', 'paddingLeft', 'marginTop', 'borderRadius'];
  const parts = { body: 'body', header: 'header', navigation: 'nav a', main: 'main', h1: 'h1', h2: 'main h2', h3: 'main h3',
                  paragraph: 'main p', link: 'main a', button: 'main button, main .btn, main .button', input: 'main input:not([type=hidden])', footer: 'footer', 'footer link': 'footer a' };
  const styles = {};
  for (const [name, sel] of Object.entries(parts)) {
    const el = [...document.querySelectorAll(sel)].find(e => e.checkVisibility() && !e.closest('.visually-hidden, .sr-only'));
    if (!el) { styles[name] = null; continue; }
    const cs = getComputedStyle(el); styles[name] = Object.fromEntries(props.map(p => [p, cs[p]]));
  }
  const counts = {};
  for (const [name, sel] of Object.entries({ headings: 'h1,h2,h3', links: 'a[href]', images: 'img', forms: 'form', buttons: 'button',
      'form fields': 'input:not([type=hidden]),select,textarea', 'table rows': 'tr', sections: 'section', iframes: 'iframe' }))
    counts[name] = document.querySelectorAll(sel).length;
  return { styles, counts, headings: [...document.querySelectorAll('h1,h2')].map(h => h.innerText.replace(/\s+/g, ' ').trim()).filter(Boolean).slice(0, 40) };
}
"""


def snapshot_diff(dev: dict, live: dict) -> tuple[list[str], list[str]]:
    """(style changes, structure changes) between two STYLE_SNAPSHOT_JS results, as short sentences."""
    styles, dom = [], []
    if not dev or not live:
        return styles, dom
    for part, d in dev["styles"].items():
        l = live["styles"].get(part)
        if (d is None) != (l is None):
            dom.append(f"{part}: {'missing on dev' if d is None else 'only on dev'}")
        elif d and d != l:
            styles.append(f"{part}: " + ", ".join(f"{k} {l[k]} → {d[k]}" for k in d if d[k] != l[k]))
    for name, n in dev["counts"].items():
        if n != live["counts"].get(name):
            dom.append(f"{name}: {live['counts'].get(name)} on live, {n} on dev")
    gone = [h for h in dict.fromkeys(live["headings"]) if h not in dev["headings"]]
    added = [h for h in dict.fromkeys(dev["headings"]) if h not in live["headings"]]
    if gone:
        dom.append("headings missing on dev: " + "; ".join(gone[:5]))
    if added:
        dom.append("headings only on dev: " + "; ".join(added[:5]))
    return styles, dom


def layout_issues(audit: dict) -> list[str]:
    """Turn the audit data into short human sentences."""
    issues = []
    if audit.get("horizontal_overflow"):
        culprits = "; ".join(audit.get("overflow_culprits") or [])
        issues.append(f"Horizontal scroll: page is {audit['scroll_width']}px wide in a {audit['viewport_width']}px viewport"
                      + (f" (caused by: {culprits})" if culprits else ""))
    for src in audit.get("broken_images") or []:
        issues.append(f"Broken image: {src}")
    for fam in audit.get("failed_fonts") or []:
        issues.append(f"Web font failed to load: {fam}")
    for el in audit.get("clipped_text") or []:
        issues.append(f"Text is cut off: {el}")
    for pair in audit.get("overlaps") or []:
        issues.append(f"Elements overlap: {pair}")
    for el in audit.get("offscreen_controls") or []:
        issues.append(f"Control is off-screen: {el}")
    return issues
