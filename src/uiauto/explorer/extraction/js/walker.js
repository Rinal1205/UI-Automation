// DOM walker injected into every frame. Returns a flat list of "interesting" nodes:
// interactive candidates and the containers they live in. Enters open shadow roots.
// It registers each emitted element in window.__uiauto so Python can later check
// that a locator resolves to exactly this element (no DOM attributes are added).
(opts) => {
  const FI = opts.frameIndex;
  const MAXT = opts.maxText || 120;
  const TESTID = opts.testIdAttrs || [];
  const reg = (window.__uiauto = { map: new WeakMap(), els: [] });
  const nodes = [];

  const GEN_ID = [/\d{3,}/, /^[a-z]+[-_:]?\d+$/i, /[a-f0-9]{8,}/i, /^:r[0-9a-z]+:$/i, /^[A-Za-z]+-[A-Za-z0-9]{5,}$/, /(^|[-_])(ember|mat|mui|rc|react|ng|cdk|radix|headlessui)[-_]/i, /[-_][a-z0-9]*\d[a-z0-9]*$/i];
  const isGenerated = v => !v || GEN_ID.some(r => r.test(v));

  const INTERACTIVE_ROLES = new Set(['button','link','checkbox','radio','switch','textbox','searchbox','combobox','listbox','option','menuitem','menuitemcheckbox','menuitemradio','tab','slider','spinbutton','treeitem']);
  const CONTAINER_ROLES = new Set(['dialog','alertdialog','form','search','table','grid','treegrid','navigation','menu','menubar','tablist','tabpanel','radiogroup']);
  const HIDDEN_OK = new Set(['dialog','alertdialog','menu','menubar','tabpanel','listbox']);
  // A <form> lets its named fields shadow built-in properties (form.id, form.attributes, form.children ...
  // return the <input name="id"> element instead). Read these through the real prototype accessors.
  const EP = Element.prototype;
  const getter = name => Object.getOwnPropertyDescriptor(EP, name).get;
  const G_ATTRS = getter('attributes'), G_CHILDREN = getter('children'), G_TAG = getter('tagName');
  const idOf = el => EP.getAttribute.call(el, 'id') || '';
  const attrsList = el => [...G_ATTRS.call(el)];
  const kids = el => [...G_CHILDREN.call(el)];
  const isForm = el => G_TAG.call(el) === 'FORM';
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const cut = (s, n = MAXT) => { s = clean(s); return s.length > n ? s.slice(0, n - 1) + '…' : s; };

  function implicitRole(el) {
    const t = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    switch (t) {
      case 'a': case 'area': return el.hasAttribute('href') ? 'link' : null;
      case 'button': return 'button';
      case 'summary': return 'button';
      case 'select': return (el.multiple || el.size > 1) ? 'listbox' : 'combobox';
      case 'textarea': return 'textbox';
      case 'option': return 'option';
      case 'nav': return 'navigation';
      case 'form': return 'form';
      case 'table': return 'table';
      case 'dialog': return 'dialog';
      case 'input':
        if (['button','submit','reset','image'].includes(type)) return 'button';
        if (type === 'checkbox') return 'checkbox';
        if (type === 'radio') return 'radio';
        if (type === 'range') return 'slider';
        if (type === 'number') return 'spinbutton';
        if (type === 'search') return el.hasAttribute('list') ? 'combobox' : 'searchbox';
        if (['email','tel','text','url'].includes(type)) return el.hasAttribute('list') ? 'combobox' : 'textbox';
        return null; // password, date, file, color, hidden ... have no ARIA role
      default:
        if (/^h[1-6]$/.test(t)) return 'heading';
        return null;
    }
  }

  function isVisible(el) {
    if (el.checkVisibility) {
      if (!el.checkVisibility({ visibilityProperty: true, contentVisibilityAuto: true })) return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function rootQueryById(el, id) {
    const root = el.getRootNode();
    try { return root.getElementById ? root.getElementById(id) : root.querySelector('[id="' + CSS.escape(id) + '"]'); } catch (e) { return null; }
  }

  function textOf(el) {
    let t = '';
    try { t = el.innerText; } catch (e) {}
    if (!clean(t)) t = el.textContent || '';
    return clean(t);
  }

  function labelFor(el) {
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      const t = by.split(/\s+/).map(id => { const n = rootQueryById(el, id); return n ? textOf(n) : ''; }).join(' ');
      if (clean(t)) return [cut(t), 'aria-labelledby'];
    }
    if (idOf(el)) {
      const root = el.getRootNode();
      try {
        const l = root.querySelector('label[for="' + CSS.escape(idOf(el)) + '"]');
        if (l && textOf(l)) return [cut(textOf(l)), 'label-for'];
      } catch (e) {}
    }
    const wrap = el.closest('label');
    if (wrap) {
      const clone = wrap.cloneNode(true);
      clone.querySelectorAll('input,select,textarea,button').forEach(n => n.remove());
      const t = clean(clone.textContent);
      if (t) return [cut(t), 'label-wrap'];
    }
    const al = el.getAttribute('aria-label');
    if (clean(al)) return [cut(al), 'aria-label'];
    return [null, null];
  }

  function nearbyText(el) {
    // Preceding sibling text, or the parent's own text, for inputs with no label.
    let p = el.previousElementSibling;
    for (let i = 0; p && i < 3; i++, p = p.previousElementSibling) {
      const t = textOf(p);
      if (t && t.length <= 60 && !p.querySelector('input,select,textarea,button')) return t;
    }
    const par = el.parentElement;
    if (par) {
      const own = [...par.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join(' ');
      if (clean(own) && clean(own).length <= 60) return clean(own);
    }
    return null;
  }

  function accName(el, role, label) {
    const by = el.getAttribute('aria-labelledby');
    if (by && label) return label;
    const al = el.getAttribute('aria-label');
    if (clean(al)) return cut(al);
    const t = el.tagName.toLowerCase();
    if (['input','select','textarea'].includes(t)) {
      const type = (el.getAttribute('type') || '').toLowerCase();
      if (['submit','reset','button'].includes(type)) return cut(el.value || (type === 'submit' ? 'Submit' : type === 'reset' ? 'Reset' : ''));
      if (type === 'image') return cut(el.getAttribute('alt') || '');
      if (label) return label;
      return cut(el.getAttribute('title') || el.getAttribute('placeholder') || '');
    }
    if (role && ['button','link','tab','menuitem','menuitemcheckbox','menuitemradio','option','checkbox','radio','switch','treeitem','heading'].includes(role)) {
      let txt = textOf(el);
      if (!txt) { const img = el.querySelector('img[alt]'); if (img) txt = img.getAttribute('alt'); }
      if (!txt) { const svgT = el.querySelector('svg title'); if (svgT) txt = svgT.textContent; }
      if (clean(txt)) return cut(txt);
    }
    if (label) return label;
    return cut(el.getAttribute('title') || '');
  }

  function cssSeg(el) {
    for (const a of TESTID) { const v = el.getAttribute(a); if (v) return { seg: '[' + a + '="' + v.replace(/"/g, '\\"') + '"]', anchor: true }; }
    const eid = idOf(el);
    if (eid && !isGenerated(eid)) return { seg: el.tagName.toLowerCase() + '[id="' + eid.replace(/"/g, '\\"') + '"]', anchor: true };
    const t = el.tagName.toLowerCase();
    const par = el.parentElement;
    if (!par) return { seg: t, anchor: false };
    const same = kids(par).filter(c => c.tagName === el.tagName);
    return { seg: same.length > 1 ? t + ':nth-of-type(' + (same.indexOf(el) + 1) + ')' : t, anchor: false };
  }

  function cssPath(el) {
    const parts = [];
    let cur = el, guard = 0;
    while (cur && guard++ < 40) {
      const { seg, anchor } = cssSeg(cur);
      parts.unshift(seg);
      if (anchor) break;
      if (cur.parentElement) { parts.unshift('>'); cur = cur.parentElement; continue; }
      const root = cur.getRootNode();
      if (root && root.host) { parts.unshift(' '); cur = root.host; continue; } // shadow boundary: descendant (Playwright pierces)
      break;
    }
    return parts.join(' ').replace(/ > /g, ' > ').replace(/\s{3,}/g, ' ').replace(/^html > /, '');
  }

  function tableInfo(el) {
    let rows = [...el.querySelectorAll('tr, [role=row]')];
    const headers = [...el.querySelectorAll('th, [role=columnheader]')].map(h => cut(textOf(h), 60)).filter(Boolean).slice(0, 30);
    const bodyRows = rows.filter(r => !r.querySelector('th') || r.querySelector('td'));
    const first = bodyRows[0] || rows[0];
    const cols = first ? first.querySelectorAll('td, th, [role=cell], [role=gridcell], [role=columnheader]').length : 0;
    const sortable = [...el.querySelectorAll('th[aria-sort], [role=columnheader][aria-sort], th button')].map(h => cut(textOf(h), 60)).filter(Boolean);
    return { headers, rows: bodyRows.length, cols, sortable_columns: [...new Set(sortable)].slice(0, 30), caption: cut((el.querySelector('caption') || {}).textContent || '', 80) || null };
  }

  function isOverlay(el, cs) {
    if (cs.position !== 'fixed') return false;
    const z = parseInt(cs.zIndex, 10);
    if (!(z >= 10)) return false;
    const r = el.getBoundingClientRect();
    const area = (r.width * r.height) / (innerWidth * innerHeight);
    return area >= 0.2 && !!el.querySelector('a[href],button,input,select,textarea,[role=button]');
  }

  function attrsOf(el) {
    const o = {};
    for (const a of attrsList(el)) {
      if (a.name === 'style' || a.name.startsWith('on')) continue;
      if (a.name === 'value' && (el.getAttribute('type') || '').toLowerCase() === 'password') continue;
      o[a.name] = a.value.length > 200 ? a.value.slice(0, 199) + '…' : a.value;
    }
    return o;
  }

  const containerKindIsTable = el => el.tagName.toLowerCase() === 'table' || ['table','grid','treegrid','row'].includes(el.getAttribute('role'));

  function emit(el, ctx, info) {
    const idx = reg.els.length;
    reg.els.push(el); reg.map.set(el, idx);
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').trim().split(/\s+/)[0] || null;
    const impl = implicitRole(el);
    const effRole = role || impl;
    const [label, labelSource] = labelFor(el);
    const r = el.getBoundingClientRect();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : null;
    const n = {
      idx, frame: FI, tag, type, role, implicit_role: impl,
      name: accName(el, effRole, label), label, label_source: labelSource,
      placeholder: el.getAttribute('placeholder'), text: cut(textOf(el)),
      nearby_text: (!label && ['input','select','textarea'].includes(tag)) ? nearbyText(el) : null,
      attrs: attrsOf(el), visible: ctx.visible,
      bbox: { x: Math.round(r.x + scrollX), y: Math.round(r.y + scrollY), width: Math.round(r.width), height: Math.round(r.height) },
      disabled: !!((!isForm(el) && el.disabled) || el.getAttribute('aria-disabled') === 'true' || el.closest('fieldset[disabled]')),
      checked: ('checked' in el && ['checkbox','radio'].includes(type)) ? el.checked : (el.hasAttribute('aria-checked') ? el.getAttribute('aria-checked') === 'true' : null),
      selected: el.hasAttribute('aria-selected') ? el.getAttribute('aria-selected') === 'true' : null,
      expanded: el.hasAttribute('aria-expanded') ? el.getAttribute('aria-expanded') === 'true' : (tag === 'summary' && el.parentElement ? el.parentElement.open : null),
      required: !!((!isForm(el) && el.required) || el.getAttribute('aria-required') === 'true'),
      readonly: !!((!isForm(el) && el.readOnly) || el.getAttribute('aria-readonly') === 'true'),
      haspopup: el.getAttribute('aria-haspopup'),
      href: el.href && typeof el.href === 'string' ? el.href : null,
      in_shadow: ctx.shadow, containers: ctx.containers.slice(), interactive_ancestor: ctx.interactiveAnc,
      css_path: cssPath(el), id_generated: idOf(el) ? isGenerated(idOf(el)) : null,
      icon_only: !textOf(el) && !!el.querySelector('svg,img,i,[class*=icon]'),
      ...info,
    };
    if (tag === 'select') {
      n.options = [...el.options].slice(0, 50).map(o => ({ text: cut(o.text, 60), value: o.value, selected: o.selected }));
      n.multiple = el.multiple;
    }
    if (tag === 'table' || ['table','grid','treegrid'].includes(role)) n.table = tableInfo(el);
    if (tag === 'dialog') n.open = el.open;
    if (['dialog','alertdialog'].includes(effRole) || info.overlay) {
      const h = el.querySelector('h1,h2,h3,h4,[role=heading]');
      n.heading = h ? cut(textOf(h), 80) : null;
    }
    if (info.container_kind === 'implicit_form') {
      let h = el.querySelector('h1,h2,h3,h4,legend,[role=heading]');
      if (!h) { const ps = el.previousElementSibling; if (ps && /^H[1-6]$/.test(ps.tagName)) h = ps; }
      n.heading = h ? cut(textOf(h), 80) : null;
    }
    if (type === 'radio') n.radio_name = el.getAttribute('name');
    const row = el.closest('tr, [role=row]');
    if (row && !containerKindIsTable(el)) {
      const firstCell = row.querySelector('td, [role=cell], [role=gridcell], th, [role=rowheader]');
      n.row_key = firstCell ? cut(textOf(firstCell), 60) : null;
    }
    const f = el.closest('form'); n.in_form = !!f;
    nodes.push(n);
    return idx;
  }

  function walk(el, ctx) {
    if (!(el instanceof Element)) return;
    const tag = el.tagName.toLowerCase();
    if (['script','style','noscript','template','head','meta','link','svg','path'].includes(tag)) return;
    const cs = getComputedStyle(el);
    const visible = isVisible(el);
    const role = (el.getAttribute('role') || '').trim().split(/\s+/)[0];
    const effRole = role || implicitRole(el);
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : null;

    let containerKind = null;
    if (['form','table','nav','dialog'].includes(tag)) containerKind = tag;
    if (CONTAINER_ROLES.has(role)) containerKind = role;
    if (!containerKind && IMPLICIT.has(el)) containerKind = 'implicit_form';
    const overlay = !containerKind && visible && isOverlay(el, cs);
    if (overlay) containerKind = 'overlay';

    // Hidden things worth recording: dialogs, menus, tab panels, collapsed <details> and
    // regions a visible control expands (aria-controls). Other hidden markup is skipped.
    const collapsible = (tag === 'details' && !el.open) || (idOf(el) && CONTROLLED.has(idOf(el)) && !visible);
    const hiddenOk = ctx.hiddenContainer || (!visible && (HIDDEN_OK.has(effRole) || tag === 'dialog')) || collapsible;
    const emitVisible = visible;
    let childCtx = ctx;

    let reason = null;
    if (type === 'hidden') reason = null;
    else if (['a','area'].includes(tag) && el.hasAttribute('href')) reason = 'native';
    else if (['button','input','select','textarea','summary'].includes(tag)) reason = 'native';
    else if (role && INTERACTIVE_ROLES.has(role)) reason = 'aria-role';
    else if (el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable)) reason = 'contenteditable';
    else if (!ctx.interactiveAnc && !['label','html','body'].includes(tag) && visible) {
      const parentPointer = el.parentElement && getComputedStyle(el.parentElement).cursor === 'pointer';
      const tabbable = el.hasAttribute('tabindex') && parseInt(el.getAttribute('tabindex'), 10) >= 0;
      const pointerOrigin = cs.cursor === 'pointer' && !parentPointer;
      if ((pointerOrigin || el.hasAttribute('onclick') || tabbable) && !el.querySelector('a[href],button,input,select,textarea,[role=button],[role=link]')) {
        reason = pointerOrigin ? 'pointer-cursor' : (el.hasAttribute('onclick') ? 'onclick' : 'tabindex');
      }
    }
    if (role === 'listbox' && ctx.interactiveAnc) reason = null;

    let myIdx = null;
    if ((containerKind || reason) && (emitVisible || hiddenOk)) {
      myIdx = emit(el, { ...ctx, visible: emitVisible }, { container_kind: containerKind, interactive_reason: reason, overlay });
    }
    if (myIdx !== null || hiddenOk !== ctx.hiddenContainer) {
      childCtx = {
        ...ctx,
        containers: containerKind && myIdx !== null ? ctx.containers.concat([myIdx]) : ctx.containers,
        interactiveAnc: ctx.interactiveAnc || (!!reason && !['aria-role'].includes(reason) ? true : ctx.interactiveAnc || (reason === 'aria-role' && !['tab'].includes(role))),
        hiddenContainer: hiddenOk && (!visible || collapsible) ? true : ctx.hiddenContainer,
      };
    }
    // Options of a native select are reported on the select itself.
    if (tag === 'select') return;
    for (const c of kids(el)) walk(c, childCtx);
    if (el.shadowRoot) {
      const sctx = { ...childCtx, shadow: true };
      for (const c of el.shadowRoot.children) walk(c, sctx);
    }
  }

  // Implicit forms (spec P1-FR-35): the smallest container that is not inside a real form, holds at least
  // two fields, and has a submit-like button. Apps built from <div>s often have no <form> tag.
  const IMPLICIT = new Set();
  (function findImplicitForms() {
    const FIELD = 'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]), select, textarea, ' +
      '[role=textbox], [role=combobox], [role=searchbox], [role=checkbox], [role=radio], [role=switch], [role=slider], [role=spinbutton], [contenteditable=""], [contenteditable="true"]';
    const SUBMIT = 'button, input[type=submit], input[type=button], [role=button]';
    const WORDS = /^(submit|save|send|create|add|register|sign ?up|sign ?in|log ?in|continue|next|update|apply|confirm|search|go|post|publish|done|ok|finish|join|subscribe|book|pay|place order|checkout)\b/i;
    const STOP = 'form, [role=form], [role=search], nav, table, [role=table], [role=grid], [role=tablist]';
    const NOT_FORM_TAGS = new Set(['a', 'button', 'label', 'select', 'li', 'ul', 'ol', 'tr', 'td', 'th']);
    const inRealForm = el => !!el.closest('form, [role=form], [role=search]');
    const climb = (el, fn) => {
      for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
        if (p.matches(STOP)) break;
        fn(p);
      }
    };
    const fields = new Map(), submits = new Set();
    document.querySelectorAll(FIELD).forEach(f => { if (isVisible(f) && !inRealForm(f)) climb(f, p => fields.set(p, (fields.get(p) || 0) + 1)); });
    document.querySelectorAll(SUBMIT).forEach(b => {
      if (!isVisible(b) || inRealForm(b)) return;
      const label = (textOf(b) || b.getAttribute('aria-label') || b.value || '').trim();
      if (b.getAttribute('type') === 'submit' || WORDS.test(label)) climb(b, p => submits.add(p));
    });
    const q = new Set([...fields.keys()].filter(p => fields.get(p) >= 2 && submits.has(p) && !NOT_FORM_TAGS.has(p.tagName.toLowerCase())));
    const hasInner = new Set();
    q.forEach(c => { for (let p = c.parentElement; p; p = p.parentElement) if (q.has(p)) hasInner.add(p); });
    q.forEach(c => { if (!hasInner.has(c) && fields.get(c) <= 40) IMPLICIT.add(c); });
  })();

  const CONTROLLED = new Set();
  (function collect(root) {
    root.querySelectorAll('[aria-controls]').forEach(e => e.getAttribute('aria-controls').split(/\s+/).forEach(id => CONTROLLED.add(id)));
    root.querySelectorAll('*').forEach(e => e.shadowRoot && collect(e.shadowRoot));
  })(document);
  walk(document.documentElement, { containers: [], interactiveAnc: false, shadow: false, hiddenContainer: false, visible: true });

  // Selectors for the iframes of this frame, so Python can build frame paths.
  const iframes = [...document.querySelectorAll('iframe, frame')].map(f => ({
    name: f.getAttribute('name'), id: idOf(f) || null, title: f.getAttribute('title'), src: f.getAttribute('src'),
    css: cssPath(f),
  }));
  return { url: location.href, title: document.title, nodes, iframes, viewport: { width: innerWidth, height: innerHeight } };
}
