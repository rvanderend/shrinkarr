// Shrinkarr web UI (no build step): library, detail panel, queue, history, login and routing.
import {
  $, $$, esc, store, t, lang, bytes, dur, num, savePct, when, clock, collate, I, icon, api, post, put, toast,
  events, stage, presetLabel, locale, drawer as panel,
} from './util.js';
import { calendar, isoDay, parseDay, nearDay } from './vendor/designarr/designarr-calendar.js';
import { renderSettings } from './settings.js';
import { renderWizard } from './wizard.js';

const posterOf = (kind, id) => `/api/cover/${kind === 'movie' ? 'radarr' : 'sonarr'}/${id}/poster`;

export const S = {
  route: 'library',
  lib: null,
  preset: store.get('preset', null),
  f: { q: '', type: 'all', show: 'todo', sort: 'savings', root: 'all', ...store.get('filters', {}) },
  selecting: false,
  selected: new Set(),
  jobs: null,
  detail: null,
  day: null, // the day that is open in the panel, from the calendar
  doneCount: null,
  lastDone: null,
  setupDone: true,
  auth: { enabled: false, loggedIn: true },
};

// --- static texts in index.html -------------------------------------------------
export function applyStaticTexts() {
  $$('[data-i18n]').forEach((el) => { el.textContent = t(el.dataset.i18n); });
  $$('[data-i18n-title]').forEach((el) => { el.title = t(el.dataset.i18nTitle); el.setAttribute('aria-label', t(el.dataset.i18nTitle)); });
  applyTheme();
}

// --- theme --------------------------------------------------------------------------
function applyTheme() {
  const th = store.get('theme', 'auto');
  if (th === 'auto') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = th;
  $('#theme-btn').innerHTML = th === 'light' ? I.sun : th === 'dark' ? I.moon : I.auto;
  $('#theme-btn').title = t('theme.' + th);
  $('#theme-btn').setAttribute('aria-label', t('theme.' + th));
}
$('#theme-btn').addEventListener('click', () => {
  const order = ['auto', 'light', 'dark'];
  store.set('theme', order[(order.indexOf(store.get('theme', 'auto')) + 1) % 3]);
  applyTheme();
});
$('#logout-btn').addEventListener('click', async () => {
  await post('/api/auth/logout');
  location.reload();
});

// --- routing --------------------------------------------------------------------------
const ROUTES = { queue: 'queue', wachtrij: 'queue', history: 'history', geschiedenis: 'history',
  settings: 'settings', instellingen: 'settings', setup: 'setup' };
function parseHash() {
  const parts = location.hash.replace(/^#\/?/, '').split('/');
  if (parts[0] === 'item') return { route: 'library', item: { kind: parts[1], id: +parts[2] } };
  return { route: ROUTES[parts[0]] || 'library' };
}
export async function route(force = false) {
  let { route: r, item } = parseHash();
  if (!S.setupDone && r !== 'setup') { location.hash = '#/setup'; return; }
  const changed = force || r !== S.route || !$('#view').dataset.route;
  S.route = r;
  document.body.classList.toggle('setup-mode', r === 'setup');
  $$('#tabs a').forEach((a) => a.classList.toggle('active', a.dataset.route === r));
  if (changed) {
    $('#view').dataset.route = r;
    if (r !== 'library') { S.selecting = false; S.selected.clear(); updateSelectionBar(); }
    const views = { library: renderLibrary, queue: renderQueue, history: renderHistory,
      settings: () => renderSettings(S), setup: () => renderWizard(S) };
    await views[r]();
    window.scrollTo(0, 0);
  }
  if (item) openDetail(item.kind, item.id); else closeDrawer(false);
}
window.addEventListener('hashchange', () => route());

// ==========================================================================
// Library
// ==========================================================================
export async function loadLibrary() {
  S.lib = await api('/api/library' + (S.preset ? `?preset=${S.preset}` : ''));
  if (!S.preset) S.preset = S.lib.preset;
}

async function renderLibrary() {
  const v = $('#view');
  if (!S.lib) {
    v.innerHTML = `<div class="empty"><div class="spinner"></div><p>${t('lib.loading')}</p></div>`;
    try { await loadLibrary(); } catch (e) { v.innerHTML = `<div class="empty">${t('lib.loadFailed', { err: esc(e.message) })}</div>`; return; }
  }
  if (!S.lib.configured) {
    v.innerHTML = `<div class="empty">${I.film}<p>${t('lib.notConfigured')}</p><a class="btn primary" href="#/setup">${t('lib.openSetup')}</a></div>`;
    return;
  }
  const f = S.f;
  v.innerHTML = `
    ${S.lib.error ? `<div class="banner warn">${esc(S.lib.error)}</div>` : ''}
    ${S.lib.roots.some((r) => !r.writable) ? `<div class="banner warn">${t('lib.readOnly', { list: S.lib.roots.filter((r) => !r.writable).map((r) => esc(r.label)).join(', ') })}</div>` : ''}
    <div class="lib-head">
      <section class="ringcard" id="lib-stats" aria-label="${t('lib.storage')}"></section>
      <div class="lib-controls">
        <div class="lib-search">
          <label class="field lg">${I.search}<input id="q" type="search" placeholder="${t('lib.search')}" aria-label="${t('lib.searchLabel')}" value="${esc(f.q)}" autocomplete="off"></label>
          <button class="icon-btn lg ${S.selecting ? 'on' : ''}" id="select-btn" aria-label="${t('lib.select')}" title="${t('lib.select')}">${I.select}</button>
          <button class="icon-btn lg" id="refresh-btn" aria-label="${t('lib.refresh')}" title="${t('lib.refreshTitle')}">${I.refresh}</button>
        </div>
        <div class="seg seg-full" id="type-seg">
          ${[['all', t('lib.all')], ['movie', t('lib.movies')], ['series', t('lib.series')]].map(([k, l]) => `<button data-v="${k}" class="${f.type === k ? 'on' : ''}">${l}</button>`).join('')}
        </div>
        <div class="chips" id="chips"></div>
      </div>
    </div>
    <div id="measure-note"></div>
    <div class="grid ${S.selecting ? 'selecting' : ''}" id="grid"></div>`;
  if (f.root !== 'all' && !S.lib.roots.some((r) => r.path === f.root)) f.root = 'all';
  renderChips();

  let tm;
  $('#q').addEventListener('input', (e) => { clearTimeout(tm); tm = setTimeout(() => { f.q = e.target.value; saveFilters(); updateGrid(); }, 120); });
  $('#type-seg').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    f.type = b.dataset.v; $$('#type-seg button').forEach((x) => x.classList.toggle('on', x === b)); saveFilters(); updateGrid();
  });
  const setChip = async (k, v) => {
    if (k === 'preset') {
      S.preset = v; store.set('preset', S.preset); renderChips(); await loadLibrary(); updateGrid(); return;
    }
    if (k === 'show') S.selected.clear();  // what can be selected depends on it
    f[k] = v; saveFilters(); renderChips(); updateGrid(); updateSelectionBar();
  };
  $('#chips').addEventListener('change', (e) => { if (e.target.dataset.k) setChip(e.target.dataset.k, e.target.value); });
  $('#chips').addEventListener('click', async (e) => {
    const chip = e.target.closest('button.chip');
    if (chip) { toggleChipMenu(chip); return; }
    const o = e.target.closest('.chip-menu [role="option"]');
    if (o) {
      const k = o.dataset.k;
      closeChipMenu(); await setChip(k, o.dataset.v);
      $(`#chips .chip[data-k="${k}"]`)?.focus();
      return;
    }
    const b = e.target.closest('.chip-x'); if (!b) return;
    f[b.dataset.k] = 'all'; saveFilters(); renderChips(); updateGrid();
  });
  $('#chips').addEventListener('keydown', (e) => {
    const menu = e.target.closest('.chip-menu');
    if (e.key === 'ArrowDown' && e.target.matches('button.chip')) { e.preventDefault(); toggleChipMenu(e.target, true); return; }
    if (!menu) return;
    const items = [...menu.querySelectorAll('[role="option"]')], i = items.indexOf(e.target);
    const go = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: items.length - 1 }[e.key];
    if (go !== undefined) { e.preventDefault(); items[(go + items.length) % items.length].focus(); }
    else if (e.key === 'Escape') { e.stopPropagation(); closeChipMenu(true); }
    else if (e.key === 'Tab') closeChipMenu();
  });
  $('#select-btn').addEventListener('click', () => {
    S.selecting = !S.selecting; if (!S.selecting) S.selected.clear();
    $('#select-btn').classList.toggle('on', S.selecting); $('#grid').classList.toggle('selecting', S.selecting);
    $$('.tile.selected').forEach((x) => x.classList.remove('selected')); updateSelectionBar();
  });
  $('#refresh-btn').addEventListener('click', async (e) => {
    const b = e.currentTarget; b.innerHTML = '<span class="spinner"></span>'; b.disabled = true;
    try { await post('/api/library/refresh'); await loadLibrary(); updateGrid(); toast(t('lib.refreshed'), 'good'); }
    catch (err) { toast(err.message, 'bad'); }
    b.innerHTML = I.refresh; b.disabled = false;
  });
  $('#grid').addEventListener('click', onTileClick);
  $('#grid').addEventListener('keydown', (e) => { if (e.key === 'Enter') onTileClick(e); });
  updateGrid();
}
function saveFilters() { store.set('filters', S.f); }

// Under "Shrink anyway" a tile shows the forced re-encode instead of the normal estimate (which is nothing).
const forceShown = (i) => S.f.show === 'force' && i.force;
// Under "Shrink anyway" selecting is for measuring several movies; elsewhere for shrinking them.
const selectable = (i) => (S.f.show === 'force' ? !!i.force && !i.force.measuring && !i.force.waiting : i.convertible > 0);
const shown = (i) => (forceShown(i) ? { estSize: i.force.estSize, estSeconds: 0 } : i);

function filtered() {
  const f = S.f, q = f.q.trim().toLowerCase();
  const items = S.lib.items.filter((i) =>
    (f.type === 'all' || i.kind === f.type)
    && (f.root === 'all' || i.root === f.root)
    && (!q || i.title.toLowerCase().includes(q))
    && (f.show === 'all' || (f.show === 'todo' && i.convertible > 0) || (f.show === 'efficient' && i.convertible === 0)
      || (f.show === 'force' && i.force) || (f.show === 'queued' && i.queued > 0) || (f.show === 'dts' && i.dts > 0)));
  const sv = (i) => i.size - shown(i).estSize;
  const sorters = {
    savings: (a, b) => sv(b) - sv(a),
    size: (a, b) => b.size - a.size,
    pct: (a, b) => sv(b) / b.size - sv(a) / a.size,
    quick: (a, b) => sv(b) / (shown(b).estSeconds || 1e9) - sv(a) / (shown(a).estSeconds || 1e9),
    name: (a, b) => collate(a.sortTitle, b.sortTitle),
  };
  return items.sort(sorters[f.sort] || sorters.savings);
}

function rootOptions() {
  const roots = S.lib.roots || [];
  const dup = (l) => roots.filter((r) => r.label === l).length > 1;
  return roots.map((r) => [r.path, dup(r.label) ? `${r.label} (${r.app === 'radarr' ? 'Radarr' : 'Sonarr'})` : r.label]);
}

// With a mouse, filter chips open their own menu instead of a native <select>, whose open list can't be styled.
function closeChipMenu(refocus = false) {
  const menu = $('.chip-menu:not([hidden])'); if (!menu) return;
  const chip = menu.previousElementSibling;
  menu.hidden = true; chip.setAttribute('aria-expanded', 'false');
  if (refocus) chip.focus();
}

function toggleChipMenu(chip, open) {
  const menu = chip.nextElementSibling, wasOpen = !menu.hidden;
  closeChipMenu();
  if (wasOpen && !open) return;
  menu.hidden = false; chip.setAttribute('aria-expanded', 'true');
  // Align the menu right when it would stick out of the screen.
  menu.classList.remove('end');
  if (menu.getBoundingClientRect().right > document.documentElement.clientWidth - 8) menu.classList.add('end');
  (menu.querySelector('[aria-selected="true"]') || menu.firstElementChild).focus();
}

document.addEventListener('pointerdown', (e) => { if (!e.target.closest('.chip-group')) closeChipMenu(); });

function renderChips() {
  const f = S.f;
  // Touch screens keep the native picker (the iOS wheel); with a mouse the open list of a <select> looks out of place.
  const native = matchMedia('(pointer: coarse)').matches;
  const chip = (k, title, opts, value, active) => {
    const cur = (opts.find(([v]) => v === value) || opts[0])[1];
    const pick = native
      ? `<label class="chip" title="${esc(title)}"><span>${esc(cur)}</span>${I.chevDown}
        <select data-k="${k}" aria-label="${esc(title)}">${opts.map(([v, l]) => `<option value="${esc(v)}" ${v === value ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></label>`
      : `<button class="chip" data-k="${k}" title="${esc(title)}" aria-label="${esc(title)}: ${esc(cur)}" aria-haspopup="listbox" aria-expanded="false"><span>${esc(cur)}</span>${I.chevDown}</button>
      <div class="chip-menu" role="listbox" aria-label="${esc(title)}" hidden>${opts.map(([v, l]) => `<button role="option" data-k="${k}" data-v="${esc(v)}" aria-selected="${v === value}">${esc(l)}${I.check}</button>`).join('')}</div>`;
    return `<span class="chip-group ${active ? 'on' : ''}">
      ${pick}
      ${active ? `<button class="chip-x" data-k="${k}" aria-label="${esc(t('chip.remove', { name: title }))}">${I.x}</button>` : ''}</span>`;
  };
  const force = f.show === 'force' || S.lib.items.some((i) => i.force);
  const show = ['todo', 'efficient', ...(force ? ['force'] : []), 'queued', 'dts', 'all'].map((k) => [k, t('show.' + k)]);
  const sort = ['savings', 'size', 'pct', 'quick', 'name'].map((k) => [k, t('sort.' + k)]);
  $('#chips').innerHTML = [
    chip('show', t('chip.show'), show, f.show, f.show !== 'all'),
    chip('sort', t('chip.sort'), sort, f.sort, false),
    rootOptions().length > 1 ? chip('root', t('chip.folder'), [['all', t('chip.allFolders')], ...rootOptions()], f.root, f.root !== 'all') : '',
    chip('preset', t('chip.preset'), ['high', 'balanced', 'max'].map((k) => [k, presetLabel(k)]), S.preset, false),
  ].join('');
}

function donut(parts) {
  // parts: [{frac, color}] around the ring, starting at the top
  const C = 2 * Math.PI * 48;
  let off = 0;
  const arcs = parts.map((p) => {
    const len = Math.max(0, p.frac * C);
    const draw = len > 4 ? len - 2 : len;
    const a = len > 0 ? `<circle cx="60" cy="60" r="48" fill="none" stroke="${p.color}" stroke-width="14" stroke-dasharray="${draw.toFixed(1)} ${C.toFixed(1)}" stroke-dashoffset="${(-off).toFixed(1)}" transform="rotate(-90 60 60)"></circle>` : '';
    off += len;
    return a;
  });
  return `<circle cx="60" cy="60" r="48" fill="none" stroke="rgba(255,255,255,0.16)" stroke-width="14"></circle>${arcs.join('')}`;
}

function updateStats() {
  if (!$('#lib-stats')) return;
  const all = S.lib.items;
  const size = all.reduce((s, i) => s + i.size, 0);
  const conv = all.filter((i) => i.convertible > 0);
  const est = all.reduce((s, i) => s + i.estSize, 0);
  const secs = conv.reduce((s, i) => s + i.estSeconds, 0);
  const saved = S.jobs?.totals?.saved || 0;
  const todo = Math.max(0, size - est);
  const orig = size + saved || 1;
  const pct = savePct(size, est);
  const movies = all.filter((i) => i.kind === 'movie').length, series = all.length - movies;
  const p = (x) => Math.round((x / orig) * 100);
  $('#lib-stats').innerHTML = `
    <div class="ring-row">
      <div class="donut">
        <svg width="120" height="120" viewBox="0 0 120 120" role="img"
          aria-label="${esc(t('ring.aria', { total: bytes(orig), saved: p(saved), todo: p(todo), rest: p(est) }))}">
          ${donut([{ frac: saved / orig, color: '#86efac' }, { frac: todo / orig, color: '#ffffff' }, { frac: est / orig, color: 'rgba(255,255,255,0.32)' }])}
        </svg>
        <div class="mid"><span class="pct num">${pct}%</span><span class="lbl">${t('ring.toGain')}</span></div>
      </div>
      <div class="ring-nums">
        <div><div class="legend"><i style="background:#fff"></i>${t('ring.toSave')}</div><div class="big num">${conv.length ? '~' + bytes(todo) : t('ring.nothing')}</div></div>
        <div class="ring-pair">
          <div><div class="legend"><i style="background:#86efac"></i>${t('ring.saved')}</div><div class="val num">${bytes(saved)}</div></div>
          <div><div class="legend"><i style="background:rgba(255,255,255,.45)"></i>${t('ring.remains')}</div><div class="val num">~${bytes(est)}</div></div>
        </div>
      </div>
    </div>
    <div class="ring-strip">
      <div title="${esc(t('ring.counts', { movies, series }))}"><div class="l">${t('ring.library')}</div><div class="v num">${bytes(size)}</div></div>
      <div><div class="l">${t('ring.time')}</div><div class="v num">${conv.length ? '~' + dur(secs) : '–'}</div></div>
      <div><div class="l">${t('ring.todo')}</div><div class="v num">${t('ring.titles', { n: conv.length })}</div></div>
    </div>`;
}

function forceTileHtml(i) {
  const fo = i.force, pct = savePct(i.size, fo.estSize);
  const foot = fo.measuring ? `<span>${t('tile.forceMeasuring')}</span>` : fo.waiting ? `<span>${t('tile.forceWaiting')}</span>`
    : fo.error ? `<span class="bad">${t('tile.forceError')}</span>` : fo.failed ? `<span>${fo.failed === 'no_target' ? t('tile.forceNoTarget') : t('tile.noGain')}</span>`
    : fo.measured ? `<span class="good num">−${bytes(i.size - fo.estSize)}</span><span class="num">VMAF ${fo.vmaf.toFixed(1)}</span>`
      : `<span class="good num">−${bytes(i.size - fo.estSize)}</span><span>${t('tile.forceRough')}</span>`;
  return `<div class="tile ${fo.failed ? 'dim' : ''} ${S.selected.has(i.key) ? 'selected' : ''}" data-key="${i.key}" tabindex="0">
    <div class="poster">
      <div class="ph">${esc(i.title)}</div>
      ${i.poster ? `<img loading="lazy" src="${i.poster}" alt="" onload="this.classList.add('loaded')" onerror="this.remove()">` : ''}
      <div class="tags"><span class="badge good">${esc(i.codec)}</span><span class="badge">${esc(i.resolution)}</span></div>
      <div class="shade"><span class="num">${bytes(i.size)}</span>${fo.failed ? '' : `<span class="num">−${pct}%</span>`}</div>
      <div class="check">${I.check}</div>
      <div class="ov-slot">${overlayHtml(i.key)}</div>
    </div>
    <div class="meta">
      <div class="title">${esc(i.title)}</div>
      <div class="sub">${i.year || ''}${i.rootLabel ? ' · ' + esc(i.rootLabel) : ''}</div>
      ${fo.failed ? '' : `<div class="sizes num"><span>${bytes(i.size)}</span><span class="arrow">→</span><span class="good">~${bytes(fo.estSize)}</span></div>
      <div class="meter thin"><i style="width:${Math.max(3, 100 - pct)}%"></i></div>`}
      <div class="foot">${foot}</div>
    </div>
  </div>`;
}

function tileHtml(i) {
  if (forceShown(i)) return forceTileHtml(i);
  const savings = i.size - i.estSize;
  const pct = savePct(i.size, i.estSize);
  const eff = i.convertible === 0;
  const isHevc = ['HEVC', 'AV1', 'VP9'].includes(i.codec);
  const sub = i.kind === 'movie' ? `${i.year || ''}${i.rootLabel ? ' · ' + esc(i.rootLabel) : ''}` : `${i.year || ''} · ${t('tile.eps', { n: i.fileCount })}`;
  let foot;
  if (eff && i.damaged) foot = `<span class="bad">${t('tile.damaged')}</span>`;
  else if (eff && i.saved) foot = `<span class="good">✓ ${t('tile.saved', { size: bytes(i.saved) })}</span>`;
  else if (eff && i.force && !i.force.failed) foot = `<span>${t('tile.forceCan')}</span>`;
  else if (eff) foot = `<span>${i.noGain ? t('tile.noGain') : t('tile.efficient')}</span>`;
  else foot = `<span class="good num">−${bytes(savings)}</span><span class="num">~${dur(i.estSeconds)}</span>`;
  const partial = !eff && i.kind === 'series' && i.convertible < i.fileCount ? ` · ${t('tile.todo', { n: i.convertible })}` : '';
  return `<div class="tile ${eff ? 'dim' : ''} ${S.selected.has(i.key) ? 'selected' : ''}" data-key="${i.key}" tabindex="0">
    <div class="poster">
      <div class="ph">${esc(i.title)}</div>
      ${i.poster ? `<img loading="lazy" src="${i.poster}" alt="" onload="this.classList.add('loaded')" onerror="this.remove()">` : ''}
      <div class="tags"><span class="badge ${isHevc ? 'good' : ''}">${esc(i.codec)}</span><span class="badge">${esc(i.resolution)}</span></div>
      <div class="shade"><span class="num">${bytes(i.size)}</span>${eff ? '' : `<span class="num">−${pct}%</span>`}</div>
      <div class="check">${I.check}</div>
      <div class="ov-slot">${overlayHtml(i.key)}</div>
    </div>
    <div class="meta">
      <div class="title">${esc(i.title)}</div>
      <div class="sub">${sub}${partial}</div>
      ${eff ? '' : `<div class="sizes num"><span>${bytes(i.size)}</span><span class="arrow">→</span><span class="good">~${bytes(i.estSize)}</span></div>
      <div class="meter thin"><i style="width:${Math.max(3, 100 - pct)}%"></i></div>`}
      <div class="foot">${foot}</div>
    </div>
  </div>`;
}

const jobKey = (j) => `${j.kind === 'movie' ? 'movie' : 'series'}:${j.arr_id}`;
function overlayHtml(key) {
  const mine = (S.jobs?.queue || []).filter((j) => jobKey(j) === key);
  if (!mine.length) return '';
  const run = mine.find((j) => j.status === 'running');
  if (run) {
    const p = Math.round((run.progress || 0) * 100), c = 2 * Math.PI * 27;
    return `<div class="overlay"><div><div class="ring"><svg viewBox="0 0 64 64"><circle class="bg" cx="32" cy="32" r="27"/>
      <circle class="fg" cx="32" cy="32" r="27" stroke-dasharray="${c}" stroke-dashoffset="${c * (1 - (run.progress || 0))}"/></svg>${p}%</div>
      <div style="margin-top:6px">${esc(stage(run.stage))}</div></div></div>`;
  }
  return `<div class="overlay"><div>${icon('clock', 22)}<div>${t('tile.queued')}${mine.length > 1 ? ` (${mine.length})` : ''}</div></div></div>`;
}

export function updateGrid() {
  if (!$('#grid')) return;
  updateStats();
  updateMeasureNote();
  const items = filtered();
  $('#grid').innerHTML = items.length ? items.map(tileHtml).join('')
    : `<div class="empty" style="grid-column:1/-1">${I.film}<p>${t('lib.nothing')}</p></div>`;
}
function updateOverlays() {
  $$('#grid .tile').forEach((el) => {
    const html = overlayHtml(el.dataset.key), slot = $('.ov-slot', el);
    if (slot.dataset.h !== html) { slot.innerHTML = html; slot.dataset.h = html; }
  });
}

function onTileClick(e) {
  const el = e.target.closest('.tile'); if (!el) return;
  const key = el.dataset.key;
  if (S.selecting) {
    const item = S.lib.items.find((i) => i.key === key);
    if (!item || !selectable(item)) { toast(t(S.f.show === 'force' ? 'sel.beingMeasured' : 'lib.alreadyEfficient')); return; }
    if (S.selected.has(key)) S.selected.delete(key); else S.selected.add(key);
    el.classList.toggle('selected', S.selected.has(key));
    updateSelectionBar();
    return;
  }
  const [kind, id] = key.split(':');
  location.hash = `#/item/${kind}/${id}`;
}

function selectAll(items) {
  items.forEach((i) => S.selected.add(i.key));
  $$('#grid .tile').forEach((el) => el.classList.toggle('selected', S.selected.has(el.dataset.key))); updateSelectionBar();
}

// Selecting under "Shrink anyway": measure the quality of several movies, one after the other, and queue the
// ones whose measurement reached the target with enough gain. Not measured yet: no size to decide on, so not queued.
function measureBar(bar) {
  const items = S.lib.items.filter((i) => S.selected.has(i.key) && selectable(i));
  const isReady = (i) => i.force.measured && !i.force.failed && !i.force.error;
  const isNew = (i) => !i.force.measured && !i.force.failed && !i.force.error;
  const ready = items.filter(isReady), visible = filtered().filter(selectable);
  const size = ready.reduce((s, i) => s + i.size, 0), est = ready.reduce((s, i) => s + i.force.estSize, 0);
  bar.hidden = false;
  bar.innerHTML = `
    <div class="info">${!items.length ? t('sel.hint') : `${t('sel.count', { n: items.length })} · ${ready.length
    ? `${t('sel.measured', { n: ready.length })}: <span class="num">${bytes(size)} → ~${bytes(est)}</span> · <span class="good num">−${bytes(size - est)}</span>`
    : `<span class="num">${bytes(items.reduce((s, i) => s + i.size, 0))}</span>`}`}</div>
    ${visible.some(isNew) ? `<button class="btn sm ghost" id="sel-all">${t('sel.unmeasured')}</button>` : ''}
    ${visible.some(isReady) ? `<button class="btn sm ghost" id="sel-ready">${t('sel.allMeasured')}</button>` : ''}
    <button class="btn sm ghost" id="sel-none">${t('common.cancel')}</button>
    <button class="btn ${ready.length ? '' : 'grad'}" id="sel-go" ${items.length ? '' : 'disabled'}>${I.flask}${t('force.measure')}</button>
    ${ready.length ? `<button class="btn grad" id="sel-force">${I.shrink}${t('sel.force', { n: ready.length })}</button>` : ''}`;
  $('#sel-all')?.addEventListener('click', () => { S.selected.clear(); selectAll(visible.filter(isNew)); });
  $('#sel-ready')?.addEventListener('click', () => { S.selected.clear(); selectAll(visible.filter(isReady)); });
  $('#sel-force')?.addEventListener('click', async (e) => {
    if (!confirm(t('sel.forceConfirm', { n: ready.length, size: bytes(size), est: bytes(est), vmaf: S.jobs?.forceVmaf ?? '' }))) return;
    e.target.closest('button').disabled = true;
    try {
      const r = await post('/api/jobs', { items: ready.map((i) => ({ kind: i.kind, id: i.id })), preset: S.preset, force: true });
      toast(t('toast.added', { n: r.added }), 'good');
      if (r.readOnly) toast(t('toast.readOnly', { n: r.readOnly }), 'bad');
      $('#select-btn').click();
      await pollJobs(); await loadLibrary(); updateGrid();
    } catch (err) { toast(err.message, 'bad'); updateSelectionBar(); }
  });
  $('#sel-none').onclick = () => $('#select-btn').click();
  $('#sel-go').onclick = async () => {
    $('#sel-go').disabled = true;
    try {
      const r = await post('/api/measure', { ids: items.map((i) => i.id) });
      toast(t('toast.measuring', { n: r.added }), 'good');
      $('#select-btn').click();
      await pollJobs();
    } catch (e) { toast(e.message, 'bad'); updateSelectionBar(); }
  };
}

function updateMeasureNote() {
  const el = $('#measure-note'); if (!el) return;
  const now = S.jobs?.measuring || [], n = S.jobs?.measureWaiting || 0;
  if (S.f.show !== 'force' || (!now.length && !n)) { el.innerHTML = ''; return; }
  const title = S.lib.items.find((i) => i.key === now[0])?.title;
  el.innerHTML = `<div class="banner info"><span class="spinner" style="width:14px;height:14px;border-width:2px"></span>
    <span>${title ? t('force.batchNow', { title: esc(title) }) : t('force.batchPaused')}${n ? ' ' + t('force.batchWaiting', { n }) : ''}</span>
    ${n ? `<button class="btn sm ghost" id="measure-stop">${t('force.batchStop')}</button>` : ''}</div>`;
  $('#measure-stop')?.addEventListener('click', async () => {
    try { await api('/api/measure', { method: 'DELETE' }); await pollJobs(); } catch (e) { toast(e.message, 'bad'); }
  });
}

function updateSelectionBar() {
  const bar = $('#selection-bar');
  if (!S.selecting) { bar.hidden = true; return; }
  if (S.f.show === 'force') { measureBar(bar); return; }
  const items = S.lib.items.filter((i) => S.selected.has(i.key));
  const size = items.reduce((s, i) => s + i.size, 0), est = items.reduce((s, i) => s + i.estSize, 0);
  const secs = items.reduce((s, i) => s + i.estSeconds, 0);
  bar.hidden = false;
  bar.innerHTML = `
    <div class="info">${items.length ? `${t('sel.count', { n: items.length })} · <span class="num">${bytes(size)} → ~${bytes(est)}</span>
      · <span class="good num">−${bytes(size - est)}</span> · <span class="num">~${dur(secs)}</span>` : t('sel.hint')}</div>
    <button class="btn sm ghost" id="sel-all">${t('sel.allVisible')}</button>
    <button class="btn sm ghost" id="sel-none">${t('common.cancel')}</button>
    <button class="btn grad" id="sel-go" ${items.length ? '' : 'disabled'}>${I.shrink}${t('common.shrink')}</button>`;
  $('#sel-all').onclick = () => {
    selectAll(filtered().filter(selectable));
  };
  $('#sel-none').onclick = () => $('#select-btn').click();
  $('#sel-go').onclick = async () => {
    try {
      const r = await post('/api/jobs', { items: items.map((i) => ({ kind: i.kind, id: i.id })), preset: S.preset });
      toast(t('toast.added', { n: r.added }), 'good');
      if (r.readOnly) toast(t('toast.readOnly', { n: r.readOnly }), 'bad');
      $('#select-btn').click();
      await pollJobs(); updateGrid();
    } catch (e) { toast(e.message, 'bad'); }
  };
}

// ==========================================================================
// Detail panel
// ==========================================================================
async function openDetail(kind, id, preset) {
  const drawer = $('#drawer');
  const same = S.detail && S.detail.kind === kind && S.detail.id === id;
  if (!same) {
    drawer.innerHTML = `<div class="empty" style="padding-top:120px"><div class="spinner"></div></div>`;
    S.detail = { kind, id, data: null, sel: null, from: S.day }; S.day = null;
  }
  panel.open();
  try {
    const d = await api(`/api/item/${kind}/${id}?preset=${preset || S.preset || ''}`);
    if (!S.detail || S.detail.id !== id) return;
    const prevSel = S.detail.sel;
    S.detail.data = d;
    // Keep the picked files that can still be converted; none (another preset may open up files): all of them.
    const open = d.files.filter((f) => f.convertible && !f.job).map((f) => f.fileId);
    const kept = prevSel ? open.filter((x) => prevSel.has(x)) : [];
    S.detail.sel = new Set(kept.length ? kept : open);
    renderDetail();
  } catch (e) {
    drawer.innerHTML = `<button class="icon-btn close-btn" id="close-btn" aria-label="${t('common.close')}">${I.x}</button><div class="empty">${esc(e.message)}<p>${dayBack()}</p></div>`;
    $('#close-btn').onclick = () => closeDrawer();
    wireDayBack();
  }
}
// The panel itself is Designarr's: it also closes with Escape and a click next to it.
let closeNav = true;
panel.onclose = () => {
  S.detail = null; S.day = null;
  if (closeNav && location.hash.startsWith('#/item')) location.hash = '#/';
};
function closeDrawer(nav = true) { closeNav = nav; panel.close(); closeNav = true; }

function fileDetails(f) {
  const mbps = f.vbr ? num(f.vbr / 1e6, 1) + ' Mbps' : '–';
  return `<dl class="kv">
    <dt>${t('file.file')}</dt><dd>${esc(f.name)}</dd>
    <dt>${t('file.folder')}</dt><dd class="muted">${esc(f.path.replace(/\/[^/]*$/, ''))}</dd>
    <dt>${t('file.video')}</dt><dd>${esc(f.codecLabel)} · ${f.width}×${f.height} · ${f.bitDepth}-bit · ~${mbps}${f.hdr ? ' · ' + esc(f.hdr) : ''}</dd>
    <dt>${t('file.audio')}</dt><dd>${esc(f.audioCodec)} ${f.audioChannels || ''} · ${esc(f.audio || t('file.unknown'))} <span class="muted">(${[f.toEac3 ? t('file.audioEac3') : '', f.dropLangs?.length ? t('file.audioDrop', { list: f.dropLangs.join(', ') }) : ''].filter(Boolean).join('; ') || t('file.audioKept')})</span></dd>
    <dt>${t('file.subs')}</dt><dd>${esc(f.subs || t('file.none'))} <span class="muted">(${t('file.subsKept')})</span></dd>
    <dt>${t('file.duration')}</dt><dd>${dur(f.duration)}</dd>
    <dt>${t('file.quality')}</dt><dd>${esc(f.quality)}</dd>
  </dl>`;
}

const BROKEN_CLS = { marked: 'bad', none: 'bad', search: 'accent', download: 'accent', replaced: 'good' };
const brokenBadge = (state) => (state ? `<span class="badge ${BROKEN_CLS[state] || ''}">${t('broken.s.' + state)}</span>` : '');
// Marking a file as broken, in the detail panel.
const brokenBtn = (f) => (f.broken ? brokenBadge(f.broken) : f.job ? '' : `<button class="btn sm ghost" data-broken="${f.fileId}">${t('broken.mark')}</button>`);

const outcomeBadge = (o) => (o ? `<span class="badge ${o.result === 'damaged' ? 'bad' : 'warn'}">${t(o.result === 'damaged' ? 'tile.damaged' : 'tile.noGain')}</span>` : '');

// Nothing to convert because of earlier attempts: say why, and keep the presets (another one may gain enough).
function triedBanner(d, tried) {
  const damaged = tried.filter((f) => f.outcome.result === 'damaged');
  const noGain = tried.filter((f) => f.outcome.result === 'no_gain');
  const lines = [];
  if (damaged.length) lines.push(d.kind === 'series' ? t('detail.damagedN', { n: damaged.length }) : t('detail.damaged'));
  if (noGain.length) {
    const pct = noGain[0].outcome.pct;
    lines.push(d.kind === 'series' ? t('detail.noGainN', { n: noGain.length })
      : pct < 0 ? t('detail.grew', { pct: -pct }) : t('detail.noGain', { pct }));
  }
  return `<div class="banner warn"><div>${lines.join('<br>')}</div>
    ${noGain.length ? `<div class="seg" id="d-preset">${['high', 'balanced', 'max'].map((k) => `<button data-v="${k}" class="${d.preset === k ? 'on' : ''}">${presetLabel(k)}</button>`).join('')}</div>` : ''}</div>`;
}

// Shrink anyway: a movie whose video is already efficient but has a high bitrate. First measure the quality
// value that reaches the VMAF target, then queue it with the expected size in the confirm.
function forceCard(d) {
  const f = d.kind === 'movie' ? d.files[0] : null;
  const fv = f?.force;
  if (!fv?.candidate || f.job) return '';
  const vm = d.forceVmaf;
  const head = `<b>${t('force.title')}</b><p class="help" style="margin:6px 0 10px">${t('force.intro', { codec: esc(f.codecLabel), mbps: (f.vbr / 1e6).toFixed(0), vmaf: vm })}</p>`;
  if (!d.vmaf) return `<div class="card estimate">${head}<div class="note">${t('force.noVmaf')}</div></div>`;
  if (d.forceMeasuring) {
    return `<div class="card estimate">${head}<div class="note"><span class="spinner" style="width:12px;height:12px;border-width:2px"></span> ${t(d.forceWaiting ? 'force.waiting' : 'force.measuringLong')}</div></div>`;
  }
  if (d.forceError) {
    return `<div class="card estimate">${head}<div class="note">${t('force.failed', { msg: esc(d.forceError) })}</div>
      <div class="actions"><button class="btn lg" id="force-measure">${I.flask} ${t('force.measureAgain')}</button></div></div>`;
  }
  const o = fv.outcome;
  if (o && (o.result === 'no_target' || o.result === 'no_gain')) {
    const why = o.result === 'no_target' ? t('force.noTarget', { vmaf: vm })
      : o.pct < 0 ? t('force.bigger', { vmaf: vm, pct: -o.pct }) : t('force.noGain', { vmaf: vm, pct: o.pct });
    return `<div class="card estimate">${head}<div class="note">${why} ${t('force.again')}</div>
      <div class="actions"><button class="btn lg" id="force-measure">${I.flask} ${t('force.measureAgain')}</button></div></div>`;
  }
  if (!fv.measured) {
    return `<div class="card estimate">${head}<div class="actions">
      <button class="btn lg" id="force-measure">${I.flask} ${t('force.measure')}</button></div></div>`;
  }
  const pct = savePct(f.size, fv.estSize);
  return `<div class="card estimate">${head}
    <div class="note">${icon('flask', 15)} ${t('force.result', { vmaf: fv.vmaf.toFixed(1), q: fv.q, size: bytes(fv.estSize), pct })}</div>
    <div class="actions"><button class="btn grad lg" id="force-go">${I.shrink} ${t('force.go', { size: bytes(fv.estSize) })}</button>
      <button class="btn lg" id="force-measure">${I.flask} ${t('force.measure')}</button></div></div>`;
}

const jobBadge = (j) => (j ? `<span class="badge accent" data-job="${j.id}">${jobBadgeInner(j)}</span>` : '');
function jobBadgeInner(j) {
  return j.status === 'running' ? `<span class="spinner" style="width:10px;height:10px;border-width:2px"></span> ${esc(stage(j.stage))} ${Math.round((j.progress || 0) * 100)}%`
    : t('tile.queued');
}
function updateDetailBadges() {
  const q = S.jobs?.queue || [];
  $$('#drawer [data-job]').forEach((el) => {
    const j = q.find((x) => x.id === +el.dataset.job);
    const html = j ? jobBadgeInner(j) : t('status.done');
    if (el.dataset.h !== html) { el.innerHTML = html; el.dataset.h = html; }
  });
}

function renderDetail() {
  const { data: d, sel } = S.detail;
  watchForce(d);
  const conv = d.files.filter((f) => f.convertible);
  const tried = d.files.filter((f) => f.outcome && !f.job);
  // When everything left to convert is already queued or running, estimate those files instead of an empty selection.
  const queuedOnly = conv.length > 0 && conv.every((f) => f.job);
  const chosen = queuedOnly ? conv : d.files.filter((f) => sel.has(f.fileId));
  const size = chosen.reduce((s, f) => s + f.size, 0), est = chosen.reduce((s, f) => s + f.estSize, 0);
  const secs = chosen.reduce((s, f) => s + f.estSeconds, 0);
  const pct = savePct(size, est);
  const isSeries = d.kind === 'series';
  const info = [d.year, isSeries ? d.network : null, (d.genres || []).slice(0, 3).join(', ')].filter(Boolean).join(' · ');
  const totalSize = d.files.reduce((s, f) => s + f.size, 0);

  let filesHtml;
  if (!isSeries) {
    const f = d.files[0];
    filesHtml = `<div class="section-title">${t('detail.file')} ${jobBadge(f.job)}</div><div class="card">${fileDetails(f)}<div style="margin-top:10px">${brokenBtn(f)}</div></div>`;
  } else {
    const seasons = new Map();
    d.files.forEach((f) => { const k = f.season ?? 0; if (!seasons.has(k)) seasons.set(k, []); seasons.get(k).push(f); });
    filesHtml = `<div class="section-title"><span>${t('detail.episodes')}</span>
      <span><button class="btn sm ghost" id="sel-all-eps">${t('detail.all')}</button><button class="btn sm ghost" id="sel-no-eps">${t('detail.none')}</button></span></div>` +
      [...seasons.entries()].sort((a, b) => a[0] - b[0]).map(([s, files]) => {
        const c = files.filter((f) => f.convertible && !f.job);
        const allOn = c.length && c.every((f) => sel.has(f.fileId));
        const sz = files.reduce((a, f) => a + f.size, 0);
        return `<details class="card fold" ${seasons.size === 1 ? 'open' : ''}>
          <summary>${I.chev.replace('<svg', '<svg class="chev"')}
            <input type="checkbox" class="cb" data-season="${s}" ${allOn ? 'checked' : ''} ${c.length ? '' : 'disabled'} onclick="event.stopPropagation()" aria-label="${s === 0 ? t('detail.specials') : t('detail.season', { n: s })}">
            ${s === 0 ? t('detail.specials') : t('detail.season', { n: s })}
            <span class="right num">${t('tile.eps', { n: files.length })} · ${bytes(sz)}${c.length ? '' : ' · ' + t('tile.efficient').toLowerCase()}</span></summary>
          <div class="body">${files.map((f) => `
            <label class="file">
              <input type="checkbox" class="cb" data-file="${f.fileId}" ${sel.has(f.fileId) ? 'checked' : ''} ${f.convertible && !f.job ? '' : 'disabled'}>
              <div style="min-width:0"><div class="name">${esc(f.label)}</div>
                <div class="det"><span class="badge ${f.convertible || f.outcome ? '' : 'good'}">${esc(f.codecLabel)}</span>${esc(f.bucket)} ${jobBadge(f.job)}${f.job ? '' : outcomeBadge(f.outcome)} ${brokenBtn(f)}</div></div>
              <div class="sz num">${bytes(f.size)}${f.convertible ? `<br><span class="est">~${bytes(f.estSize)}</span>` : ''}</div>
            </label>`).join('')}</div>
        </details>`;
      }).join('');
  }

  const hist = d.history?.length ? `<div class="section-title">${t('detail.history')}</div><div class="card">${d.history.map((h) => `
    <div class="list-row"><div><div class="t">${esc(h.subtitle || d.title)}</div><div class="s">${esc(h.message || '')} · ${when(h.finished)}</div></div>
    <div class="r">${h.status === 'done' ? `<span class="num">${bytes(h.size_before)} → ${bytes(h.size_after)}</span>` : statusBadge(h.status)}</div></div>`).join('')}</div>` : '';

  $('#drawer').innerHTML = `
    <button class="icon-btn close-btn" id="close-btn" aria-label="${t('common.close')}">${I.x}</button>
    <div class="hero" style="${d.fanart ? `background-image:url('${d.fanart}')` : ''}">
      ${d.poster ? `<img class="poster-sm" src="${d.poster}" alt="">` : ''}
      <div><h2>${esc(d.title)}</h2><div class="info">${esc(info)}</div>
        <div class="chips"><span class="badge">${esc(d.codec)}</span><span class="badge">${esc(d.resolution)}</span>
          <span class="badge">${bytes(totalSize)}</span>${isSeries ? `<span class="badge">${t('detail.episodesN', { n: d.fileCount })}</span>` : ''}
          ${d.saved ? `<span class="badge">✓ ${t('tile.saved', { size: bytes(d.saved) })}</span>` : ''}</div></div>
    </div>
    <div class="drawer-body">
      ${dayBack()}
      ${d.overview ? `<p class="overview" onclick="this.classList.toggle('open')">${esc(d.overview)}</p>` : ''}
      ${conv.length ? `
      <div class="card estimate">
        <div class="row"><b>${isSeries ? t('detail.estimateN', { n: chosen.length }) : t('detail.estimate')}</b>
          <div class="seg" id="d-preset">${['high', 'balanced', 'max'].map((k) => `<button data-v="${k}" class="${d.preset === k ? 'on' : ''}">${presetLabel(k)}</button>`).join('')}</div></div>
        <div class="big">
          <div><div class="label">${t('detail.now')}</div><div class="value num">${bytes(size)}</div></div>
          <div><div class="label">${t('detail.after')}</div><div class="value num good">~${bytes(est)}</div></div>
          <div><div class="label">${t('detail.saving')}</div><div class="value num">${pct}%</div></div>
          <div><div class="label">${t('detail.time')}</div><div class="value num">~${dur(secs)}</div></div>
        </div>
        <div class="meter"><i style="width:${size ? Math.max(2, (est / size) * 100) : 0}%"></i></div>
        <div class="note">${d.sampled ? `${icon('flask', 15)} ${t('detail.sampled')}` : (S.lib?.learned ? t('detail.roughLearned') : t('detail.rough'))}</div>
        <div class="actions">
          ${queuedOnly ? `<button class="btn lg" disabled>${conv.some((f) => f.job.status === 'running') ? t('detail.running') : t('detail.queued')}</button>`
            : `<button class="btn grad lg" id="go-btn" ${chosen.length ? '' : 'disabled'}>${I.shrink} ${t('common.shrink')}${isSeries ? ` (${chosen.length})` : ''}</button>`}
          <button class="btn lg" id="sample-btn" title="${t('detail.sampleTitle')}">${I.flask} ${t('detail.sample')}</button>
        </div>
      </div>` : tried.length ? triedBanner(d, tried) : `<div class="banner info">${icon('check', 18)} ${isSeries ? t('detail.allEfficientSeries') : t('detail.allEfficientMovie')}</div>`}
      ${conv.length ? '' : forceCard(d)}
      ${filesHtml}
      ${hist}
    </div>`;

  $('#close-btn').onclick = () => closeDrawer();
  wireDayBack();
  $('#d-preset')?.addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    openDetail(d.kind, d.id, b.dataset.v);
  });
  $('#go-btn')?.addEventListener('click', async (e) => {
    e.currentTarget.disabled = true;
    try {
      const r = await post('/api/jobs', { items: [{ kind: d.kind, id: d.id, fileIds: [...sel] }], preset: d.preset });
      toast(t('toast.added', { n: r.added }), 'good');
      if (r.readOnly) toast(t('toast.readOnly', { n: r.readOnly }), 'bad');
      S.detail.sel = null;
      await pollJobs();
      openDetail(d.kind, d.id, d.preset);
      loadLibrary().then(updateGrid);
    } catch (err) { toast(err.message, 'bad'); }
  });
  $('#force-measure')?.addEventListener('click', async (e) => {
    const b = e.currentTarget;
    b.disabled = true; b.innerHTML = `<span class="spinner"></span> ${t('force.measuring')}`;
    try {
      const nd = await post('/api/estimate', { kind: d.kind, id: d.id, preset: d.preset, force: true });
      if (S.detail?.id === d.id) { S.detail.data = nd; renderDetailKeepScroll(); }
      loadLibrary().then(updateGrid);
    } catch (err) {
      toast(err.message, 'bad');
      openDetail(d.kind, d.id, d.preset);  // a measurement that missed the target shows why
    }
  });
  $('#force-go')?.addEventListener('click', async (e) => {
    const f = d.files[0], fv = f.force;
    if (!confirm(t('force.confirm', { size: bytes(fv.estSize), pct: savePct(f.size, fv.estSize), vmaf: d.forceVmaf }))) return;
    e.currentTarget.disabled = true;
    try {
      const r = await post('/api/jobs', { items: [{ kind: d.kind, id: d.id, fileIds: [f.fileId] }], preset: d.preset, force: true });
      toast(t('toast.added', { n: r.added }), r.added ? 'good' : 'bad');
      if (r.readOnly) toast(t('toast.readOnly', { n: r.readOnly }), 'bad');
      await pollJobs();
      openDetail(d.kind, d.id, d.preset);
    } catch (err) { toast(err.message, 'bad'); }
  });
  $('#sample-btn')?.addEventListener('click', async (e) => {
    const b = e.currentTarget;
    b.disabled = true; b.innerHTML = `<span class="spinner"></span> ${t('detail.sampling')}`;
    try {
      const nd = await post('/api/estimate', { kind: d.kind, id: d.id, preset: d.preset });
      if (S.detail?.id === d.id) { S.detail.data = nd; renderDetail(); }
      loadLibrary().then(updateGrid);
    } catch (err) { toast(err.message, 'bad'); b.disabled = false; b.innerHTML = `${I.flask} ${t('detail.sample')}`; }
  });
  $$('#drawer input[data-file]').forEach((cb) => cb.addEventListener('change', () => {
    const id = +cb.dataset.file; if (cb.checked) sel.add(id); else sel.delete(id); renderDetailKeepScroll();
  }));
  $$('#drawer [data-broken]').forEach((b) => b.addEventListener('click', async (e) => {
    e.preventDefault();  // the row is a label with a checkbox
    const f = d.files.find((x) => String(x.fileId) === b.dataset.broken);
    if (!confirm(t('broken.confirm', { title: d.kind === 'series' ? `${d.title} ${f.label}` : d.title }))) return;
    b.disabled = true;
    try { await post('/api/broken', { kind: d.kind, id: d.id, fileIds: [f.fileId] }); toast(t('broken.marked'), 'good'); } catch (err) { toast(err.message, 'bad'); }
    openDetail(d.kind, d.id, d.preset);
  }));
  $$('#drawer input[data-season]').forEach((cb) => cb.addEventListener('change', () => {
    const s = +cb.dataset.season;
    d.files.filter((f) => (f.season ?? 0) === s && f.convertible && !f.job).forEach((f) => (cb.checked ? sel.add(f.fileId) : sel.delete(f.fileId)));
    renderDetailKeepScroll();
  }));
  $('#sel-all-eps')?.addEventListener('click', () => { d.files.filter((f) => f.convertible && !f.job).forEach((f) => sel.add(f.fileId)); renderDetailKeepScroll(); });
  $('#sel-no-eps')?.addEventListener('click', () => { sel.clear(); renderDetailKeepScroll(); });
}
// A Shrink anyway measurement runs on the server for minutes: while it does, the open panel asks every 5 s.
let forcePoll = null;
function watchForce(d) {
  clearTimeout(forcePoll);
  if (!d.forceMeasuring) return;
  forcePoll = setTimeout(async () => {
    const same = () => S.detail && S.detail.kind === d.kind && S.detail.id === d.id;
    if (!same()) return;
    try {
      const nd = await api(`/api/item/${d.kind}/${d.id}?preset=${d.preset}`);
      if (!same()) return;
      S.detail.data = nd; renderDetailKeepScroll();
      if (!nd.forceMeasuring) loadLibrary().then(updateGrid);
    } catch { watchForce(d); }
  }, 5000);
}

function renderDetailKeepScroll() {
  const dr = $('#drawer'), top = dr.scrollTop;
  const open = $$('details.fold', dr).map((x) => x.open);
  renderDetail();
  $$('details.fold', dr).forEach((x, i) => { if (open[i] != null) x.open = open[i]; });
  dr.scrollTop = top;
}

// ==========================================================================
// Queue
// ==========================================================================
const autoBadge = (j) => (j.source === 'auto' ? `<span class="badge">${t('queue.auto')}</span>` : '') +
  (j.force ? `<span class="badge">${t('queue.force', { vmaf: S.jobs?.forceVmaf ?? '' })}</span>` : '');
function autoWhen(j) {
  if (j.source !== 'auto' || j.status !== 'queued') return '';
  const nb = j.not_before && j.not_before * 1000 > Date.now() ? ' · ' + t('queue.notBefore', { time: clock(j.not_before) }) : '';
  return ' · ' + t('queue.inWindow') + nb;
}
export function statusBadge(s) {
  const cls = { done: 'good', failed: 'bad', skipped: 'warn', cancelled: '', reverted: '', redownload: '', queued: 'accent', running: 'accent' }[s] ?? '';
  return `<span class="badge ${cls}">${t('status.' + s)}</span>`;
}

async function renderQueue() {
  $('#view').innerHTML = `<div id="q-root"><div class="empty"><div class="spinner"></div></div></div>`;
  await pollJobs();
}

function drawQueue() {
  const root = $('#q-root'); if (!root || !S.jobs) return;
  const J = S.jobs, run = J.queue.find((j) => j.status === 'running'), waiting = J.queue.filter((j) => j.status === 'queued');
  const remaining = (run ? run.eta || 0 : 0) + waiting.reduce((s, j) => s + (j.est_seconds || 0), 0);
  const sig = JSON.stringify([J.paused, J.state, J.bypass, run?.id, run?.stage, waiting.map((j) => j.id), lang()]);
  if (root.dataset.sig !== sig) {
    root.dataset.sig = sig;
    root.innerHTML = `
      <div class="toolbar">
        <div><h1 class="page">${t('nav.queue')}</h1><p class="page-sub" style="margin:0" id="q-sub"></p></div>
        <div class="spacer"></div>
        ${J.paused ? `<button class="btn primary" id="resume-btn">${I.play} ${t('queue.resume')}</button>`
          : `<button class="btn" id="pause-btn">${I.pause} ${t('queue.pause')}</button>`}
      </div>
      ${J.paused ? `<div class="banner warn">${icon('pause', 18)} ${t('queue.paused')}</div>` : ''}
      ${!J.paused && J.state === 'waiting_auto' ? `<div class="banner info">${icon('clock', 18)} ${t('queue.onlyAuto', { window: esc(J.autoWindow) })}
        <a class="btn sm" href="#/settings">${t('nav.settings')}</a></div>` : ''}
      ${!J.paused && J.state === 'waiting_storage' ? `<div class="banner warn">${icon('clock', 18)} ${t('queue.storage')}</div>` : ''}
      ${!J.paused && J.state === 'waiting' ? `<div class="banner info">${icon('clock', 18)} ${t('queue.waiting', { window: esc(J.window) })}
        <button class="btn sm primary" id="start-now" title="${esc(t('queue.startNowHelp'))}">${I.play} ${t('queue.startNow')}</button>
        <a class="btn sm" href="#/settings">${t('nav.settings')}</a></div>` : ''}
      ${!J.paused && J.bypass ? `<div class="banner info">${icon('clock', 18)} ${t('queue.bypass', { window: esc(J.window) })}</div>` : ''}
      ${run ? `<div class="card current" id="cur">
        <img class="poster-sm" src="${posterOf(run.kind, run.arr_id)}" alt="" onerror="this.style.visibility='hidden'">
        <div style="min-width:0">
          <h3>${esc(run.title)} ${autoBadge(run)}</h3><div class="muted">${esc(run.subtitle)}</div>
          <div class="stage"><span class="spinner" style="width:13px;height:13px"></span><span id="cur-stage"></span></div>
          <div class="pbar"><i id="cur-bar" style="width:0%"></i></div>
          <div class="metrics">
            <div class="metric"><div class="label">${t('queue.progress')}</div><div class="value num" id="m-pct"></div></div>
            <div class="metric"><div class="label">${t('queue.speed')}</div><div class="value num" id="m-speed"></div></div>
            <div class="metric"><div class="label">${t('queue.remaining')}</div><div class="value num" id="m-eta"></div></div>
            <div class="metric"><div class="label">${t('queue.original')}</div><div class="value num">${bytes(run.size_before)}</div></div>
            <div class="metric"><div class="label">${t('queue.written')}</div><div class="value num" id="m-cur"></div></div>
            <div class="metric"><div class="label">${t('queue.expected')}</div><div class="value num good" id="m-est"></div></div>
          </div>
          <div class="actions"><button class="btn sm danger" data-cancel="${run.id}">${I.x} ${t('common.cancel')}</button></div>
        </div></div>` : ''}
      ${waiting.length ? `<div class="section-title">${t('queue.next', { n: waiting.length })}</div>
        <div class="card qlist">${waiting.map((j, n) => `
          <div class="qrow"><div class="pos">${n + 1}</div>
            <img src="${posterOf(j.kind, j.arr_id)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">
            <div style="min-width:0"><div class="t">${esc(j.title)} ${autoBadge(j)}</div><div class="s">${esc(j.subtitle)} · ${presetLabel(j.preset)}${autoWhen(j)}</div></div>
            <div class="r num">${bytes(j.size_before)} → <span class="good">~${bytes(j.est_size)}</span><br><span class="muted">~${dur(j.est_seconds)}</span></div>
            <div class="btns"><button class="btn sm ghost" data-top="${j.id}" title="${t('queue.top')}" aria-label="${t('queue.top')}"${n || j.source === 'auto' ? '' : ' style="visibility:hidden" tabindex="-1" aria-hidden="true"'}>${I.up}</button>
              <button class="btn sm ghost" data-cancel="${j.id}" title="${t('queue.remove')}" aria-label="${t('queue.remove')}">${I.trash}</button></div>
          </div>`).join('')}</div>` : ''}
      ${!run && !waiting.length ? `<div class="empty">${I.inbox}<p>${t('queue.empty')}</p></div>` : ''}`;
    root.onclick = async (e) => {
      const b = e.target.closest('button'); if (!b) return;
      try {
        if (b.id === 'pause-btn' || b.id === 'resume-btn') await put('/api/settings', { paused: b.id === 'pause-btn' });
        else if (b.id === 'start-now') await post('/api/queue/start-now');
        else if (b.dataset.cancel) {
          if (b.closest('#cur') && !confirm(t('queue.confirmCancel'))) return;
          await api('/api/jobs/' + b.dataset.cancel, { method: 'DELETE' });
        } else if (b.dataset.top) await post(`/api/jobs/${b.dataset.top}/top`);
        await pollJobs();
      } catch (err) { toast(err.message, 'bad'); }
    };
  }
  const toSave = waiting.reduce((s, j) => s + (j.size_before - (j.est_size || j.size_before)), 0) + (run ? run.size_before - (run.est_size || run.size_before) : 0);
  $('#q-sub').textContent = J.queue.length ? t('queue.summary', { files: t('queue.files', { n: J.queue.length }), time: dur(remaining), size: bytes(toSave) }) : t('queue.nothing');
  if (run) {
    const p = (run.progress || 0) * 100;
    const converting = run.stage === 'encode' || run.stage === 'encode_sw';
    $('#cur-stage').textContent = stage(run.stage);
    $('#cur-bar').style.width = p.toFixed(1) + '%';
    $('#m-pct').textContent = num(p, 1) + '%';
    $('#m-speed').textContent = converting && run.speed ? `${num(run.speed, 1)}× · ${num(run.fps)} fps` : '–';
    $('#m-eta').textContent = converting && run.eta != null ? dur(run.eta) : '–';
    $('#m-cur').textContent = run.cur_size ? bytes(run.cur_size) : '–';
    // Expected final size: what is written so far, projected to 100% (once enough is encoded)
    const proj = converting && run.progress > 0.08 && run.cur_size ? run.cur_size / run.progress : run.est_size;
    $('#m-est').textContent = '~' + bytes(proj);
  }
}

// ==========================================================================
// History
// ==========================================================================
let cal = null;
const historyView = () => store.get('historyView', 'calendar');
async function renderHistory() {
  cal?.destroy(); cal = null;
  $('#view').innerHTML = `<div id="h-top"></div><div id="h-broken"></div><div id="h-root"><div class="empty"><div class="spinner"></div></div></div>`;
  $('#h-top').onclick = async (e) => {
    const v = e.target.closest('[data-view]')?.dataset.view;
    if (v && v !== historyView()) { store.set('historyView', v); renderHistory(); }
    else if (e.target.closest('#clear-btn')) { try { await post('/api/jobs/clear'); await pollJobs(); } catch (err) { toast(err.message, 'bad'); } }
  };
  await pollJobs();
}
function drawHistory() {
  const top = $('#h-top'), root = $('#h-root'); if (!root || !S.jobs) return;
  const J = S.jobs, tt = J.totals, asCal = historyView() === 'calendar';
  const recent = J.recent.map((j) => [j.id, j.status, j.stage, j.kept_path]);
  const topSig = JSON.stringify([tt, lang(), asCal]);
  if (top.dataset.sig !== topSig) {
    top.dataset.sig = topSig;
    top.innerHTML = `
    <div class="toolbar"><div><h1 class="page">${t('nav.history')}</h1></div><div class="spacer"></div>
      <div class="seg" role="group" aria-label="${t('hist.view')}">${['calendar', 'list'].map((v) => `<button type="button" data-view="${v}" class="${v === historyView() ? 'on' : ''}" aria-pressed="${v === historyView()}">${t('hist.' + v)}</button>`).join('')}</div>
      <button class="btn ghost" id="clear-btn">${I.trash} ${t('hist.clear')}</button></div>
    <div class="stats">
      <div class="card stat feature"><div class="label">${t('hist.saved')}</div><div class="value num">${bytes(tt.saved)}</div>
        <div class="sub">${tt.before ? t('hist.smaller', { pct: savePct(tt.before, tt.before - tt.saved) }) : '&nbsp;'}</div></div>
      <div class="card stat"><div class="label">${t('hist.converted')}</div><div class="value num">${tt.n}</div><div class="sub">${t('hist.files')}</div></div>
      <div class="card stat"><div class="label">${t('hist.failed')}</div><div class="value num">${tt.failed}</div><div class="sub">${t('hist.kept')}</div></div>
    </div>`;
  }
  drawBroken();
  // The calendar also shows the queue: load it again when that changed, not for every percent of progress.
  const sig = JSON.stringify([recent, lang(), S.broken, asCal && [J.paused, J.bypass, J.queue.map((j) => [j.id, j.status])]]);
  if (root.dataset.sig === sig) return;
  root.dataset.sig = sig;
  if (asCal) { if (cal) cal.refresh(); else drawCalendar(root); return; }
  root.innerHTML = J.recent.length ? `<div class="card">${J.recent.map((j) => historyRow(j)).join('')}</div>` : `<div class="empty">${I.inbox}<p>${t('hist.empty')}</p></div>`;
  historyActions(root);
}

// The files marked as broken, and how far the new copy is: above the calendar and the list.
function drawBroken() {
  const el = $('#h-broken'), B = S.broken || [], sig = JSON.stringify([B, lang()]);
  if (el.dataset.sig === sig) return;
  el.dataset.sig = sig;
  el.innerHTML = B.length ? `<div class="card" style="margin-bottom:16px"><div style="padding:14px 16px 0"><h3 style="margin:0">${t('broken.title')}</h3><p class="help" style="margin:4px 0 0">${t('broken.help')}</p></div>${B.map((b) => `
      <div class="list-row" style="display:block"><div style="min-width:0"><div class="t">${esc(b.title)} ${brokenBadge(b.state)}</div>
          <div class="s">${esc(b.subtitle)} · ${when(b.updated)}</div>
          ${b.note ? `<div class="s">${esc(b.note)}</div>` : ''}${b.message ? `<div class="s" style="overflow-wrap:anywhere">${esc(b.message)}</div>` : ''}</div>
        <div class="btns" style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap">
          ${['marked', 'none'].includes(b.state) ? `<button class="btn sm" data-bsearch="${b.id}">${I.download} ${t('broken.search')}</button>` : ''}
          ${['search', 'download'].includes(b.state) ? '' : `<button class="btn sm ghost" data-bdel="${b.id}">${t(b.state === 'replaced' ? 'broken.remove' : 'broken.unmark')}</button>`}</div></div>`).join('')}</div>` : '';
  historyActions(el);
}
const isBroken = (j) => (S.broken || []).some((b) => b.job_id === j.id && b.state !== 'replaced');

function historyRow(j, poster = false) {
  return `
      <div class="list-row ${poster ? 'with-poster' : ''}">${poster ? rowPoster(j) : ''}
        <div style="min-width:0"><div class="t">${poster ? rowTitle(j) : esc(j.title)} ${statusBadge(j.status)} ${autoBadge(j)}</div>
          <div class="s">${esc(j.subtitle)} · ${when(j.finished)} · ${presetLabel(j.preset)}</div>
          ${j.message ? `<div class="s" style="color:${j.status === 'done' ? 'var(--good)' : j.status === 'failed' ? 'var(--bad)' : 'var(--muted)'}">${esc(j.message)}</div>` : ''}
          ${j.status === 'done' && j.kept_path && j.kept_until * 1000 > Date.now() ? `<div class="s">${t('hist.keptUntil', { date: when(j.kept_until) })}
            <button class="btn sm" data-undo="${j.id}" style="margin-left:6px">${I.retry} ${t('hist.undo')}</button></div>` : ''}
          ${j.status === 'done' && !isBroken(j) ? `<div class="s"><button class="btn sm ghost" style="margin-left:-8px" data-jbroken="${j.id}" data-title="${esc(`${j.title} ${j.subtitle}`)}">${t('broken.mark')}</button></div>` : ''}
          ${j.status === 'failed' && j.stage === 'damaged' ? `<div class="s" style="margin-top:6px"><button class="btn sm" data-redownload="${j.id}" data-app="${j.kind === 'movie' ? 'Radarr' : 'Sonarr'}">${I.download} ${t('hist.redownload')}</button></div>` : ''}</div>
        <div class="r">${j.status === 'done' ? `<span class="num">${bytes(j.size_before)} → <b>${bytes(j.size_after)}</b></span><br><span class="good num">−${bytes(j.size_before - j.size_after)}</span>` : ''}
          <div class="btns" style="margin-top:4px">
            ${!['done', 'redownload'].includes(j.status) ? `<button class="btn sm ghost" data-retry="${j.id}" title="${t('hist.retry')}" aria-label="${t('hist.retry')}">${I.retry}</button>` : ''}
            <button class="btn sm ghost" data-del="${j.id}" ${j.kept_path ? `data-kept="${esc(when(j.kept_until))}"` : ''} title="${t('hist.remove')}" aria-label="${t('hist.remove')}">${I.trash}</button></div></div>
        ${j.status === 'failed' && j.stage !== 'damaged' ? `<details data-log="${j.id}"><summary class="s" style="cursor:pointer">${t('hist.log')}</summary><pre class="log">${t('common.loading')}</pre></details>` : ''}
      </div>`;
}
/** Wires the buttons and logs of historyRow() inside root. */
function historyActions(root) {
  root.onclick = async (e) => {
    const b = e.target.closest('button'); if (!b) return;
    try {
      if (b.dataset.jbroken) {
        if (!confirm(t('broken.confirm', { title: b.dataset.title }))) return;
        await post(`/api/jobs/${b.dataset.jbroken}/broken`); toast(t('broken.marked'), 'good');
      }
      else if (b.dataset.bsearch) await post(`/api/broken/${b.dataset.bsearch}/search`);
      else if (b.dataset.bdel) await api(`/api/broken/${b.dataset.bdel}`, { method: 'DELETE' });
      else if (b.dataset.retry) { await post(`/api/jobs/${b.dataset.retry}/retry`); toast(t('hist.requeued'), 'good'); }
      else if (b.dataset.del) {
        if (b.dataset.kept && !confirm(t('hist.removeKept', { date: b.dataset.kept }))) return;
        await api('/api/jobs/' + b.dataset.del, { method: 'DELETE' });
      }
      else if (b.dataset.undo) {
        if (!confirm(t('hist.undoConfirm'))) return;
        await post(`/api/jobs/${b.dataset.undo}/undo`); toast(t('hist.undone'), 'good');
        setTimeout(() => loadLibrary(), 25000);
      } else if (b.dataset.redownload) {
        const app = b.dataset.app;
        if (!confirm(t('hist.redownloadConfirm', { app }))) return;
        const r = await post(`/api/jobs/${b.dataset.redownload}/redownload`);
        toast(t(r.blocklisted ? 'hist.redownloadedOther' : 'hist.redownloaded', { app }), 'good');
        setTimeout(() => loadLibrary(), 25000);
      } else return;
      await pollJobs();
    } catch (err) { toast(err.message, 'bad'); }
  };
  $$('details[data-log]', root).forEach((det) => det.addEventListener('toggle', async () => {
    if (!det.open || det.dataset.loaded) return;
    const j = await api('/api/jobs/' + det.dataset.log);
    $('pre', det).textContent = j.log || t('hist.noLog'); det.dataset.loaded = 1;
  }));
}

// --- calendar: what was done, what the queue will do and which kept originals go ---------------
const CAL_TONES = { planned: 'accent', done: 'good', failed: 'bad', expires: 'warn', skipped: '', reverted: '', redownload: '', cancelled: '' };
let calDays = {};
function drawCalendar(root) {
  root.innerHTML = '<div id="cal"></div>';
  cal = calendar($('#cal'), {
    key: 'history', lang: locale(),
    kinds: Object.fromEntries(Object.entries(CAL_TONES).map(([k, tone]) => [k, { tone, label: t('cal.' + k) }])),
    load: async (from, to) => {
      const end = parseDay(to); end.setDate(end.getDate() + 1);
      const r = await api(`/api/calendar?start=${parseDay(from) / 1000}&end=${end / 1000}`), days = {};
      const add = (ts, kind, j) => { ((days[isoDay(new Date(ts * 1000))] ||= {})[kind] ||= []).push(j); };
      r.planned.forEach((j) => add(j.status === 'running' ? Date.now() / 1000 : j.starts, 'planned', j));
      r.history.forEach((j) => add(j.finished, j.status, j));
      r.kept.forEach((j) => add(j.kept_until, 'expires', j));
      calDays = days;
      if (S.day) drawDay();
      return Object.fromEntries(Object.entries(days).map(([d, kinds]) => [d, Object.keys(CAL_TONES).filter((k) => kinds[k]).map((kind) =>
        ({ kind, label: calLabel(kind, kinds[kind]), plan: kind === 'planned' || kind === 'expires' }))]));
    },
    onOpen: (day, kind) => openDay({ day, kind }),
  });
}
// A title opened from a day has a way back to that day.
const dayBack = () => (S.detail?.from ? `<button class="btn sm ghost" id="day-back">${I.back} ${esc(dayName(S.detail.from.day))}</button>` : '');
function wireDayBack() { $('#day-back')?.addEventListener('click', () => openDay(S.detail.from)); }
function openDay(day) { S.detail = null; S.day = day; panel.open(''); drawDay(); $('#drawer').scrollTop = 0; }
function dayName(day) {
  const s = parseDay(day).toLocaleDateString(locale(), { weekday: 'long', day: 'numeric', month: 'long' });
  return s[0].toUpperCase() + s.slice(1);
}
const savedOf = (L) => L.reduce((s, j) => s + j.size_before - j.size_after, 0);
const calLabel = (kind, L) => t('cal.n.' + kind, { n: L.length }) + (kind === 'done' ? ` · −${bytes(savedOf(L))}` : '');
const rowPoster = (j) => `<img class="row-poster" src="${posterOf(j.kind, j.arr_id)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">`;
const rowTitle = (j) => `<button type="button" class="row-title" data-item="${j.kind === 'movie' ? 'movie' : 'series'}:${j.arr_id}">${esc(j.title)}</button>`;
const plannedRow = (j) => `<div class="list-row with-poster">${rowPoster(j)}
  <div style="min-width:0"><div class="t">${rowTitle(j)} ${j.status === 'running' ? statusBadge('running') : ''} ${autoBadge(j)}</div>
    <div class="s">${esc(j.subtitle)} · ${presetLabel(j.preset)}${j.status === 'running' ? '' : ' · ' + t('cal.around', { time: clock(j.starts) })}</div></div>
  <div class="r num">${bytes(j.size_before)} → <span class="good">~${bytes(j.est_size)}</span><br><span class="muted">~${dur(j.est_seconds)}</span></div></div>`;

function drawDay() {
  const { day, kind } = S.day, groups = calDays[day] || {}, kinds = Object.keys(CAL_TONES).filter((k) => groups[k]);
  const pick = kinds.includes(kind) ? kind : null;
  const near = nearDay(day), d = $('#drawer'), top = d.scrollTop;
  d.innerHTML = `<div class="drawer-head"><h2>${esc(dayName(day))}${near ? ` <span class="muted day-near">${esc(near)}</span>` : ''}</h2>
      <button class="icon-btn" data-close aria-label="${t('common.close')}">${I.x}</button></div>
    <div class="drawer-body">
      ${kinds.length > 1 ? `<div class="pills day-kinds" role="group" aria-label="${t('cal.show')}">${[null, ...kinds].map((k) => `<button type="button" data-kind="${k || ''}" class="${k === pick ? 'on' : ''}" aria-pressed="${k === pick}">${k ? t('cal.' + k) : t('cal.all')}</button>`).join('')}</div>` : ''}
      ${kinds.filter((k) => !pick || k === pick).map((k) => `<div class="section-title">${esc(calLabel(k, groups[k]))}</div>
        ${k === 'planned' ? `<p class="help">${t('cal.plannedHelp')}</p>` : k === 'expires' ? `<p class="help">${t('cal.expiresHelp')}</p>` : ''}
        <div class="card">${groups[k].map((j) => (k === 'planned' ? plannedRow(j) : historyRow(j, true))).join('')}</div>`).join('')
        || `<div class="empty">${I.clock}<p>${t('cal.nothing')}</p></div>`}
    </div>`;
  d.scrollTop = top;
  $('[data-close]', d).onclick = () => closeDrawer();
  const body = $('.drawer-body', d); historyActions(body);
  body.addEventListener('click', (e) => {
    const k = e.target.closest('[data-kind]'), i = e.target.closest('[data-item]');
    if (k) { S.day.kind = k.dataset.kind || null; drawDay(); d.scrollTop = 0; }
    else if (i) { const [type, id] = i.dataset.item.split(':'); openDetail(type, +id); }
  });
}

// ==========================================================================
// Polling the queue
// ==========================================================================
let pollSeq = 0, pollApplied = 0;
export async function pollJobs() {
  if (!S.setupDone || !S.auth.loggedIn) return;
  // Polls can overlap (timer plus a tab switch, or a frozen tab that wakes up);
  // an older answer that arrives late must not overwrite a newer one.
  const seq = ++pollSeq;
  let J;
  try { J = await api('/api/jobs'); } catch { return; }
  if (seq < pollApplied) return;
  pollApplied = seq;
  S.jobs = J;
  // A measurement for Shrink anyway started or finished: the tiles show the result.
  const ms = JSON.stringify([J.measuring, J.measureWaiting]);
  if (S.measuring !== undefined && S.measuring !== ms)
    loadLibrary().then(() => { if (S.route === 'library') { updateGrid(); updateSelectionBar(); } }).catch(() => {});
  S.measuring = ms;
  const run = J.queue.find((j) => j.status === 'running');
  const qc = $('#queue-count'); qc.hidden = !J.queue.length; qc.textContent = J.queue.length;
  const hc = $('#history-count'); hc.hidden = !J.totals.failed; hc.textContent = J.totals.failed;
  hc.title = t('hist.failedCount', { n: J.totals.failed });
  const mp = $('#mini-progress');
  if (run && S.route !== 'queue') {
    mp.hidden = false;
    mp.innerHTML = `<span class="spinner" style="width:12px;height:12px"></span><span class="txt">${esc(run.title.slice(0, 26))}</span>
      <span class="bar"><i style="width:${(run.progress || 0) * 100}%"></i></span><span class="num">${Math.round((run.progress || 0) * 100)}%</span>`;
    mp.onclick = () => { location.hash = '#/queue'; };
  } else mp.hidden = true;
  // Toast once per newly finished job, by its finish time: a count can change for
  // other reasons (undo) and the same change could otherwise be seen twice.
  const last = J.recent.find((j) => j.status === 'done');
  if (S.doneCount != null && last && last.finished > (S.lastDone ?? 0))
    toast(t('toast.saved', { title: last.title, size: bytes(last.size_before - last.size_after) }), 'good');
  if (S.doneCount != null && J.totals.n !== S.doneCount) {
    // Sonarr/Radarr need a moment for the rescan; then reload the library.
    setTimeout(() => loadLibrary().then(() => S.route === 'library' && updateGrid()), 25000);
  }
  S.doneCount = J.totals.n;
  S.lastDone = Math.max(S.lastDone ?? 0, last?.finished ?? 0);
  if (S.route === 'queue') drawQueue();
  else if (S.route === 'history') { S.broken = (await api('/api/broken').catch(() => null))?.items || S.broken; drawHistory(); }
  else if (S.route === 'library' && S.lib) { updateOverlays(); updateStats(); }
  if (S.detail?.data) updateDetailBadges();
}
function schedulePoll() {
  const busy = S.jobs?.queue?.some((j) => j.status === 'running');
  const ms = document.hidden ? 15000 : S.route === 'queue' ? 1500 : busy ? 3000 : 8000;
  setTimeout(async () => { await pollJobs(); schedulePoll(); }, ms);
}

// ==========================================================================
// Login
// ==========================================================================
function renderLogin() {
  document.body.classList.add('login-mode');
  $('#view').innerHTML = `
    <form class="card login" id="login-form">
      <img src="/static/icon.svg" alt="" width="56" height="56">
      <h1>Shrinkarr</h1>
      <label>${t('login.user')}<input class="input" name="user" autocomplete="username" required></label>
      <label>${t('login.password')}<input class="input" name="password" type="password" autocomplete="current-password" required></label>
      <p class="login-err" id="login-err" hidden>${t('login.wrong')}</p>
      <button class="btn primary lg" type="submit">${I.lock} ${t('login.submit')}</button>
    </form>`;
  $('#login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target), btn = $('button', e.target);
    btn.disabled = true;
    try {
      await post('/api/auth/login', { user: fd.get('user'), password: fd.get('password') });
      location.reload();
    } catch { $('#login-err').hidden = false; btn.disabled = false; }
  });
  $('input', $('#login-form')).focus();
}
events.addEventListener('login', () => { if (S.auth.loggedIn) { S.auth.loggedIn = false; renderLogin(); } });

// --- start -------------------------------------------------------------------------
applyStaticTexts();
(async () => {
  try { S.auth = await api('/api/auth/status'); } catch { /* network error: try anyway */ }
  if (!S.auth.loggedIn) { renderLogin(); return; }
  $('#logout-btn').hidden = !S.auth.enabled;
  try { S.setupDone = (await api('/api/setup')).setupDone; } catch { /* keep default */ }
  await pollJobs();
  await route(true);
  schedulePoll();
})();
