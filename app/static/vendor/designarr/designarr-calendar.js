// Designarr calendar: a month view with a list view. Optional; needs designarr.js next to it and designarr-calendar.css.
// It draws the days and tells you what was clicked. What a day contains and what opens is up to the app.
//
//   import { calendar } from './designarr-calendar.js';
//   const cal = calendar($('#cal'), {
//     kinds: { added: { label: 'Added', tone: 'good' }, soon: { label: 'Expected', tone: 'accent' } },   // tone: good | warn | bad | accent | ''
//     load: async (from, to) => ({ '2026-12-24': [{ kind: 'added', label: '3 added' }, { kind: 'soon', label: 'Show S01E02', plan: true }] }),
//     onOpen: (day, kind) => openMyDrawer(day, kind),   // kind is null when the day itself was clicked
//   });
//   cal.refresh();   // load the same month again, without flicker
//   cal.destroy();
//
// Options: lang ('nl-NL'; default: <html lang>), labels (own texts, see LABELS), max (entries per day, 4), firstDay (0 = Sunday,
// 1 = Monday) and key (prefix in localStorage for the view and the filter; give each calendar in an app its own).
// On a narrow screen it is always a list. In a list the days ahead come first, then the days behind, newest first.
import { $, $$, esc, I, store } from './designarr.js';

const LABELS = {
  en: { today: 'Today', tomorrow: 'Tomorrow', yesterday: 'Yesterday', prev: 'Previous month', next: 'Next month', month: 'Month', list: 'List',
    ahead: 'Coming up', now: 'Today and later', behind: 'Earlier', planned: 'planned', more: (n) => `${n} more`, empty: 'Nothing this month', filter: 'Show', view: 'View' },
  nl: { today: 'Vandaag', tomorrow: 'Morgen', yesterday: 'Gisteren', prev: 'Vorige maand', next: 'Volgende maand', month: 'Maand', list: 'Lijst',
    ahead: 'Komt eraan', now: 'Vandaag en later', behind: 'Eerder', planned: 'gepland', more: (n) => `nog ${n}`, empty: 'Niets in deze maand', filter: 'Tonen', view: 'Weergave' },
};
const pageLang = () => document.documentElement.lang || 'en';
const labelsFor = (lang) => LABELS[lang.slice(0, 2).toLowerCase()] || LABELS.en;
const NARROW = '(max-width: 760px)';

export const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
export const parseDay = (s) => new Date(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10));
const plus = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);

/** 'Today', 'Tomorrow', 'Yesterday' or '' for a day like '2026-12-24', in the language of the page. */
export function nearDay(day, labels = labelsFor(pageLang())) {
  const now = new Date();
  return { [isoDay(now)]: labels.today, [isoDay(plus(now, 1))]: labels.tomorrow, [isoDay(plus(now, -1))]: labels.yesterday }[day] || '';
}

export function calendar(el, { kinds, load, onOpen, lang = pageLang(), labels, max = 4, key = 'calendar', firstDay = 1 } = {}) {
  const T = { ...labelsFor(lang), ...labels }, narrow = matchMedia(NARROW), fmt = (o) => new Intl.DateTimeFormat(lang, o).format;
  const F = { title: fmt({ month: 'long', year: 'numeric' }), long: fmt({ weekday: 'long', day: 'numeric', month: 'long' }), short: fmt({ weekday: 'short' }), month: fmt({ month: 'short' }) };
  const cap = (s) => s[0].toUpperCase() + s.slice(1);
  const S = { at: new Date(new Date().getFullYear(), new Date().getMonth(), 1), days: {}, off: new Set(store.get(`${key}-off`, [])), view: store.get(`${key}-view`, 'month'), focus: null, turn: 0, error: '' };
  const isList = () => narrow.matches || S.view === 'list';
  const shown = (day) => (S.days[day] || []).filter((e) => !S.off.has(e.kind));
  const range = () => {  // the whole weeks around this month
    const from = plus(S.at, -((S.at.getDay() - firstDay + 7) % 7)), last = new Date(S.at.getFullYear(), S.at.getMonth() + 1, 0);
    return [from, plus(last, 6 - ((last.getDay() - firstDay + 7) % 7))];
  };
  const entry = (e, day) => `<button type="button" class="cal-ev ${kinds[e.kind]?.tone || ''} ${e.plan ? 'plan' : ''}" data-day="${day}" data-kind="${esc(e.kind)}" title="${esc(e.label)}${e.plan ? ` (${esc(T.planned)})` : ''}"><i></i><span>${esc(e.label)}</span></button>`;

  function month() {
    const [from, to] = range(), today = isoDay(new Date()), cells = [];
    for (let d = from; d <= to; d = plus(d, 1)) {
      const day = isoDay(d), ev = shown(day), fit = ev.length > max ? max - 1 : max, out = d.getMonth() !== S.at.getMonth();
      cells.push(`<div role="gridcell" class="cal-day ${out ? 'out' : ''} ${day === today ? 'today' : ''} ${day < today ? 'past' : ''}" ${day === today ? 'aria-current="date"' : ''}>
        <button type="button" class="cal-num" data-day="${day}" tabindex="${day === S.focus ? 0 : -1}" aria-label="${esc(F.long(d))}${ev.length ? `: ${esc(ev.map((e) => e.label).join(', '))}` : ''}"><span>${d.getDate()}</span></button>
        ${ev.slice(0, fit).map((e) => entry(e, day)).join('')}${ev.length > fit ? `<button type="button" class="cal-more" data-day="${day}">${esc(T.more(ev.length - fit))}</button>` : ''}</div>`);
    }
    const heads = [0, 1, 2, 3, 4, 5, 6].map((i) => `<div role="columnheader">${esc(F.short(plus(from, i)))}</div>`).join('');
    const rows = Array.from({ length: cells.length / 7 }, (_, i) => `<div role="row" class="cal-week">${cells.slice(i * 7, i * 7 + 7).join('')}</div>`).join('');
    return `<div class="cal-grid" role="grid" aria-label="${esc(F.title(S.at))}"><div role="row" class="cal-heads">${heads}</div>${rows}</div>`;
  }

  function list() {
    const today = isoDay(new Date()), m = isoDay(S.at).slice(0, 7);
    const days = Object.keys(S.days).filter((d) => d.startsWith(m) && shown(d).length).sort();
    const row = (day) => { const d = parseDay(day), near = nearDay(day, T);
      return `<div class="cal-row ${day === today ? 'today' : ''}"><button type="button" class="cal-date" data-day="${day}" aria-label="${esc(F.long(d))}"><b>${d.getDate()}</b><small>${esc(F.short(d))}</small></button>
        <div class="cal-evs">${near ? `<div class="cal-near">${esc(near)}</div>` : ''}${shown(day).map((e) => entry(e, day)).join('')}</div></div>`; };
    const ahead = days.filter((d) => d >= today), behind = days.filter((d) => d < today).reverse();
    const part = (title, L) => (L.length ? `<h2 class="section-title">${esc(title)}</h2><div class="card flush cal-list">${L.map(row).join('')}</div>` : '');
    if (!days.length) return `<div class="card empty">${I.clock}<p>${esc(S.error || T.empty)}</p></div>`;
    return part(ahead[0] === today ? T.now : T.ahead, ahead) + part(T.behind, behind);
  }

  function draw(focus) {
    const today = isoDay(new Date()), m = isoDay(S.at).slice(0, 7), now = today.startsWith(m), used = new Set(Object.values(S.days).flat().map((e) => e.kind));
    if (!S.focus?.startsWith(m)) S.focus = now ? today : isoDay(S.at);
    el.classList.add('cal');
    $('.cal-title', el).textContent = cap(F.title(S.at));
    $('[data-go="0"]', el).disabled = now;
    $$('.cal-view button', el).forEach((b) => { const on = b.dataset.v === S.view; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); });
    $('.cal-kinds', el).innerHTML = Object.entries(kinds).filter(([k]) => used.has(k)).map(([k, v]) => `<button type="button" class="cal-kind ${v.tone || ''}" data-k="${esc(k)}" aria-pressed="${!S.off.has(k)}"><i></i>${esc(v.label)}</button>`).join('');
    $('.cal-body', el).innerHTML = isList() ? list() : month();
    if (focus) $(`.cal-num[data-day="${S.focus}"]`, el)?.focus();
  }

  async function refresh(focus) {
    const turn = ++S.turn, [from, to] = range(), busy = setTimeout(() => el.classList.add('busy'), 150);
    try { const days = await load(isoDay(from), isoDay(to)); if (turn !== S.turn) return; S.days = days; S.error = ''; }
    catch (e) { if (turn !== S.turn) return; S.days = {}; S.error = e.message; }
    finally { clearTimeout(busy); if (turn === S.turn) el.classList.remove('busy'); }
    draw(focus);
  }
  function go(n, focus) {
    const now = new Date();
    S.at = n ? new Date(S.at.getFullYear(), S.at.getMonth() + n, 1) : new Date(now.getFullYear(), now.getMonth(), 1);
    S.days = {}; draw(); return refresh(focus);
  }

  el.innerHTML = `<div class="cal-head"><h2 class="cal-title" aria-live="polite"></h2><span class="spinner"></span><div class="cal-nav"><button type="button" class="icon-btn" data-go="-1" aria-label="${esc(T.prev)}" title="${esc(T.prev)}">${I.back}</button>
      <button type="button" class="btn sm" data-go="0">${esc(T.today)}</button><button type="button" class="icon-btn" data-go="1" aria-label="${esc(T.next)}" title="${esc(T.next)}">${I.chev}</button></div>
      <div class="seg cal-view" role="group" aria-label="${esc(T.view)}"><button type="button" data-v="month">${esc(T.month)}</button><button type="button" data-v="list">${esc(T.list)}</button></div></div>
    <div class="cal-kinds" role="group" aria-label="${esc(T.filter)}"></div><div class="cal-body"></div>`;

  const click = (e) => {
    const b = e.target.closest('button'); if (!b || !el.contains(b)) return;
    if (b.dataset.go) go(+b.dataset.go);
    else if (b.dataset.v) { S.view = b.dataset.v; store.set(`${key}-view`, S.view); draw(); }
    else if (b.dataset.k) { S.off[S.off.has(b.dataset.k) ? 'delete' : 'add'](b.dataset.k); store.set(`${key}-off`, [...S.off]); draw(); $(`.cal-kind[data-k="${b.dataset.k}"]`, el)?.focus(); }
    else if (b.dataset.day) { S.focus = b.dataset.day; onOpen?.(b.dataset.day, b.dataset.kind || null); }
  };
  const keys = (e) => {  // arrows walk over the days, Page Up and Page Down over the months
    if (!e.target.matches('.cal-num')) return;
    const n = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key], jump = { PageUp: -1, PageDown: 1 }[e.key];
    if (n === undefined && !jump) return;
    e.preventDefault();
    const d = parseDay(e.target.dataset.day), last = jump && new Date(d.getFullYear(), d.getMonth() + jump + 1, 0).getDate();
    const to = jump ? new Date(d.getFullYear(), d.getMonth() + jump, Math.min(d.getDate(), last)) : plus(d, n);
    S.focus = isoDay(to);
    const months = (to.getFullYear() - S.at.getFullYear()) * 12 + to.getMonth() - S.at.getMonth();
    if (months) go(months, true); else draw(true);
  };
  const resize = () => draw();
  el.addEventListener('click', click); el.addEventListener('keydown', keys); narrow.addEventListener('change', resize);
  draw(); refresh();
  return { refresh: () => refresh(), destroy() { S.turn++; el.removeEventListener('click', click); el.removeEventListener('keydown', keys); narrow.removeEventListener('change', resize); el.replaceChildren(); el.classList.remove('cal', 'busy'); } };
}
