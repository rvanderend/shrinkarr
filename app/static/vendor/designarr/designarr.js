// Designarr: small helpers that go with the CSS. Plain ES module, no build step, no dependencies.
//   import { I, icon, initTheme, toast, drawer, chipMenus } from './designarr.js';

export const $ = (s, el = document) => el.querySelector(s);
export const $$ = (s, el = document) => [...el.querySelectorAll(s)];
export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
};

// --- icons (Lucide style: 24×24, stroke 2, round caps) ------------------------------------
const ic = (p, extra = '') => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" ${extra}>${p}</svg>`;
export const I = {
  search: ic('<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>'),
  sun: ic('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
  moon: ic('<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>'),
  auto: ic('<circle cx="12" cy="12" r="9"/><path d="M12 3v18" /><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>'),
  check: ic('<path d="M20 6 9 17l-5-5"/>', 'stroke-width="3"'),
  x: ic('<path d="M18 6 6 18M6 6l12 12"/>'),
  play: ic('<path d="m6 3 14 9-14 9z"/>'),
  pause: ic('<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>'),
  up: ic('<path d="m18 15-6-6-6 6"/>'),
  trash: ic('<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/>'),
  retry: ic('<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>'),
  download: ic('<path d="M12 3v12M7 10l5 5 5-5"/><path d="M5 21h14"/>'),
  refresh: ic('<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>'),
  select: ic('<rect x="3" y="3" width="18" height="18" rx="4"/><path d="m8 12 3 3 5-6"/>'),
  chev: ic('<path d="m9 18 6-6-6-6"/>'),
  chevDown: ic('<path d="m6 9 6 6 6-6"/>', 'stroke-width="2.4"'),
  back: ic('<path d="m15 18-6-6 6-6"/>'),
  film: ic('<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M7 3v18M17 3v18M3 7.5h4M3 12h18M3 16.5h4M17 7.5h4M17 16.5h4"/>'),
  inbox: ic('<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z"/>'),
  clock: ic('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'),
  flask: ic('<path d="M9 3h6M10 3v6L4.5 18.5A2 2 0 0 0 6.2 21h11.6a2 2 0 0 0 1.7-2.5L14 9V3"/><path d="M7 15h10"/>'),
  plus: ic('<path d="M12 5v14M5 12h14"/>'),
  lock: ic('<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>'),
  logout: ic('<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>'),
  link: ic('<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>'),
  copy: ic('<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>'),
  globe: ic('<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>'),
  info: ic('<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>'),
  alert: ic('<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>'),
  settings: ic('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>'),
  edit: ic('<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>'),
  external: ic('<path d="M15 3h6v6M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'),
  arrowUp: ic('<path d="M12 19V5M5 12l7-7 7 7"/>'),
  arrowDown: ic('<path d="M12 5v14M19 12l-7 7-7-7"/>'),
  box: ic('<path d="M21 8 12 3 3 8v8l9 5 9-5z"/><path d="m3 8 9 5 9-5M12 13v8"/>'),
  trendDown: ic('<path d="m22 17-8.5-8.5-5 5L2 7"/><path d="M16 17h6v-6"/>'),
};
/** icon('check', 14) → svg string with an explicit size. */
export const icon = (name, size) => (size ? I[name].replace('<svg', `<svg width="${size}" height="${size}"`) : I[name]);

// --- theme: auto → light → dark ---------------------------------------------------------------
// Put this in <head> before the CSS loads, so there is no flash:
//   <script>try{const t=JSON.parse(localStorage.getItem('theme'));if(t==='light'||t==='dark')document.documentElement.dataset.theme=t}catch(e){}</script>
const THEMES = ['auto', 'light', 'dark'];
/** initTheme(button, {auto:'Automatisch', light:'Licht', dark:'Donker'}) wires up a theme button (.icon-btn). */
export function initTheme(btn, labels = { auto: 'Theme: automatic', light: 'Theme: light', dark: 'Theme: dark' }) {
  const apply = () => {
    const th = store.get('theme', 'auto');
    if (th === 'auto') delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = th;
    if (!btn) return;
    btn.innerHTML = th === 'light' ? I.sun : th === 'dark' ? I.moon : I.auto;
    btn.title = labels[th]; btn.setAttribute('aria-label', labels[th]);
  };
  btn?.addEventListener('click', () => {
    store.set('theme', THEMES[(THEMES.indexOf(store.get('theme', 'auto')) + 1) % THEMES.length]);
    apply();
  });
  apply();
}

// --- toasts -----------------------------------------------------------------------------------
/** toast('Opgeslagen', 'good' | 'bad' | 'warn' | '') — needs <div class="toasts" id="toasts"></div>. */
export function toast(msg, kind = '', ms = 4500) {
  let box = $('#toasts');
  if (!box) { box = Object.assign(document.createElement('div'), { id: 'toasts', className: 'toasts' }); document.body.append(box); }
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.setAttribute('role', kind === 'bad' ? 'alert' : 'status');
  el.textContent = msg;
  box.append(el);
  setTimeout(() => el.remove(), ms);
}

// --- drawer -----------------------------------------------------------------------------------
// <div class="drawer-backdrop" id="drawer-backdrop" hidden></div>
// <aside class="drawer" id="drawer" role="dialog" aria-modal="true" hidden></aside>
export const drawer = {
  onclose: null,
  open(html) {
    const d = $('#drawer');
    if (html != null) d.innerHTML = html;
    d.hidden = false; $('#drawer-backdrop').hidden = false; document.body.style.overflow = 'hidden';
    d.querySelector('.close-btn, [data-close]')?.addEventListener('click', () => drawer.close());
    return d;
  },
  close() {
    const d = $('#drawer');
    if (!d || d.hidden) return;
    d.hidden = true; $('#drawer-backdrop').hidden = true; document.body.style.overflow = '';
    drawer.onclose?.();
  },
  get isOpen() { return !!$('#drawer') && !$('#drawer').hidden; },
};
document.addEventListener('click', (e) => { if (e.target.id === 'drawer-backdrop') drawer.close(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('.chip-menu:not([hidden])')) drawer.close(); });

// --- filter chips ---------------------------------------------------------------------------------
/**
 * chip({key, title, options: [[value, label], …], value, active, removeLabel}) → html for one filter chip.
 * With a mouse it opens its own menu (a native <select> list can't be styled); on touch screens it keeps
 * the native picker (the iOS wheel). Wire a container once with chipMenus(container, onChange).
 */
export function chip({ key, title, options, value, active = false, removeLabel = 'Remove filter' }) {
  const native = matchMedia('(pointer: coarse)').matches;
  const cur = (options.find(([v]) => v === value) || options[0])[1];
  const pick = native
    ? `<label class="chip" title="${esc(title)}"><span>${esc(cur)}</span>${I.chevDown}
      <select data-k="${esc(key)}" aria-label="${esc(title)}">${options.map(([v, l]) => `<option value="${esc(v)}" ${v === value ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></label>`
    : `<button class="chip" data-k="${esc(key)}" title="${esc(title)}" aria-label="${esc(title)}: ${esc(cur)}" aria-haspopup="listbox" aria-expanded="false"><span>${esc(cur)}</span>${I.chevDown}</button>
    <div class="chip-menu" role="listbox" aria-label="${esc(title)}" hidden>${options.map(([v, l]) => `<button role="option" data-k="${esc(key)}" data-v="${esc(v)}" aria-selected="${v === value}">${esc(l)}${I.check}</button>`).join('')}</div>`;
  return `<span class="chip-group ${active ? 'on' : ''}">${pick}${active ? `<button class="chip-x" data-k="${esc(key)}" data-v="" aria-label="${esc(removeLabel)}">${I.x}</button>` : ''}</span>`;
}

function closeChipMenu(refocus = false) {
  const menu = $('.chip-menu:not([hidden])'); if (!menu) return;
  const c = menu.previousElementSibling;
  menu.hidden = true; c.setAttribute('aria-expanded', 'false');
  if (refocus) c.focus();
}
function toggleChipMenu(c, open) {
  const menu = c.nextElementSibling, wasOpen = !menu.hidden;
  closeChipMenu();
  if (wasOpen && !open) return;
  menu.hidden = false; c.setAttribute('aria-expanded', 'true');
  menu.classList.remove('end');
  if (menu.getBoundingClientRect().right > document.documentElement.clientWidth - 8) menu.classList.add('end');
  (menu.querySelector('[aria-selected="true"]') || menu.firstElementChild).focus();
}
document.addEventListener('pointerdown', (e) => { if (!e.target.closest('.chip-group')) closeChipMenu(); });

/** chipMenus(el, (key, value) => …): value '' means the chip's × was pressed. */
export function chipMenus(el, onChange) {
  el.addEventListener('change', (e) => { if (e.target.dataset.k) onChange(e.target.dataset.k, e.target.value); });
  el.addEventListener('click', (e) => {
    const c = e.target.closest('button.chip');
    if (c) { toggleChipMenu(c); return; }
    const o = e.target.closest('.chip-menu [role="option"], .chip-x');
    if (!o) return;
    closeChipMenu();
    onChange(o.dataset.k, o.dataset.v);
  });
  el.addEventListener('keydown', (e) => {
    const menu = e.target.closest('.chip-menu');
    if (e.key === 'ArrowDown' && e.target.matches('button.chip')) { e.preventDefault(); toggleChipMenu(e.target, true); return; }
    if (!menu) return;
    const items = [...menu.querySelectorAll('[role="option"]')], i = items.indexOf(e.target);
    const go = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: items.length - 1 }[e.key];
    if (go !== undefined) { e.preventDefault(); items[(go + items.length) % items.length].focus(); }
    else if (e.key === 'Escape') { e.stopPropagation(); closeChipMenu(true); }
    else if (e.key === 'Tab') closeChipMenu();
  });
}

// --- modal ----------------------------------------------------------------------------------------
/**
 * modal(html, {wide, onclose}) → {el, close}: opens a native <dialog class="modal"> (Esc, focus trap and backdrop
 * come with it). html is the inside: .modal-head, .modal-body, .modal-foot. [data-close] and a click on the
 * backdrop close it; the dialog is removed after closing. For a short form or a confirmation; details go in the drawer.
 */
export function modal(html, { wide = false, onclose } = {}) {
  const d = document.createElement('dialog');
  d.className = 'modal' + (wide ? ' wide' : '');
  d.innerHTML = html;
  document.body.append(d);
  const prev = document.body.style.overflow;
  document.body.style.overflow = 'hidden';
  d.addEventListener('click', (e) => { if (e.target === d || e.target.closest('[data-close]')) d.close(); });
  d.addEventListener('close', () => { d.remove(); document.body.style.overflow = prev; onclose?.(); });
  d.tabIndex = -1;
  d.showModal();
  // no [autofocus] inside: focus the dialog itself, not the first button (that would show a focus ring on ×)
  if (!d.querySelector('[autofocus]')) d.focus();
  return { el: d, close: () => d.close() };
}

/**
 * confirmModal({title, text, ok, cancel, danger}) → Promise<boolean>: a confirmation in a modal, in place of confirm().
 */
export function confirmModal({ title, text = '', ok = 'OK', cancel = 'Cancel', danger = false }) {
  return new Promise((resolve) => {
    let yes = false;
    const m = modal(`<div class="modal-head"><h2>${esc(title)}</h2></div>
      ${text ? `<div class="modal-body"><p style="margin:0">${esc(text)}</p></div>` : ''}
      <div class="modal-foot"><button class="btn ghost" data-close>${esc(cancel)}</button><button class="btn ${danger ? 'danger' : 'primary'}" data-ok>${esc(ok)}</button></div>`,
      { onclose: () => resolve(yes) });
    m.el.querySelector('[data-ok]').addEventListener('click', () => { yes = true; m.close(); });
  });
}

// --- donut and ring -------------------------------------------------------------------------------
/** donut([{value, color}], {size, stroke}) → svg for .donut; segments are drawn in order from the top. */
export function donut(parts, { size = 120, stroke = 14, track = 'rgba(255,255,255,.18)' } = {}) {
  const r = (size - stroke) / 2, c = 2 * Math.PI * r, total = parts.reduce((s, p) => s + p.value, 0) || 1;
  let off = 0;
  const segs = parts.map((p) => {
    const len = (p.value / total) * c;
    const s = `<circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${p.color}" stroke-width="${stroke}" stroke-dasharray="${len} ${c - len}" stroke-dashoffset="${-off}"/>`;
    off += len; return s;
  }).join('');
  return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-hidden="true" style="transform:rotate(-90deg)"><circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${track}" stroke-width="${stroke}"/>${segs}</svg>`;
}
/** ring(0.42) → small progress ring (on a dark overlay). */
export function ring(p, label = Math.round(p * 100) + '%') {
  const c = 2 * Math.PI * 27;
  return `<div class="ring"><svg viewBox="0 0 64 64"><circle class="bg" cx="32" cy="32" r="27"/><circle class="fg" cx="32" cy="32" r="27" stroke-dasharray="${c}" stroke-dashoffset="${c * (1 - p)}"/></svg>${esc(label)}</div>`;
}
