// Shared helpers: DOM, storage, translation, formatting, icons and the API.
import { DICT } from './i18n.js';
import { $, $$, esc, store, I as ICONS, icon, toast, drawer } from './vendor/designarr/designarr.js';

export { $, $$, esc, store, icon, toast, drawer };

// --- language ------------------------------------------------------------------
let LANG = store.get('lang', null) || ((navigator.language || 'en').toLowerCase().startsWith('nl') ? 'nl' : 'en');
export const lang = () => LANG;
export function setLang(l) {
  LANG = DICT[l] ? l : 'en';
  store.set('lang', LANG);
  document.documentElement.lang = LANG;
  buildFormats();
}
/** t('key', {n: 3}) → text with {n} filled in. Keys ending in a count pick `key.one` when n === 1. */
export function t(key, vars = {}) {
  let s = DICT[LANG][key] ?? DICT.en[key];
  if (vars.n === 1 && (DICT[LANG][key + '.one'] ?? DICT.en[key + '.one'])) s = DICT[LANG][key + '.one'] ?? DICT.en[key + '.one'];
  if (s == null) return key;
  return s.replace(/\{(\w+)\}/g, (_, k) => (vars[k] ?? `{${k}}`));
}

// --- formatting ---------------------------------------------------------------
let nf0, nf1, nf2, LOCALE;
function buildFormats() {
  LOCALE = LANG === 'nl' ? 'nl-NL' : 'en-GB';
  nf0 = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 });
  nf1 = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  nf2 = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
setLang(LANG);
export const num = (v, d = 0) => (d === 2 ? nf2 : d === 1 ? nf1 : nf0).format(v);
export function bytes(b) {
  if (b == null || isNaN(b)) return '–';
  const a = Math.abs(b);
  if (a >= 1e12) return nf2.format(b / 1e12) + ' TB';
  if (a >= 1e9) return nf1.format(b / 1e9) + ' GB';
  if (a >= 1e6) return nf0.format(b / 1e6) + ' MB';
  return nf0.format(b / 1e3) + ' kB';
}
export function dur(s) {
  if (s == null || isNaN(s)) return '–';
  s = Math.max(0, Math.round(s));
  const h_ = t('unit.h'), d_ = t('unit.d');
  if (s < 60) return '<1 min';
  const m = Math.round(s / 60);
  if (m < 60) return m + ' min';
  const h = Math.floor(m / 60), mm = m % 60;
  if (h < 48) return `${h} ${h_}` + (mm ? ` ${mm} min` : '');
  const d = Math.floor(h / 24), hh = h % 24;
  return `${d} ${d_}` + (hh ? ` ${hh} ${h_}` : '');
}
export const savePct = (size, est) => (size > 0 ? Math.max(0, Math.round((1 - est / size) * 100)) : 0);
export const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString(LOCALE, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '');
export const clock = (ts) => new Date(ts * 1000).toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit' });
export const locale = () => LOCALE;
export const collate = (a, b) => a.localeCompare(b, LOCALE);

// --- icons: Designarr's, and one of our own ------------------------------------
ICONS.shrink = ICONS.box.replace(/<path.*<\/svg>/, '<path d="m15 15 6 6M15 21v-6h6M9 9 3 3M9 3v6H3M15 9l6-6M15 3v6h6M9 15l-6 6M9 21v-6H3"/></svg>');
export const I = ICONS;

// --- API and messages ----------------------------------------------------------
export const events = new EventTarget();
export async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', ...opts });
  if (r.status === 401 && !path.startsWith('/api/auth/')) {
    events.dispatchEvent(new Event('login'));
    throw new Error(t('login.required'));
  }
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch { /* not json */ }
    const err = new Error(t('err.' + msg) !== 'err.' + msg ? t('err.' + msg) : msg);
    err.status = r.status; err.code = msg;
    throw err;
  }
  return r.json();
}
export const put = (path, body) => api(path, { method: 'PUT', body: JSON.stringify(body) });
export const post = (path, body = {}) => api(path, { method: 'POST', body: JSON.stringify(body) });

/** Translates a stage code from the server; older Dutch stage texts are shown as they are. */
export const stage = (s) => (s ? (t('stage.' + s) !== 'stage.' + s ? t('stage.' + s) : s) : '');
export const presetLabel = (p) => t('preset.' + p);
