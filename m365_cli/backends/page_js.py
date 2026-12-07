"""JavaScript snippets run inside the Copilot page. Each one was tested on the real
copilot.cloud.microsoft page (Dec 2026) before being put here."""

# Installed on every page load: capture what the Copy button writes instead of using the clipboard.
CLIPBOARD_HOOK = r"""
(() => {
  if (window.__ccliHooked) return;
  window.__ccliHooked = true;
  window.__ccliCap = null;
  const cb = navigator.clipboard;
  if (!cb) return;
  cb.writeText = async (t) => { window.__ccliCap = (t === undefined || t === null) ? '' : String(t); };
  cb.write = async (items) => {
    let plain = '';
    for (const it of items) {
      if (it.types.includes('text/plain')) plain = await (await it.getType('text/plain')).text();
    }
    window.__ccliCap = plain;
  };
})();
"""

# Replace the whole input box content with `text` via a synthetic paste (Lexical editor).
PASTE_JS = r"""
async ([sel, text]) => {
  const el = document.querySelector(sel);
  if (!el) return -1;
  el.focus();
  // select everything already in the box so the paste replaces it (execCommand does not work here)
  const range = document.createRange();
  range.selectNodeContents(el);
  const s = window.getSelection();
  s.removeAllRanges();
  s.addRange(range);
  await new Promise(r => setTimeout(r, 100));
  const dt = new DataTransfer();
  dt.setData('text/plain', text);
  el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
  // the editor renders asynchronously: wait until the text shows up before measuring
  await new Promise(r => setTimeout(r, 300));
  for (let i = 0; i < 20 && el.innerText.trim().length < 2; i++) await new Promise(r => setTimeout(r, 100));
  return el.innerText.replace(/[​‌]/g, '').trim().length;
}
"""

# Length of the text in the input box (zero-width characters removed, trimmed).
INPUT_LEN_JS = r"""
(sel) => {
  const el = document.querySelector(sel);
  return el ? el.innerText.replace(/[\u200b\u200c]/g, '').trim().length : -1;
}
"""

# Clear the input box.
CLEAR_JS = r"""
async (sel) => {
  const el = document.querySelector(sel);
  if (!el) return false;
  el.focus();
  const range = document.createRange();
  range.selectNodeContents(el);
  const s = window.getSelection();
  s.removeAllRanges();
  s.addRange(range);
  el.dispatchEvent(new InputEvent('beforeinput', {inputType: 'deleteContentBackward', bubbles: true, cancelable: true}));
  await new Promise(r => setTimeout(r, 200));
  return el.innerText.replace(/[\u200b\u200c]/g, '').trim() === '';
}
"""

# Click the Copy button that belongs to the NEWEST reply and return what it tried to put on the clipboard.
# Ownership by DOM position: a button inside the newest reply's [role=article] (else anywhere in the page)
# that is inside or follows the newest response element. No such button yet (it renders late) -> null.
COPY_LAST_JS = r"""
async ([copySels, respSels]) => {
  window.__ccliCap = null;
  let resp = null;
  for (const s of respSels) { const a = document.querySelectorAll(s); if (a.length) { resp = a[a.length - 1]; break; } }
  if (!resp) return null;
  const scope = resp.closest('[role=article]') || document;
  let btns = [];
  for (const s of copySels) { btns = [...scope.querySelectorAll(s)]; if (btns.length) break; }
  btns = btns.filter(b => resp.contains(b) || (resp.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING));
  if (!btns.length) return null;
  btns[btns.length - 1].click();
  for (let i = 0; i < 30 && window.__ccliCap === null; i++) await new Promise(r => setTimeout(r, 100));
  return window.__ccliCap;
}
"""

# Fallback: reply text straight from the DOM (may miss lines of very long code blocks).
DOM_TEXT_JS = r"""
(sels) => {
  let el = null;
  for (const s of sels) { const a = document.querySelectorAll(s); if (a.length) { el = a[a.length - 1]; break; } }
  if (!el) return '';
  const clone = el.cloneNode(true);
  clone.querySelectorAll('[aria-label="Code editor"]').forEach(ed => {
    const lines = [...ed.querySelectorAll('[data-line-index]')].map(d => d.textContent);
    ed.replaceWith(document.createTextNode('\n' + lines.join('\n') + '\n'));
  });
  clone.querySelectorAll('button, style, script').forEach(n => n.remove());
  clone.style.position = 'fixed'; clone.style.left = '-99999px';
  document.body.appendChild(clone);
  const t = clone.innerText;
  clone.remove();
  return t;
}
"""

# Pick a model in the "Model Selector" menu (top-level items and Claude/GPT submenus).
SELECT_MODEL_JS = r"""
async (name) => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const want = norm(name);
  const esc = () => { const t = document.activeElement || document.body;
    t.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', code: 'Escape', keyCode: 27, bubbles: true})); };
  const closeAll = async () => { for (let i = 0; i < 3 && document.querySelector('[role="menu"]'); i++) { esc(); await sleep(150); } };
  // The picker's label is localised ("Opus 5.5, Model Selector" / "..., Bộ chọn mô hình"), so match the
  // label suffix in several languages, then fall back to a menu button whose text is a known model name.
  const LABEL = /model selector|model picker|bộ chọn mô hình|chọn mô hình|mô hình|modell|modèle|modelo/i;
  const NAMES = /^(auto|tự động|quick response|phản hồi nhanh|think deeper|suy nghĩ sâu hơn|sonnet|opus|gpt|claude)\b/i;
  const menuBtns = () => [...document.querySelectorAll('button[aria-haspopup="menu"]')];
  const findBtn = () => menuBtns().find(b => LABEL.test(b.getAttribute('aria-label') || ''))
    || menuBtns().find(b => NAMES.test((b.innerText || b.getAttribute('aria-label') || '').trim()));
  const current = () => {
    const b = findBtn(); if (!b) return null;
    const label = (b.getAttribute('aria-label') || '').trim();
    return (label.includes(',') ? label.split(',')[0] : (b.innerText || label)).trim();
  };
  let btn = null;
  for (let i = 0; i < 75 && !(btn = findBtn()); i++) await sleep(200);
  if (!btn) return {ok: false, error: 'no model selector button',
    buttons: menuBtns().map(b => (b.getAttribute('aria-label') || b.innerText || '').trim().slice(0, 60)),
    lang: document.documentElement.lang, url: location.href};
  if (norm(current()) === want) return {ok: true, model: current(), changed: false};
  if (btn.getAttribute('aria-expanded') !== 'true') btn.click();
  const seen = new Set();
  const options = () => [...document.querySelectorAll('[role="menu"] [role="menuitemradio"]')];
  const pick = () => { const o = options(); o.forEach(e => seen.add(e.innerText.split('\n')[0].trim()));
    return o.find(e => norm(e.innerText.split('\n')[0]) === want); };
  let opt = null;
  for (let i = 0; i < 15 && !(opt = pick()); i++) await sleep(100);
  if (!opt) {
    const subs = [...document.querySelectorAll('[role="menu"] [role="menuitem"][aria-haspopup="menu"]')];
    for (const s of subs) {
      s.click();
      for (let i = 0; i < 10 && !(opt = pick()); i++) await sleep(100);
      if (opt) break;
    }
  }
  if (!opt) { await closeAll(); return {ok: false, error: 'model not found', available: [...seen]}; }
  if (opt.getAttribute('aria-disabled') === 'true') { await closeAll(); return {ok: false, error: 'disabled', model: current()}; }
  opt.click();
  for (let i = 0; i < 20 && norm(current()) !== want; i++) await sleep(100);
  await closeAll();
  return {ok: norm(current()) === want, model: current(), changed: true};
}
"""

# Is any element matching one of the selectors visible?
ANY_VISIBLE_JS = r"""
(sels) => sels.some(s => [...document.querySelectorAll(s)].some(e => e.offsetParent !== null))
"""

# One round trip per poll: newest reply, whether Copilot is still writing, number of Copy buttons,
# and the text of a notice card (or null).
STATE_JS = r"""
([respSels, stopSels, copySels, noticeSels, noticeContentSels, sentinelSels]) => {
  // the chat list is virtualized: keep the newest message rendered by scrolling the bottom sentinel into view
  for (const s of (sentinelSels || [])) {
    const all = document.querySelectorAll(s);
    if (all.length) { all[all.length - 1].scrollIntoView(); break; }
  }
  let reply = null;
  for (const s of respSels) {
    const all = [...document.querySelectorAll(s)].filter(e => e.innerText.trim());   // empty placeholders are no reply
    if (all.length) {
      const el = all[all.length - 1];
      reply = {id: el.getAttribute('data-message-id'), text: el.innerText};   // id: real id or null
      break;
    }
  }
  const stop = stopSels.some(s => [...document.querySelectorAll(s)].some(e => e.offsetParent !== null));
  let copies = 0;
  for (const s of copySels) { copies = document.querySelectorAll(s).length; if (copies) break; }
  // a notice card (e.g. "used your priority access ...") is a Copilot message without a markdown reply
  let notice = null;
  let card = null;
  for (const s of (noticeSels || [])) {
    const all = document.querySelectorAll(s);
    if (all.length) { card = all[all.length - 1]; break; }   // first selector that matches wins (order = preference)
  }
  if (card && card.classList.contains('fai-CopilotMessage') && !respSels.some(s => [...card.querySelectorAll(s)].some(e => e.innerText.trim()))) {
    let content = null;
    for (const s of (noticeContentSels || [])) { content = card.querySelector(s); if (content) break; }
    notice = content ? content.innerText.trim()
                     : card.innerText.replace(/^\s*Copilot said:\s*\n?/i, '').trim();
  }
  // activity signature of the newest Copilot message (reasoning blocks grow before any markdown reply exists)
  let activity = null;
  const arts = document.querySelectorAll('[role=article].fai-CopilotMessage');
  if (arts.length) {
    const t = arts[arts.length - 1].innerText;
    activity = t.length + ':' + t.slice(-120);
  }
  return {reply, stop, copies, notice, activity};
}
"""

# Diagnostic DOM summary for debug dumps: where the quota-notice text sits (ancestor chains), the last
# articles and the data-testid vocabulary of the page. Only called on failure paths.
DOM_SUMMARY_JS = r"""
(patterns) => {
  const pats = (patterns || []).filter(Boolean).map(p => p.toLowerCase());
  const describe = e => {
    let d = e.tagName.toLowerCase();
    if (e.id) d += '#' + e.id;
    const cls = [...e.classList].slice(0, 6);
    if (cls.length) d += '.' + cls.join('.');
    for (const a of ['data-testid', 'role']) if (e.getAttribute(a)) d += '[' + a + '=' + e.getAttribute(a) + ']';
    return d;
  };
  const hasPat = e => { const t = (e.innerText || '').toLowerCase(); return pats.some(p => t.includes(p)); };
  const hits = [...document.querySelectorAll('body *')].filter(e => hasPat(e) && ![...e.children].some(hasPat));
  const chains = hits.slice(-6).map(e => {
    const chain = [];
    for (let n = e; n && n.nodeType === 1 && chain.length < 16; n = n.parentElement) chain.push(describe(n));
    return {text: (e.innerText || '').trim().slice(0, 300), chain};
  });
  const articles = [...document.querySelectorAll('[role=article]')].slice(-4)
    .map(e => ({el: describe(e), text: (e.innerText || '').trim().slice(0, 400)}));
  const testids = [...new Set([...document.querySelectorAll('[data-testid]')].map(e => e.getAttribute('data-testid')))].slice(0, 300);
  return {url: location.href, chains, articles, testids};
}
"""

# Microsoft "Pick an account" page: click the tile of an account that is already signed in.
# Never types anything; returns what it clicked (or null when no suitable tile is shown).
PICK_ACCOUNT_JS = r"""
(account) => {
  const want = (account || '').trim().toLowerCase();
  const tiles = [...document.querySelectorAll('[data-test-id], [role="button"], .table[role], .tile')]
    .filter(e => e.offsetParent !== null && /@/.test(e.innerText || e.getAttribute('data-test-id') || ''));
  let tile = want ? tiles.find(e => ((e.getAttribute('data-test-id') || '') + ' ' + (e.innerText || '')).toLowerCase().includes(want)) : null;
  if (!tile && !want) tile = tiles[0];
  if (!tile) return null;
  tile.click();
  return ((tile.getAttribute('data-test-id') || tile.innerText || '').split('\n').find(l => /@/.test(l)) || '').trim();
}
"""
