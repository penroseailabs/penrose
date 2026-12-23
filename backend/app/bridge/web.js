// relay-bridge page script. Web.java sends it into a WebView with evaluateJavascript; build.py
// embeds it in WebScript.java. It reads the DOM the way Dump.java reads Views (kept nodes,
// handles that survive redraws, roles, state, list rows) and acts on it. Everything it returns
// is plain JSON. It runs in the page's own world so framework-controlled inputs see real events.
//
// The expression evaluates to the API object; installing twice on one page is a no-op.
(function () {
  'use strict';
  var VERSION = '16';
  var top = window;
  try { if (top.__relay && top.__relay.v === VERSION) return top.__relay; } catch (e) { /* fall through */ }

  var EPOCH = Math.random().toString(36).slice(2, 10);  // a new page (reload, navigation) gets a new one
  var MAX_TEXT = 300;
  var PAGE_TEXT = 3000;  // a text run's limit in the whole page (scope 'page')
  var PAGE_CHARS = 60000;  // the whole page's words in one read: several of the runtime's reads on, and bounded
  var BIG = 1e9;
  var SKIP = { script: 1, style: 1, template: 1, noscript: 1, head: 1, meta: 1, link: 1, title: 1, base: 1,
               datalist: 1, option: 1, optgroup: 1, source: 1, track: 1, param: 1, area: 1, map: 1 };
  var HEADING = { h1: 1, h2: 2, h3: 3, h4: 4, h5: 5, h6: 6 };
  var ROLE_ACTIVE = { button: 1, link: 1, checkbox: 1, radio: 1, 'switch': 1, tab: 1, menuitem: 1,
                      menuitemcheckbox: 1, menuitemradio: 1, option: 1, treeitem: 1, combobox: 1,
                      searchbox: 1, textbox: 1, slider: 1, spinbutton: 1, listbox: 0 };
  var ROLE_CHECK = { checkbox: 1, radio: 1, 'switch': 1, menuitemcheckbox: 1, menuitemradio: 1 };
  var ROLE_EDIT = { textbox: 1, searchbox: 1, spinbutton: 1 };
  var LIST_ROLES = { list: 1, listbox: 1, grid: 1, table: 1, tree: 1, menu: 1, menubar: 1, tablist: 1, rowgroup: 0 };
  var ROW_ROLES = { listitem: 1, row: 1, option: 1, treeitem: 1, menuitem: 1, tab: 1, gridcell: 0 };
  var TEXT_INPUTS = { text: 1, search: 1, email: 1, url: 1, tel: 1, password: 1, number: 1, date: 1,
                      time: 1, 'datetime-local': 1, month: 1, week: 1 };
  var BUTTON_INPUTS = { button: 1, submit: 1, reset: 1, image: 1, color: 1 };
  // A password field stays one when "Show password" turns it into a text box: known by its type when it was
  // seen as one, or by its name, id or autofill hint. Its value is never read out.
  var SECRET_HINT = /(^|\s)([a-z0-9]*pass(word|wd)[a-z0-9]*|pwd|passcode)(\s|$)/i;  // in a name or id as words (nameWords)
  var secrets = new WeakSet();
  var NATIVE_CLICK = { a: 1, button: 1, input: 1, select: 1, textarea: 1, summary: 1, label: 1, option: 1 };
  var RECORDED = ['pointerdown', 'pointerup', 'touchstart', 'touchend', 'mousedown', 'mouseup', 'click'];

  // ---- handles ---------------------------------------------------------------------------

  var ids = new WeakMap();
  var els = new Map();
  var nextId = 1;

  function idOf(el) {
    var i = ids.get(el);
    if (!i) { i = nextId++; ids.set(el, i); els.set(i, new WeakRef(el)); }
    return i;
  }

  function byId(i) {
    var r = els.get(i);
    var el = r && r.deref();
    return el && el.isConnected ? el : null;
  }

  function prune() {
    els.forEach(function (r, i) { if (!r.deref()) els.delete(i); });
  }

  // ---- small helpers ---------------------------------------------------------------------

  function collapse(s) { return String(s).replace(/\s+/g, ' ').trim(); }
  function clipText(s, n) { n = n || MAX_TEXT; return s.length > n ? s.slice(0, n) + '…' : s; }
  function attr(el, n) { var v = el.getAttribute(n); return v == null ? '' : collapse(v); }
  function round(r) { return [Math.round(r[0] * 10) / 10, Math.round(r[1] * 10) / 10, Math.round(r[2] * 10) / 10, Math.round(r[3] * 10) / 10]; }

  function inter(a, b) {
    if (!a || !b) return null;
    var l = Math.max(a[0], b[0]), t = Math.max(a[1], b[1]), r = Math.min(a[2], b[2]), bt = Math.min(a[3], b[3]);
    return r > l && bt > t ? [l, t, r, bt] : null;
  }

  function union(a, b) { return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])]; }

  function viewBox() {
    var v = top.visualViewport;
    if (v) return { x: v.offsetLeft, y: v.offsetTop, w: v.width, h: v.height, scale: v.scale };
    return { x: 0, y: 0, w: top.innerWidth, h: top.innerHeight, scale: 1 };
  }

  function composedContains(a, b) {
    for (var n = b; n; n = n.parentNode || n.host) if (n === a) return true;
    return false;
  }

  // Closed shadow roots, which the page's own script cannot reach (el.shadowRoot is null): a host that can (Chrome
  // over DevTools, DOM.getDocument with pierce) hands each one in (api.adopt) and they are read as open ones.
  var closedRoots = new WeakMap();

  function shadowOf(node) { return node.shadowRoot || closedRoots.get(node) || null; }

  /** How many elements look like hosts of a closed shadow root: a custom element with a size, no children and no
   * open root. The host adopts the roots (adopt) when there are any, and reads again. */
  function closedHosts(doc) {
    var n = 0, all = doc.body ? doc.body.getElementsByTagName('*') : [];
    for (var i = 0; i < all.length && i < 20000; i++) {
      var e = all[i];
      if (e.localName.indexOf('-') < 0 || e.shadowRoot || closedRoots.has(e) || e.firstChild) continue;
      var r = e.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) n++;
    }
    return n;
  }

  function adopt(root) {
    try { if (root && root.host && root.nodeType === 11) { closedRoots.set(root.host, root); return true; } } catch (e) { /* not a root */ }
    return false;
  }

  function childNodesOf(node) {
    if (node.nodeType === 1) {
      if (node.localName === 'slot') {
        var assigned = node.assignedNodes({ flatten: true });
        return Array.prototype.slice.call(assigned.length ? assigned : node.childNodes);
      }
      var sr = shadowOf(node);
      if (sr) return Array.prototype.slice.call(sr.childNodes);
    }
    return Array.prototype.slice.call(node.childNodes);
  }

  /** Offset of a same-origin frame's viewport inside the top window, in CSS px. */
  function frameOffset(win) {
    var x = 0, y = 0;
    try {
      while (win && win !== top && win.frameElement) {
        var fe = win.frameElement, r = fe.getBoundingClientRect();
        x += r.left + fe.clientLeft;
        y += r.top + fe.clientTop;
        win = win.parent;
      }
    } catch (e) { /* cross-origin parent: stop */ }
    return [x, y];
  }

  function docCtx(el) {
    var doc = el.ownerDocument, off = frameOffset(doc.defaultView);
    return { win: doc.defaultView, doc: doc, ox: off[0], oy: off[1] };
  }

  function absRect(el, d) {
    var r = el.getBoundingClientRect();
    return [r.left + d.ox, r.top + d.oy, r.right + d.ox, r.bottom + d.oy];
  }

  function hitAt(el, x, y, d) {
    var root = el.getRootNode && el.getRootNode();
    if (!root || !root.elementFromPoint) root = d.doc;
    return root.elementFromPoint(x - d.ox, y - d.oy);
  }

  /** What is at a point of `doc` (its own coordinates) through shadow roots: the document's own answer stops at the
   * outermost shadow host, which hid a dialog drawn inside a component (its fixed layer, its role) from what asks
   * what is on screen. */
  function deepHit(doc, x, y) {
    var h = doc.elementFromPoint(x, y);
    for (var k = 0; h && k < 32; k++) {
      var sr = shadowOf(h), inner = sr && sr.elementFromPoint ? sr.elementFromPoint(x, y) : null;
      if (!inner || inner === h || !composedContains(h, inner)) break;
      h = inner;
    }
    return h;
  }

  /** The parent a box is drawn in: across a shadow root's edge to its host. */
  function upOf(n) { return n.parentElement || (n.parentNode && n.parentNode.host) || null; }

  function related(h, el) { return !!h && (h === el || composedContains(el, h) || composedContains(h, el)); }

  function checkKind(e) {
    var t = e.localName === 'input' ? String(e.type || '').toLowerCase() : attr(e, 'role');
    return t === 'switch' ? 'checkbox' : t === 'radio' || t === 'checkbox' ? t : '';
  }

  /** Is `h`, hit at a point of `el`, the control itself to a person's finger rather than something over it? Its
   * label or labelled control; or, within the box `el` sits in, what a tap on `el` reaches: `el` lets touches
   * through (pointer-events none: a focus outline laid over a card whose face takes the tap), or `h` is the
   * invisible native input of the same kind laid over a drawn radio or checkbox. */
  function ownHit(h, el) {
    if (related(h, el)) return true;
    if (!h || h.nodeType !== 1) return false;
    var i, ls = h.labels || [];
    for (i = 0; i < ls.length; i++) if (related(ls[i], el)) return true;
    ls = el.labels || [];
    for (i = 0; i < ls.length; i++) if (related(ls[i], h)) return true;
    var p = el.parentElement || (el.parentNode && el.parentNode.host) || null;
    for (var k = 0; p && k < 3 && !composedContains(p, h); k++) p = p.parentElement || (p.parentNode && p.parentNode.host) || null;
    if (!p || !composedContains(p, h)) return false;
    var win = el.ownerDocument.defaultView;
    var er = el.getBoundingClientRect(), pr = p.getBoundingClientRect();
    if (win.getComputedStyle(el).pointerEvents === 'none' && pr.width * pr.height <= 1.5 * er.width * er.height) return true;
    if (h.localName !== 'input' || !checkKind(el) || checkKind(h) !== checkKind(el)) return false;
    for (var op = 1, n = h; n && n.nodeType === 1; n = n.parentElement) op *= parseFloat(win.getComputedStyle(n).opacity);
    return op < 0.05;
  }

  /** First point of the visible rect where `el` is what a tap would hit; null when covered. */
  function probePoint(el, vis, d) {
    var w = vis[2] - vis[0], h = vis[3] - vis[1];
    var pts = [[.5, .5], [.25, .25], [.75, .25], [.25, .75], [.75, .75]];
    for (var i = 0; i < pts.length; i++) {
      var x = vis[0] + w * pts[i][0], y = vis[1] + h * pts[i][1];
      if (ownHit(hitAt(el, x, y, d), el)) return [x, y];
    }
    return null;
  }

  /** Is `h`, which a probe found over all of a control, really in the way of a person? Not when nothing of it
   * shows (a transparent or hidden layer: a captcha's invisible frame), and not when it is a bar pinned to the
   * screen's edge (a fixed or sticky header or footer, not a modal) that the page scrolls the control out from
   * under: a tap brings the control to the middle first (prepare). */
  function inTheWay(h, box) {
    if (!h) return false;
    // A layer the browser hit-tests takes the tap, drawn or not (an invisible click-catcher while a menu is open):
    // only a frame that shows nothing (a captcha's invisible widget) is let through, as before.
    if (h.localName === 'iframe' || h.localName === 'frame') {
      var win = h.ownerDocument.defaultView, op = 1;
      for (var n = h; n && n.nodeType === 1; n = n.parentElement || (n.parentNode && n.parentNode.host)) op *= parseFloat(win.getComputedStyle(n).opacity);
      if (op < 0.01) return false;
    }
    var bar = pinnedBar(h);
    if (!bar || !box) return !bar;
    // A bar is in the way where the page cannot scroll the control clear of it: at the page's end or top.
    var doc = h.ownerDocument, se = doc.scrollingElement || doc.documentElement, br = bar.getBoundingClientRect();
    if (se.scrollHeight <= se.clientHeight + 1) return false;  // an inner scroller moves it: not known from here
    if (br.top + br.bottom > doc.defaultView.innerHeight) return se.scrollHeight - se.scrollTop - se.clientHeight < box[3] - br.top + 1;
    return se.scrollTop < br.bottom - box[1] + 1;
  }

  /** The fixed or sticky layer `h` is part of, when the page scrolls under it: at most a third of the screen high, no
   * dialog (a header, a footer, a cookie banner, a toast). Whether it is in the way of a control is then a matter of
   * room to scroll the control clear of it (inTheWay): at the page's end a cookie banner covers for good. */
  function pinnedBar(h) {
    if (!h) return null;
    var win = h.ownerDocument.defaultView, vb = win === top ? viewBox() : { x: 0, y: 0, w: win.innerWidth, h: win.innerHeight };
    for (var n = h; n && n.nodeType === 1 && n !== h.ownerDocument.body; n = n.parentElement) {
      if (n.localName === 'dialog' || n.getAttribute('aria-modal') === 'true' || /^(alert)?dialog$/.test(attr(n, 'role'))) return null;
      var pos = win.getComputedStyle(n).position;
      if (pos === 'fixed' || pos === 'sticky') {
        var r = n.getBoundingClientRect();
        return r.height <= vb.h / 3 ? n : null;
      }
    }
    return null;
  }

  /** The page's focused element. `:focus` is false while the WebView itself lacks window focus. */
  function isFocused(el) {
    var root = el.getRootNode && el.getRootNode();
    return !!root && root.activeElement === el;
  }

  function alphaOf(color) {
    if (!color || color === 'transparent') return 0;
    var m = /rgba?\(([^)]+)\)/.exec(color);
    if (!m) return 1;
    var parts = m[1].split(/[,/ ]+/).filter(Boolean);
    return parts.length > 3 ? parseFloat(parts[3]) : 1;
  }

  /** Does `h`, found on top of some text, actually hide it? A modal or an opaque positioned layer
   * (backdrop, cookie bar) does; a transparent click overlay (a "stretched link") does not. */
  function hides(h, owner) {
    var win = h.ownerDocument.defaultView, opaque = false, layered = false;
    for (var n = h; n && n.nodeType === 1 && n !== h.ownerDocument.body; n = n.parentElement) {
      // A box that holds the text too is its background (a select's value under its own transparent input), not
      // a layer over it; nor is anything above it.
      if (owner && composedContains(n, owner)) return false;
      if (n.localName === 'dialog' || n.getAttribute('aria-modal') === 'true') return true;
      var cs = win.getComputedStyle(n);
      if (alphaOf(cs.backgroundColor) >= 0.3) opaque = true;
      if (cs.position !== 'static') layered = true;
      // An opaque box in a positioned layer (a modal's white panel inside its transparent fixed wrapper).
      if (opaque && layered) return true;
    }
    return false;
  }

  function isDisabled(el) {
    try { if (el.matches(':disabled')) return true; } catch (e) { /* not a form control */ }
    return attr(el, 'aria-disabled') === 'true';
  }

  // Shown as not available (a greyed-out date, a sold-out size): disabled, a no-entry cursor, or a class
  // saying so (flatpickr-disabled, is-disabled).
  function unavailable(el, cs) {
    if (isDisabled(el) || cs.cursor === 'not-allowed') return true;
    var cl = el.classList;
    for (var i = 0; cl && i < cl.length; i++) if (/(^|[-_])disabled$/i.test(cl[i])) return true;
    return false;
  }

  /** Are `el`'s words drawn struck through (a sold-out size)? On it or on the one element holding all its words. */
  function struck(el) {
    var win = el.ownerDocument.defaultView;
    for (var n = el, k = 0; n && k < 3; k++) {
      if (/line-through/.test(win.getComputedStyle(n).textDecorationLine || '')) return !!collapse(n.textContent || '');
      if (n.children.length !== 1 || collapse(n.children[0].textContent || '') !== collapse(n.textContent || '')) break;
      n = n.children[0];
    }
    return false;
  }

  // A day or chip marked chosen only by its look (a date range's end and the days between carry no ARIA state):
  // a class saying so on it or its cell, as `unavailable` reads a disabled one.
  var CHOSEN_CLASS = /(^|[-_])(selected|in-?range|range-?(start|end|middle))$/i;

  var NOT_CHOSEN = /(^|[-_])(not|un|non|no)[-_]?(selected|in-?range)/i;
  function chosenMark(el) {
    // Only a day or a chip: one drawn in a cell of a grid or table, or whose words are a day's number. A slider's
    // "range-start" handle or a tab's close button is not chosen by its looks or its tab's state.
    var p = el.parentElement, cell = p && (/^(td|th)$/.test(p.localName) || attr(p, 'role') === 'gridcell') ? p : null;
    var dayish = !!cell || /^(td|th)$/.test(el.localName) || attr(el, 'role') === 'gridcell' || /^\d{1,2}$/.test(collapse(el.textContent || ''));
    var holder = cell || (p && (p.localName === 'li' || attr(p, 'role') === 'option') ? p : null);  // a menu's or tab bar's item
    for (var n = el, k = 0; n && k < 2; n = n === el ? holder : null, k++) {
      var cl = n.classList;
      for (var i = 0; cl && i < cl.length; i++) {
        if (!CHOSEN_CLASS.test(cl[i]) || NOT_CHOSEN.test(cl[i])) continue;
        if (dayish || /(^|[-_])selected$/i.test(cl[i])) return true;  // a range's ends and middle only on days
      }
      if (n === cell && attr(n, 'aria-selected') === 'true') return true;  // the grid cell holding the day button
    }
    return false;
  }

  function stableId(s) {
    if (!s || s.length > 40) return '';
    if (/^[\d:«»r_-]+$/i.test(s) || /[0-9a-f]{8}-[0-9a-f]{4}/i.test(s) || (s.match(/\d/g) || []).length >= 6) return '';
    return s;
  }

  function describeEl(el) {
    if (!el) return 'something';
    var t = collapse(el.getAttribute && (el.getAttribute('aria-label') || '') || '') || collapse((el.textContent || '')).slice(0, 40);
    return el.localName + (el.id ? '#' + el.id : '') + (t ? ' "' + t + '"' : '');
  }

  // ---- naming ----------------------------------------------------------------------------

  function labelsText(el) {
    var out = [];
    var labels = el.labels;
    // A label's own words, not those of what it wraps: a select inside its label gave its name all its options' text.
    for (var i = 0; labels && i < labels.length; i++) {
      var w = el.ownerDocument.createTreeWalker(labels[i], 4), t, s = '';
      while ((t = w.nextNode())) {
        var p = t.parentElement;
        if (p && (composedContains(el, p) || p.closest('select,textarea,option,datalist,script,style'))) continue;
        s += t.nodeValue;
      }
      s = collapse(s);
      if (s) out.push(s);
    }
    return out.join(' ');
  }

  // The words of the elements an ARIA attribute points at by id (aria-labelledby="a b").
  function idsText(el, name) {
    var ref = attr(el, name);
    if (!ref) return '';
    var root = el.getRootNode(), out = [];
    ref.split(' ').forEach(function (id) {
      var n = root.getElementById ? root.getElementById(id) : null;
      if (n) out.push(collapse(n.textContent || ''));
    });
    return collapse(out.join(' '));
  }

  function labelledBy(el) { return idsText(el, 'aria-labelledby'); }

  /** Does `el`'s aria-labelledby name `box` or something inside it (a checkbox labelled by its own label's text)? */
  function labelledByIn(el, box) {
    var root = el.getRootNode(), ids = attr(el, 'aria-labelledby').split(' ');
    for (var i = 0; i < ids.length; i++) {
      var n = ids[i] && root.getElementById ? root.getElementById(ids[i]) : null;
      if (n && (n === box || box.contains(n))) return true;
    }
    return false;
  }

  // What the page says about a control beyond its name: its help text and, once it was rejected, why
  // (aria-errormessage, or the browser's own validation message).
  function noteOf(el, invalid) {
    var parts = [];
    var err = invalid ? idsText(el, 'aria-errormessage') || collapse(typeof el.validationMessage === 'string' ? el.validationMessage : '') : '';
    if (err) parts.push(err);
    var help = idsText(el, 'aria-describedby');
    if (help && help !== err) parts.push(help);
    return parts.join(' · ');
  }

  // The help and error texts that listed controls say as their note (noteOf), so the page walk leaves them
  // out. Only a shown control's: a dialog's description or a hidden field's help stays where it is.
  function describedEls(doc) {
    var set = new WeakSet();
    var owners = doc.querySelectorAll('[aria-describedby],[aria-errormessage]');
    for (var i = 0; i < owners.length; i++) {
      var el = owners[i];
      if (!el.getClientRects().length || !interactiveInfo(el, doc.defaultView.getComputedStyle(el), el.localName)) continue;
      var invalid = attr(el, 'aria-invalid') === 'true';
      try { invalid = invalid || el.matches(':user-invalid'); } catch (e) { /* old engine */ }
      var refs = attr(el, 'aria-describedby') + (invalid ? ' ' + attr(el, 'aria-errormessage') : '');
      refs.split(' ').forEach(function (id) { var n = id && doc.getElementById(id); if (n) set.add(n); });
    }
    return set;
  }

  // A value read out as words: aria-valuetext, else the number against its maximum.
  function valueText(el, tag) {
    var vt = attr(el, 'aria-valuetext');
    if (vt) return vt;
    var now = attr(el, 'aria-valuenow'), max = attr(el, 'aria-valuemax');
    if (!now && (tag === 'meter' || (tag === 'progress' && el.hasAttribute('value')))) { now = String(el.value); max = String(el.max); }
    if (!now) return '';
    if (max === '1' || max === '100') return Math.round(Number(now) * (max === '1' ? 100 : 1)) + '%';
    return max ? now + ' of ' + max : now;
  }

  function nameOf(el, tag, type) {
    var s = attr(el, 'aria-label') || labelledBy(el);
    if (s) return s;
    if (el.labels && el.labels.length) { s = labelsText(el); if (s) return s; }
    if (tag === 'input' && BUTTON_INPUTS[type]) { s = collapse(el.value || '') || attr(el, 'alt'); if (s) return s; }
    if (tag === 'img') { s = attr(el, 'alt'); if (s) return s; }
    return attr(el, 'title');
  }

  var NEAR_MAX = 80;  // a label is short; more is a paragraph, of which its end is the question

  function tailOf(s) {
    s = collapse(s);
    if (s.length <= NEAR_MAX) return s;
    var t = s.slice(-NEAR_MAX);
    return '…' + (t.indexOf(' ') > 0 ? t.slice(t.indexOf(' ') + 1) : t);
  }

  /** Are the words of text node `t` drawn for a person? Not in a script or style, not hidden or clipped to nothing
   * (a screen reader's copy), not an icon font's ligature (aria-hidden: "expand_more"). */
  var shownMemo = new WeakMap();
  function textShown(t) {
    var p = t.parentElement;
    if (!p) return false;
    var known = shownMemo.get(p);
    if (known && known.at === dumpStamp) return known.v;
    var v = !SKIP[p.localName] && !p.closest('[aria-hidden=true]') && p.getClientRects().length > 0;
    if (v) {
      var cs = p.ownerDocument.defaultView.getComputedStyle(p), r = p.getBoundingClientRect();
      v = cs.visibility === 'visible' && parseFloat(cs.opacity) >= 0.01 && r.width >= 2 && r.height >= 2 && !controlHidden(p);
    }
    shownMemo.set(p, { at: dumpStamp, v: v });
    return v;
  }
  var dumpStamp = 0;  // a new one per read: what shows changes between reads

  /** The words of `box` a person sees, in order, leaving out those inside elements matching `skip`; at most `max`. */
  function shownWords(box, skip, max) {
    var doc = box.ownerDocument, w = doc.createTreeWalker(box, 4), out = '', t;
    max = max || 200;
    while ((t = w.nextNode()) && out.length < max) {
      if (!/\S/.test(t.nodeValue) || !textShown(t)) continue;
      if (skip) { var s = t.parentElement.closest(skip); if (s && box.contains(s)) continue; }
      out += t.nodeValue + ' ';
    }
    return collapse(out);
  }

  /** The words before `el` inside `box`, as a person reads them: the shown ones, read back from `el` until a control
   * (the links and buttons before a header's search box are not its name). */
  function textBefore(box, el) {
    try {
      var w = el.ownerDocument.createTreeWalker(box, 4), out = '', t;
      w.currentNode = el;
      while ((t = w.previousNode()) && out.length < NEAR_MAX + 40) {
        if (!/\S/.test(t.nodeValue) || !textShown(t)) continue;
        var c = t.parentElement.closest('a,button,select,textarea,[role=button],[role=link]');
        if (c && box.contains(c)) break;
        out = t.nodeValue + ' ' + out;
      }
      return collapse(out);
    } catch (e) { return ''; }
  }

  /** A field's name where the page ties no label to it: the words before it in its own row (the nearest ancestors
   * that hold no other field), or for a checkbox or radio the words right after it ("[ ] checkbox 1"). */
  function nearbyName(el, info, drawn, C) {
    if (info.check || ROLE_CHECK[info.role]) {
      var out = '', used = [];
      for (var n = el.nextSibling; n && out.length < NEAR_MAX; n = n.nextSibling) {
        if (n.nodeType === 3) { out += n.nodeValue; used.push(n); continue; }
        if (n.nodeType !== 1 || n.localName === 'br' || n.matches(FIELDS) || n.querySelector(FIELDS)) break;
        var disp = n.ownerDocument.defaultView.getComputedStyle(n).display;
        if (disp !== 'inline' && collapse(out)) break;
        out += ' ' + (n.textContent || '');
        used.push(n);
        if (disp !== 'inline') break;
      }
      if (collapse(out)) {
        // The words are its name now: not listed again as a loose line after it.
        if (C && out.length < NEAR_MAX) for (var u = 0; u < used.length; u++) C.taken.add(used[u]);
        return tailOf(out).replace(/^…/, '').slice(0, NEAR_MAX);
      }
    }
    var boxes = ownBoxes(el), from = el;
    for (var i = 0; i < boxes.length; i++) {
      if (drawn && drawn.contains(boxes[i])) { from = drawn; continue; }  // inside the box its value is drawn in
      var t = textBefore(boxes[i], from);
      if (t) return tailOf(t);
    }
    return '';
  }

  /** The question a checkbox or radio answers along with the others of its group: the fieldset's legend, the
   * group's ARIA name, or the words before the group inside the box that holds the group and nothing else. */
  function groupName(el, C) {
    var fs = el.closest('fieldset'), lg = fs && fs.querySelector('legend');
    if (lg && collapse(lg.textContent || '')) return collapse(lg.textContent);
    var g = el.closest('[role=radiogroup],[role=group]');
    var s = g ? attr(g, 'aria-label') || labelledBy(g) : '';
    if (s) return s;
    if (!el.name) return '';
    var key = (el.form ? idOf(el.form) : 0) + '|' + el.type + '|' + el.name;  // one look per group, not per option
    if (C && C.groups.has(key)) return C.groups.get(key);
    var found = matesName(el);
    if (C) C.groups.set(key, found);
    return found;
  }

  function matesName(el) {
    var mates = Array.prototype.filter.call(el.ownerDocument.getElementsByName(el.name), function (m) { return m.type === el.type; });
    if (mates.length < 2) return '';
    var p = el.parentElement;
    for (var k = 0; p && k < 6 && !mates.every(function (m) { return p.contains(m); }); k++) p = p.parentElement;
    for (var j = 0; p && j < 3 && p !== el.ownerDocument.body; j++, p = p.parentElement) {
      var fields = p.querySelectorAll(FIELDS);
      for (var f = 0; f < fields.length; f++) if (fields[f].name !== el.name) return '';  // another question's
      var t = textBefore(p, mates[0]);
      if (t) return tailOf(t);
    }
    return '';
  }

  /** What the page says about a group of options as a whole: the error or help its fieldset or ARIA group points
   * at, or an alert inside the group's own box. Those words are then not listed again as a loose line. */
  function groupNote(el, C) {
    var g = el.closest('fieldset,[role=radiogroup],[role=group]');
    if (!g) return '';
    var invalid = attr(g, 'aria-invalid') === 'true', parts = [], used = [];
    ['aria-errormessage', 'aria-describedby'].forEach(function (a) {
      if (a === 'aria-errormessage' && !invalid) return;
      attr(g, a).split(' ').forEach(function (id) {
        var n = id && g.getRootNode().getElementById && g.getRootNode().getElementById(id);
        var t = n ? shownWords(n, null, 160) : '';
        if (t && parts.indexOf(t) < 0) { parts.push(t); used.push(n); }
      });
    });
    if (!parts.length) {
      var al = g.querySelector('[role=alert],[aria-live=assertive]');
      var at = al ? shownWords(al, null, 160) : '';
      if (at) { parts.push(at); used.push(al); }
    }
    for (var i = 0; i < used.length; i++) C.absorbed.push(used[i]);
    return clipText(parts.join(' · '), 160);
  }

  /** {name, box}: the labelled grid, table, group or list `el` sits in (its ARIA name, its caption, or the heading
   * right before it), or null. */
  var GROUP_BOX = '[role=grid],[role=table],[role=treegrid],[role=group],[role=radiogroup],[role=listbox],[role=tablist],[role=list],table,ul,ol';
  function labelledGroup(el) {
    var box = el.parentElement && el.parentElement.closest(GROUP_BOX);
    if (!box) return null;
    var nm = attr(box, 'aria-label') || labelledBy(box) || (box.caption ? collapse(box.caption.textContent || '') : '');
    for (var p = box.previousElementSibling, k = 0; !nm && p && k < 2; p = p.previousElementSibling, k++) {
      if (HEADING[p.localName] || attr(p, 'role') === 'heading') nm = collapse(p.textContent || '');
    }
    // A month of days drawn as bare numbers (links "1".."31" in a table) whose month is written in the picker's
    // header outside the table, between its Prev and Next: each day carries it, as a day button does.
    if (!nm && dayGrid(box)) nm = gridMonth(box);
    return nm ? { name: clipText(nm, 80), box: box } : null;
  }

  /** Is `box` a month of days: at least 28 of its cells, and most of them, a bare number 1 to 31? A row of page
   * numbers (1 2 3) is not one. */
  function dayGrid(box) {
    if (box.localName !== 'table' && !/^(grid|table|treegrid)$/.test(attr(box, 'role'))) return false;
    var cells = box.querySelectorAll('td, th, [role=gridcell]'), n = 0, days = 0;
    for (var i = 0; i < cells.length && i < 120; i++) {
      var t = collapse(cells[i].textContent || '');
      if (!t) continue;
      n++;
      if (/^\d{1,2}$/.test(t) && +t >= 1 && +t <= 31) days++;
    }
    return days >= 28 && days >= 0.7 * n;
  }

  /** The month a day grid shows, when it is written next to the grid rather than in it: a month name with its year
   * ("December 2026"), or a month name alone as all of a line, in the few elements before the grid or before the
   * boxes around it (a picker's header row). "" when none. */
  function gridMonth(box) {
    var lang = langOf(box);
    for (var a = box, lvl = 0; a && lvl < 3; a = a.parentElement, lvl++) {
      for (var p = a.previousElementSibling, k = 0; p && k < 2; p = p.previousElementSibling, k++) {
        var t = collapse(p.textContent || ''), w = t.length <= 80 ? t.split(' ') : [];
        for (var i = 0; i < w.length; i++) {
          var word = w[i].replace(/,$/, '');
          if (/^\d+$/.test(word) || !monthOf(word, lang)) continue;
          if (/^\d{4}$/.test(w[i + 1] || '')) return word + ' ' + w[i + 1];
          if (w.length === 1) return word;
        }
      }
    }
    return '';
  }

  function iconOf(el) {
    var name = '';
    try {
      var u = el.querySelector('use');
      var ref = u && (u.getAttribute('href') || u.getAttribute('xlink:href'));
      if (ref) name = ref.split('#').pop().split('/').pop();
      if (!name) {
        var im = el.querySelector('img[src]');
        if (im && !attr(im, 'alt')) name = (im.getAttribute('src') || '').split(/[?#]/)[0].split('/').pop().replace(/\.[a-z0-9]+$/i, '');
      }
      if (!name) {
        var ic = el.querySelector('i[class], span[class], svg[class]');
        if (ic) {
          var toks = (ic.getAttribute('class') || '').split(/\s+/);
          for (var k = 0; k < toks.length; k++) {
            if (/^(fa|fas|far|fab|fal|mdi|bi|ti|ic|icon|glyphicon|lucide|feather|material-icons|material-symbols)[-_]/.test(toks[k]) &&
                !/^(fa|icon|ic)$/.test(toks[k]) && !/^(fa-(solid|regular|brands|fw|lg|2x|3x))$/.test(toks[k])) { name = toks[k]; break; }
          }
        }
      }
    } catch (e) { /* querySelector on a detached node */ }
    return clipText(name, 40);
  }

  /** Does a class name read as words ("close-icon", "toggle_list"), not a generated token ("WhDFk", "x1a2b3")? Lower
   * case, its parts split by - or _, each part with letters having a vowel. */
  function readsAsWords(t) {
    if (!/^[a-z][a-z0-9]*([-_]+[a-z0-9]+)*$/.test(t) || t.length < 3) return false;
    var parts = t.split(/[-_]+/);
    for (var i = 0; i < parts.length; i++) if (/[a-z]/.test(parts[i]) && (!/[aeiouy]/.test(parts[i]) || /[^aeiouy0-9]{5}/.test(parts[i]))) return false;
    return true;
  }

  /** For a control that is itself a picture or an icon and has no words (an <img> or <svg> the page listens
   * to): its file name, or its first class name, the one hint the page gives of what it does. */
  function ownHint(el, tag) {
    var name = '';
    if (tag === 'img') name = (el.currentSrc || el.getAttribute('src') || '').split(/[?#]/)[0].split('/').pop().replace(/\.[a-z0-9]+$/i, '');
    if (!name || name.indexOf('data:') === 0) {
      var cls = el.getAttribute('class') || '';
      // Not a generated name (css-1x2y3z, sc-AbCdE) or one that only says what any control is (btn, button).
      name = (cls.split(/\s+/).filter(function (t) {
        return readsAsWords(t) && !/^(css|sc|jsx|ng|svelte|emotion)-|\d{3}|^(btn|button|link|icon|clickable|active|ng-star-inserted)$/i.test(t);
      })[0]) || '';
    }
    return clipText(name, 40);
  }

  // ---- interactivity ---------------------------------------------------------------------

  function isSecret(el, type) {
    if (type === 'password') { secrets.add(el); return true; }
    if (secrets.has(el)) return true;
    // A text input drawn as dots (a PIN, a password shown through a style) hides what is typed.
    try {
      var cs = (el.ownerDocument.defaultView || window).getComputedStyle(el), ts = cs.webkitTextSecurity || cs.getPropertyValue('-webkit-text-security');
      if (ts && ts !== 'none') return true;
    } catch (e) { /* not styled */ }
    // A search box is never a secret by its hints: sites mark one autocomplete="new-password" only to keep the
    // browser's autofill away, and a generated id can hold "pwd" by chance.
    var role = attr(el, 'role');
    if (type === 'search' || role === 'combobox' || role === 'searchbox' || attr(el, 'aria-autocomplete') ||
        /^search$/i.test(attr(el, 'enterkeyhint'))) return false;
    if (/(^|\s)(current-password|new-password)(\s|$)/i.test(attr(el, 'autocomplete'))) return true;
    return SECRET_HINT.test(nameWords(attr(el, 'name')) + ' ' + nameWords(el.id || ''));
  }

  // A name or id as words ("newPwd2" -> "new pwd 2"), so the hint matches a word, not letters inside another one.
  function nameWords(s) {
    return String(s || '').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/([A-Za-z])(\d)|(\d)([A-Za-z])/g, '$1$3 $2$4').replace(/[^A-Za-z0-9]+/g, ' ');
  }

  // A value never said back from a script's answer: a password, a card's number or code, a one-time code.
  var PRIVATE_FILL = /(^|\s)(cc-number|cc-csc|cc-exp\S*|one-time-code)(\s|$)/i;
  function privateField(el) {
    if (el.localName !== 'input' && el.localName !== 'textarea') return false;
    return isSecret(el, String(el.type || '').toLowerCase()) || PRIVATE_FILL.test(attr(el, 'autocomplete'));
  }

  // What a tap does lives in the page's script, and markup does not always show it: an <img> or <div> the
  // page listens to for clicks (a framework's @click or data-action, addEventListener) with no role, onclick
  // attribute or pointer cursor is a button to the person and plain content to everything above. A host that
  // can ask the browser which elements have listeners (Chrome over DevTools: getEventListeners) hands that
  // question in as dump's `listeners`; without it the reader goes by markup alone, as before.
  var HEARD = ['click', 'mousedown', 'mouseup', 'pointerdown', 'pointerup'];  // not touch alone: a carousel swipes
  var HEARD_AREA = 0.25;   // of the viewport: larger is a backdrop or a whole section, not a control
  var HEARD_INNER = 40;    // elements inside: more is a container that listens for its children
  var HEARD_MAX = 120;     // per page: a script that listens on everything tells nothing

  function listenerProbe(ask) {
    var memo = new WeakMap();
    return function (el) {
      var known = memo.get(el);
      if (known === undefined) {
        known = false;
        try {
          var l = ask(el) || {};
          for (var i = 0; i < HEARD.length; i++) if (l[HEARD[i]] && l[HEARD[i]].length) { known = true; break; }
        } catch (e) { /* not something the browser lists */ }
        memo.set(el, known);
      }
      return known;
    };
  }

  /** The page listens for clicks on `el` itself, and `el` is the thing to tap (soleTarget). */
  function heardControl(el, C) {
    if (C.heardCount >= HEARD_MAX || !C.heard(el) || !soleTarget(el, C)) return false;
    C.heardCount++;
    return true;
  }

  /** An element that only hints at a tap (a click listener, an onclick handler, a pointer cursor, a tabindex) is
   * the thing to tap when it is one target: no control inside it (a card that listens around its own link or
   * button is that link's container), not most of the screen, and not a whole section. Frameworks put such hints
   * on their page wrappers (React's root and every onClick element get an onclick handler), and a wrapper taken
   * for a button swallowed the page: its controls became its children and their labels its name. */
  // A card a person taps (a product, a flight, a search result) is one even with a rating's SVG, a wishlist heart and
  // an ADD button inside it: those are listed as its children, and only its own words name it. What it must not be is
  // a page's wrapper: taller than the window, most of it, or holding more than a card's few controls or any form.
  var CARD_AREA = 0.6;      // of the layout viewport
  var CARD_INNER = 150;     // elements inside, not counting a drawing's parts
  var CARD_CONTROLS = 5;    // controls inside
  function soleTarget(el, C) {
    if (C) {
      var memo = C.sole.get(el);
      if (memo !== undefined) return memo;
      if (Date.now() > C.deadline) return false;
    }
    var ok = cardLike(el, C);
    if (C) C.sole.set(el, ok);
    return ok;
  }

  function cardLike(el, C) {
    var doc = el.ownerDocument, win = doc.defaultView;
    // The layout viewport: the keyboard halves the visual one, and a card is not a wrapper for that.
    var vw = doc.documentElement.clientWidth || win.innerWidth, vh = win.innerHeight;
    var r = el.getBoundingClientRect();
    if (r.height > 0.9 * vh || r.width * r.height > CARD_AREA * vw * vh) return false;
    var inner = el.getElementsByTagName('*'), n = 0, found = [];
    for (var i = 0; i < inner.length; i++) {
      var k = inner[i];
      if (k.ownerSVGElement) continue;  // a star rating's paths are one picture
      if (++n > CARD_INNER) return false;
      if (found.length && found[found.length - 1].contains(k)) continue;  // inside a control already counted
      var info = (C && C.heard && C.heard(k)) ? { role: 'button' } : interactiveInfo(k, win.getComputedStyle(k), k.localName, C);
      if (!info) continue;
      if (info.edit || info.select || found.length >= CARD_CONTROLS) return false;  // a form, or a section of controls
      found.push(k);
    }
    if (!found.length) return true;
    // Around its controls it must show something of its own (a title, a price, a photo): a box that only listens
    // for its one link or checkbox (a list item, a menu toggle's wrapper) is that control's, not a second target.
    var w = doc.createTreeWalker(el, 5), t;
    while ((t = w.nextNode())) {
      var mine = true;
      for (var f = 0; f < found.length && mine; f++) if (found[f].contains(t)) mine = false;
      if (!mine) continue;
      if (t.nodeType === 3 && /\S/.test(t.nodeValue) && textShown(t)) return true;
      if (t.nodeType === 1 && t.localName === 'img') { var ir = t.getBoundingClientRect(); if (ir.width >= 32 && ir.height >= 32) return true; }
    }
    return false;
  }

  // ---- select-like widgets ---------------------------------------------------------------
  //
  // A custom select (an autocomplete or a combobox) draws its value and placeholder beside a small or zero-width
  // input that only takes keys: the input says nothing, and with no width it was not listed at all. Its own box is
  // the nearest ancestor holding no other field; the words there are its value.
  var FIELDS = 'input:not([type=hidden]),select,textarea,[role=combobox],[role=textbox],[role=searchbox],[role=listbox]';

  function comboLike(el, tag) {
    if (tag !== 'input' || !TEXT_INPUTS[String(el.type || 'text').toLowerCase()]) return false;
    var pop = attr(el, 'aria-haspopup');
    return attr(el, 'role') === 'combobox' || /^(list|both)$/.test(attr(el, 'aria-autocomplete')) ||
           ((pop === 'true' || pop === 'listbox') && el.hasAttribute('aria-expanded'));
  }

  /** The widget's own ancestors, nearest first: those that hold no other field and none of its labels. */
  function ownBoxes(el) {
    var out = [];
    for (var p = el.parentElement, k = 0; p && k < 4 && p !== el.ownerDocument.body; p = p.parentElement, k++) {
      if (p.querySelectorAll(FIELDS).length > 1) break;
      var lab = false;
      for (var i = 0; el.labels && i < el.labels.length; i++) if (p.contains(el.labels[i])) lab = true;
      if (lab) break;
      out.push(p);
    }
    return out;
  }

  /** The box a person taps for a combobox input drawn with no size of its own. */
  function widgetHost(el) {
    var boxes = ownBoxes(el);
    for (var i = 0; i < boxes.length; i++) {
      var r = boxes[i].getBoundingClientRect();
      if (r.width >= 16 && r.height >= 12) return boxes[i];
    }
    return null;
  }

  /** The drawn track of a range input that has no size or no ink of its own (a price filter draws its own handles
   * over a transparent or 1 px input): the nearest ancestor with a slider's size, when the input takes the pointer. */
  function rangeTrack(el, tag, cs) {
    if (tag !== 'input' || String(el.type).toLowerCase() !== 'range' || cs.pointerEvents === 'none' || cs.visibility !== 'visible') return null;
    var win = el.ownerDocument.defaultView, r = el.getBoundingClientRect();
    // The box holding the drawn handles (they lie over the input: probed there, they are its own, not a cover).
    for (var p = el.parentElement, k = 0; p && k < 3; p = p.parentElement, k++) {
      var pr = p.getBoundingClientRect();
      if (pr.width * pr.height > HEARD_AREA * win.innerWidth * win.innerHeight) break;
      if (pr.width >= 24 && pr.height >= 4) return p;
    }
    return r.width >= 24 && r.height >= 2 ? el : null;  // sized, only transparent: its own box is where it is dragged
  }

  /** The first of a field's labels drawn with a size, or null. */
  function sizedLabel(el) {
    for (var i = 0; el.labels && i < el.labels.length; i++) {
      var r = el.labels[i].getBoundingClientRect();
      if (r.width >= 2 && r.height >= 2) return el.labels[i];
    }
    return null;
  }

  /** {text, box, placeholder} the widget shows beside its input, or null. A placeholder is known by the input's
   * description pointing at it (aria-describedby), or its holder named so. */
  function widgetText(el) {
    var boxes = ownBoxes(el);
    for (var i = 0; i < boxes.length; i++) {
      // Not the words of controls around the input (a search button, a cart link) nor of its open suggestions.
      var t = shownWords(boxes[i], null, 'a,button,li,[role=button],[role=link],[role=option],[role=listbox],[role=menu],[role=menuitem],label');
      if (!t) continue;
      if (t.length > 120) return null;  // more than a value: a section of the page
      var ph = false, refs = attr(el, 'aria-describedby').split(' ');
      for (var j = 0; j < refs.length && !ph; j++) {
        var n = refs[j] && el.ownerDocument.getElementById(refs[j]);
        if (n && boxes[i].contains(n) && collapse(n.innerText || '') === t) ph = true;
      }
      var holder = boxes[i].querySelector('[class*="placeholder" i],[id*="placeholder" i]');
      if (!ph && holder && collapse(holder.innerText || '') === t) ph = true;
      return { text: t, box: boxes[i], placeholder: ph };
    }
    return null;
  }

  function interactiveInfo(el, cs, tag, C) {
    var role = attr(el, 'role').split(' ')[0].toLowerCase();
    var type = tag === 'input' ? String(el.type || 'text').toLowerCase() : '';
    if (tag === 'a') {
      if (el.hasAttribute('href') || ROLE_ACTIVE[role]) return { role: role && ROLE_ACTIVE[role] ? role : 'link' };
    } else if (tag === 'button') {
      return { role: role && ROLE_ACTIVE[role] ? role : 'button', check: !!ROLE_CHECK[role] };
    } else if (tag === 'summary') {
      return { role: 'button' };
    } else if (tag === 'input') {
      if (type === 'hidden') return null;
      if (type === 'checkbox' || type === 'radio') return { role: type, check: true };
      if (BUTTON_INPUTS[type]) return { role: 'button' };
      if (type === 'range') return { role: 'slider', edit: true };
      if (type === 'file') return { role: 'file' };
      return { role: 'textbox', edit: true, password: isSecret(el, type), type: type };
    } else if (tag === 'textarea') {
      return { role: 'textbox', edit: true };
    } else if (tag === 'select') {
      return { role: 'combobox', select: true };
    } else if (tag === 'label') {
      var c = el.control;
      if (c && c.localName === 'input' && (c.type === 'checkbox' || c.type === 'radio') && controlHidden(c)) {
        // Where the input has a drawn form of its own, that is the control and these are its words.
        return drawnBy(c) ? null : { role: c.type, check: true, control: c };
      }
    }
    var ce = el.getAttribute && el.getAttribute('contenteditable');
    if (ce !== null && ce !== 'false' && el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable)) {
      return { role: 'textbox', edit: true, rich: true };
    }
    if (role && ROLE_ACTIVE[role]) return { role: role, check: !!ROLE_CHECK[role], edit: !!ROLE_EDIT[role] };
    var own = ownCheck(el);
    if (own) return { role: attr(own, 'role').toLowerCase() === 'switch' ? 'switch' : own.type, check: true, control: own, form: true };
    if (tag === 'html' || tag === 'body') return null;
    var hinted = el.hasAttribute('onclick') || typeof el.onclick === 'function';
    if (!hinted && cs.cursor === 'pointer') {
      var p = el.parentElement;
      hinted = !(p && el.ownerDocument.defaultView.getComputedStyle(p).cursor === 'pointer');
    }
    var ti = el.getAttribute && el.getAttribute('tabindex');
    if (!hinted && ti !== null && Number(ti) >= 0 && (attr(el, 'aria-label') || collapse(el.textContent || ''))) hinted = true;
    if (hinted) return soleTarget(el, C) ? { role: 'button', generic: true } : null;
    if (C && C.heard && heardControl(el, C)) return { role: 'button', generic: true, heard: true };
    return null;
  }

  /** The checkbox or radio that `el` is the drawn form of: a custom switch or checkbox keeps the real input
   * invisible inside the styled element a person sees and taps, so that element is the control, with the
   * input's name and state. Not a section that merely holds one, and not where a label inside `el` already
   * stands in for it (interactiveInfo's label case). */
  function ownCheck(el) {
    for (var k = el.firstElementChild; k; k = k.nextElementSibling) {
      if (k.localName !== 'input' || (k.type !== 'checkbox' && k.type !== 'radio')) continue;
      if (!controlHidden(k)) return null;
      var r = el.getBoundingClientRect(), win = el.ownerDocument.defaultView;
      if (r.width * r.height > HEARD_AREA * win.innerWidth * win.innerHeight) return null;
      for (var i = 0; k.labels && i < k.labels.length; i++) if (el.contains(k.labels[i])) return null;
      return k;
    }
    return null;
  }

  /** The drawn form of the hidden checkbox or radio `c` (ownCheck), if it has one. */
  function drawnBy(c) {
    var p = c.parentElement;
    return p && ownCheck(p) === c ? p : null;
  }

  /** A transparent checkbox or radio that is listed as itself: its drawn form (ownCheck) was not listed on this
   * read, or it has none and no label with a size, which would stand in for it. */
  function bareCheck(el, tag, C) {
    if (tag !== 'input' || (el.type !== 'checkbox' && el.type !== 'radio') || C.stood.has(el)) return false;
    if (drawnBy(el)) return true;
    for (var i = 0; el.labels && i < el.labels.length; i++) {
      var r = el.labels[i].getBoundingClientRect();
      if (r.width >= 2 && r.height >= 2) return false;
    }
    return true;
  }

  function controlHidden(c) {
    var cs = c.ownerDocument.defaultView.getComputedStyle(c);
    var r = c.getBoundingClientRect();
    if (parseFloat(cs.opacity) < 0.01 || r.width < 2 || r.height < 2 || cs.visibility !== 'visible') return true;
    // Kept in a box clipped to nothing (a screen reader's checkbox inside a 1 px overflow:hidden holder).
    for (var p = c, k = 0; p && k < 3; p = p.parentElement, k++) {
      var ps = p === c ? cs : c.ownerDocument.defaultView.getComputedStyle(p);
      if (/^rect\(0(px)?,? 0(px)?,? 0(px)?,? 0(px)?\)$/.test(ps.clip) || ps.clipPath === 'inset(50%)') return true;
      if (p !== c && ps.overflowX !== 'visible') { var pr = p.getBoundingClientRect(); if (pr.width < 2 || pr.height < 2) return true; }
    }
    return false;
  }

  // ---- the dump --------------------------------------------------------------------------

  function Ctx(opts) {
    dumpStamp++;
    var vb = viewBox();
    this.vb = vb;
    this.view = [vb.x, vb.y, vb.x + vb.w, vb.y + vb.h];
    this.page = opts.scope === 'page';
    this.lim = this.page ? [-BIG, -BIG, BIG, BIG] : this.view;
    // The keyboard shrinks only the visual viewport: the page under it is still laid out where it was, and the
    // rest of a form is there to fill field after field (a tap scrolls it into view first). Not when zoomed.
    // In quirks mode (no doctype) the root's clientHeight is the whole content's height, not the window's.
    var layoutH = (document.compatMode === 'BackCompat' && document.body ? document.body.clientHeight : document.documentElement.clientHeight) || top.innerHeight;
    if (!this.page && Math.abs(vb.scale - 1) < 0.05 && layoutH > vb.y + vb.h + 1) this.lim = [vb.x, vb.y, vb.x + vb.w, layoutH];
    this.absClip = [-BIG, -BIG, BIG, BIG];  // the clip absolutely positioned elements take (see visit)
    // A fixed layer (a dialog) is clipped by the window, which under the keyboard reaches past what shows: the rest
    // of a dialog's form is listed as the page's is (lim).
    this.fixedClip = this.page ? this.view : this.lim;
    this.count = 0;
    this.max = opts.max || (this.page ? 2500 : 900);
    this.chars = 0;  // words read so far (PAGE_CHARS)
    this.deadline = Date.now() + 1800;
    this.truncated = false;
    this.frames = 0;
    this.near = 0;  // frames off screen said to be there (visitEl)
    this.blocked = [];
    this.rows = new WeakMap();
    this.tables = new WeakMap();  // table -> holds data (dataRow), asked once per read
    this.sole = new WeakMap();  // element -> is a tap target of its own (tapTarget), asked once per read
    this.groups = new Map();  // a radio group's question (groupName), asked once per read
    this.said = new Set();
    this.taken = new WeakSet();  // words a listed control is named by (nearbyName, aria-labelledby): not read again  // groups whose question or label a member already carries (grp)
    this.live = null;  // 'alert' or 'status' while inside a region the page announces
    this.described = describedEls(document);
    this.heard = typeof opts.listeners === 'function' ? listenerProbe(opts.listeners) : null;
    this.heardCount = 0;
    this.stood = new WeakSet();  // hidden checkboxes and radios that a listed element stands in for
    this.pinned = this.page ? [] : pinnedOnScreen(vb);
    this.owners = new Map();  // text node -> the element its words came from
    this.absorbed = [];  // boxes whose words a control says as its value (widgetText): not listed again as text
    this.stats ={ text_runs: 0, no_rect: 0, outside: 0, covered_text: 0, covered_controls: 0 };
  }

  /** The fixed elements drawn on screen (a footer bar, a chat button), found by asking what is at a grid of
   * points. A fixed element's place has nothing to do with its parent's: one whose parent lies off screen (a
   * form's Continue bar inside the form's long section) was skipped with that parent. Asked through shadow roots
   * (a component's full-screen dialog inside a section far down the page), and the outermost fixed layer is taken:
   * a dialog's own fixed header bar alone left the rest of the dialog unread. */
  function pinnedOnScreen(vb) {
    var found = [], memo = new WeakMap();  // element -> the outermost fixed layer at or above it (null: none)
    var ys = [6, 30, vb.h - 30, vb.h - 6];  // bars hug the edges: thin ones fall between the grid's rows
    for (var r = 0; r < 8; r++) ys.push(vb.h * (r + 0.5) / 8);
    for (var i = 0; i < 4; i++) {
      for (var j = 0; j < ys.length; j++) {
        var x = vb.x + vb.w * (i + 0.5) / 4, y = vb.y + ys[j], path = [], res = null;
        for (var n = deepHit(document, x, y); n && n.nodeType === 1 && n !== document.body; n = upOf(n)) {
          if (memo.has(n)) { res = memo.get(n); break; }
          path.push(n);
        }
        for (var k = path.length - 1; k >= 0; k--) {
          if (!res && getComputedStyle(path[k]).position === 'fixed') res = path[k];
          memo.set(path[k], res);
        }
        if (res && found.indexOf(res) < 0) found.push(res);
      }
    }
    return found;
  }

  function newRun() { return { parts: [], rects: [], owner: null, label: null, role: null, level: 0 }; }

  function textRect(tn, d) {
    var rg = d.doc.createRange();
    rg.selectNodeContents(tn);
    var rs = rg.getClientRects(), out = null;
    for (var i = 0; i < rs.length; i++) {
      if (rs[i].width <= 0 || rs[i].height <= 0) continue;
      var r = [rs[i].left + d.ox, rs[i].top + d.oy, rs[i].right + d.ox, rs[i].bottom + d.oy];
      out = out ? union(out, r) : r;
    }
    return out;
  }

  function addText(tn, C, d, clip, S) {
    var raw = tn.nodeValue;
    if (!raw || S.noText || (!S.label && C.taken.has(tn))) return;
    if (!/\S/.test(raw)) {
      var sink = S.label || (S.parts.length ? S.parts : null);
      if (sink) sink.push(' ');
      return;
    }
    var t = raw.replace(/\s+/g, ' ');
    if (S.label) { S.label.push(t); return; }
    if (!clip) return;
    var r = textRect(tn, d);
    var eff = inter(clip, C.lim);
    var vis = r && eff && inter(r, eff);
    if (!vis) { if (!r) C.stats.no_rect++; else C.stats.outside++; return; }
    if (!S.owner) S.owner = tn.parentElement || (tn.parentNode && tn.parentNode.host) || null;
    S.parts.push(t);
    S.rects.push(vis);
  }

  function flush(S, C, d, out) {
    if (S.label || !S.parts.length) return;
    var text = collapse(S.parts.join(''));
    var rects = S.rects, owner = S.owner;
    S.parts = []; S.rects = []; S.owner = null;
    if (!text || !rects.length) return;
    var b = rects.reduce(union);
    if (owner && inter(b, C.view)) {  // text under a modal backdrop is not what the user sees
      var cx = (b[0] + b[2]) / 2, cy = (b[1] + b[3]) / 2;
      var top = hitAt(owner, cx, cy, d);
      if (!related(top, owner) && top && hides(top, owner)) { C.stats.covered_text++; return; }
    }
    C.stats.text_runs++;
    C.chars += text.length;
    // The whole page (read_page) keeps a paragraph whole: cut there, a card lost its details mid-way.
    var lim = C.page ? PAGE_TEXT : MAX_TEXT;
    var node = { cls: 'web:text', b: round(b), text: clipText(text, lim) };
    if (text.length > lim) node.cut = text.length;
    if (S.role) { node.wrole = S.role; if (S.level) node.level = S.level; }
    else if (C.live) node.wrole = C.live;
    if (owner) C.owners.set(node, owner);
    out.push(node);
    C.count++;
  }

  function walkNodes(nodes, C, d, clip, S, out) {
    for (var k = 0; k < nodes.length; k++) {
      if (C.count >= C.max || Date.now() > C.deadline || (C.page && C.chars > PAGE_CHARS)) { C.truncated = true; return; }
      var n = nodes[k];
      if (n.nodeType === 3) addText(n, C, d, clip, S);
      else if (n.nodeType === 1) visit(n, C, d, clip, S, out);
    }
  }

  function isListContainer(el, tag) {
    return tag === 'ul' || tag === 'ol' || tag === 'menu' || tag === 'table' || !!LIST_ROLES[attr(el, 'role')];
  }

  function rowsOf(el, tag) {
    var rows = [];
    var kids = el.children;
    for (var i = 0; i < kids.length; i++) {
      var k = kids[i], kt = k.localName;
      if (kt === 'li' || kt === 'tr' || ROW_ROLES[attr(k, 'role')]) rows.push(k);
      else if (tag === 'table' && (kt === 'tbody' || kt === 'thead' || kt === 'tfoot')) {
        for (var j = 0; j < k.children.length; j++) if (k.children[j].localName === 'tr') rows.push(k.children[j]);
      }
    }
    return rows;
  }

  function scrollFlags(el, cs, flags) {
    var oy = cs.overflowY, ox = cs.overflowX;
    if ((oy === 'auto' || oy === 'scroll' || oy === 'overlay') && el.scrollHeight > el.clientHeight + 1) {
      if (el.scrollTop + el.clientHeight < el.scrollHeight - 1) flags.push('can_scroll_down');
      if (el.scrollTop > 0) flags.push('can_scroll_up');
    }
    if ((ox === 'auto' || ox === 'scroll' || ox === 'overlay') && el.scrollWidth > el.clientWidth + 1) {
      if (el.scrollLeft + el.clientWidth < el.scrollWidth - 1) flags.push('can_scroll_right');
      if (el.scrollLeft > 0) flags.push('can_scroll_left');
    }
  }

  // An element is clipped by the overflow of the ancestors it is laid out in, as the browser does it: an
  // absolutely positioned one only by those from its containing block (the nearest positioned ancestor) up,
  // a fixed one by the viewport. C.absClip is the clip at that containing block. A framework's popup lives
  // in a zero-size overflow:hidden host (UI5's #sap-ui-static, many portals) that clips nothing on screen.
  function visit(el, C, d, clip, S, out) {
    var outerAbs = C.absClip;
    try { visitEl(el, C, d, clip, S, out); } finally { C.absClip = outerAbs; }
  }

  function visitEl(el, C, d, clip, S, out) {
    if (!clip && !C.absClip) return;
    var tag = el.localName;
    if (SKIP[tag]) return;
    if (el.inert) return;  // the browser lets no one reach it: nothing to read or act on
    // A closed <details> shows its summary only: the rest keeps a layout box (content-visibility) but is not drawn.
    var par = el.parentElement;
    if (par && par.localName === 'details' && !par.open && tag !== 'summary') return;
    var cs = d.win.getComputedStyle(el);
    var disp = cs.display;
    if (disp === 'none') return;
    var pos = cs.position;
    var myClip = pos === 'fixed' ? C.fixedClip : pos === 'absolute' ? C.absClip : clip;
    if (!myClip) return;
    if (disp === 'contents') { walkNodes(childNodesOf(el), C, d, myClip, S, out); return; }
    // Drawn invisible. One thing is still listed: a checkbox or radio laid transparent over its own drawing that
    // nothing else stands in for (a custom switch whose drawn part lies outside what shows), where a tap lands on it.
    var unseen = parseFloat(cs.opacity) < 0.01;
    var rect = el.getBoundingClientRect();
    // A combobox input drawn with no size or no ink of its own is listed with its widget's box (widgetHost).
    // So is a range input drawn invisible (transparent, or 1 px tall) under the track a person drags (rangeTrack).
    var tiny = rect.width < 2 || rect.height < 2;
    var host = !(unseen || tiny) ? null : comboLike(el, tag) ? widgetHost(el) : rangeTrack(el, tag, cs);
    if (unseen && !host && !bareCheck(el, tag, C)) return;
    if (host) { rect = host.getBoundingClientRect(); unseen = false; }
    // A field drawn smaller than a dot is for screen readers only (a select a widget wraps and stands for): a person
    // sees and taps the widget, and the field read as a covered control of its own only got in the way. Not a file
    // input: it is drawn as its label ("Upload") and tapped through it, and the label's box is its box.
    else if (tiny && tag === 'input' && el.type === 'file' && sizedLabel(el)) { host = sizedLabel(el); rect = host.getBoundingClientRect(); }
    else if (tiny && (tag === 'select' || tag === 'textarea' ||
             (tag === 'input' && el.type !== 'checkbox' && el.type !== 'radio'))) return;
    var abs = [rect.left + d.ox, rect.top + d.oy, rect.right + d.ox, rect.bottom + d.oy];
    var sized = rect.width > 0 && rect.height > 0;
    var eff = inter(myClip, C.lim);
    var spill = false;  // its box is off screen, but what overflows it is on screen (a 100vh wrapper scrolled past)
    if (sized && eff && !inter(abs, eff) && cs.overflowX === 'visible' && cs.overflowY === 'visible' &&
        (el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1)) {
      spill = !!inter([abs[0], abs[1], abs[0] + Math.max(rect.width, el.scrollWidth), abs[1] + Math.max(rect.height, el.scrollHeight)], eff);
    }
    // The body and the root hold the page whatever their own box says: a body sized to the window (height:100%)
    // with the page overflowing it and its overflow set (a used value the viewport takes over) lay wholly above
    // the view once the page scrolled under the keyboard, and the whole page went unread.
    var root = tag === 'body' || tag === 'html';
    if (sized && !spill && !root && (!eff || !inter(abs, eff))) {  // outside what the user can see
      // A frame (a payment form, a map) above or below is said to be there: its content is read only once it shows,
      // and nothing else on the screen tells that the page holds one.
      if ((tag === 'iframe' || tag === 'frame') && !C.page && !S.label && C.near < 3 && cs.visibility === 'visible' &&
          rect.width >= 80 && rect.height >= 40 && abs[2] > C.view[0] && abs[0] < C.view[2] &&
          abs[1] < C.view[3] + 1.5 * C.vb.h && abs[3] > C.view[1] - 1.5 * C.vb.h) {
        var below = abs[1] >= C.view[3], fname = attr(el, 'title') || attr(el, 'aria-label') || attr(el, 'name');
        flush(S, C, d, out);
        var ey = below ? C.view[3] - 1 : C.view[1];
        out.push({ cls: 'web:text', b: round([Math.max(abs[0], C.view[0]), ey, Math.min(abs[2], C.view[2]), ey + 1]),
                   text: 'frame' + (fname ? ' "' + clipText(fname, 40) + '"' : '') + (below ? ' below' : ' above') });
        C.near++;
        C.count++;
        return;
      }
      // Its own transparent checkbox can still reach into view: a switch whose knob is clipped away while the
      // input spans the whole track.
      var reach = cs.overflowX === 'visible' && cs.overflowY === 'visible' ? ownCheck(el) : null;
      if (reach) {
        if (pos !== 'static' || cs.transform !== 'none') C.absClip = myClip;
        visit(reach, C, d, myClip, S, out);
      }
      // A fixed bar on screen inside it is read all the same (pinnedOnScreen).
      if (S.label || cs.transform !== 'none') return;
      for (var pi = 0; pi < C.pinned.length; pi++) {
        if (C.pinned[pi] === el || !composedContains(el, C.pinned[pi])) continue;
        flush(S, C, d, out);
        var Sp = newRun();
        visit(C.pinned[pi], C, d, C.view, Sp, out);
        flush(Sp, C, d, out);
      }
      return;
    }
    var shown = cs.visibility === 'visible';
    var childClip = myClip;
    if (tag !== 'html' && tag !== 'body' && (cs.overflowX !== 'visible' || cs.overflowY !== 'visible')) {
      childClip = inter(myClip, abs);
    }
    // This element is the containing block of absolutely positioned descendants: they take its clip.
    if (pos !== 'static' || cs.transform !== 'none') C.absClip = childClip;
    var vis = sized && eff ? inter(abs, eff) : null;
    // Clipped to a sliver (an autofill helper or a screen reader's copy kept in a 1 px box with clip:rect(0 0 0 0)):
    // nothing of it shows, though its own box has a size.
    // Only a page's own clip counts: the screen's edge cutting a field to a line is the person's scroll position.
    var onLim = vis && inter(abs, C.lim);
    if (vis && !host && onLim && rect.width >= 2 && rect.height >= 2 && (vis[2] - vis[0] < 2 || vis[3] - vis[1] < 2) &&
        onLim[2] - onLim[0] >= 4 && onLim[3] - onLim[1] >= 4) return;
    if (!host && (/^rect\(0(px)?,? 0(px)?,? 0(px)?,? 0(px)?\)$/.test(cs.clip) || cs.clipPath === 'inset(50%)')) return;
    var inLabel = !!S.label;
    if (unseen && !(shown && vis && probePoint(el, vis, d))) return;

    if (shown && vis && !C.readOnly) {
      // A date field drawn as sections is one field (its sections' own boxes are not three fields).
      var seg = !inLabel && attr(el, 'role') === 'group' ? segSections(el) : null;
      var info = seg ? { role: 'textbox', edit: true, seg: seg } : interactiveInfo(el, cs, tag, C);
      if (info) {
        if (host) info.host = host;
        if (!inLabel) flush(S, C, d, out);
        else S.label.push(' ');
        var node = buildInteractive(el, cs, info, tag, vis, childClip, C, d);
        if (node) { out.push(node); C.count++; return; }
      }
    }

    // A progress bar or meter reads as its value; one with no value yet is still loading. A div that only
    // claims the role without a value keeps its own words (a "Step 2 of 4" strip).
    var ownRole = attr(el, 'role');
    if (tag === 'progress' || tag === 'meter' || ownRole === 'progressbar' || ownRole === 'meter') {
      var amount = valueText(el, tag);
      if (amount || tag === 'progress' || tag === 'meter') {
        if (shown && vis && !inLabel) {
          flush(S, C, d, out);
          var what = attr(el, 'aria-label') || labelledBy(el) || labelsText(el);
          out.push({ cls: 'web:' + tag, wrole: 'progress', b: round(vis), text: clipText((what ? what + ': ' : '') + (amount || 'in progress')) });
          C.count++;
        }
        return;
      }
    }

    // A control's help or error text is said with the control (note=), as a label is: not again here.
    if ((C.described.has(el) || C.taken.has(el)) && !inLabel) {
      flush(S, C, d, out);
      var S5 = newRun();
      S5.noText = true;
      walkNodes(childNodesOf(el), C, d, childClip, S5, out);
      return;
    }

    // A block of words with an accessible name reads as that name (aria-label: what a screen reader says,
    // "October 29, 2026" for a day drawn as "29"); one shown as not available is marked so.
    if (shown && vis && !inLabel && disp !== 'inline' && !el.firstElementChild && /\S/.test(el.textContent || '')) {
      var named = attr(el, 'aria-label'), off = unavailable(el, cs);
      if (named || off) {
        flush(S, C, d, out);
        var S4 = newRun(), before = out.length;
        S4.parts.push(named || el.textContent); S4.rects.push(vis); S4.owner = el;
        flush(S4, C, d, out);
        if (off && out.length > before) out[out.length - 1].f = ['disabled'];
        return;
      }
    }

    if (tag === 'iframe' || tag === 'frame') {
      // A frame no one can see or reach (a captcha's invisible widget) is not read: its document does not know it
      // is hidden, and its controls were listed on every screen.
      // One that takes no touches (pointer-events:none: an embedded preview) is read, its controls as words: a
      // frame of another site is then not read (its controls would be listed by the host).
      if (!shown || !vis) return;
      var noTouch = cs.pointerEvents === 'none';
      var fdoc = null;
      try { fdoc = el.contentDocument; } catch (e) { /* cross-origin */ }
      if (noTouch && !fdoc) return;
      if (!inLabel) flush(S, C, d, out);
      var outerRead = C.readOnly;
      if (noTouch) C.readOnly = true;
      try { frameNode(el, C, d, abs, vis, myClip, out); } finally { C.readOnly = outerRead; }
      return;
    }
    if (tag === 'img') {
      var alt = attr(el, 'alt');
      if (vis && inLabel && alt) S.label.push(' ' + alt + ' ');
      var big = rect.width >= 48 && rect.height >= 48;
      if (vis && (inLabel || !alt ? big : rect.width >= 16 && rect.height >= 16)) {
        // A picture is a node of its own, also without words and also inside a link or button (a product card's
        // photo): it says nothing on screen, but it has a handle, so the host can ask for a picture of it for the
        // user (capture). Inside a label the alt text is already the label's.
        if (!inLabel) flush(S, C, d, out);
        var img = { cls: 'web:img', wrole: 'img', b: round(vis), i: idOf(el) };
        if (alt && !inLabel) img.desc = clipText(alt);
        else if (!inLabel) {  // no words of its own: its file name is the one hint the page gives of what it shows
          var file = (el.currentSrc || el.src || '').split('#')[0].split('?')[0].split('/').pop();
          if (file && file.indexOf('data:') !== 0 && file.length <= 80) img.file = file;
        }
        out.push(img);
        C.count++;
      }
      return;
    }
    if (tag === 'svg' || tag === 'math') {
      var label = attr(el, 'aria-label');
      if (!label) { var tt = el.querySelector && el.querySelector('title'); label = tt ? collapse(tt.textContent || '') : ''; }
      if (label && inLabel) S.label.push(' ' + label + ' ');
      return;
    }
    if (tag === 'canvas' || tag === 'video') {
      if (vis && !inLabel && rect.width >= 40 && rect.height >= 40) {
        flush(S, C, d, out);
        out.push({ cls: 'web:' + tag, wrole: tag, b: round(vis), desc: attr(el, 'aria-label'), f: ['opaque'] });
        C.count++;
      }
      return;
    }
    if (tag === 'br') { if (inLabel) S.label.push(' '); else if (S.parts.length) S.parts.push(' '); return; }

    var block = disp !== 'inline';
    var role = attr(el, 'role');

    if (tag === 'label' && !inLabel && el.control && !attr(el.control, 'aria-label') &&
        (!attr(el.control, 'aria-labelledby') || labelledByIn(el.control, el))) {
      // The control carries this label as its name; the words would only repeat it.
      flush(S, C, d, out);
      var S3 = newRun();
      S3.noText = true;
      walkNodes(childNodesOf(el), C, d, childClip, S3, out);
      return;
    }

    if (tag === 'time') {  // "Tomorrow" or "Thu" with the exact date the page means beside it
      var when = attr(el, 'datetime'), said = collapse(el.textContent || '');
      if (when && said && said.indexOf(when) < 0) {
        walkNodes(childNodesOf(el), C, d, childClip, S, out);
        var sink = S.label || (S.parts.length ? S.parts : null);
        if (sink) sink.push(' (' + when + ')');
        return;
      }
    }

    if (inLabel) {  // inside an interactive element: its words belong to its label
      if (block) S.label.push(' ');
      walkNodes(childNodesOf(el), C, d, childClip, S, out);
      if (block) S.label.push(' ');
      return;
    }

    if (!block && !HEADING[tag]) {  // inline text keeps flowing into the surrounding run
      walkNodes(childNodesOf(el), C, d, childClip, S, out);
      return;
    }

    flush(S, C, d, out);
    var S2 = newRun();
    var level = HEADING[tag] || (role === 'heading' ? Number(attr(el, 'aria-level')) || 2 : 0);
    if (level) { S2.role = 'heading'; S2.level = level; }
    var rows = null;
    if (isListContainer(el, tag)) {
      rows = rowsOf(el, tag);
      for (var i = 0; i < rows.length; i++) C.rows.set(rows[i], i);
    }
    // What the page announces (role=alert or status, an assertive live region): its words, however deep,
    // are marked so, like a heading's.
    var outerLive = C.live;
    if (role === 'alert' || attr(el, 'aria-live') === 'assertive') C.live = 'alert';
    else if (role === 'status' && !C.live) C.live = 'status';
    var kids = [];
    if ((tag === 'tr' || role === 'row') && !level && dataRow(el, C)) walkRow(el, C, d, childClip, kids, vis || abs);
    else walkNodes(childNodesOf(el), C, d, childClip, S2, kids);
    flush(S2, C, d, kids);
    C.live = outerLive;

    var flags = [], props = null;
    if (attr(el, 'aria-busy') === 'true') flags.push('loading');  // a mark to read, never something to wait on
    var row = C.rows.get(el);
    if (row !== undefined) { props = props || {}; props.li = row; }
    if (rows) { flags.push('list'); props = props || {}; props.items = rows.length; }
    if (el !== d.doc.body && el !== d.doc.documentElement) scrollFlags(el, cs, flags);
    var dialog = tag === 'dialog' || role === 'dialog' || role === 'alertdialog';
    if (dialog) { props = props || {}; props.wrole = 'dialog'; var nm = attr(el, 'aria-label') || labelledBy(el); if (nm) props.desc = clipText(nm); flags.push('modal'); }
    if (flags.length || props || kids.length >= 2) {
      var g = { cls: 'web:' + tag, b: round(vis || abs), c: kids };
      if (props) for (var key in props) g[key] = props[key];
      if (flags.length) g.f = flags;
      for (var fi = 0; fi < flags.length; fi++) {
        if (flags[fi].indexOf('can_scroll_') === 0) { g.i = idOf(el); break; }  // a scroll area is acted on
      }
      out.push(g);
      C.count++;
    } else {
      for (var m = 0; m < kids.length; m++) out.push(kids[m]);
    }
  }

  /** A table row as one line, its cells in order between " | " (an empty cell keeps its place, so a price is
   * read under its column as the header row says it), then the controls in it. Cell by cell, every cell's words
   * stood on a line of their own and the row could be told only by counting. */
  function walkRow(el, C, d, clip, kids, box) {
    var cells = [], keep = [], said = false, before = C.count;
    var ch = childNodesOf(el);
    for (var i = 0; i < ch.length; i++) {
      var ck = [], Sc = newRun(), words = [];
      if (ch[i].nodeType === 3) {  // words straight in the row (a div row's "Total" before its price's cell)
        if (!/\S/.test(ch[i].nodeValue)) continue;
        addText(ch[i], C, d, clip, Sc);
      } else if (ch[i].nodeType === 1) visit(ch[i], C, d, clip, Sc, ck);
      else continue;
      flush(Sc, C, d, ck);
      cellParts(ck, words, keep, C);
      var w = words.join(' ');
      if (w) said = true;
      cells.push(w);
    }
    while (cells.length && !cells[cells.length - 1]) cells.pop();
    C.count = before + keep.length;  // the cells' words are one node now, not one each
    if (said) {
      var line = cells.join(' | '), lim = C.page ? PAGE_TEXT : MAX_TEXT;
      var node = { cls: 'web:text', b: round(box), text: clipText(line, lim) };
      if (line.length > lim) node.cut = line.length;
      kids.push(node);
      C.count++;
    }
    for (var k = 0; k < keep.length; k++) kids.push(keep[k]);
  }

  function cellParts(nodes, words, keep, C) {
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      if (n.i !== undefined || n.cls === 'web:frame') keep.push(n);
      else if (n.c) cellParts(n.c, words, keep, C);
      else if (n.text && !absorbedText(n, C)) words.push(n.text);
    }
  }

  /** Is text node `n` words a control already says as its value (C.absorbed)? */
  function absorbedText(n, C) {
    var own = C.owners.get(n);
    for (var k = 0; own && k < C.absorbed.length; k++) if (C.absorbed[k].contains(own)) return true;
    return false;
  }

  /** Is `tr` (or a role=row) a row of data, to be read as one line of cells? A table used for layout (an HTML email,
   * an old site, a receipt laid out with nested tables) is not: its cells hold whole sections, headings and alerts,
   * and read as one clipped line they were lost. Data: an ARIA table or grid, or a table with header cells or a
   * caption, whose row's cells are short and hold no table, heading or list of their own. */
  function dataRow(el, C) {
    var tb = el.closest('table,[role=table],[role=grid],[role=treegrid]');
    if (!tb) return attr(el, 'role') === 'row';
    var known = C.tables.get(tb);
    if (known === undefined) {
      var tr = attr(tb, 'role');
      known = tr === 'presentation' || tr === 'none' ? false : tr ? true :
        !!(tb.tHead || tb.caption || (tb.rows && tb.rows.length && tb.rows[0].querySelector(':scope > th')) ||
           tb.querySelector(':scope > tbody > tr > th, :scope > tr > th'));
      C.tables.set(tb, known);
    }
    if (!known) return false;
    for (var c = el.firstElementChild; c; c = c.nextElementSibling) {
      if (c.querySelector('table,h1,h2,h3,h4,h5,h6,ul,ol,p,[role=heading],[role=alert]')) return false;
      if ((c.textContent || '').length > 400) return false;
    }
    return true;
  }

  function frameNode(el, C, d, abs, vis, clip, out) {
    var doc = null;
    try { doc = el.contentDocument; } catch (e) { /* cross-origin */ }
    C.frames++;
    var title = attr(el, 'title') || attr(el, 'name');
    if (doc && doc.documentElement && doc.defaultView) {
      var d2 = { win: doc.defaultView, doc: doc, ox: abs[0] + el.clientLeft, oy: abs[1] + el.clientTop };
      var S2 = newRun(), kids = [];
      C.absClip = inter(clip, abs);  // nothing in the frame is drawn outside it (visit restores the outer one)
      walkNodes([doc.body || doc.documentElement], C, d2, C.absClip, S2, kids);
      flush(S2, C, d2, kids);
      if (kids.length) {
        var n = { cls: 'web:frame', wrole: 'frame', b: round(vis || abs), c: kids };
        if (title) n.desc = title;
        out.push(n);
        C.count++;
      }
      return;
    }
    var src = el.getAttribute('src') || '';
    var host = '', href = '';
    try { var u = new URL(src, d.doc.baseURI); host = u.host; href = u.href; } catch (e) { /* data: and about: have no host */ }
    C.blocked.push(host || (src.split(':')[0] + ':'));
    if (vis) {
      // Its handle, URL and the origin of its content box (top-window CSS px): a host that can run the script
      // inside the frame (Chrome over DevTools) hangs the frame's own nodes here, placed by `fo`.
      out.push({ cls: 'web:frame', wrole: 'frame', b: round(vis), desc: title || host || 'frame', f: ['blocked_frame'],
                 i: idOf(el), src: href, fo: [Math.round(abs[0] + el.clientLeft), Math.round(abs[1] + el.clientTop)] });
      C.count++;
    }
  }

  /** Where a frame element's content box is now, in top-window CSS px (a frame's own coordinates are offset by it). */
  function frameOrigin(el) {
    var r = absRect(el, docCtx(el));
    return { ok: true, fo: [Math.round(r[0] + el.clientLeft), Math.round(r[1] + el.clientTop)] };
  }

  function buildInteractive(el, cs, info, tag, vis, childClip, C, d) {
    var ctl = info.control || el;  // a label or a drawn form standing in for a hidden checkbox
    if (info.control) C.stood.add(info.control);
    var type = tag === 'input' ? String(el.type || 'text').toLowerCase() : '';
    var onScreen = !!inter(vis, C.view);
    var covered = false;
    if (onScreen) {
      var probed = info.host || el;
      covered = !probePoint(probed, vis, d) &&
        inTheWay(hitAt(probed, (vis[0] + vis[2]) / 2, (vis[1] + vis[3]) / 2, d), [vis[0] - d.ox, vis[1] - d.oy, vis[2] - d.ox, vis[3] - d.oy]);
      if (covered) C.stats.covered_controls++;
    }
    var node = { cls: 'web:' + tag, wrole: info.role, b: round(vis), i: idOf(ctl) };
    var id = stableId(ctl.id) || stableId(attr(ctl, 'data-testid') || attr(ctl, 'data-test') || attr(ctl, 'data-test-id') || attr(ctl, 'data-qa') || attr(ctl, 'data-cy'));
    if (id) node.id = id;
    var nm = attr(ctl, 'name');
    if (nm && (tag === 'input' || tag === 'select' || tag === 'textarea' || info.control)) node.name = clipText(nm, 40);
    if (info.type && info.type !== 'text') node.type = info.type;

    var flags = ['click'];
    var kids = [];
    var text = '';
    var segIn = info.seg || (tag === 'input' && info.edit ? segInput(ctl) : null);
    if (segIn) {  // its sections' letters are a placeholder, not a value
      text = segText(segIn);
      node.hint = segFormat(segIn);
    } else if (info.edit && !info.rich && ctl.value !== undefined) {
      text = info.password ? (ctl.value ? '[redacted]' : '') : collapse(ctl.value);
    } else if (info.select) {
      var chosen = [], choices = [];
      for (var i = 0; i < el.options.length; i++) {
        var o = el.options[i], ot = collapse(o.text || o.label || '');
        if (choices.length < 40) choices.push(ot);
        if (o.selected) chosen.push(ot);
      }
      text = chosen.join(', ');
      node.choices = choices;
      if (el.options.length > choices.length) node.nchoices = el.options.length;  // the rest are chosen by name
      if (el.multiple) node.multi = true;
      flags = ['select'];
    } else if (tag === 'input' && BUTTON_INPUTS[type]) {
      text = collapse(el.value || '');
    } else if (info.role === 'file') {  // what it holds: the picker's answer shows nowhere else
      var names = [];
      for (var fi2 = 0; el.files && fi2 < el.files.length && fi2 < 5; fi2++) names.push(el.files[fi2].name);
      text = names.length ? 'chosen: ' + names.join(', ') + (el.files.length > 5 ? ' …' : '') : 'no file chosen';
    } else if (info.rich) {
      var Sr = { label: [], parts: [], rects: [], owner: null };
      walkNodes(childNodesOf(el), C, d, childClip, Sr, kids);
      text = collapse(Sr.label.join(''));
      kids = [];
    } else {
      var S = { label: [], parts: [], rects: [], owner: null };
      walkNodes(childNodesOf(el), C, d, childClip, S, kids);
      text = collapse(S.label.join(''));
      if (!text && shadowOf(el)) text = collapse(shadowOf(el).textContent || '');
    }
    var shownBy = !text && info.edit && comboLike(ctl, tag) ? widgetText(ctl) : null;
    if (shownBy) {  // its value (or placeholder) is drawn beside it: said here, and not again as loose words
      if (!shownBy.placeholder) text = shownBy.text;
      else if (!attr(ctl, 'placeholder')) node.hint = clipText(shownBy.text);
      C.absorbed.push(shownBy.box);
    }
    if (text) { node.text = clipText(text, C.page ? PAGE_TEXT : MAX_TEXT); C.chars += node.text.length; }
    var name = nameOf(ctl, ctl.localName, type) || (info.control ? collapse(el.textContent || '') : '');
    if (!name && (info.edit || info.select || ((info.check || ROLE_CHECK[info.role]) && !node.text))) name = nearbyName(ctl, info, shownBy && shownBy.box, C);
    if (!name && !node.text && (info.check || ROLE_CHECK[info.role]) && ctl.localName === 'input') {
      // A swatch: a colour or size drawn as a picture, named only by its label's tooltip or its own value.
      for (var li2 = 0; !name && ctl.labels && li2 < ctl.labels.length; li2++) name = attr(ctl.labels[li2], 'aria-label') || attr(ctl.labels[li2], 'title');
      var val = String(ctl.value || '');
      if (!name && val && val !== 'on' && val.length <= 40 && !/^\d{5,}$/.test(val) && !/[0-9a-f]{8}-/i.test(val)) name = collapse(val.replace(/[-_]+/g, ' '));
    }
    if (attr(ctl, 'aria-labelledby') && !attr(ctl, 'aria-label')) {  // the words it is named by are not listed again
      attr(ctl, 'aria-labelledby').split(' ').forEach(function (r) { var ln = r && ctl.getRootNode().getElementById && ctl.getRootNode().getElementById(r); if (ln && !ln.contains(ctl)) C.taken.add(ln); });
    }
    // The question a group of options answers (told apart by it where options repeat), or the label of the grid or
    // list a control sits in (a calendar's "March 1958" over days drawn as bare numbers, the day over time slots):
    // carried by every member as `grp`, and the group's first listed member is marked `gfirst` (Screen says it there).
    var grp = (info.check || ROLE_CHECK[info.role]) && ctl.localName === 'input' ? groupName(ctl, C) : '';
    var gbox = grp ? 'q|' + grp : '';
    if (!grp && !info.edit && !info.select) {
      var lg = labelledGroup(el);
      if (lg && (name || node.text || '').toLowerCase().indexOf(lg.name.toLowerCase()) < 0) { grp = lg.name; gbox = idOf(lg.box); }
    }
    if (grp) {
      node.grp = clipText(grp, 80);  // on every member: Screen says it where labels repeat ("Yes" under two questions)
      if (!C.said.has(gbox)) {
        C.said.add(gbox);
        node.gfirst = true;  // and on the first one always (a calendar's month over its bare day numbers)
        var gn = (info.check || ROLE_CHECK[info.role]) ? groupNote(ctl, C) : '';
        if (gn) node.gnote = gn;  // the group's error ("Please select a gender."), told once with its question
      }
    }
    if (name && name.toLowerCase() !== String(node.text || '').toLowerCase()) {  // tooltips often just repeat the text
      if (info.control && !info.form && !node.text) node.text = clipText(name); else node.desc = clipText(name);
    }
    var ph = attr(ctl, 'placeholder');
    if (ph && !segIn) node.hint = clipText(ph);
    else if (tag === 'input' && DATELIKE[type]) node.hint = dateHint(ctl, type);  // it shows no text of its own to go by
    if (tag === 'a' || tag === 'area') {
      try {
        var u = new URL(el.href, d.doc.baseURI);
        var shown = (u.origin !== d.win.location.origin ? u.origin : '') + u.pathname + u.search;
        node.href = shown.length > 100 ? shown.slice(0, 100) + '…' : shown;
        if (u.protocol === 'javascript:') node.href = 'javascript:';
      } catch (e) { /* unparsable href */ }
    }
    var icon = (tag === 'input' ? '' : iconOf(el));
    if ((tag === 'a' || tag === 'area') && !node.text && !node.desc) {
      // An icon-only link to a file (a boarding pass, a receipt): named by the file it gives.
      var dl = el.getAttribute('download'), file = '';
      try { file = decodeURIComponent(new URL(el.href, d.doc.baseURI).pathname.split('/').pop()); } catch (e) { /* unparsable */ }
      var fname = collapse(dl || '') || (/\.[a-z0-9]{2,5}$/i.test(file) ? file : '');
      if (fname) node.desc = clipText(fname, 60);
    }
    if ((tag === 'a' || tag === 'area') && el.hasAttribute('download')) node.state = 'download';  // with words too
    if (!icon && !node.text && !node.desc && tag !== 'input') icon = ownHint(el, tag);  // a page's own word for it, the last hint
    if (icon) node.icon = icon;

    // Offered for typing only what typing reaches (fieldFor): a stepper's number drawn in a div named a spinbutton
    // or textbox takes no text; it is set by its buttons or arrow keys.
    if (info.edit && (info.seg || tag === 'input' || tag === 'textarea' || ctl.isContentEditable ||
                      ctl.localName === 'input' || ctl.localName === 'textarea')) flags.push('edit');
    if (info.password) flags.push('password');
    if (info.check || ROLE_CHECK[info.role]) {
      flags.push('checkable');
      if (ctl.checked === true || attr(ctl, 'aria-checked') === 'true') flags.push('checked');
    }
    if (attr(ctl, 'aria-selected') === 'true' || (tag === 'option' && el.selected) || chosenMark(el)) flags.push('selected');
    // Shown as not available: disabled, a no-entry cursor or a "disabled" class (a past day), on it or on the grid
    // cell it is drawn in.
    var cellP = el.parentElement && (/^(td|th)$/.test(el.parentElement.localName) || attr(el.parentElement, 'role') === 'gridcell') ? el.parentElement : null;
    if (isDisabled(ctl) || (ctl === el && !info.edit && unavailable(el, cs)) || (cellP && attr(cellP, 'aria-disabled') === 'true')) flags.push('disabled');
    if (tag === 'input' && info.edit && ctl.list && ctl.list.options) {  // a <datalist>: what the field suggests
      var sug = [];
      for (var si = 0; si < ctl.list.options.length && sug.length < 12; si++) {
        var so = collapse(ctl.list.options[si].value || ctl.list.options[si].label || '');
        if (so) sug.push(so);
      }
      if (sug.length) node.choices = sug;
    }
    if (isFocused(ctl)) flags.push('focused');
    if (ctl.required || attr(ctl, 'aria-required') === 'true') flags.push('required');
    if (ctl.readOnly || attr(ctl, 'aria-readonly') === 'true') flags.push('readonly');
    var invalid = attr(ctl, 'aria-invalid') === 'true';
    try { invalid = invalid || ctl.matches(':user-invalid'); } catch (e) { /* old engine */ }
    if (invalid) flags.push('invalid');
    var note = noteOf(ctl, invalid);
    if (note && note !== node.desc && note !== node.hint) node.note = clipText(note);
    if (node.gnote) { if (!node.note) node.note = node.gnote; else if (node.note.indexOf(node.gnote) < 0) node.note = clipText(node.gnote + ' · ' + node.note); delete node.gnote; }
    if (attr(ctl, 'aria-busy') === 'true') flags.push('loading');
    if (covered) flags.push('covered');
    if (!onScreen) flags.push('offscreen');
    scrollFlags(el, cs, flags);
    var states = [];
    if (!node.text && (info.role === 'slider' || info.role === 'spinbutton')) {  // a div slider: its value in words
      var amount = valueText(ctl, tag);
      if (amount) states.push(amount);
    }
    // A slider, or a spinbutton that takes no text (a stepper's number in a div): set by value (set_value), its range
    // said so the value means something.
    if (info.role === 'slider' || (info.role === 'spinbutton' && flags.indexOf('edit') < 0)) {
      var sl = sliderOf(ctl);
      if (sl) {
        flags.push('adjust');
        if (sl.min != null && sl.max != null) node.range = [sl.min, sl.max, sl.kind === 'range' ? sl.step : 1];
      }
    }
    var ex = attr(ctl, 'aria-expanded');
    if (!ex) {  // a <details> summary (or a control inside one) says it by the details' own open state
      var sm = ctl.localName === 'summary' ? ctl : ctl.closest ? ctl.closest('summary') : null;
      if (sm && sm.parentElement && sm.parentElement.localName === 'details') ex = sm.parentElement.open ? 'true' : 'false';
    }
    if (ex) states.push(ex === 'true' ? 'expanded' : 'collapsed');
    if (attr(ctl, 'aria-pressed') === 'true') states.push('pressed');
    var cur = attr(ctl, 'aria-current');
    if (cur && cur !== 'false') states.push('current');
    var pop = attr(ctl, 'aria-haspopup');
    if (pop && pop !== 'false') states.push('opens ' + (pop === 'true' ? 'menu' : pop));
    if (node.state === 'download') states.push('download');
    // A choice shown sold out though it still takes a tap: its words struck through, or said so in its name.
    if (flags.indexOf('disabled') < 0 && (info.check || info.role === 'button' || info.role === 'option' || info.role === 'radio') &&
        (/\b(sold[ -]?out|out of stock|unavailable|not available)\b/i.test([node.text, node.desc, attr(el, 'title')].join(' ')) || struck(el))) states.push('unavailable');
    if (states.length) node.state = states.join(', ');
    var row = C.rows.get(el);
    if (row !== undefined) node.li = row;
    node.f = flags;
    if (kids.length) node.c = kids;
    return node;
  }

  /** `nodes` without the text whose words a control already says as its value (C.absorbed). */
  function unabsorbed(nodes, C) {
    var kept = [];
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i], own = C.owners.get(n), gone = false;
      for (var k = 0; own && k < C.absorbed.length && !gone; k++) gone = C.absorbed[k].contains(own);
      if (gone) continue;
      if (n.c && n.cls !== 'web:frame') n.c = unabsorbed(n.c, C);
      kept.push(n);
    }
    return kept;
  }

  function dump(opts) {
    try {
      opts = opts || {};
      prune();
      var t0 = Date.now();
      var C = new Ctx(opts);
      var out = [];
      var body = document.body;
      if (body) {
        var d0 = { win: top, doc: document, ox: 0, oy: 0 };
        var S = newRun();
        walkNodes([body], C, d0, [-BIG, -BIG, BIG, BIG], S, out);
        flush(S, C, d0, out);
        if (C.absorbed.length) out = unabsorbed(out, C);
      }
      var se = document.scrollingElement || document.documentElement;
      var vb = C.vb;
      return {
        epoch: EPOCH, url: location.href, title: document.title, ready: document.readyState,
        vv: { x: vb.x, y: vb.y, w: vb.w, h: vb.h, scale: vb.scale }, dpr: top.devicePixelRatio,
        scroll: { x: se.scrollLeft, y: se.scrollTop, w: se.scrollWidth, h: se.scrollHeight },
        nodes: out, count: C.count, truncated: C.truncated, closed: closedHosts(document),
        frames: { n: C.frames, blocked: C.blocked }, stats: C.stats, heard: C.heardCount,
        pane: (function () { try { return paneState(); } catch (e) { return null; } })(), ms: Date.now() - t0
      };
    } catch (e) {
      return { error: 'js: ' + (e && e.message || e), stack: String(e && e.stack || '').slice(0, 400) };
    }
  }

  function pageText(limit) {
    try {
      return { epoch: EPOCH, url: location.href, title: document.title,
               text: clipText(document.body ? document.body.innerText : '', limit || 20000) };
    } catch (e) {
      return { error: 'js: ' + (e && e.message || e) };
    }
  }

  // ---- acting ----------------------------------------------------------------------------

  var rec = null;

  function stopRecording() {
    if (!rec) return null;
    clearTimeout(rec.timer);
    rec.types.forEach(function (t) { rec.doc.removeEventListener(t, rec.fn, true); });
    var seen = rec.seen;
    if (rec.at) seen.at = rec.at;
    rec = null;
    return seen;
  }

  // `types`: the trusted events that count as the input having reached the page (a touch's, or a key's).
  // `within`: only events at that element count (keys typed into a field, not where the page moved them).
  function startRecording(doc, types, within) {
    stopRecording();
    types = types || RECORDED;
    var seen = {};
    var fn = function (e) {
      if (!e.isTrusted) return;
      if (within && !composedContains(within, e.composedPath ? e.composedPath()[0] : e.target)) return;
      seen[e.type] = true;
      // When the page got the touch, on the device's clock (ms since 1970): the host tells by it which
      // requests the page sent in answer.
      if (rec && !rec.at) rec.at = performance.timeOrigin + e.timeStamp;
    };
    types.forEach(function (t) { doc.addEventListener(t, fn, true); });
    rec = { doc: doc, fn: fn, types: types, seen: seen, at: 0, timer: setTimeout(stopRecording, 4000) };
  }

  /** The element whose box a person would tap: a hidden checkbox is tapped through its label. */
  function geom(el) {
    var r = el.getBoundingClientRect();
    if (el.labels && el.labels.length && controlHidden(el)) {
      for (var i = 0; i < el.labels.length; i++) {
        var lr = el.labels[i].getBoundingClientRect();
        if (lr.width >= 2 && lr.height >= 2) return el.labels[i];
      }
    }
    // No label, and no size of its own: the styled element drawn around it is what is tapped (ownCheck).
    if ((r.width < 2 || r.height < 2) && drawnBy(el)) return el.parentElement;
    // A text input with no size of its own inside a drawn control (a custom select or combobox keeps a zero-width
    // input in the box a person taps): the nearest box around it that has a size, not more than a control's.
    if ((r.width < 2 || r.height < 2) && el.localName === 'input') {
      var wh = comboLike(el, 'input') ? widgetHost(el) : null;  // the box the dump listed it with (visitEl)
      if (wh) return wh;
      var win = el.ownerDocument.defaultView;
      for (var p = el.parentElement, k = 0; p && k < 6; p = p.parentElement, k++) {
        var pr = p.getBoundingClientRect();
        if (pr.width * pr.height > HEARD_AREA * win.innerWidth * win.innerHeight) break;
        if (pr.width >= 8 && pr.height >= 8) return p;
      }
    }
    return el;
  }

  // Brings `g` into the middle of what shows: scrollIntoView centres it in the layout viewport, which the keyboard
  // may cover (the visual viewport is then smaller): the rest is scrolled by hand.
  function centre(g) {
    try { g.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); } catch (e) { g.scrollIntoView(true); }
    var vb = viewBox(), r = absRect(g, docCtx(g)), cy = (r[1] + r[3]) / 2;
    if (cy < vb.y || cy > vb.y + vb.h) {
      // 'instant' also here: a page's smooth scroll-behavior would still be moving it when the point is measured.
      var s = scrollerOf(g, 'y'), by = cy - (vb.y + vb.h / 2);
      if (s) { if (s === docScroller(s.ownerDocument)) s.ownerDocument.defaultView.scrollBy({ top: by, behavior: 'instant' }); else s.scrollBy({ top: by, behavior: 'instant' }); }
    }
  }

  /** Right before the touch: is the point prepare chose (`a.x`, `a.y`, top CSS px) still on the element, the view
   * where it was? Else it is measured once more (the page moved after a scroll: an animation, a late layout), and
   * refused when nothing of it can be tapped now, so a tap never lands on something else. */
  function aim(el, a) {
    var g = geom(el), d = docCtx(g), vb = viewBox();
    var same = a.vv && Math.abs(vb.x - a.vv.x) < 1 && Math.abs(vb.y - a.vv.y) < 1, r = absRect(g, d);
    var inside = a.x != null && a.x >= r[0] && a.x <= r[2] && a.y >= r[1] && a.y <= r[3];
    if (same && inside && ownHit(hitAt(g, a.x, a.y, d), g)) {
      return { ok: true, x: a.x, y: a.y, vv: a.vv };
    }
    var p = prepare(el);
    if (p.ok) p.moved = true;
    else p.error = 'it moved before the tap, and now: ' + p.error;
    return p;
  }

  function prepare(el) {
    if (isDisabled(el)) return { ok: false, error: 'disabled' };
    var g = geom(el), d = docCtx(g), scrolled = false;
    var vb = viewBox(), view = [vb.x, vb.y, vb.x + vb.w, vb.y + vb.h];
    var r = absRect(g, d);
    if (r[2] - r[0] < 1 || r[3] - r[1] < 1) return { ok: false, error: 'element has no size on the page (hidden)' };
    var cx = (r[0] + r[2]) / 2, cy = (r[1] + r[3]) / 2;
    if (cx < view[0] || cx > view[2] || cy < view[1] || cy > view[3]) {
      centre(g);
      scrolled = true;
      d = docCtx(g);
      r = absRect(g, d);
      vb = viewBox();
      view = [vb.x, vb.y, vb.x + vb.w, vb.y + vb.h];
    }
    var vis = inter(r, view);
    if (!vis) return { ok: false, error: 'not visible even after scrolling it into view' };
    var pt = probePoint(g, vis, d);
    if (!pt && !scrolled && (r[0] < view[0] || r[1] < view[1] || r[2] > view[2] || r[3] > view[3] ||
                             pinnedBar(hitAt(g, (vis[0] + vis[2]) / 2, (vis[1] + vis[3]) / 2, d)))) {
      // Partly past the screen's edge, under a pinned bar or the keyboard there: brought whole into view first.
      centre(g);
      scrolled = true;
      d = docCtx(g); r = absRect(g, d); vb = viewBox(); view = [vb.x, vb.y, vb.x + vb.w, vb.y + vb.h];
      vis = inter(r, view);
      if (!vis) return { ok: false, error: 'not visible even after scrolling it into view' };
      pt = probePoint(g, vis, d);
    }
    if (!pt) {
      var h = hitAt(g, (vis[0] + vis[2]) / 2, (vis[1] + vis[3]) / 2, d);
      return { ok: false, covered: true, error: 'covered by ' + describeEl(h) };
    }
    startRecording(d.doc);
    var picking = el.closest && !!el.closest(OPTION_LIKE + ',[role=menu],ul,ol');  // a suggestion of a list
    var tf = picking && suggestionsOf(editableNow()) ? editableNow() : null;
    if (tf && (tf === el || composedContains(el, tf) || composedContains(tf, el))) tf = null;
    tapField = tf ? { ref: new WeakRef(tf), at: Date.now() } : null;
    var link = el.closest ? el.closest('a[href], area[href]') : null, target = link ? attr(link, 'target').toLowerCase() : '';
    var t = el.localName === 'input' ? String(el.type || '').toLowerCase() : '';
    return { ok: true, x: pt[0], y: pt[1], scrolled: scrolled, vv: { x: vb.x, y: vb.y, w: vb.w, h: vb.h },
             // what the tap is about to open: another tab (a link with a target), the system's file picker
             blank: !!target && target !== '_self' && target !== '_parent' && target !== '_top', file: t === 'file' };
  }

  // The autocomplete field that had the focus when a tap on one of its suggestions was prepared (prepare), for the
  // settle after that tap to say what it holds: weakly held, dropped when the tap never reached the page
  // (delivered) and ignored once older than a tap's settle (an in-app WebView never settles).
  var tapField = null;
  var TAP_FIELD_MS = 10000;

  function tapFieldNow() {
    var f = tapField && Date.now() - tapField.at < TAP_FIELD_MS ? tapField.ref.deref() : null;
    return f && f.isConnected ? f : null;
  }

  function delivered() {
    var seen = stopRecording();
    var at = seen && seen.at || 0;
    if (seen) delete seen.at;
    var keys = seen ? Object.keys(seen) : [];
    if (!keys.length) tapField = null;  // no tap reached the page: no suggestion was picked
    var r = { ok: true, delivered: keys.length > 0, click: !!(seen && seen.click), seen: keys, at: at,
              hidden: !!document.hidden };  // another tab or app came over the page
    return r;
  }

  function fire(win, el, type, x, y, buttons) {
    var Ev = type.indexOf('pointer') === 0 && win.PointerEvent ? win.PointerEvent : win.MouseEvent;
    el.dispatchEvent(new Ev(type, { bubbles: true, cancelable: true, composed: true, view: win, clientX: x, clientY: y,
                                    button: 0, buttons: buttons, pointerType: 'mouse', isPrimary: true }));
  }

  function jsClick(el) {
    if (isDisabled(el)) return { ok: false, error: 'disabled' };
    var win = el.ownerDocument.defaultView, tag = el.localName;
    try { el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); } catch (e) { /* detached */ }
    var r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (!NATIVE_CLICK[tag]) {  // custom controls often listen for pointer/mouse down, not click
      fire(win, el, 'pointerdown', x, y, 1); fire(win, el, 'mousedown', x, y, 1);
      fire(win, el, 'pointerup', x, y, 0); fire(win, el, 'mouseup', x, y, 0);
    }
    try { if (typeof el.focus === 'function') el.focus({ preventScroll: true }); } catch (e) { /* not focusable */ }
    if (typeof el.click === 'function') el.click(); else fire(win, el, 'click', x, y, 0);
    return { ok: true, via: 'web_js_click' };
  }

  function setValue(el, text) {
    var win = el.ownerDocument.defaultView;
    if (el.isContentEditable && el.localName !== 'input' && el.localName !== 'textarea') {
      el.focus();
      var sel = win.getSelection(), range = el.ownerDocument.createRange();
      range.selectNodeContents(el);
      sel.removeAllRanges(); sel.addRange(range);
      var done = false;
      try { done = el.ownerDocument.execCommand('insertText', false, text); } catch (e) { /* disabled */ }
      if (!done) {
        el.textContent = text;
        el.dispatchEvent(new win.InputEvent('input', { bubbles: true, composed: true, inputType: 'insertText', data: text }));
      }
      return collapse(el.textContent || '');
    }
    // The prototype's setter, not the instance's: frameworks (React) shadow `value` on the node
    // to track it, and only a write that bypasses the tracker is seen as a change.
    var proto = Object.getPrototypeOf(el), desc = null;
    while (proto && !desc) { desc = Object.getOwnPropertyDescriptor(proto, 'value'); proto = Object.getPrototypeOf(proto); }
    el.focus();
    if (desc && desc.set) desc.set.call(el, text); else el.value = text;
    el.dispatchEvent(new win.InputEvent('input', { bubbles: true, composed: true, inputType: 'insertText', data: text }));
    el.dispatchEvent(new win.Event('change', { bubbles: true }));
    try { el.setSelectionRange(el.value.length, el.value.length); } catch (e) { /* type without selection */ }
    return privateField(el) ? (el.value ? '[redacted]' : '') : el.value;
  }

  // ---- typing by real keys ---------------------------------------------------------------
  //
  // A script write (setValue) replaces the whole value and sends no keys, so a widget that listens for keys (an
  // autocomplete, an input mask, a phone field holding a country code) misses it or reads it wrong. Where the host
  // can send trusted keys (Chrome over DevTools, chrome.py type_text), this script only readies the field for them
  // (fieldFor) and reads it back afterwards (readBack). setValue stays the way in a WebView, and the fallback.

  // The one exact form each native date or time input takes from a script: anything else leaves it empty.
  var DATELIKE = { date: 'YYYY-MM-DD', time: 'HH:MM', 'datetime-local': 'YYYY-MM-DDTHH:MM', month: 'YYYY-MM', week: 'YYYY-Www' };
  var KEYS_RECORDED = ['keydown', 'keypress', 'keyup', 'beforeinput', 'input'];

  function isRich(el) { return !!el.isContentEditable && el.localName !== 'input' && el.localName !== 'textarea'; }

  function textOf(el) {
    var seg = segSections(el) || segInput(el);  // a segmented date field: "" while it shows only its sections' letters
    if (seg) return segText(seg);
    return isRich(el) ? collapse(el.innerText || el.textContent || '') : String(el.value);
  }

  // Keys go to the focused element of the focused frame: the element must be its document's active one, and that
  // document the one with focus (a frame of another site cannot take it by script alone).
  function hasFocus(el) {
    var root = el.getRootNode && el.getRootNode(), active = root && root.activeElement;
    var inside = active === el || (isRich(el) && !!active && composedContains(el, active));
    return inside && el.ownerDocument.hasFocus();
  }

  // Where the keys land: over all the field holds (a type replaces it), the caret at its end or start (append,
  // prepend), or as it is ('keep', for the Enter key). False when the field has no caret to place (an email or a
  // number input): all of it is selected, and the host moves to the end it needs with an arrow key.
  function placeCaret(el, at) {
    if (at === 'keep') return true;
    if (!isRich(el)) {
      var n = el.value.length;
      try {
        if (at === 'end') el.setSelectionRange(n, n); else if (at === 'start') el.setSelectionRange(0, 0); else el.setSelectionRange(0, n);
        return true;
      } catch (e) {
        el.select();
        try { el.ownerDocument.execCommand('selectAll'); } catch (e2) { /* nothing more to try */ }
        return at !== 'end' && at !== 'start';
      }
    }
    var doc = el.ownerDocument, sel = doc.defaultView.getSelection(), range = doc.createRange();
    range.selectNodeContents(el);
    if (at === 'end') range.collapse(false); else if (at === 'start') range.collapse(true);
    sel.removeAllRanges(); sel.addRange(range);
    return true;
  }

  function fieldFor(el, a) {
    var seg = segSections(el) || segInput(el);
    // A field drawn as sections shows its letters as its value once focused; an empty input whose placeholder alone
    // names a date's form is a plain text field (a mask may add the separators): typed as text, cleared as text.
    if (seg && seg.input && !el.value) {
      try { el.focus(); } catch (e) { /* not focusable */ }
      if (!el.value) seg = null;
    }
    if (seg) return segField(el, seg, a);
    var tag = el.localName, rich = isRich(el);
    if (!(tag === 'input' || tag === 'textarea' || rich)) return { ok: false, error: 'not a text field' };
    if (isDisabled(el)) return { ok: false, error: 'disabled' };
    var type = tag === 'input' ? String(el.type || 'text').toLowerCase() : '';
    var r = { ok: true, secret: privateField(el) };
    // A date or time input has no text to type into on a phone (a tap opens the system's picker), and a read-only
    // field takes no keys: both are written whole, by script.
    if (DATELIKE[type] || (!rich && el.readOnly)) { r.whole = true; return r; }
    try { el.focus(); } catch (e) { /* not focusable */ }
    r.focused = hasFocus(el);
    var v = textOf(el);
    r.len = v.length;
    if (!r.secret) r.value = v;
    if (r.focused) r.caret = placeCaret(el, a.at);
    // Where the keys go, for the host to tell a field that reformats as it is typed into (keyed) from a plain one.
    if (r.focused && !r.secret && !rich) { var s0 = selOf(el); if (s0) r.sel = s0; }
    if (a.record) startRecording(el.ownerDocument, KEYS_RECORDED, a.record === 'field' ? el : null);
    return r;
  }

  function selOf(el) {
    try { return el.selectionStart == null ? null : [el.selectionStart, el.selectionEnd]; } catch (e) { return null; }
  }

  // A field that reformats as it is typed into (a phone, date or money mask) often puts its value or its caret back a
  // frame later (a re-render, a deferred setSelectionRange): a key sent before that lands where the caret was, or on
  // the old value. After one key: the field as the key left it (`first`), and with `wait` as it is once its value and
  // caret have held still over a frame and a task (`now`; `moved` when the page changed them meanwhile), at most
  // KEY_SETTLE_MS. Never a password's value.
  var KEY_SETTLE_MS = 300;
  function keyed(el, a) {
    if (privateField(el) || isRich(el)) return { ok: true, secret: true };
    var win = el.ownerDocument.defaultView || window, t0 = Date.now();
    function look() { var s = selOf(el) || [null, null]; return { v: String(el.value), s: s[0], e: s[1] }; }
    var first = look();
    if (!a.wait) return { ok: true, first: first, now: first, focused: hasFocus(el) };
    return new Promise(function (resolve) {
      var last = first, done = false, moved = false;
      function finish(late) {
        if (done) return;
        done = true;
        resolve({ ok: true, first: first, now: last, moved: moved, late: !!late, focused: hasFocus(el) });
      }
      function tick() {
        (win.requestAnimationFrame || win.setTimeout)(function () {
          win.setTimeout(function () {
            var n = look(), same = n.v === last.v && n.s === last.s && n.e === last.e;
            if (!same) moved = true;
            last = n;
            if (same) finish(false); else if (Date.now() - t0 > KEY_SETTLE_MS) finish(true); else tick();
          }, 0);
        });
      }
      win.setTimeout(function () { last = look(); finish(true); }, KEY_SETTLE_MS + 50);  // a page that draws no frames
      tick();
    });
  }

  /** The row of one-character boxes a code is typed into (one input per digit, the page moving the focus on): the
   * keys typed into the first box went on into the others, so the code is what the row holds together. */
  function codeBoxes(el, n) {
    // A box takes one or two characters: by its maxlength, or narrow and marked for a code (one-time-code, a
    // numeric keypad, a name that counts its characters: "Please enter OTP character 1"). Ordinary text fields side
    // by side are never one.
    function boxLike(b) {
      if (b.maxLength > 0 && b.maxLength <= 2) return true;
      var r = b.getBoundingClientRect();
      return b.maxLength < 0 && r.width > 0 && r.width <= r.height * 1.6 &&
        (/one-time-code/i.test(attr(b, 'autocomplete')) || /^(numeric|decimal)$/i.test(attr(b, 'inputmode')) ||
         /\b(otp|code|digit|character)\b.*\d/i.test(attr(b, 'aria-label')));
    }
    if (el.value.length >= n || !boxLike(el)) return null;
    var w0 = el.getBoundingClientRect().width;
    for (var p = el.parentElement, depth = 0; p && depth < 4; p = p.parentElement, depth++) {
      var all = p.querySelectorAll('input'), row = [];
      for (var i = 0; i < all.length && row.length <= 12; i++) {
        var t = String(all[i].type || 'text').toLowerCase(), wi = all[i].getBoundingClientRect().width;
        // the same shape as the box typed into
        if (TEXT_INPUTS[t] && !DATELIKE[t] && boxLike(all[i]) && Math.abs(wi - w0) <= 0.2 * Math.max(w0, 1)) row.push(all[i]);
      }
      if (row.length >= 3) return row.length <= 12 ? row : null;
    }
    return null;
  }

  function readBack(el, a) {
    // A private entry (password, card, one-time code) never comes back, whole or clipped (privateField, as settle).
    var tag = el.localName, secret = privateField(el);
    var v = textOf(el), r = { ok: true, len: v.length, focused: hasFocus(el) };
    // Did the field itself take the keys (fieldFor's record 'field')? A value that reads the same after them is
    // then the page's own doing (a mask that turns the same digits into the same text), not keys that went nowhere.
    var seen = stopRecording();
    if (seen) r.heard = !!(seen.input || seen.beforeinput || seen.keydown);
    var boxes = tag === 'input' ? codeBoxes(el, a.n || 0) : null;
    if (boxes) {
      // A row of code boxes holds a code: private, like a one-time-code field; how many are filled is sayable.
      v = boxes.map(function (b) { return b.value; }).join('');
      secret = true;
      r.boxes = boxes.length;
      r.filled = boxes.filter(function (b) { return b.value !== ''; }).length;
    }
    r.now = secret ? (v ? '[redacted]' : '') : v;
    return r;
  }

  // ---- dates for native date and time inputs ---------------------------------------------
  //
  // A date as a person writes it (12/25/2026, 25 Dec 2026, Dec 25, 2026, 7:30 pm) is read here and written in the
  // field's own form. Where the numbers leave the order open (03/04/2026), the page's day-month order decides,
  // and the result says which date was set.
  var MONTH_NAMES = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september',
                     'october', 'november', 'december'];
  var MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var DAY_SHORT = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  var WEEKDAY = /^(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(day|nesday|rsday|urday)?\.?$/i;

  function pad(n, w) { n = String(n); while (n.length < (w || 2)) n = '0' + n; return n; }

  // The page's language with its region (en-GB), which says the order of day and month: the element's own lang
  // when it names a region, else the phone's when it is the same language.
  function langOf(el) {
    var holder = el.closest && el.closest('[lang]'), page = holder ? holder.getAttribute('lang') || '' : '';
    var phone = navigator.language || 'en-US';
    if (page.indexOf('-') > 0) return page;
    if (!page || phone.split('-')[0].toLowerCase() === page.toLowerCase()) return phone;
    return page;
  }

  function dayFirst(lang) {
    try {
      var parts = new Intl.DateTimeFormat(lang, { day: 'numeric', month: 'numeric', year: 'numeric' }).formatToParts(new Date(2000, 10, 22));
      for (var i = 0; i < parts.length; i++) {
        if (parts[i].type === 'day') return true;
        if (parts[i].type === 'month') return false;
      }
    } catch (e) { /* an unknown language */ }
    return false;
  }

  function monthOf(word, lang) {
    var w = word.toLowerCase().replace(/\.$/, '');
    if (w.length < 3) return 0;
    for (var i = 0; i < 12; i++) if (MONTH_NAMES[i].indexOf(w) === 0) return i + 1;
    try {  // the page's own language's names (déc., dez)
      for (var k = 0; k < 12; k++) {
        var d = new Date(2000, k, 15);
        var long = new Intl.DateTimeFormat(lang, { month: 'long' }).format(d).toLowerCase();
        var short = new Intl.DateTimeFormat(lang, { month: 'short' }).format(d).toLowerCase().replace(/\.$/, '');
        if (w === long || w === short) return k + 1;
      }
    } catch (e) { /* an unknown language */ }
    return 0;
  }

  function realDate(y, m, d) {
    if (y < 100) y += 2000;
    var t = new Date(Date.UTC(y, m - 1, d));
    return m >= 1 && m <= 12 && t.getUTCFullYear() === y && t.getUTCMonth() === m - 1 && t.getUTCDate() === d ? { y: y, m: m, d: d } : null;
  }

  function parseDate(text, lang) {
    var t = collapse(text).replace(/(\d)(st|nd|rd|th)\b/gi, '$1'), m;
    if ((m = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$/.exec(t))) return realDate(+m[1], +m[2], +m[3]);
    if ((m = /^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})$/.exec(t))) {
      var a = +m[1], b = +m[2], first = a > 12 ? true : b > 12 ? false : dayFirst(lang);
      return first ? realDate(+m[3], b, a) : realDate(+m[3], a, b);
    }
    var all = t.split(/[\s,]+/), named = all.filter(function (w) { return w && WEEKDAY.test(w); })[0];
    var words = all.filter(function (w) { return w && !WEEKDAY.test(w); });
    if (named) {  // "Thursday, December 25, 2026": a weekday that is not that date's says the date is not what was meant
      var dd = parseDate(words.join(' '), lang);
      if (!dd) return null;
      var wd = DAY_SHORT[new Date(Date.UTC(dd.y, dd.m - 1, dd.d)).getUTCDay()].toLowerCase();
      if (named.toLowerCase().slice(0, 2) !== wd.slice(0, 2)) { dd.wrongDay = named.replace(/\.$/, ''); }
      return dd;
    }
    var month = 0, nums = [];
    for (var i = 0; i < words.length; i++) {
      var mo = /^\d+$/.test(words[i]) ? 0 : monthOf(words[i], lang);
      if (mo && !month) month = mo;
      else if (/^\d{1,4}$/.test(words[i])) nums.push(words[i]);
      else return null;
    }
    if (!month || nums.length !== 2) return null;
    var day = nums[0].length <= 2 ? nums[0] : nums[1], year = day === nums[0] ? nums[1] : nums[0];
    if (day.length > 2 || (year.length !== 4 && year.length !== 2)) return null;
    return realDate(+year, month, +day);
  }

  function parseTime(text) {
    var t = collapse(text).toLowerCase(), m;
    if ((m = /^(\d{1,2})(?:[:.](\d{2}))?(?::(\d{2}))?\s*([ap])\.?\s*m?\.?$/.exec(t))) {
      var h = +m[1];
      if (h < 1 || h > 12) return null;
      h = h % 12 + (m[4] === 'p' ? 12 : 0);
      return clock(h, +(m[2] || 0), m[3]);
    }
    if ((m = /^(\d{1,2})[:.](\d{2})(?::(\d{2}))?$/.exec(t))) return clock(+m[1], +m[2], m[3]);
    return null;
  }

  function clock(h, mi, s) {
    if (h > 23 || mi > 59 || (s && +s > 59)) return null;
    return pad(h) + ':' + pad(mi) + (s && +s ? ':' + pad(+s) : '');
  }

  function isoDate(d) { return pad(d.y, 4) + '-' + pad(d.m) + '-' + pad(d.d); }

  function saidDate(d) {
    return DAY_SHORT[new Date(Date.UTC(d.y, d.m - 1, d.d)).getUTCDay()] + ' ' + d.d + ' ' + MONTH_SHORT[d.m - 1] + ' ' + d.y;
  }

  /** {value, said} for `text` in the form a date-like input of `type` takes, or {error} naming that form. */
  function dateValue(el, type, text) {
    var t = collapse(text), lang = langOf(el), d = null, tm = null, m, value = null, said = '';
    if (type === 'date') {
      if ((d = parseDate(t, lang))) { value = isoDate(d); said = saidDate(d); }
    } else if (type === 'time') {
      if ((tm = parseTime(t))) { value = said = tm; }
    } else if (type === 'datetime-local') {
      m = /^(.*?)(?:\s*[T,\s]\s*(?:at\s+)?)(\d{1,2}(?:[:.]\d{2}){0,2}\s*(?:[ap]\.?\s*m?\.?)?)$/i.exec(t);
      if (m && (d = parseDate(m[1], lang)) && (tm = parseTime(m[2]))) { value = isoDate(d) + 'T' + tm; said = saidDate(d) + ' ' + tm; }
    } else if (type === 'month') {
      if ((m = /^(\d{4})[-/.](\d{1,2})$/.exec(t)) || (m = /^(\d{1,2})[-/.](\d{4})$/.exec(t))) {
        var y = m[1].length === 4 ? +m[1] : +m[2], mo = m[1].length === 4 ? +m[2] : +m[1];
        if (mo >= 1 && mo <= 12) { value = pad(y, 4) + '-' + pad(mo); said = MONTH_SHORT[mo - 1] + ' ' + y; }
      } else {
        var parts = t.split(/[\s,]+/), mm = parts.length === 2 ? (monthOf(parts[0], lang) || monthOf(parts[1], lang)) : 0;
        var yy = parts.length === 2 ? (/^\d{4}$/.test(parts[1]) ? +parts[1] : /^\d{4}$/.test(parts[0]) ? +parts[0] : 0) : 0;
        if (mm && yy) { value = pad(yy, 4) + '-' + pad(mm); said = MONTH_SHORT[mm - 1] + ' ' + yy; }
      }
    } else if (type === 'week') {
      if ((m = /^(\d{4})-?w(\d{1,2})$/i.exec(t)) && +m[2] >= 1 && +m[2] <= 53) { value = m[1] + '-W' + pad(+m[2]); said = 'week ' + +m[2] + ' of ' + m[1]; }
    }
    if (d && d.wrongDay) return { error: d.d + ' ' + MONTH_SHORT[d.m - 1] + ' ' + d.y + ' is a ' + saidDate(d).split(' ')[0] + ', not a ' + d.wrongDay + ': say which date is meant' };
    if (value === null) {
      return { error: 'this ' + type + ' field could not read that as a ' + (type === 'datetime-local' ? 'date and time' : type) +
               ': type it as ' + DATELIKE[type] + (type === 'date' ? ' (e.g. 2026-12-25), or like 25 Dec 2026' : '') };
    }
    var min = el.min || '', max = el.max || '';
    if ((min && value < min) || (max && value > max)) {
      return { error: said + ' is outside what this field takes (' + (min && max ? min + ' to ' + max : min ? 'from ' + min : 'until ' + max) + ')' };
    }
    return { value: value, said: said };
  }

  function setDate(el, type, text) {
    var d = dateValue(el, type, text);
    if (d.error) return { ok: false, via: 'web_set_date', error: d.error };
    setValue(el, d.value);
    if (el.value !== d.value) return { ok: false, via: 'web_set_date', error: 'the field did not take ' + d.said + ' (' + d.value + ')' };
    return { ok: true, via: 'web_set_date', now: el.value, read_as: d.said };
  }

  // What a date-like input wants, for the agent: its form, and its range when it has one.
  function dateHint(el, type) {
    var min = el.min || '', max = el.max || '';
    return DATELIKE[type] + (min && max ? ', ' + min + ' to ' + max : min ? ', from ' + min : max ? ', until ' + max : '');
  }

  // ---- segmented date fields -------------------------------------------------------------
  //
  // A date field drawn as sections (MM / DD / YYYY), each a spinbutton the page types digits into and moves on from
  // when full, or one input whose value shows the sections' letters until they are filled. It takes no script write
  // and no "03/14/1958" typed as text: it takes the digits of each section, in its own order, from its first section.
  var SEG_WIDTH = { M: 2, D: 2, Y: 4 };

  function segKind(sp) {
    var lab = (attr(sp, 'aria-label') + ' ' + attr(sp, 'data-type')).toLowerCase(), max = num(attr(sp, 'aria-valuemax'));
    if (/year/.test(lab)) return 'Y';
    if (/month/.test(lab)) return 'M';
    if (/day/.test(lab) && !/weekday/.test(lab)) return 'D';
    return max === 12 ? 'M' : max === 31 ? 'D' : max != null && max >= 999 ? 'Y' : null;
  }

  /** {box, parts: [{el, kind}], sep} for a group of date spinbuttons (role=group holding 2 to 3 of them, each a month,
   * day or year by its name or range), else null. */
  function segSections(el) {
    if (!el || el.nodeType !== 1 || attr(el, 'role') !== 'group') return null;
    var sps = el.querySelectorAll('[role=spinbutton]');
    if (sps.length < 2 || sps.length > 3) return null;
    var parts = [], seen = {};
    for (var i = 0; i < sps.length; i++) {
      var k = segKind(sps[i]);
      if (!k || seen[k]) return null;
      seen[k] = true;
      parts.push({ el: sps[i], kind: k });
    }
    var m = /[^\sA-Za-z0-9]/.exec(el.textContent || '');
    return { box: el, parts: parts, sep: m ? m[0] : '/' };
  }

  // One input showing its sections' letters ("MM/DD/YYYY") until they are filled.
  var SEG_TOKEN = /^(MM?|DD?|YY(YY)?)$/i;
  function segInput(el) {
    if (!el || el.localName !== 'input' || !TEXT_INPUTS[String(el.type || 'text').toLowerCase()] || DATELIKE[el.type]) return null;
    var v = String(el.value || '') || attr(el, 'placeholder'), m = /^[A-Za-z]+([\/.\- ])[A-Za-z]+(\1[A-Za-z]+)?$/.exec(v);
    if (!m) return null;
    var toks = v.split(m[1]), parts = [], seen = {};
    for (var i = 0; i < toks.length; i++) {
      if (!SEG_TOKEN.test(toks[i])) return null;
      var k = toks[i].charAt(0).toUpperCase();
      if (seen[k]) return null;
      seen[k] = true;
      parts.push({ el: el, kind: k });
    }
    return { box: el, parts: parts, sep: m[1], input: true };
  }

  function segFormat(seg) {
    return seg.parts.map(function (p) { return p.kind === 'Y' ? 'YYYY' : p.kind + p.kind; }).join(seg.sep);
  }

  /** What the field holds: "" while it shows only its sections' letters, else the sections as shown. */
  function segText(seg) {
    if (seg.input) return /\d/.test(seg.box.value || '') ? String(seg.box.value) : '';
    var got = false, out = seg.parts.map(function (p) {
      var t = collapse(p.el.textContent || '');
      if (/^\d+$/.test(t) && attr(p.el, 'aria-valuetext') !== 'Empty') { got = true; return t; }
      return p.kind === 'Y' ? 'YYYY' : p.kind + p.kind;
    });
    return got ? out.join(seg.sep) : '';
  }

  /** {keys, expect, said} to type `text` into `seg`, or {error}. Numbers alone ("03/14/1958") are read in the field's
   * own order of month and day; anything else as a date input reads it ("March 14 1958", "1958-03-14"). */
  function segKeys(seg, el, text) {
    var t = collapse(text), d = null, m = /^(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{4}|\d{2})$/.exec(t);
    if (m) {
      var order = seg.parts.map(function (p) { return p.kind; }).join('');
      var dFirst = order.indexOf('D') >= 0 && order.indexOf('M') >= 0 ? order.indexOf('D') < order.indexOf('M') : dayFirst(langOf(el));
      if (+m[1] > 12) dFirst = true; else if (+m[2] > 12) dFirst = false;
      d = dFirst ? realDate(+m[3], +m[2], +m[1]) : realDate(+m[3], +m[1], +m[2]);
    } else d = parseDate(t, langOf(el));
    if (!d) return { error: 'this date field could not read that as a date: type it as ' + segFormat(seg) + ', or like 14 Mar 1958' };
    if (d.wrongDay) return { error: d.d + ' ' + MONTH_SHORT[d.m - 1] + ' ' + d.y + ' is a ' + saidDate(d).split(' ')[0] + ', not a ' + d.wrongDay + ': say which date is meant' };
    var vals = { M: pad(d.m), D: pad(d.d), Y: pad(d.y, 4) };
    var each = seg.parts.map(function (p) { return vals[p.kind]; });
    return { keys: each.join(''), expect: each.join(seg.sep), said: saidDate(d) };
  }

  /** fieldFor's answer for a segmented date field: its first section focused (all of it selected), and with `a.text`
   * the digits to send as keys and what the field then shows. */
  function segField(el, seg, a) {
    if (isDisabled(el)) return { ok: false, error: 'disabled' };
    if (a.at === 'start' || a.at === 'end') return { ok: false, error: 'a date field takes a whole date: type all of it' };
    var r = { ok: true, seg: segFormat(seg), value: segText(seg) };
    r.len = r.value.length;
    if (a.text != null) {
      if (String(a.text) === '') return { ok: false, error: 'this date field is not cleared by typing: type the new date over it, or use its own clear button' };
      var k = segKeys(seg, el, String(a.text));
      if (k.error) return { ok: false, error: k.error };
      r.keys = k.keys; r.expect = k.expect; r.said = k.said;
    }
    var first = seg.parts[0].el;
    try { first.focus(); } catch (e) { /* not focusable */ }
    if (seg.input) { try { first.setSelectionRange(0, seg.parts[0].kind === 'Y' ? 4 : 2); } catch (e) { /* no caret */ } }
    else if (isRich(first)) placeCaret(first, 'all');
    var root = first.getRootNode && first.getRootNode();
    r.focused = !!root && root.activeElement === first && first.ownerDocument.hasFocus();
    r.caret = true;
    if (a.record) startRecording(el.ownerDocument, KEYS_RECORDED, a.record === 'field' ? seg.box : null);
    return r;
  }

  // The option of a select that `text` names: its exact text or value, then the same ignoring case and accents,
  // then the one option whose text starts with it, then the one that holds it. A select of 250 countries shows
  // the agent only its first few, so the rest are picked by name. {index} or {error, near: [closest texts]}.
  function fold(s) { return collapse(s).toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, ''); }

  // `list`: options of a custom listbox ({text, value, disabled}) in place of a select's own.
  function optionFor(el, text, list) {
    var opts = list || el.options, want = collapse(text), f = fold(text), i, found = [];
    // A text match before a value match (an option shown as "5" before one whose hidden value is 5); exact before
    // folded. An empty text picks the blank (placeholder) option again.
    var tests = [function (o) { return collapse(o.text) === want; },
                 function (o) { return o.value === want; },
                 function (o) { return fold(o.text) === f; },
                 function (o) { return fold(o.value) === f; },
                 function (o) { return fold(o.text).indexOf(f) === 0; },
                 function (o) { return fold(o.text).indexOf(f) >= 0; }];
    if (!f) tests = tests.slice(0, 2);  // blank: shown blank, else the option whose value is blank ("Choose...")
    for (var k = 0; k < tests.length; k++) {
      found = [];
      for (i = 0; i < opts.length; i++) if (!opts[i].disabled && tests[k](opts[i])) found.push(i);
      if (found.length === 1) return { index: found[0] };
      if (found.length > 1 && k < 4) return { index: found[0] };  // the same text twice: the first, as a person would
      if (found.length > 1) break;
    }
    var near = found.length > 1 ? found : [];
    if (!near.length) {  // nothing holds it: the options sharing its first letters, or the first few
      for (var len = Math.min(f.length, 3); len > 0 && !near.length; len--) {
        for (i = 0; i < opts.length; i++) if (fold(opts[i].text).indexOf(f.slice(0, len)) === 0) near.push(i);
      }
    }
    return { error: (found.length > 1 ? found.length + ' options match "' + want + '"' : 'no option matches "' + want + '"') +
             ' among its ' + opts.length,
             near: near.slice(0, 8).map(function (j) { return collapse(opts[j].text); }) };
  }

  // ---- sliders ---------------------------------------------------------------------------
  //
  // A range input is set by its value (the prototype's setter, then input and change, as a drag ends); an ARIA
  // slider has no value to write, only the keys its script listens for, which the host sends (chrome.py set_value).

  function num(s) { return s === '' || s == null || isNaN(+s) ? null : +s; }

  function sliderOf(el) {
    if (el.localName === 'input' && String(el.type || '').toLowerCase() === 'range') {
      var step = el.step === 'any' ? 0 : num(el.step);
      return { kind: 'range', min: num(el.min) != null ? +el.min : 0, max: num(el.max) != null ? +el.max : 100,
               step: step == null ? 1 : step, now: +el.value };
    }
    var role = attr(el, 'role');
    if (role !== 'slider' && role !== 'spinbutton') return null;
    return { kind: 'aria', min: num(attr(el, 'aria-valuemin')), max: num(attr(el, 'aria-valuemax')),
             now: num(attr(el, 'aria-valuenow')), said: attr(el, 'aria-valuetext') };
  }

  /** The values of the other handles of the slider `el` is a handle of (a price range's minimum and maximum): the
   * sliders of the same kind in its nearest container that holds 2 to 3, at most 3 levels up. They may hold it back. */
  function otherHandles(el) {
    var sel = el.localName === 'input' ? 'input[type=range]' : '[role=slider]';
    for (var p = el.parentElement, depth = 0; p && depth < 3; p = p.parentElement, depth++) {
      var all = p.querySelectorAll(sel);
      if (all.length > 3) return [];
      if (all.length >= 2) {
        var out = [];
        for (var i = 0; i < all.length; i++) {
          if (all[i] === el) continue;
          var s = sliderOf(all[i]);
          if (s && s.now != null && !isNaN(s.now)) out.push(s.now);
        }
        return out;
      }
    }
    return [];
  }

  function setRange(el, v) {
    var win = el.ownerDocument.defaultView, proto = Object.getPrototypeOf(el), desc = null;
    while (proto && !desc) { desc = Object.getOwnPropertyDescriptor(proto, 'value'); proto = Object.getPrototypeOf(proto); }
    if (desc && desc.set) desc.set.call(el, String(v)); else el.value = String(v);
    el.dispatchEvent(new win.Event('input', { bubbles: true, composed: true }));
    el.dispatchEvent(new win.Event('change', { bubbles: true }));
    return { ok: true, via: 'web_set_range', now: +el.value };
  }

  // The listbox a custom select (a combobox or a button that opens a listbox) shows its options in: the one it
  // names (aria-controls, aria-owns), else the only listbox showing while it says it is open. Null when closed.
  function listboxOf(el) {
    var ids = (attr(el, 'aria-controls') + ' ' + attr(el, 'aria-owns')).split(' '), root = el.getRootNode ? el.getRootNode() : document;
    for (var i = 0; i < ids.length; i++) {
      var lb = ids[i] && root.getElementById ? root.getElementById(ids[i]) : null;
      if (lb && lb.getClientRects().length && (attr(lb, 'role') === 'listbox' || lb.querySelector('[role=option]'))) return lb;
    }
    if (attr(el, 'aria-expanded') !== 'true') return null;
    var shown = Array.prototype.filter.call(el.ownerDocument.querySelectorAll('[role=listbox]'), function (b) {
      return b !== el && b.getClientRects().length && b.querySelector('[role=option]');
    });
    return shown.length === 1 ? shown[0] : null;
  }

  /** `choose` on a custom select: its listbox's option named `text`, for the host to tap as a person would
   * ({pick: the option's handle id, name}); {open: true} while the listbox is closed (the host taps the control
   * to open it, then asks again). Both come with ok false and an error saying the taps, for a host that does
   * not make them. */
  function chooseCustom(el, a) {
    var role = attr(el, 'role'), pops = attr(el, 'aria-haspopup');
    if (role !== 'combobox' && pops !== 'listbox' && !listboxOf(el)) return { ok: false, error: 'not a select' };
    var lb = listboxOf(el);
    // Not ok: a host that does not tap for it (the WebView's) passes the error on, which says what to do.
    if (!lb) return { ok: false, open: true, error: 'its list is closed: tap it to open the list, then tap the option' };
    var found = lb.querySelectorAll('[role=option]'), list = [];
    for (var i = 0; i < found.length; i++) {
      list.push({ text: collapse(attr(found[i], 'aria-label') || found[i].innerText || found[i].textContent || ''),
                  value: attr(found[i], 'data-value') || attr(found[i], 'value'),
                  disabled: attr(found[i], 'aria-disabled') === 'true' });
    }
    if (!list.length) return { ok: false, error: 'its list shows no options yet' };
    var m = optionFor(el, String(a.text == null ? '' : a.text), list);
    if (m.error) return { ok: false, error: m.error + (m.near.length ? ': ' + m.near.join(' | ') : ''), near: m.near };
    var opt = found[m.index];
    try { opt.scrollIntoView({ block: 'nearest', behavior: 'instant' }); } catch (e) { /* detached */ }
    return { ok: false, pick: idOf(opt), name: list[m.index].text, error: 'tap its option "' + clipText(list[m.index].text, 60) + '" in the open list' };
  }

  function choose(el, a) {
    if (el.localName !== 'select') return chooseCustom(el, a);
    var index = a.index != null ? a.index : -1;
    if (index < 0 && a.text != null) {
      var m = optionFor(el, String(a.text));
      if (m.error) return { ok: false, error: m.error + (m.near.length ? ': ' + m.near.join(' | ') : ''), near: m.near };
      index = m.index;
    }
    if (index < 0 || index >= el.options.length) return { ok: false, error: 'no such option' };
    var win = el.ownerDocument.defaultView;
    if (el.multiple) el.options[index].selected = !el.options[index].selected; else el.selectedIndex = index;
    el.dispatchEvent(new win.Event('input', { bubbles: true }));
    el.dispatchEvent(new win.Event('change', { bubbles: true }));
    var now = [];
    for (var k = 0; k < el.options.length; k++) if (el.options[k].selected) now.push(collapse(el.options[k].text));
    return { ok: true, via: 'web_select', now: now.join(', ') };
  }

  function submit(el) {
    var win = el.ownerDocument.defaultView;
    el.focus();
    var init = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true, composed: true };
    var go = el.dispatchEvent(new win.KeyboardEvent('keydown', init));
    el.dispatchEvent(new win.KeyboardEvent('keypress', init));
    var via = 'enter key events';
    if (go && el.form && el.localName === 'input') {  // the implicit submission a real Enter performs
      if (el.form.requestSubmit) el.form.requestSubmit(); else el.form.submit();
      via += ' + form submit';
    }
    el.dispatchEvent(new win.KeyboardEvent('keyup', init));
    return { ok: true, via: 'web_enter (' + via + ')' };
  }

  // ---- scrolling -------------------------------------------------------------------------
  //
  // A scroll goes to what actually scrolls: the element itself when it does, else its nearest scrolling ancestor,
  // else its document. The page's own scroll (the web view's) goes to an open dialog's scroller when a dialog covers
  // the page: the page behind it is not what the person sees move. Each step leaves about a fifth of the view on
  // screen (less what fixed bars cover), so nothing is passed unseen.

  function docScroller(doc) { return doc.scrollingElement || doc.documentElement; }

  function scrolls(el, axis) {
    var doc = el.ownerDocument, win = doc.defaultView;
    if (el === docScroller(doc)) {
      var hs = win.getComputedStyle(doc.documentElement), bs = doc.body ? win.getComputedStyle(doc.body) : hs;
      var o = axis === 'y' ? [hs.overflowY, bs.overflowY] : [hs.overflowX, bs.overflowX];
      if (o[0] === 'hidden' || o[0] === 'clip' || (o[0] === 'visible' && (o[1] === 'hidden' || o[1] === 'clip'))) return false;
    } else {
      var cs = win.getComputedStyle(el), ov = axis === 'y' ? cs.overflowY : cs.overflowX;
      if (ov !== 'auto' && ov !== 'scroll' && ov !== 'overlay') return false;
      // The body's overflow goes to the window when the root's is visible: the window scrolls, the body never does
      // (a body with overflow-x:hidden computes overflow-y auto and was taken for the page's scroller).
      if (el === doc.body && win.getComputedStyle(doc.documentElement).overflowY === 'visible' &&
          win.getComputedStyle(doc.documentElement).overflowX === 'visible') return false;
    }
    return axis === 'y' ? el.scrollHeight > el.clientHeight + 1 : el.scrollWidth > el.clientWidth + 1;
  }

  function scrollerOf(el, axis) {
    for (var n = el; n; n = n.parentElement || (n.parentNode && n.parentNode.host) || null) {
      if (n.nodeType === 1 && scrolls(n, axis)) return n;
    }
    var se = docScroller(el.ownerDocument);
    return scrolls(se, axis) ? se : null;
  }

  function axisOf(dir) { return dir === 'left' || dir === 'right' ? 'x' : 'y'; }

  /** Can `s` move toward `dir` from where it is? Read from its own offsets. The top document also while the
   * zoomed-in visual viewport has room left inside the layout one. */
  function canMove(s, dir) {
    var more;
    if (dir === 'down' || dir === 'bottom') more = s.scrollTop + s.clientHeight < s.scrollHeight - 1;
    else if (dir === 'up' || dir === 'top') more = s.scrollTop > 0.5;
    else if (dir === 'right') more = s.scrollLeft + s.clientWidth < s.scrollWidth - 1;
    else more = s.scrollLeft > 0.5;
    var v = top.visualViewport;
    if (more || !v || s !== docScroller(top.document)) return more;
    if (dir === 'down' || dir === 'bottom') return v.offsetTop + v.height < top.innerHeight - 1;
    if (dir === 'up' || dir === 'top') return v.offsetTop > 0.5;
    return dir === 'right' ? v.offsetLeft + v.width < top.innerWidth - 1 : v.offsetLeft > 0.5;
  }

  /** What a finger on `start` moves toward `dir`: the nearest element from it outward that scrolls along that
   * axis and has room that way, the document last (not past `stop`, a dialog). Null when nothing has room. */
  function movable(start, dir, stop, share) {
    var axis = axisOf(dir), vb = viewBox(), view = [vb.x, vb.y, vb.x + vb.w, vb.y + vb.h];
    for (var n = start; n; n = n.parentElement || (n.parentNode && n.parentNode.host) || null) {
      if (n.nodeType === 1 && scrolls(n, axis) && canMove(n, dir)) {
        // `share`: only one showing that much of the screen (the page's main column, not a small box in it).
        var r = n.getBoundingClientRect(), v = share ? inter([r.left, r.top, r.right, r.bottom], view) : null;
        if (!share || n === docScroller(n.ownerDocument) || (v && (v[2] - v[0]) * (v[3] - v[1]) >= share * vb.w * vb.h)) return n;
      }
      if (n === stop) return null;
    }
    var se = start ? docScroller(start.ownerDocument) : null;
    return se && !stop && scrolls(se, axis) && canMove(se, dir) ? se : null;
  }

  /** The element at the middle of what the person sees (the visual viewport, which the keyboard or a zoom moves
   * inside the layout one). */
  function atCentre() {
    var vb = viewBox();
    return deepHit(document, vb.x + vb.w / 2, vb.y + vb.h / 2);
  }

  // Is `e` a backdrop: a layer over (nearly) the whole view that dims the page behind it, see-through?
  function dims(e, vb) {
    var cs = top.getComputedStyle(e), r = e.getBoundingClientRect();
    if ((cs.position !== 'fixed' && cs.position !== 'absolute') || r.width * r.height < 0.9 * vb.w * vb.h) return false;
    var a = alphaOf(cs.backgroundColor) * parseFloat(cs.opacity);
    return (a >= 0.1 && a <= 0.95) || (!!cs.backdropFilter && cs.backdropFilter !== 'none');
  }

  // The open dialog the person sees over the page: aria-modal, an open <dialog>, a role=dialog, or a fixed layer
  // that covers most of the viewport at its centre with a backdrop dimming the page (it, an ancestor, or a layer
  // beside one of them). A fixed app shell without one is the page itself, not a dialog. Null when none.
  function openDialog() {
    var vb = viewBox(), hit = atCentre();
    for (var n = hit; n && n.nodeType === 1 && n !== document.body; n = n.parentElement || (n.parentNode && n.parentNode.host) || null) {
      var role = attr(n, 'role');
      if ((n.localName === 'dialog' && n.open) || attr(n, 'aria-modal') === 'true' || role === 'dialog' || role === 'alertdialog') return n;
    }
    var layer = null, dimmed = false;
    for (n = hit; n && n.nodeType === 1 && n !== document.body; n = upOf(n)) {
      var r = n.getBoundingClientRect();
      if (!layer && top.getComputedStyle(n).position === 'fixed' && r.width * r.height >= 0.5 * vb.w * vb.h) layer = n;
      if (!layer) continue;
      if (dims(n, vb)) dimmed = true;
      for (var s = n.parentNode && n.parentNode.firstElementChild || null; s && !dimmed; s = s.nextElementSibling) {
        if (s !== n && dims(s, vb)) dimmed = true;
      }
      if (dimmed) return layer;
    }
    return null;
  }

  var POPUP_ROLES = { dialog: 1, alertdialog: 1, menu: 1, listbox: 1, grid: 1, tree: 1 };

  // What Escape would close, in a few words ("" when nothing is open): an open dialog, or a control that says it
  // has opened a popup (aria-expanded, with a popup role or aria-haspopup) that shows. Back on a page closes it
  // first, as a person expects. An expanded accordion or disclosure is not one: Escape would do nothing there but
  // clear a focused search field.
  function openPopup() {
    try {
      var dlg = openDialog();
      if (dlg) return 'the dialog' + ((attr(dlg, 'aria-label') || labelledBy(dlg)) ? ' "' + clipText(attr(dlg, 'aria-label') || labelledBy(dlg), 40) + '"' : '');
      var ex = document.querySelectorAll('[aria-expanded=true]');
      for (var i = 0; i < ex.length; i++) {
        var ref = (attr(ex[i], 'aria-controls') || attr(ex[i], 'aria-owns')).split(' ')[0];
        var pop = ref ? document.getElementById(ref) : null, hp = attr(ex[i], 'aria-haspopup');
        if (!pop || !(POPUP_ROLES[attr(pop, 'role')] || (hp && hp !== 'false'))) continue;
        if (pop.getClientRects().length && ex[i].getClientRects().length) {
          return 'the ' + (attr(pop, 'role') || 'popup') + ' of ' + describeEl(ex[i]);
        }
      }
    } catch (e) { /* nothing to say */ }
    return '';
  }

  // What scrolls `box` (a dialog, the body) toward `dir`: what a finger at the centre of what shows of it moves,
  // else the largest element inside it that has room that way (else the largest that scrolls at all), else a layer
  // around it that scrolls it (a fixed overlay with the dialog inside), never the document behind it.
  function innerScroller(box, dir) {
    var axis = axisOf(dir);
    // At the centre of what shows of it: the body's own centre can lie far off screen.
    var r = box.getBoundingClientRect(), vb = viewBox();
    var vr = inter([r.left, r.top, r.right, r.bottom], [vb.x, vb.y, vb.x + vb.w, vb.y + vb.h]) || [r.left, r.top, r.right, r.bottom];
    var hit = deepHit(document, (vr[0] + vr[2]) / 2, (vr[1] + vr[3]) / 2);
    var s = hit && composedContains(box, hit) ? movable(hit, dir, box) || scrollerOf(hit, axis) : null;
    if (s && composedContains(box, s)) return s;
    if (scrolls(box, axis)) return box;
    var all = box.querySelectorAll('*'), best = null, area = 0, room = false;
    for (var i = 0; i < all.length && i < 3000; i++) {
      if (!scrolls(all[i], axis)) continue;
      var b = all[i].getBoundingClientRect(), more = canMove(all[i], dir);
      if (b.width * b.height > 0 && (more && !room || (more === room && b.width * b.height > area))) {
        area = b.width * b.height; best = all[i]; room = more;
      }
    }
    if (best) return best;
    var se = docScroller(box.ownerDocument);
    for (var p = box.parentElement; p && p !== se && p !== box.ownerDocument.body; p = p.parentElement) {
      if (scrolls(p, axis)) return p;
    }
    return null;
  }

  // How far the fixed or sticky bars at the top and bottom of the window cover it (px), so a page step leaves
  // what was under them on screen.
  function barsCover(win) {
    // The edges of what shows: in the top window the visual viewport, which the keyboard or a zoom moves.
    var v = win === top ? viewBox() : { x: 0, y: 0, w: win.innerWidth, h: win.innerHeight };
    var h = v.h, cover = 0;
    [[v.y + 2, true], [v.y + h - 2, false]].forEach(function (p) {
      for (var n = win.document.elementFromPoint(v.x + v.w / 2, p[0]); n && n.nodeType === 1 && n !== win.document.body; n = n.parentElement) {
        var pos = win.getComputedStyle(n).position;
        if (pos === 'fixed' || pos === 'sticky') {
          var r = n.getBoundingClientRect();
          if (r.height < h / 3) cover += p[1] ? Math.max(0, r.bottom - v.y) : Math.max(0, v.y + h - r.top);
          break;
        }
      }
    });
    return cover;
  }

  function what(s) {
    var doc = s.ownerDocument;
    if (s === docScroller(doc)) return doc.defaultView === top ? 'the page' : 'the frame';
    for (var n = s; n && n.nodeType === 1; n = upOf(n)) {
      var role = attr(n, 'role');
      if (n.localName === 'dialog' || attr(n, 'aria-modal') === 'true' || role === 'dialog' || role === 'alertdialog') {
        var nm = attr(n, 'aria-label') || labelledBy(n);
        return 'the dialog' + (nm ? ' "' + clipText(nm, 40) + '"' : '');
      }
    }
    var label = attr(s, 'aria-label');
    return label ? '"' + clipText(label, 40) + '"' : isListContainer(s, s.localName) ? 'the list' : 'the scroll area';
  }

  // One step of `s` toward `dir` (up, down, left, right, top, bottom), and what it did, truthfully: its end is
  // told only when neither it nor (`outer`) anything around it has room left that way.
  function scrollBy(s, dir, outer, seen) {
    var doc = s.ownerDocument, win = doc.defaultView, isDoc = s === docScroller(doc);
    var vertical = dir === 'up' || dir === 'down' || dir === 'top' || dir === 'bottom';
    var size;
    if (isDoc) {
      size = vertical ? (win === top ? viewBox().h : win.innerHeight) - barsCover(win) : (win === top ? viewBox().w : win.innerWidth);
    } else {
      // Only what shows of it: a scroller taller than the screen (a page laid out in an inner column) stepped by
      // its own height would pass whole sections unseen.
      var sr = s.getBoundingClientRect(), wv = win === top ? viewBox() : { x: 0, y: 0, w: win.innerWidth, h: win.innerHeight };
      var sv = inter([sr.left, sr.top, sr.right, sr.bottom], [wv.x, wv.y, wv.x + wv.w, wv.y + wv.h]);
      var shown = sv ? (vertical ? sv[3] - sv[1] : sv[2] - sv[0]) : 0;
      size = vertical ? Math.min(s.clientHeight, shown || s.clientHeight) : Math.min(s.clientWidth, shown || s.clientWidth);
      if (vertical && shown >= 0.6 * wv.h) size -= barsCover(win);
    }
    // `seen`: the height of what the last look showed (the visual viewport then). The view has grown since (the
    // keyboard closed between that look and this step): a step sized from the larger view passed by what that look
    // never showed (a form's Continue button between its last field and the footer).
    if (vertical && seen > 0 && win === top) size -= Math.max(0, viewBox().h - seen);
    var step = Math.max(40, size * 0.8), t0 = s.scrollTop, l0 = s.scrollLeft;
    var to = { behavior: 'instant' };
    if (dir === 'top') to.top = 0;
    else if (dir === 'bottom') to.top = s.scrollHeight;
    else if (dir === 'down') to.top = t0 + step; else if (dir === 'up') to.top = t0 - step;
    else if (dir === 'right') to.left = l0 + step; else if (dir === 'left') to.left = l0 - step;
    // 'instant' also where the page asks for smooth scrolling (scroll-behavior): the step is measured right after.
    if (isDoc) win.scrollTo({ left: to.left != null ? to.left : win.pageXOffset, top: to.top != null ? to.top : win.pageYOffset, behavior: 'instant' });
    else s.scrollTo(to);
    var moved = vertical ? s.scrollTop - t0 : s.scrollLeft - l0, name = what(s);
    var where = dir === 'top' || dir === 'up' ? 'top' : dir === 'left' ? 'left end' : dir === 'right' ? 'right end' : 'bottom';
    var parent = isDoc ? null : s.parentElement || (s.parentNode && s.parentNode.host) || null;
    var end = !canMove(s, dir) && !(outer && parent && movable(parent, dir, null));
    if (!moved) {
      if (canMove(s, dir)) {  // room left that a script cannot reach (a zoomed-in view): a finger can
        var swipe = { down: 'up', bottom: 'up', up: 'down', top: 'down', right: 'left', left: 'right' }[dir];
        return { ok: false, via: 'web_scroll', what: name, error: name + ' did not move, though there is more that way: swipe ' + swipe };
      }
      return { ok: false, via: 'web_scroll', what: name, error: name + ' did not move: it is already at its ' + where };
    }
    return { ok: true, via: 'web_scroll', what: name, moved: Math.round(Math.abs(moved)),
             said: name + ' scrolled' + (end ? ', now at its ' + where : '') };
  }

  // An element's scroll moves what a finger on it moves: the nearest scroller from it outward with room that way
  // (a list at its end passes the swipe on to the page), else the nearest that scrolls, to say it is at its end.
  function scrollEl(el, dir) {
    var axis = axisOf(dir), s = movable(el, dir, null) || scrollerOf(el, axis);
    if (!s) return { ok: false, error: 'neither the element nor anything around it scrolls ' + (axis === 'y' ? 'up or down' : 'sideways') };
    return scrollBy(s, dir, true);
  }

  // The page's own scroll (the web view's): what a finger at the middle of the screen moves, the document last;
  // inside an open dialog only what is in it.
  function pageScroller(dir) {
    var axis = axisOf(dir), dlg = openDialog(), hit = atCentre(), s;
    if (dlg) return { dlg: dlg, s: innerScroller(dlg, dir) };
    var body = document.body || document.documentElement, se = docScroller(document);
    s = movable(hit || body, dir, null, 0.4);
    if (!s && !scrolls(se, axis)) s = innerScroller(body, dir);
    return { s: s || (scrolls(se, axis) ? se : null) || (hit && scrollerOf(hit, axis)) || se };
  }

  /** Which ways the page's own scroll (scrollPage) has room now, read from the scroller each way would move: the
   * web view's scroll flags, which Chrome reports for the document alone (a page in an inner column, a dialog). */
  function paneState() {
    var o = {};
    ['up', 'down', 'left', 'right'].forEach(function (d) {
      var s = pageScroller(d).s;
      o[d] = !!s && scrolls(s, axisOf(d)) && canMove(s, d);
    });
    return o;
  }

  function scrollPage(dir, seen) {
    try {
      var p = pageScroller(dir), s = p.s;
      if (p.dlg && !s) {
        var fr = p.dlg.querySelector('iframe, frame'), dr = p.dlg.getBoundingClientRect(), vb = viewBox();
        var cut = dr.bottom > vb.y + vb.h + 1 || dr.top < vb.y - 1;
        return { ok: false, error: 'a dialog covers the page and nothing in it scrolls' +
                 (fr ? ' here: its content is a frame, scroll an element inside the frame'
                     : cut ? ', though it reaches past the screen\'s edge: swipe in it' : '') };
      }
      return scrollBy(s, dir, !p.dlg, seen);
    } catch (e) {
      return { ok: false, error: 'js: ' + (e && e.message || e) };
    }
  }

  // ---- settling after an action ----------------------------------------------------------
  //
  // An action's look must not catch the page halfway: a tap on a field opens the keyboard, the viewport shrinks
  // and the browser then scrolls the field into view; a link to an anchor scrolls smoothly; typed letters bring an
  // autocomplete's new suggestions a moment later. This waits on those events (viewport resize and scroll, and
  // changes to the field's suggestion list) until none came for `quiet` ms, at most `max` ms. With `expect` the
  // first change is awaited up to `first` ms (the keyboard is on its way); otherwise a page that does not move is
  // read after `quiet` ms.

  function editableNow() {
    var a = document.activeElement;
    while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
    if (!a) return null;
    var t = a.localName === 'input' ? String(a.type || 'text').toLowerCase() : '';
    return (a.localName === 'input' && TEXT_INPUTS[t] && !DATELIKE[t] && !a.readOnly) || a.localName === 'textarea' || a.isContentEditable ? a : null;
  }

  // The element an autocomplete puts its suggestions in, or the document's body when the field says it has a list
  // but not where; null when the field has none.
  function suggestionsOf(el) {
    if (!el || el.localName === 'textarea') return null;
    var ref = (attr(el, 'aria-controls') || attr(el, 'aria-owns')).split(' ')[0];
    var root = el.getRootNode(), box = ref && root.getElementById ? root.getElementById(ref) : null;
    if (box) return box;
    var role = attr(el, 'role'), auto = attr(el, 'aria-autocomplete');
    return role === 'combobox' || (auto && auto !== 'none') || attr(el, 'aria-haspopup') === 'listbox' ? document.body : null;
  }

  var OPTION_LIKE = '[role=option],[role=listbox],[role=menuitem],li,option';

  function settle(o) {
    o = o || {};
    var t0 = Date.now(), quiet = o.quiet || 200, max = o.max || 1500, field = editableNow();
    var expect = o.expect === 'keyboard' ? !!field : o.expect === 'no-keyboard' ? !field : false;
    var list = o.typed ? suggestionsOf(field) : null;
    return new Promise(function (resolve) {
      var done = false, n = 0, timer = null, cap = null, mo = null, vv = top.visualViewport, h0 = viewBox().h;
      function off() {
        if (vv) { vv.removeEventListener('resize', hit); vv.removeEventListener('scroll', hit); }
        top.removeEventListener('resize', hit); top.removeEventListener('scroll', hit);
        if (mo) mo.disconnect();
      }
      function finish(why) {
        if (done) return;
        done = true; clearTimeout(timer); clearTimeout(cap); off();
        var r = { ok: true, ms: Date.now() - t0, events: n, why: why, resized: viewBox().h !== h0 };
        // A suggestion tapped under the field being typed in: what the field holds now says whether it was picked.
        var tf = tapFieldNow();
        if (tf) {
          var fv = collapse(textOf(tf));
          // A private entry's value whole or not at all: clipped, it no longer matched the host's scrub.
          r.field = { now: privateField(tf) ? (fv ? '[redacted]' : '') : clipText(fv, 80),
                      name: clipText(nameOf(tf, tf.localName, '') || attr(tf, 'placeholder') || tf.id || '', 40) };
          // A custom select empties its input and draws the choice beside it: the words of the control around it.
          for (var p = tf.parentElement, k = 0; !r.field.now && p && k < 4; p = p.parentElement, k++) {
            var words = collapse(p.innerText || '');
            if (words) { r.field.shows = clipText(words, 80); break; }
          }
        }
        tapField = null;
        if (emptyPopup()) r.empty = true;  // opened with nothing in it yet: the host waits for it to fill (filled)
        resolve(r);
      }
      function arm(ms) { clearTimeout(timer); timer = setTimeout(function () { finish(n ? 'quiet' : 'nothing'); }, ms); }
      function hit() { n++; arm(list ? Math.max(quiet, 300) : quiet); }
      if (vv) { vv.addEventListener('resize', hit); vv.addEventListener('scroll', hit); }
      top.addEventListener('resize', hit); top.addEventListener('scroll', hit);
      if (list && typeof MutationObserver === 'function') {
        // Where the field does not say where its list is, only list-like changes count, and plain lists only near the
        // field: a ticking clock or a carousel elsewhere on the page kept the wait going to its end on every look.
        var near = field.form || field.parentElement;
        for (var up = 0; near && up < 3 && near.parentElement && near !== document.body && !near.form; up++) near = near.parentElement;
        mo = new MutationObserver(function (records) {
          for (var i = 0; i < records.length; i++) {
            var r = records[i], t = r.target.nodeType === 1 ? r.target : r.target.parentElement;
            if (list !== document.body || (t && t.closest && (t.closest('[role=listbox],[role=menu],datalist') ||
                (near && near.contains(t) && t.closest('ul,ol')))) ||
                Array.prototype.some.call(r.addedNodes, function (a) {
                  return a.nodeType === 1 && (a.matches('[role=option],[role=listbox],[role=menuitem],option') || !!a.querySelector('[role=option],[role=listbox],[role=menuitem]') ||
                    (near && near.contains(a) && (a.matches('li') || !!a.querySelector('li'))));
                })) { hit(); return; }
          }
        });
        mo.observe(list, { childList: true, subtree: true, characterData: list !== document.body });
      }
      cap = setTimeout(function () { finish('max'); }, max);
      arm(expect || list ? (o.first || 1000) : quiet);
    });
  }

  // What an action opened with no content yet, its content still being fetched: an open dialog with at most one
  // control and no words beyond its own name, or an expanded combobox whose list holds no option.
  function emptyPopup() {
    var dlg = openDialog();
    if (dlg) {
      var name = attr(dlg, 'aria-label') || labelledBy(dlg) || '';
      var controls = dlg.querySelectorAll('a[href],button,input,select,textarea,[role=button],[role=option],[role=checkbox],[role=radio],[role=link],[role=menuitem],[role=tab]').length;
      if (controls <= 1 && collapse(dlg.innerText || '').length <= name.length + 12) return true;
    }
    var ex = document.querySelectorAll('[aria-expanded=true]');
    for (var i = 0; i < ex.length; i++) {
      if (attr(ex[i], 'role') !== 'combobox' && attr(ex[i], 'aria-haspopup') !== 'listbox') continue;
      var ref = (attr(ex[i], 'aria-controls') || attr(ex[i], 'aria-owns')).split(' ')[0];
      var pop = ref ? document.getElementById(ref) : null;
      if (pop && !pop.querySelector('[role=option],option,li')) return true;
    }
    return false;
  }

  // Until what the last action opened has content (emptyPopup), at most `ms`: asked again at most every 100 ms
  // while the page changes, never on a timer of its own.
  function filled(ms) {
    return new Promise(function (resolve) {
      var t0 = Date.now(), mo = null, cap = null, timer = null;
      function end(why) { if (mo) mo.disconnect(); clearTimeout(cap); clearTimeout(timer); resolve({ ok: true, why: why, ms: Date.now() - t0 }); }
      if (!emptyPopup()) return end('filled');
      cap = setTimeout(function () { end('max'); }, ms);
      mo = new MutationObserver(function () {
        if (timer) return;
        timer = setTimeout(function () { timer = null; if (!emptyPopup()) end('filled'); }, 100);
      });
      mo.observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ['aria-expanded'] });
    });
  }

  // The part of an <img>'s file that shows on screen, as fractions of the image (box.part: left, top, right, bottom),
  // for reading the words in it: what is drawn of it (object-fit and object-position in its content box), cut to
  // the viewport and to every ancestor that clips. Nothing set when none of it shows.
  function shownPart(el, r, box) {
    var s = getComputedStyle(el), bw = function (k) { return parseFloat(s[k]) || 0; };
    var cx = r.left + bw('borderLeftWidth') + bw('paddingLeft'), cy = r.top + bw('borderTopWidth') + bw('paddingTop');
    var cw = r.right - bw('borderRightWidth') - bw('paddingRight') - cx, ch = r.bottom - bw('borderBottomWidth') - bw('paddingBottom') - cy;
    var nw = el.naturalWidth, nh = el.naturalHeight;
    if (!(nw > 0 && nh > 0 && cw > 0 && ch > 0)) return;
    var fit = s.objectFit || 'fill', w = cw, h = ch;
    if (fit !== 'fill') {
      var k = fit === 'none' ? 1 : fit === 'cover' ? Math.max(cw / nw, ch / nh) : Math.min(cw / nw, ch / nh);
      if (fit === 'scale-down') k = Math.min(1, k);
      w = nw * k; h = nh * k;
    }
    var pos = String(s.objectPosition || '50% 50%').split(/\s+/);
    function at(v, free) { return /%$/.test(v) ? free * parseFloat(v) / 100 : (parseFloat(v) || 0); }
    var dx = cx + at(pos[0] || '50%', cw - w), dy = cy + at(pos[1] || '50%', ch - h);
    var l = Math.max(dx, cx, 0), t = Math.max(dy, cy, 0);
    var rt = Math.min(dx + w, cx + cw, window.innerWidth), bt = Math.min(dy + h, cy + ch, window.innerHeight);
    for (var p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      var ps = getComputedStyle(p);
      if (ps.overflowX === 'visible' && ps.overflowY === 'visible') continue;
      var q = p.getBoundingClientRect();
      if (ps.overflowX !== 'visible') { l = Math.max(l, q.left); rt = Math.min(rt, q.right); }
      if (ps.overflowY !== 'visible') { t = Math.max(t, q.top); bt = Math.min(bt, q.bottom); }
    }
    if (rt - l < 1 || bt - t < 1) return;
    box.part = [(l - dx) / w, (t - dy) / h, (rt - dx) / w, (bt - dy) / h];
  }

  function act(epoch, id, action, a) {
    try {
      if (epoch !== EPOCH) return { ok: false, error: 'stale handle' };
      // What the page saw of a tap is asked of the page, not the element: a suggestion tapped is gone once picked.
      if (action === 'delivered') return delivered();
      var el = id === 0 ? docScroller(document) : byId(id);  // 0: the document itself (a frame's own scroll)
      if (!el) return { ok: false, error: 'stale handle' };
      a = a || {};
      switch (action) {
        case 'prepare': return prepare(el);
        case 'aim': return aim(el, a);
        case 'rect': return frameOrigin(el);
        case 'box': {
          // Where the element is drawn now, for a picture of it: CSS px in the viewport (vx, vy) and in the
          // document (x, y), with the viewport's size, so the host can cut it out of a capture of the view
          // or ask DevTools for exactly that clip, bounds and picture from the same instant.
          var r = el.getBoundingClientRect();
          var box = { ok: true, vx: r.left, vy: r.top, x: r.left + window.scrollX, y: r.top + window.scrollY, w: r.width, h: r.height,
                      vw: window.innerWidth, vh: window.innerHeight, dpr: window.devicePixelRatio || 1 };
          // An <img> names its source too: the browser holds the original in its cache, better than any crop.
          if (el.localName === 'img' && (el.currentSrc || el.src)) {
            box.src = el.currentSrc || el.src; box.nw = el.naturalWidth; box.nh = el.naturalHeight; box.img = true;
            if (a && a.visible) shownPart(el, r, box);
          } else {
            var own = el.ownerDocument;
            var bg = /url\(["']?([^"')]+)["']?\)/.exec(own.defaultView.getComputedStyle(el).backgroundImage || '');
            if (bg) { try { box.src = new URL(bg[1], own.baseURI).href; } catch (e) { /* unparsable */ } }
          }
          return box;
        }
        case 'click': return jsClick(el);
        case 'set_text':
          if (!(el.localName === 'input' || el.localName === 'textarea' || el.isContentEditable)) return { ok: false, error: 'not a text field' };
          var kind = el.localName === 'input' ? String(el.type || 'text').toLowerCase() : '', text = String(a.text);
          if (DATELIKE[kind] && a.at) return { ok: false, error: 'a ' + kind + ' field takes a whole value: type all of it' };
          if (DATELIKE[kind] && text) return setDate(el, kind, text);
          // `at` (the host's fallback for adding to a field when keys did nothing): the whole text, written once.
          if (a.at && isRich(el)) {  // a rich editor keeps its lines and formatting: the words go in at the caret
            el.focus();
            placeCaret(el, a.at);
            var put = false;
            try { put = el.ownerDocument.execCommand('insertText', false, text); } catch (e) { /* disabled */ }
            if (put) return { ok: true, via: 'web_set_text', now: textOf(el) };
          }
          if (a.at) text = a.at === 'start' ? text + textOf(el) : textOf(el) + text;
          return { ok: true, via: 'web_set_text', now: setValue(el, text) };
        case 'field': return fieldFor(el, a);
        case 'readback': return readBack(el, a);
        case 'keyed': return keyed(el, a);
        case 'select': return choose(el, a);
        case 'focus': el.focus(); return { ok: isFocused(el), via: 'web_focus', text_field: el.localName === 'input' || el.localName === 'textarea' || !!el.isContentEditable };
        case 'submit': return submit(el);
        case 'scroll': return scrollEl(el, a.dir);
        case 'slider': {
          var sl = sliderOf(el);
          if (sl) { var oh = otherHandles(el); if (oh.length) sl.others = oh; }
          return sl ? { ok: true, slider: sl, focused: isFocused(el) } : { ok: false, error: 'not a slider' };
        }
        case 'set_range': return setRange(el, a.value);
        case 'where': {  // is the element still in the page, and on screen (for the result line after an action)
          var ab = absRect(el, docCtx(el));
          return { ok: true, connected: true, shown: ab[2] > ab[0] && ab[3] > ab[1] && !!inter(ab, [0, 0, top.innerWidth, top.innerHeight]) };
        }
        default: return { ok: false, error: 'unknown web action ' + action };
      }
    } catch (e) {
      return { ok: false, error: 'js: ' + (e && e.message || e) };
    }
  }

  var api = { v: VERSION, epoch: EPOCH, adopt: adopt, dump: dump, text: pageText, act: act, scrollPage: scrollPage, paneState: paneState, settle: settle, filled: filled, openPopup: openPopup };
  try { Object.defineProperty(top, '__relay', { value: api, configurable: true }); } catch (e) { top.__relay = api; }
  return api;
})()
