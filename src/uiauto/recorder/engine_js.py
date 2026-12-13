"""The in-page locator engine embedded in exported Selenium and Cypress tests.

Recorded steps use Playwright locators (get_by_role, get_by_text, ...). Playwright and TypeScript exports use them
as they are. Selenium and Cypress have no equivalent, so their files embed this one function. It resolves the same
locator descriptions inside the page, so every export finds the same elements the recording did.

    pwFind(document, calls)  ->  Element[]

`calls` is a list like [{m: "role", a: ["button"], k: {name: "Save"}}, {m: "nth", a: [1]}]. Method names are
role | label | placeholder | text | altText | title | testId | css | nth | first | last | filter.
A regular expression is passed as {re: "source", f: "flags"}.

The function is plain ES2015, uses no outside variables and contains no backticks, so it can be pasted into a
JavaScript file as a function or into a Python / JavaScript string as it is.
"""

ENGINE_JS = r"""function pwFind(doc, calls) {
  var win = doc.defaultView || window;
  var SKIP = { SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEMPLATE: 1, HEAD: 1, META: 1, LINK: 1, TITLE: 1 };
  var FROM_CONTENT = { button: 1, cell: 1, checkbox: 1, columnheader: 1, gridcell: 1, heading: 1, link: 1, menuitem: 1,
    menuitemcheckbox: 1, menuitemradio: 1, option: 1, radio: 1, row: 1, rowheader: 1, switch: 1, tab: 1, tooltip: 1, treeitem: 1 };
  function norm(s) { return String(s == null ? '' : s).replace(/\s+/g, ' ').trim(); }
  function pat(p) { return p && typeof p === 'object' && p.re !== undefined ? new RegExp(p.re, p.f || '') : p; }
  function test(hay, p, exact) {
    p = pat(p); hay = norm(hay);
    if (p instanceof RegExp) { p.lastIndex = 0; return p.test(hay); }
    p = norm(p);
    return exact ? hay === p : hay.toLowerCase().indexOf(p.toLowerCase()) !== -1;
  }
  function parentOf(e) { return e.parentElement || (e.parentNode && e.parentNode.host) || null; }
  function walk(r, out) {
    var all = r.querySelectorAll('*');
    for (var i = 0; i < all.length; i++) { out.push(all[i]); if (all[i].shadowRoot) walk(all[i].shadowRoot, out); }
  }
  function desc(ctx) { var out = []; walk(ctx, out); if (ctx.shadowRoot) walk(ctx.shadowRoot, out); return out; }
  function textOf(el) {
    var s = '';
    (function w(n) {
      for (var c = n.firstChild; c; c = c.nextSibling) {
        if (c.nodeType === 3) s += c.data; else if (c.nodeType === 1 && !SKIP[c.tagName]) w(c);
      }
    })(el);
    return s;
  }
  function hidden(el) {
    for (var e = el; e; e = parentOf(e)) {
      if (e.hidden === true || e.getAttribute('aria-hidden') === 'true') return true;
      var cs = win.getComputedStyle(e);
      if (cs.display === 'none') return true;
      if (e === el && cs.visibility === 'hidden') return true;
    }
    return false;
  }
  function roleOf(el) {
    var r = norm(el.getAttribute('role')).split(' ')[0];
    if (r) return r.toLowerCase();
    var t = el.tagName.toLowerCase(), ty = (el.getAttribute('type') || 'text').toLowerCase();
    switch (t) {
      case 'a': case 'area': return el.hasAttribute('href') ? 'link' : null;
      case 'button': return 'button';
      case 'select': return (el.multiple || el.size > 1) ? 'listbox' : 'combobox';
      case 'textarea': return 'textbox';
      case 'option': return 'option';
      case 'img': return el.getAttribute('alt') === '' ? 'presentation' : 'img';
      case 'h1': case 'h2': case 'h3': case 'h4': case 'h5': case 'h6': return 'heading';
      case 'ul': case 'ol': return 'list';
      case 'li': return 'listitem';
      case 'table': return 'table';
      case 'tr': return 'row';
      case 'td': return 'cell';
      case 'th': return 'columnheader';
      case 'nav': return 'navigation';
      case 'main': return 'main';
      case 'header': return 'banner';
      case 'footer': return 'contentinfo';
      case 'aside': return 'complementary';
      case 'form': return 'form';
      case 'dialog': return 'dialog';
      case 'progress': return 'progressbar';
      case 'hr': return 'separator';
      case 'article': return 'article';
      case 'fieldset': return 'group';
      case 'input':
        if (ty === 'button' || ty === 'submit' || ty === 'reset' || ty === 'image') return 'button';
        if (ty === 'checkbox') return 'checkbox';
        if (ty === 'radio') return 'radio';
        if (ty === 'range') return 'slider';
        if (ty === 'number') return 'spinbutton';
        if (ty === 'search') return 'searchbox';
        if (ty === 'hidden' || ty === 'password' || ty === 'file' || ty === 'color') return null;
        return el.hasAttribute('list') ? 'combobox' : 'textbox';
    }
    return null;
  }
  function nameFromContent(el, seen) {
    var out = '';
    for (var c = el.firstChild; c; c = c.nextSibling) {
      if (c.nodeType === 3) out += c.data;
      else if (c.nodeType === 1 && !SKIP[c.tagName] && !hidden(c)) {
        var sp = win.getComputedStyle(c).display.indexOf('inline') === 0 ? '' : ' ';
        out += sp + accName(c, true, seen) + sp;
      }
    }
    return out;
  }
  function accName(el, rec, seen) {
    seen = seen || [];
    if (seen.indexOf(el) !== -1) return '';
    seen = seen.concat([el]);
    var v, t = el.tagName;
    var lb = !rec && el.getAttribute('aria-labelledby');
    if (lb) {
      var root = el.getRootNode();
      v = norm(lb.split(/\s+/).map(function (id) { var n = root.getElementById ? root.getElementById(id) : null; return n ? accName(n, true, seen) : ''; }).join(' '));
      if (v) return v;
    }
    v = norm(el.getAttribute('aria-label')); if (v) return v;
    if (el.labels && el.labels.length) { v = norm(Array.prototype.map.call(el.labels, textOf).join(' ')); if (v) return v; }
    if (t === 'IMG' || t === 'AREA' || (t === 'INPUT' && el.type === 'image')) { v = norm(el.getAttribute('alt')); if (v) return v; }
    if (t === 'INPUT' && /^(button|submit|reset)$/.test(el.type)) { v = norm(el.value) || { submit: 'Submit', reset: 'Reset' }[el.type] || ''; if (v) return v; }
    if (t === 'FIELDSET') { var lg = el.querySelector('legend'); if (lg) { v = norm(textOf(lg)); if (v) return v; } }
    if (t === 'TABLE') { var cp = el.querySelector('caption'); if (cp) { v = norm(textOf(cp)); if (v) return v; } }
    if (rec || FROM_CONTENT[roleOf(el)]) { v = norm(nameFromContent(el, seen)); if (v) return v; }
    v = norm(el.getAttribute('title')); if (v) return v;
    if (t === 'INPUT' || t === 'TEXTAREA') { v = norm(el.getAttribute('placeholder')); if (v) return v; }
    return '';
  }
  function stateOK(el, k) {
    var aria = function (n) { return el.getAttribute(n) === 'true'; };
    if (k.checked !== undefined && (el.tagName === 'INPUT' && 'checked' in el ? el.checked : aria('aria-checked')) !== !!k.checked) return false;
    if (k.disabled !== undefined && (el.disabled === true || aria('aria-disabled')) !== !!k.disabled) return false;
    if (k.expanded !== undefined && aria('aria-expanded') !== !!k.expanded) return false;
    if (k.pressed !== undefined && aria('aria-pressed') !== !!k.pressed) return false;
    if (k.selected !== undefined && (el.tagName === 'OPTION' ? el.selected : aria('aria-selected')) !== !!k.selected) return false;
    if (k.level !== undefined) { var lv = el.getAttribute('aria-level') || (/^H[1-6]$/.test(el.tagName) ? el.tagName.charAt(1) : ''); if (String(lv) !== String(k.level)) return false; }
    return true;
  }
  function matchText(el) {
    if (el.tagName === 'INPUT' && /^(button|submit|reset)$/.test(el.type)) return el.value;
    return textOf(el);
  }
  function labelTexts(el) {
    var out = [], v;
    if (el.labels) for (var i = 0; i < el.labels.length; i++) out.push(textOf(el.labels[i]));
    var lb = el.getAttribute('aria-labelledby');
    if (lb) { var root = el.getRootNode(); lb.split(/\s+/).forEach(function (id) { var n = root.getElementById ? root.getElementById(id) : null; if (n) out.push(textOf(n)); }); }
    v = el.getAttribute('aria-label'); if (v) out.push(v);
    return out;
  }
  function textMatches(ctx, p, exact) {
    var cand = desc(ctx).filter(function (e) { return !SKIP[e.tagName] && test(matchText(e), p, exact); });
    var parents = new Set();
    cand.forEach(function (c) { for (var q = parentOf(c); q; q = parentOf(q)) parents.add(q); });
    return cand.filter(function (c) { return !parents.has(c); });
  }
  function cssAll(ctx, sel) {
    var roots = [ctx], all = desc(ctx), out = [], seen = new Set();
    all.forEach(function (e) { if (e.shadowRoot) roots.push(e.shadowRoot); });
    if (ctx.shadowRoot && roots.indexOf(ctx.shadowRoot) === -1) roots.push(ctx.shadowRoot);
    roots.forEach(function (r) {
      var l;
      try { l = r.querySelectorAll(sel); } catch (e) { throw new Error('Unsupported selector: ' + sel); }
      for (var i = 0; i < l.length; i++) if (!seen.has(l[i])) { seen.add(l[i]); out.push(l[i]); }
    });
    return out;
  }
  function selector(ctx, sel) {
    var m;
    if (/^(xpath=|\/\/|\(\/\/|\.\.?\/)/.test(sel)) {
      var snap = doc.evaluate(sel.replace(/^xpath=/, ''), ctx, null, 7, null), out = [];
      for (var i = 0; i < snap.snapshotLength; i++) if (snap.snapshotItem(i).nodeType === 1) out.push(snap.snapshotItem(i));
      return out;
    }
    if ((m = /^text=(?:"(.*)"|'(.*)')$/.exec(sel))) return textMatches(ctx, m[1] !== undefined ? m[1] : m[2], true);
    if ((m = /^text=([^\/].*)$/.exec(sel))) return textMatches(ctx, m[1], false);
    if (/^(role|id|data-testid|internal:)[=:]|>>|:has-text\(|:text\(|:text-is\(|:visible|:nth-match\(/.test(sel)) throw new Error('Unsupported selector: ' + sel);
    return cssAll(ctx, sel);
  }
  function find(ctx, m, a, k) {
    var attrs = { placeholder: 'placeholder', altText: 'alt', title: 'title', testId: 'data-testid' };
    switch (m) {
      case 'role':
        var role = String(a[0]).toLowerCase();
        return desc(ctx).filter(function (e) {
          return roleOf(e) === role && (k.includeHidden || !hidden(e)) && stateOK(e, k) && (k.name === undefined || test(accName(e, false), k.name, k.exact));
        });
      case 'label': return desc(ctx).filter(function (e) { return labelTexts(e).some(function (t) { return test(t, a[0], k.exact); }); });
      case 'placeholder': case 'altText': case 'title': case 'testId':
        return desc(ctx).filter(function (e) {
          var v = e.getAttribute(attrs[m]);
          return v !== null && (m === 'testId' && typeof a[0] === 'string' ? v === a[0] : test(v, a[0], k.exact));
        });
      case 'text': return textMatches(ctx, a[0], k.exact);
      case 'css': return selector(ctx, String(a[0]));
    }
    throw new Error('Unsupported locator step: ' + m);
  }
  var cur = [doc];
  calls.forEach(function (c) {
    var m = c.m, a = c.a || [], k = c.k || {}, next = [];
    if (m === 'nth') { var i = a[0] < 0 ? cur.length + a[0] : a[0]; cur = cur[i] ? [cur[i]] : []; return; }
    if (m === 'first') { cur = cur.slice(0, 1); return; }
    if (m === 'last') { cur = cur.slice(-1); return; }
    if (m === 'filter') {
      cur = cur.filter(function (e) {
        var t = matchText(e);
        return (k.hasText === undefined || test(t, k.hasText)) && (k.hasNotText === undefined || !test(t, k.hasNotText));
      });
      return;
    }
    var seen = new Set();
    cur.forEach(function (ctx) { find(ctx, m, a, k).forEach(function (e) { if (!seen.has(e)) { seen.add(e); next.push(e); } }); });
    if (m === 'css' && k.hasText !== undefined) next = next.filter(function (e) { return test(matchText(e), k.hasText); });
    cur = next;
  });
  return cur.filter(function (e) { return e !== doc; });
}
"""
