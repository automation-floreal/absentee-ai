/* ==========================================================================
   Absentee AI — front-end (plain JavaScript, no build step)

   How it works
   - On load, every JSON file in docs/data/ is fetched (a missing file is fine:
     that screen shows an empty state instead of crashing).
   - A tiny hash router (#overview, #headcount, ...) draws one screen at a time.
   - dataTable() is a reusable table with search, column sorting, "show more"
     and CSV export. Every person list uses it.
   - The Import screen talks to the GitHub API directly from the browser using
     a fine-grained token stored in this browser only (localStorage).

   Sections in this file
     1. Utilities        4. Screens (Overview ... Model accuracy)
     2. Data loading     5. Import screen (settings, parse, validate, upload, poll)
     3. Components       6. Router / start-up
   ========================================================================== */
'use strict';

/* ---------------------------------------------------------------- 1. Utilities */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/** Escape text before putting it into HTML. */
function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
/** Create an element from an HTML string. */
function html(str) {
  const t = document.createElement('template');
  t.innerHTML = str.trim();
  return t.content.firstElementChild;
}
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const fmt = {
  pct: (v, d = 0) => (v == null || isNaN(v)) ? '—' : (v * 100).toFixed(d) + '%',
  num: (v, d = 0) => (v == null || isNaN(v)) ? '—' : Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d }),
  /** '2026-11-28' -> 'Sat 28 Nov' */
  day: s => { if (!s) return '—'; const d = new Date(s.slice(0, 10) + 'T00:00:00'); return `${DAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}`; },
  /** '2026-11-28' -> '28 Nov 2026' */
  date: s => { if (!s) return '—'; const d = new Date(s.slice(0, 10) + 'T00:00:00'); return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`; },
};
const signed = v => { const r = Math.round(v); return r === 0 ? '0' : (r > 0 ? '+' : '') + fmt.num(r); };

/** localStorage wrapper — never throws (private mode, blocked storage ...). */
const store = {
  get(k, def = null) { try { const v = localStorage.getItem('absentee.' + k); return v == null ? def : JSON.parse(v); } catch { return def; } },
  set(k, v) { try { localStorage.setItem('absentee.' + k, JSON.stringify(v)); return true; } catch { return false; } },
  del(k) { try { localStorage.removeItem('absentee.' + k); } catch { /* ignore */ } },
};

/* ------------------------------------------------------------- 2. Data loading */
const FILES = ['summary', 'headcount_forecast', 'individual_risk', 'late_risk', 'chronic', 'attrition',
  'eid_return', 'overtime', 'anomalies', 'accuracy', 'import_log'];
const D = {};          // loaded data, e.g. D.summary
const charts = [];     // live Chart.js instances (destroyed on screen change)

async function loadJSON(name) {
  try {
    const r = await fetch(`data/${name}.json?v=${Date.now()}`, { cache: 'no-store' });
    if (!r.ok) return null;
    return await r.json();
  } catch { return null; }
}
async function loadAll() {
  const res = await Promise.all(FILES.map(loadJSON));
  FILES.forEach((f, i) => { D[f] = res[i]; });
  drawHeader();
}

function drawHeader() {
  const s = D.summary;
  $('#factoryName').textContent = s?.factory || 'Workforce absence prediction';
  $('#footFactory').textContent = s?.factory || '';
  $('#dataStatus').innerHTML = s
    ? `Data up to: <b>${fmt.date(s.data_end)}</b> · Last retrained: <b>${esc(s.last_retrained)}</b>${s.demo ? ' · <span class="chip navy">Test data</span>' : ''}`
    : 'No data yet';
}

/* --------------------------------------------------------------- 3. Components */
function empty(msg = 'No data available yet.') { return `<div class="empty">${esc(msg)}</div>`; }

function chip(status, label) { return `<span class="chip ${status}">${esc(label)}</span>`; }
const STATUS_LABEL = { green: '● OK', amber: '▲ Short', red: '■ Critical' };

function riskBar(p) {
  const cls = p >= 0.5 ? 'hi' : p >= 0.25 ? 'mid' : '';
  return `<span class="riskbar"><b class="num">${fmt.pct(p)}</b><span class="track"><span class="fill ${cls}" style="width:${Math.min(100, p * 100).toFixed(0)}%"></span></span></span>`;
}

/** Small inline SVG trend line (6 monthly values). */
function sparkline(vals, w = 90, h = 26) {
  const v = (vals || []).map(x => x == null ? null : x);
  const ok = v.filter(x => x != null);
  if (ok.length < 2) return '—';
  const max = Math.max(0.05, ...ok);
  const step = w / (v.length - 1);
  const pts = v.map((x, i) => x == null ? null : `${(i * step).toFixed(1)},${(h - 3 - (x / max) * (h - 6)).toFixed(1)}`).filter(Boolean);
  const last = pts[pts.length - 1].split(',');
  return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="Monthly absence trend: ${ok.map(x => fmt.pct(x)).join(', ')}">
    <polyline fill="none" stroke="#257de0" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="${pts.join(' ')}"/>
    <circle cx="${last[0]}" cy="${last[1]}" r="3" fill="#257de0"/></svg>`;
}

/** Download rows as CSV (client side). */
function downloadCSV(filename, columns, rows) {
  const cols = columns.filter(c => c.csv !== false);
  const cell = v => { const s = String(v ?? ''); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  const lines = [cols.map(c => cell(c.label)).join(',')]
    .concat(rows.map(r => cols.map(c => cell(c.csvValue ? c.csvValue(r) : (c.value ? c.value(r) : r[c.key]))).join(',')));
  const blob = new Blob(['﻿' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

/**
 * Reusable table: search box, sortable headers, "show more", CSV export.
 * columns: [{ key, label, num, render(row)->html, value(row)->sort/csv value, csv:false }]
 */
function dataTable({ columns, rows, filename = 'table.csv', search = true, pageSize = 50, sort = null, placeholder = 'Search…', toolbarExtra = '' }) {
  const wrap = html(`<div>
    <div class="toolbar">${search ? `<input type="search" placeholder="${esc(placeholder)}" aria-label="Search table">` : ''}
      ${toolbarExtra}<span class="muted small count"></span>
      <button class="btn secondary no-print" data-act="csv" style="margin-left:auto">⬇ Export CSV</button></div>
    <div class="table-wrap"><table><thead><tr></tr></thead><tbody></tbody></table></div>
    <div class="more no-print"></div></div>`);
  let q = '', shown = pageSize, sortKey = sort?.key ?? null, sortDir = sort?.dir ?? -1;
  const val = (c, r) => c.value ? c.value(r) : r[c.key];
  const headRow = $('thead tr', wrap);
  columns.forEach(c => {
    const th = html(`<th class="${c.num ? 'num' : ''}" scope="col">${esc(c.label)}</th>`);
    if (c.sortable !== false) th.addEventListener('click', () => { if (sortKey === c.key) sortDir = -sortDir; else { sortKey = c.key; sortDir = c.num ? -1 : 1; } draw(); });
    headRow.appendChild(th);
  });
  function current() {
    let r = rows;
    if (q) {
      const t = q.toLowerCase();
      r = r.filter(row => columns.some(c => String(val(c, row) ?? '').toLowerCase().includes(t)));
    }
    if (sortKey != null) {
      const c = columns.find(x => x.key === sortKey);
      r = [...r].sort((a, b) => {
        const x = val(c, a), y = val(c, b);
        if (x == null) return 1; if (y == null) return -1;
        return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))) * sortDir;
      });
    }
    return r;
  }
  function draw() {
    const r = current();
    $$('th', wrap).forEach((th, i) => { th.classList.toggle('sorted-asc', columns[i].key === sortKey && sortDir === 1); th.classList.toggle('sorted-desc', columns[i].key === sortKey && sortDir === -1); });
    $('tbody', wrap).innerHTML = r.length
      ? r.slice(0, shown).map(row => `<tr>${columns.map(c => `<td class="${c.num ? 'num' : ''} ${c.cls || ''}">${c.render ? c.render(row) : esc(val(c, row))}</td>`).join('')}</tr>`).join('')
      : `<tr><td colspan="${columns.length}">${empty(q ? 'No rows match your search.' : 'Nothing to show.')}</td></tr>`;
    $('.count', wrap).textContent = `${r.length} row${r.length === 1 ? '' : 's'}`;
    $('.more', wrap).innerHTML = r.length > shown ? `<button class="btn secondary">Show more (${r.length - shown} left)</button>` : '';
    const mb = $('.more button', wrap);
    if (mb) mb.onclick = () => { shown += pageSize; draw(); };
  }
  const s = $('input[type=search]', wrap);
  if (s) s.addEventListener('input', () => { q = s.value.trim(); shown = pageSize; draw(); });
  $('[data-act=csv]', wrap).onclick = () => downloadCSV(filename, columns, current());
  wrap.setRows = newRows => { rows = newRows; shown = pageSize; draw(); };
  draw();
  return wrap;
}

/** Chart.js wrapper: falls back to a message if the CDN could not load. */
function makeChart(canvas, config) {
  if (!window.Chart) {
    canvas.replaceWith(html('<div class="empty">Chart library could not load (offline?). The table below has the same numbers.</div>'));
    return null;
  }
  Chart.defaults.font.family = getComputedStyle(document.documentElement).fontFamily;
  Chart.defaults.color = '#5f6b7a';
  config.options = Object.assign({ responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
    plugins: {} }, config.options || {});
  const c = new Chart(canvas, config);
  charts.push(c);
  return c;
}
const GRID = { color: '#eef1f5' };
const BLUE = '#257de0', ORANGE = '#f47230', NAVY = '#1a3a5c';

function head(title, sub, extra = '') {
  return `<div class="screen-head"><div><h2>${esc(title)}</h2>${sub ? `<p>${sub}</p>` : ''}</div>${extra}</div>`;
}
function uniq(a) { return [...new Set(a)].sort(); }
function options(list, sel, allLabel) {
  return (allLabel ? `<option value="">${esc(allLabel)}</option>` : '') + list.map(v => `<option value="${esc(v)}" ${v === sel ? 'selected' : ''}>${esc(v)}</option>`).join('');
}
const deptCols = [
  { key: 'department', label: 'Department' },
  { key: 'line', label: 'Line' },
];
const personCols = [
  { key: 'name', label: 'Name', render: r => `<b>${esc(r.name)}</b>`, value: r => r.name },
  { key: 'emp_id', label: 'Emp ID', render: r => esc(r.emp_id) },
  ...deptCols,
];

/* ------------------------------------------------------------------ 4. Screens */
const screens = {};

/* ---- Overview ---- */
screens.overview = el => {
  const s = D.summary;
  if (!s) { el.innerHTML = head('Overview') + empty('No predictions yet. Run the pipeline in GitHub Actions or upload data on the Import screen.'); return; }
  const k = s.kpi;
  const cal = s.next_day_calendar || {};
  const notes = [];
  if (cal.after_off) notes.push('first working day after the weekly off / a holiday — absence is usually higher');
  if (cal.post_payday) notes.push('within 3 days after payday — absence is usually higher');
  if (cal.eid_reopen) notes.push(`day ${cal.eid_reopen} after the Eid reopening — many workers are still travelling back`);
  const red = k.lines_red > 0 ? 'red' : k.lines_below_required > 0 ? 'amber' : 'green';
  el.innerHTML = head('Overview', `Forecast for <b>${fmt.day(s.next_day)}</b> and the next 7 working days.`,
      `<button class="btn secondary no-print" id="printBtn">🖨 Print / Save as PDF</button>`) +
    `<div class="print-only small muted" style="margin-bottom:.6rem">${esc(s.factory)} · Data up to ${fmt.date(s.data_end)} · Printed ${new Date().toLocaleString()}</div>` +
    (s.stale_days > 2 ? `<div class="banner warn">⚠ The latest punch data is from <b>${fmt.date(s.data_end)}</b> (${s.stale_days} days ago). Predictions are less reliable until new punches are imported — use the <a href="#import">Import data</a> screen.</div>` : '') +
    (s.demo ? `<div class="banner info no-print">These numbers come from <b>synthetic test data</b> (fake employees), not real factory records.</div>` : '') +
    `<div class="kpis">
      <a class="kpi" href="#headcount"><div class="label">Expected absent · ${fmt.day(s.next_day)}</div><div class="value">${fmt.num(k.expected_absent)}</div><div class="sub">${fmt.pct(k.expected_absent_pct, 1)} of ${fmt.num(k.active)} active</div></a>
      <a class="kpi ${red}" href="#headcount"><div class="label">Lines below required</div><div class="value">${k.lines_below_required}</div><div class="sub">of ${k.lines_total} lines · ${k.lines_red} critical</div></a>
      <a class="kpi" href="#individual"><div class="label">High-risk people</div><div class="value">${k.high_risk_people}</div><div class="sub">absence risk ≥ 30% tomorrow</div></a>
      <a class="kpi ${k.attrition_alerts ? 'amber' : ''}" href="#attrition"><div class="label">Attrition alerts</div><div class="value">${k.attrition_alerts}</div><div class="sub">resign risk ≥ 25% in 60 days</div></a>
      <a class="kpi" href="#chronic"><div class="label">Chronic absentees</div><div class="value">${k.chronic}</div><div class="sub">rising absence trend</div></a>
      <a class="kpi ${k.anomalies_high ? 'red' : ''}" href="#anomalies"><div class="label">Punch anomalies</div><div class="value">${k.anomalies}</div><div class="sub">${k.anomalies_high} high severity (90 days)</div></a>
    </div>` +
    (notes.length ? `<div class="note">📅 ${fmt.day(s.next_day)} is the ${notes.join('; ')}.</div>` : '') +
    `<div class="grid two">
      <div class="card"><h3>Expected absent — next 7 working days</h3><div class="chart-box"><canvas id="c7"></canvas></div></div>
      <div class="card"><h3>Predicted vs actual absent — last 30 working days</h3><div class="chart-box"><canvas id="cpa"></canvas></div>
        <p class="small muted" style="margin:.5rem 0 0">Backtest: the model was trained without these days, then asked to forecast them. ${esc(D.accuracy?.models?.[0]?.headline || '')}</p></div>
    </div>
    <div class="grid two">
      <div class="card"><h3>Lines most at risk · ${fmt.day(s.next_day)}</h3><div id="riskLines"></div></div>
      <div class="card"><h3>Next long holiday</h3><div id="eidBox"></div></div>
    </div>`;
  $('#printBtn').onclick = () => window.print();
  const f = s.forecast_7d || [];
  makeChart($('#c7'), {
    type: 'bar',
    data: { labels: f.map(r => fmt.day(r.date)), datasets: [{ label: 'Expected absent', data: f.map(r => Math.round(r.expected_absent)), backgroundColor: BLUE, borderRadius: 4, maxBarThickness: 38 }] },
    options: { plugins: { legend: { display: false }, tooltip: { callbacks: { afterLabel: c => `${fmt.pct(f[c.dataIndex].expected_absent / f[c.dataIndex].active, 1)} of active · expected present ${fmt.num(f[c.dataIndex].expected_present)}` } } },
      scales: { y: { beginAtZero: true, grid: GRID, title: { display: true, text: 'people' } }, x: { grid: { display: false } } } },
  });
  const pa = s.predicted_vs_actual || { dates: [] };
  makeChart($('#cpa'), {
    type: 'line',
    data: { labels: pa.dates.map(fmt.day), datasets: [
      { label: 'Actual', data: pa.actual, borderColor: NAVY, backgroundColor: NAVY, borderWidth: 2, pointRadius: 2, tension: .25 },
      { label: 'Predicted', data: pa.predicted, borderColor: ORANGE, backgroundColor: ORANGE, borderWidth: 2, pointRadius: 2, borderDash: [5, 4], tension: .25 }] },
    options: { plugins: { legend: { position: 'bottom' } }, scales: { y: { beginAtZero: true, grid: GRID, title: { display: true, text: 'absent people' } }, x: { grid: { display: false }, ticks: { maxTicksLimit: 8 } } } },
  });
  const rows = (D.headcount_forecast?.rows || []).filter(r => r.date === s.next_day).sort((a, b) => (a.gap / a.required) - (b.gap / b.required)).slice(0, 6);
  $('#riskLines').innerHTML = rows.length ? `<div class="table-wrap"><table><thead><tr><th>Line</th><th class="num">Required</th><th class="num">Expected present</th><th class="num">Gap</th><th>Status</th></tr></thead><tbody>${
    rows.map(r => `<tr><td><b>${esc(r.line)}</b> <span class="muted small">${esc(r.department)}</span></td><td class="num">${r.required}</td><td class="num">${fmt.num(r.exp_present)}</td><td class="num">${signed(Math.round(r.gap))}</td><td>${chip(r.status, STATUS_LABEL[r.status])}</td></tr>`).join('')}</tbody></table></div>` : empty();
  const e = s.next_eid;
  $('#eidBox').innerHTML = e ? `<p style="margin:0 0 .5rem"><b>${esc(e.name)}</b> · closed ${fmt.day(e.closure_from)} – ${fmt.day(e.closure_to)}</p>
    <div class="summary-grid">${[1, 2, 3].map(i => `<div><span class="muted small">Day ${i} · ${fmt.day(e.reopen_dates?.[i - 1])}</span><b>${fmt.pct(e['factory_k' + i])}</b><span class="small muted">expected back</span></div>`).join('')}</div>
    <p class="small muted">About ${fmt.num(e.expected_absent_k1)} people are expected to be missing on the first day. <a href="#eid">Details by department →</a></p>` : empty('No long holiday found in the holiday calendar.');
};

/* ---- Headcount forecast ---- */
screens.headcount = el => {
  const H = D.headcount_forecast;
  if (!H?.rows?.length) { el.innerHTML = head('Headcount forecast') + empty(); return; }
  const depts = uniq(H.rows.map(r => r.department));
  el.innerHTML = head('Headcount forecast', 'Expected present headcount per line against the required headcount. Green = enough people, amber = short, red = more than 5% short.') +
    `<div class="card"><div class="toolbar">
      <label class="field">Day<select id="fDay">${H.dates.map(d => `<option value="${d}">${fmt.day(d)}</option>`).join('')}<option value="">All 7 days</option></select></label>
      <label class="field">Department<select id="fDept">${options(depts, '', 'All departments')}</select></label>
      <label class="field">Line<select id="fLine"><option value="">All lines</option></select></label></div>
      <div id="deptSum"></div></div>
     <div class="card"><h3>By line</h3><div id="tbl"></div></div>`;
  const cols = [
    { key: 'date', label: 'Day', render: r => fmt.day(r.date) },
    ...deptCols,
    { key: 'active', label: 'Active', num: true },
    { key: 'required', label: 'Required', num: true },
    { key: 'exp_absent', label: 'Expected absent', num: true, render: r => fmt.num(r.exp_absent, 1), csvValue: r => r.exp_absent.toFixed(1) },
    { key: 'exp_present', label: 'Expected present', num: true, render: r => fmt.num(r.exp_present), csvValue: r => r.exp_present.toFixed(1) },
    { key: 'gap', label: 'Gap', num: true, render: r => `<b>${signed(Math.round(r.gap))}</b>`, csvValue: r => r.gap.toFixed(1) },
    { key: 'status', label: 'Status', render: r => chip(r.status, STATUS_LABEL[r.status]), value: r => ({ red: 0, amber: 1, green: 2 })[r.status] },
  ];
  const t = dataTable({ columns: cols, rows: [], filename: 'headcount_forecast.csv', search: false, sort: { key: 'status', dir: 1 } });
  $('#tbl').appendChild(t);
  const update = () => {
    const day = $('#fDay').value, dept = $('#fDept').value;
    const lineSel = $('#fLine');
    const lines = uniq(H.rows.filter(r => !dept || r.department === dept).map(r => r.line));
    const keep = lines.includes(lineSel.value) ? lineSel.value : '';
    lineSel.innerHTML = options(lines, keep, 'All lines');
    const line = keep;
    const rows = H.rows.filter(r => (!day || r.date === day) && (!dept || r.department === dept) && (!line || r.line === line));
    t.setRows(rows);
    // department summary
    const by = {};
    rows.forEach(r => { const k = r.department; by[k] = by[k] || { a: 0, q: 0, x: 0, p: 0 }; by[k].a += r.active; by[k].q += r.required; by[k].x += r.exp_absent; by[k].p += r.exp_present; });
    const red = 0.05;
    $('#deptSum').innerHTML = `<div class="table-wrap"><table><thead><tr><th>Department${day ? '' : ' (7-day total)'}</th><th class="num">Required</th><th class="num">Expected absent</th><th class="num">Expected present</th><th class="num">Gap</th><th>Status</th></tr></thead><tbody>${
      Object.entries(by).map(([k, v]) => { const g = v.p - v.q; const st = g > -0.5 ? 'green' : g >= -red * v.q ? 'amber' : 'red';
        return `<tr><td><b>${esc(k)}</b></td><td class="num">${fmt.num(v.q)}</td><td class="num">${fmt.num(v.x)}</td><td class="num">${fmt.num(v.p)}</td><td class="num">${signed(Math.round(g))}</td><td>${chip(st, STATUS_LABEL[st])}</td></tr>`; }).join('')}</tbody></table></div>`;
  };
  ['#fDay', '#fDept', '#fLine'].forEach(s => $(s).addEventListener('change', update));
  update();
};

/* ---- Individual risk ---- */
screens.individual = el => {
  const R = D.individual_risk;
  if (!R?.people?.length) { el.innerHTML = head('Individual risk') + empty(); return; }
  el.innerHTML = head('Individual absence risk', `The ${R.people.length} people most likely to be absent on <b>${fmt.day(R.date)}</b>. Recent factory absence rate: ${fmt.pct(R.factory_rate, 1)}.`) + '<div class="card" id="t"></div>';
  $('#t').appendChild(dataTable({ filename: 'individual_risk.csv', placeholder: 'Search name, ID, line, reason…', sort: { key: 'risk', dir: -1 }, columns: [
    { key: 'rank', label: '#', num: true, value: r => R.people.indexOf(r) + 1 },
    ...personCols,
    { key: 'risk', label: 'Risk tomorrow', num: true, render: r => riskBar(r.risk), csvValue: r => r.risk.toFixed(3) },
    { key: 'reason', label: 'Why flagged', cls: 'reason' },
  ], rows: R.people }));
};

/* ---- Late arrivals ---- */
screens.late = el => {
  const L = D.late_risk;
  if (!L?.people?.length) { el.innerHTML = head('Late arrivals') + empty(); return; }
  el.innerHTML = head('Late arrival risk', `Chance of arriving late on <b>${fmt.day(L.date)}</b>, if the person comes to work. Late = more than the configured minutes after shift start.`) +
    '<div class="card"><h3>Lines</h3><div id="tl"></div></div><div class="card"><h3>People most likely to be late</h3><div id="tp"></div></div>';
  $('#tl').appendChild(dataTable({ filename: 'late_lines.csv', search: false, pageSize: 10, sort: { key: 'late_pct', dir: -1 }, columns: [
    ...deptCols, { key: 'people', label: 'People', num: true },
    { key: 'expected_late', label: 'Expected late', num: true, render: r => fmt.num(r.expected_late, 1), csvValue: r => r.expected_late.toFixed(1) },
    { key: 'late_pct', label: 'Expected late %', num: true, render: r => fmt.pct(r.late_pct, 1), csvValue: r => r.late_pct.toFixed(3) },
  ], rows: L.lines }));
  $('#tp').appendChild(dataTable({ filename: 'late_people.csv', sort: { key: 'risk', dir: -1 }, columns: [
    ...personCols, { key: 'shift', label: 'Shift' },
    { key: 'risk', label: 'Late risk', num: true, render: r => riskBar(r.risk), csvValue: r => r.risk.toFixed(3) },
    { key: 'reason', label: 'Why flagged', cls: 'reason' },
  ], rows: L.people }));
};

/* ---- Chronic absentees ---- */
screens.chronic = el => {
  const C = D.chronic;
  if (!C?.people) { el.innerHTML = head('Chronic absentees') + empty(); return; }
  el.innerHTML = head('Chronic absentees', 'People whose absence is high and staying high or rising. The trend line shows the last 6 months (oldest on the left). Suggested action: HR conversation, check health or family issues.') + '<div class="card" id="t"></div>';
  $('#t').appendChild(C.people.length ? dataTable({ filename: 'chronic_absentees.csv', sort: { key: 'score', dir: -1 }, columns: [
    ...personCols,
    { key: 'trend', label: '6-month trend', sortable: false, render: r => sparkline(r.trend), csvValue: r => (r.trend || []).map(v => v == null ? '' : (v * 100).toFixed(0) + '%').join(' ') },
    { key: 'rate30', label: '30-day', num: true, render: r => fmt.pct(r.rate30) },
    { key: 'rate90', label: '90-day', num: true, render: r => fmt.pct(r.rate90) },
    { key: 'score', label: 'Score', num: true },
    { key: 'reason', label: 'Why flagged', cls: 'reason' },
  ], rows: C.people }) : html(`<div>${empty('Nobody meets the chronic-absence rule right now.')}</div>`));
};

/* ---- Attrition ---- */
screens.attrition = el => {
  const A = D.attrition;
  if (!A?.people?.length) { el.innerHTML = head('Attrition warning') + empty(); return; }
  el.innerHTML = head('Attrition early warning', `Chance that each person resigns or stops coming within the next ${A.horizon_days} days, based on how their attendance has changed compared with their own normal pattern.`) + '<div class="card" id="t"></div>';
  $('#t').appendChild(dataTable({ filename: 'attrition_warning.csv', sort: { key: 'risk', dir: -1 }, columns: [
    ...personCols,
    { key: 'risk', label: `Risk (${A.horizon_days} days)`, num: true, render: r => riskBar(r.risk), csvValue: r => r.risk.toFixed(3) },
    { key: 'tenure_months', label: 'Tenure (months)', num: true, render: r => fmt.num(r.tenure_months, 0) },
    { key: 'reason', label: 'Why flagged', cls: 'reason' },
  ], rows: A.people }));
};

/* ---- Eid return ---- */
screens.eid = el => {
  const E = D.eid_return;
  const n = E?.next_event;
  if (!n) { el.innerHTML = head('Eid return') + empty('No upcoming long holiday in the holiday calendar. Upload the calendar on the Import screen (type "eid" for long closures).'); return; }
  const last = E.last_event?.name || 'last Eid';
  el.innerHTML = head('Eid / holiday return forecast', `<b>${esc(n.name)}</b>: factory closed ${fmt.day(n.closure_from)} – ${fmt.day(n.closure_to)}. Share of active workers expected back on the first three working days, compared with ${esc(last)}.`) +
    `<div class="kpis" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr))">${[1, 2, 3].map(i => `<div class="kpi"><div class="label">Day ${i} · ${fmt.day(n.reopen_dates?.[i - 1])}</div><div class="value">${fmt.pct(n['factory_k' + i])}</div><div class="sub">expected to return</div></div>`).join('')}
      <div class="kpi amber"><div class="label">Missing on day 1</div><div class="value">${fmt.num(n.expected_absent_k1)}</div><div class="sub">people (estimate)</div></div></div>
     <div class="card"><h3>Day 1 return by department</h3><div class="chart-box"><canvas id="ce"></canvas></div></div>
     <div class="card"><h3>By department — forecast vs ${esc(last)} actual</h3><div id="t"></div></div>
     <div class="card"><h3>Past holidays — factory return %</h3><div id="h"></div></div>`;
  const rows = E.by_dept || [];
  makeChart($('#ce'), {
    type: 'bar',
    data: { labels: rows.map(r => r.department), datasets: [
      { label: 'Forecast day 1', data: rows.map(r => +(r.pred_k1 * 100).toFixed(1)), backgroundColor: BLUE, borderRadius: 4, maxBarThickness: 26 },
      { label: `${last} day 1 (actual)`, data: rows.map(r => r.last_k1 == null ? null : +(r.last_k1 * 100).toFixed(1)), backgroundColor: ORANGE, borderRadius: 4, maxBarThickness: 26 }] },
    options: { plugins: { legend: { position: 'bottom' }, tooltip: { callbacks: { label: c => `${c.dataset.label}: ${c.raw}%` } } },
      scales: { y: { min: 0, max: 100, grid: GRID, ticks: { callback: v => v + '%' } }, x: { grid: { display: false } } } },
  });
  const p = k => ({ key: k, label: k.replace('pred_k', 'Forecast day ').replace('last_k', 'Last Eid day '), num: true, render: r => fmt.pct(r[k]), csvValue: r => r[k] == null ? '' : r[k].toFixed(3) });
  $('#t').appendChild(dataTable({ filename: 'eid_return.csv', search: false, sort: { key: 'pred_k1', dir: 1 }, columns: [
    { key: 'department', label: 'Department' }, { key: 'active', label: 'Active', num: true },
    p('pred_k1'), p('pred_k2'), p('pred_k3'), p('last_k1'), p('last_k2'), p('last_k3')], rows }));
  $('#h').appendChild(dataTable({ filename: 'eid_history.csv', search: false, columns: [
    { key: 'event', label: 'Holiday' }, { key: 'date', label: 'Reopened', render: r => fmt.date(r.date) },
    { key: 'k1', label: 'Day 1', num: true, render: r => fmt.pct(r.k1) }, { key: 'k2', label: 'Day 2', num: true, render: r => fmt.pct(r.k2) },
    { key: 'k3', label: 'Day 3', num: true, render: r => fmt.pct(r.k3) }], rows: E.history || [] }));
};

/* ---- Overtime ---- */
screens.overtime = el => {
  const O = D.overtime;
  if (!O?.rows?.length) { el.innerHTML = head('Overtime need') + empty(); return; }
  const depts = uniq(O.rows.map(r => r.department));
  el.innerHTML = head('Overtime need', `Overtime hours needed to cover expected absence = expected absent × ${O.hours_per_day} h × coverage factor ${O.coverage_factor} (set in config.yaml).`) +
    `<div class="card"><div class="toolbar"><label class="field">Department<select id="fDept">${options(depts, '', 'All departments')}</select></label></div>
      <div class="chart-box"><canvas id="co"></canvas></div></div><div class="card"><h3>OT hours by line and day</h3><div id="t"></div></div>`;
  let chart = null;
  const update = () => {
    const dept = $('#fDept').value;
    const rows = O.rows.filter(r => !dept || r.department === dept);
    const byDay = O.dates.map(d => rows.filter(r => r.date === d).reduce((s, r) => s + r.ot_hours, 0));
    if (chart) chart.destroy();
    chart = makeChart($('#co'), {
      type: 'bar', data: { labels: O.dates.map(fmt.day), datasets: [{ label: 'OT hours', data: byDay.map(v => Math.round(v)), backgroundColor: BLUE, borderRadius: 4, maxBarThickness: 38 }] },
      options: { plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true, grid: GRID, title: { display: true, text: 'hours' } }, x: { grid: { display: false } } } },
    });
    // pivot: one row per line, one column per day
    const piv = {};
    rows.forEach(r => { const k = r.line; piv[k] = piv[k] || { department: r.department, line: r.line, total: 0 }; piv[k][r.date] = r.ot_hours; piv[k].total += r.ot_hours; });
    const cols = [...deptCols, ...O.dates.map(d => ({ key: d, label: fmt.day(d), num: true, render: r => fmt.num(r[d]), csvValue: r => (r[d] || 0).toFixed(1) })),
      { key: 'total', label: '7-day total', num: true, render: r => `<b>${fmt.num(r.total)}</b>`, csvValue: r => r.total.toFixed(1) }];
    const nt = dataTable({ filename: 'overtime_need.csv', columns: cols, rows: Object.values(piv), sort: { key: 'total', dir: -1 }, search: false });
    $('#t').replaceChildren(nt);
  };
  $('#fDept').addEventListener('change', update);
  update();
};

/* ---- Anomalies ---- */
screens.anomalies = el => {
  const A = D.anomalies;
  if (!A?.items) { el.innerHTML = head('Anomalies') + empty(); return; }
  const types = uniq(A.items.map(a => a.type));
  el.innerHTML = head('Punch anomalies', `Suspicious punch records from ${fmt.date(A.window_from)} to ${fmt.date(A.window_to)}. These are leads to check, not proof of wrongdoing.`) +
    `<div class="card"><div class="summary-grid">${types.map(t => `<div><span class="muted small">${esc(t)}</span><b>${A.items.filter(a => a.type === t).length}</b></div>`).join('')}</div></div><div class="card" id="t"></div>`;
  const sev = { high: 'red', medium: 'amber', low: 'grey' };
  const t = dataTable({ filename: 'anomalies.csv', placeholder: 'Search name, ID, evidence…', toolbarExtra: `<select id="fType" aria-label="Type">${options(types, '', 'All types')}</select>`, columns: [
    { key: 'severity', label: 'Severity', render: r => chip(sev[r.severity], r.severity), value: r => ({ high: 0, medium: 1, low: 2 })[r.severity] },
    { key: 'type', label: 'Type', render: r => `<b>${esc(r.type)}</b>${r.subtype ? `<div class="muted small">${esc(r.subtype)}</div>` : ''}` },
    { key: 'people', label: 'People', value: r => r.people.map(p => `${p.name} (${p.emp_id})`).join(' & '),
      render: r => r.people.map(p => `${esc(p.name)} <span class="muted small">${esc(p.emp_id)} · ${esc(p.line)}</span>`).join('<br>') },
    { key: 'date_to', label: 'Dates', render: r => r.date_from === r.date_to ? fmt.date(r.date_to) : `${fmt.date(r.date_from)} – ${fmt.date(r.date_to)}`, value: r => r.date_to },
    { key: 'evidence', label: 'Evidence', cls: 'reason' },
  ], rows: A.items, sort: { key: 'severity', dir: 1 } });
  $('#t').appendChild(t);
  $('#fType').addEventListener('change', e => t.setRows(A.items.filter(a => !e.target.value || a.type === e.target.value)));
};

/* ---- Model accuracy ---- */
screens.accuracy = el => {
  const A = D.accuracy;
  if (!A?.models?.length) { el.innerHTML = head('Model accuracy') + empty(); return; }
  const mlabel = k => k.replace(/_/g, ' ');
  const mval = v => typeof v === 'number' ? (Math.abs(v) <= 1 && !Number.isInteger(v) ? v.toFixed(3) : fmt.num(v, 1)) : (v && typeof v === 'object' ? Object.entries(v).map(([a, b]) => `${a}: ${b}`).join(', ') : esc(v));
  el.innerHTML = head('Model accuracy', `Every model is tested on the last ${A.backtest_days} working days, which it did not see during training (a "backtest"). Updated ${esc(A.generated)}.`) +
    `<div class="grid two">${A.models.map(m => `<div class="card acc-card"><div class="muted small">Model ${m.id}</div><h3 style="margin:0">${esc(m.model)}</h3>
      <div class="headline">${esc(m.headline)}</div><div>${esc(m.plain)}</div>
      <details><summary>Technical metrics</summary>${Object.entries(m.metrics || {}).map(([k, v]) => `<div>${esc(mlabel(k))}: <b>${mval(v)}</b></div>`).join('') || 'none'}</details></div>`).join('')}</div>
     <div class="card"><h3>Headcount model — predicted vs actual absent (backtest)</h3><div class="chart-box"><canvas id="ca"></canvas></div></div>`;
  const s = A.models.find(m => m.id === 1)?.series;
  if (s) makeChart($('#ca'), { type: 'line', data: { labels: s.dates.map(fmt.day), datasets: [
    { label: 'Actual', data: s.actual, borderColor: NAVY, backgroundColor: NAVY, borderWidth: 2, pointRadius: 2, tension: .25 },
    { label: 'Predicted', data: s.predicted, borderColor: ORANGE, backgroundColor: ORANGE, borderWidth: 2, pointRadius: 2, borderDash: [5, 4], tension: .25 }] },
    options: { plugins: { legend: { position: 'bottom' } }, scales: { y: { beginAtZero: true, grid: GRID }, x: { grid: { display: false }, ticks: { maxTicksLimit: 10 } } } } });
};

/* -------------------------------------------------------------- 5. Import screen */
const IMPORT_TYPES = {
  punches: {
    label: 'Punch log (biometric export)', prefix: 'punch',
    fields: [
      { key: 'emp_id', label: 'Employee ID', required: true, syn: ['emp_id', 'employee id', 'emp id', 'empid', 'employee no', 'employee_no', 'emp no', 'card no', 'card id', 'user id', 'userid', 'staff id', 'enroll id', 'enrollid', 'id'] },
      { key: 'punch_datetime', label: 'Punch date + time', required: true, syn: ['punch_datetime', 'datetime', 'date time', 'date_time', 'timestamp', 'time stamp', 'check time', 'checktime', 'log time', 'punch time', 'attendance time'] },
      { key: 'punch_date', label: 'Date (if separate)', syn: ['date', 'punch date', 'log date', 'att date', 'attendance date'] },
      { key: 'punch_time', label: 'Time (if separate)', syn: ['time', 'clock time'] },
      { key: 'device_id', label: 'Device ID', syn: ['device_id', 'device', 'device id', 'terminal', 'machine', 'machine no', 'reader'] },
      { key: 'punch_type', label: 'IN / OUT', syn: ['punch_type', 'type', 'in/out', 'inout', 'status', 'check type', 'direction', 'state'] },
    ],
  },
  employees: {
    label: 'Employee master', prefix: 'employees',
    fields: ['emp_id', 'name', 'department', 'line', 'designation', 'shift', 'gender', 'join_date', 'resign_date', 'home_district'].map(k => ({
      key: k, label: k.replace('_', ' '), required: ['emp_id', 'department', 'join_date'].includes(k), syn: [k, k.replace('_', ' ')],
    })),
  },
  holidays: {
    label: 'Holiday calendar', prefix: 'holidays',
    fields: [{ key: 'date', label: 'Date', required: true, syn: ['date'] }, { key: 'name', label: 'Holiday name', required: true, syn: ['name', 'holiday', 'holiday name', 'description'] },
      { key: 'type', label: 'Type (public / eid)', syn: ['type'] }, { key: 'group', label: 'Group (e.g. Eid al-Fitr 2027)', syn: ['group', 'event'] }],
  },
};
const MAX_UPLOAD = 20 * 1024 * 1024;
const MAX_BAD_SHARE = 0.2;
const imp = { type: 'punches', file: null, headers: [], raw: [], result: null };

/** Parse CSV text (quotes, commas/semicolons/tabs, CRLF, BOM). Returns array of arrays. */
function parseCSV(text) {
  text = text.replace(/^﻿/, '');
  const first = text.slice(0, text.indexOf('\n') > 0 ? text.indexOf('\n') : text.length);
  const delim = [',', ';', '\t'].map(d => [d, first.split(d).length]).sort((a, b) => b[1] - a[1])[0][0];
  const rows = []; let row = [], cur = '', q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) {
      if (c === '"') { if (text[i + 1] === '"') { cur += '"'; i++; } else q = false; } else cur += c;
    } else if (c === '"') q = true;
    else if (c === delim) { row.push(cur); cur = ''; }
    else if (c === '\n' || c === '\r') { if (c === '\r' && text[i + 1] === '\n') i++; row.push(cur); rows.push(row); row = []; cur = ''; }
    else cur += c;
  }
  if (cur !== '' || row.length) { row.push(cur); rows.push(row); }
  return rows;
}

function loadScript(src) {
  return new Promise((ok, fail) => { const s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = () => fail(new Error('Could not load ' + src)); document.head.appendChild(s); });
}
async function readFile(file) {
  if (/\.xlsx?$/i.test(file.name)) {
    if (!window.XLSX) await loadScript('https://cdn.sheetjs.com/xlsx-0.20.3/package/dist/xlsx.full.min.js');
    const wb = XLSX.read(await file.arrayBuffer(), { type: 'array', cellDates: true });
    const ws = wb.Sheets[wb.SheetNames[0]];
    return XLSX.utils.sheet_to_json(ws, { header: 1, raw: false, dateNF: 'yyyy-mm-dd hh:mm:ss', defval: '' });
  }
  return parseCSV(await file.text());
}

/**
 * Parse a date/time string. fmtMode: 'auto' | 'ymd' | 'dmy' | 'mdy'.
 * Returns {y,m,d,H,M,S} or null. Supports '2026-11-19 08:01:22', '19/11/2026 8:01 AM',
 * '2026-11-19T08:01', '19-Nov-2026 08:01'.
 */
function parseDT(s, fmtMode = 'auto') {
  s = String(s || '').trim();
  if (!s) return null;
  let m = s.match(/^(\d{1,4})[-/.](\d{1,2}|[A-Za-z]{3,9})[-/.](\d{1,4})(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\s*([AaPp][Mm])?)?$/);
  if (!m) return null;
  let [, a, b, c, H = '0', M = '0', S = '0', ap] = m;
  let y, mo, d;
  const mon = isNaN(b) ? MONTHS.findIndex(x => b.toLowerCase().startsWith(x.toLowerCase())) + 1 : +b;
  if (!mon) return null;
  a = +a; c = +c;
  let mode = fmtMode;
  if (mode === 'auto') mode = String(m[1]).length === 4 ? 'ymd' : (a > 12 ? 'dmy' : (isNaN(b) && mon <= 12 && b.length > 2) ? 'dmy' : (mon > 12 ? 'mdy' : 'dmy'));
  if (mode === 'ymd') { y = a; mo = mon; d = c; } else if (mode === 'dmy') { d = a; mo = mon; y = c; } else { mo = a; d = mon; y = c; }
  if (y < 100) y += 2000;
  H = +H; M = +M; S = +S;
  if (ap) { ap = ap.toUpperCase(); if (ap === 'PM' && H < 12) H += 12; if (ap === 'AM' && H === 12) H = 0; }
  const dt = new Date(y, mo - 1, d, H, M, S);
  if (dt.getFullYear() !== y || dt.getMonth() !== mo - 1 || dt.getDate() !== d || H > 23 || M > 59 || S > 59) return null;
  return { y, m: mo, d, H, M, S, dt };
}
function parseTime(s) {
  const m = String(s || '').trim().match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?$/);
  if (!m) return null;
  let H = +m[1]; const ap = m[4]?.toUpperCase();
  if (ap === 'PM' && H < 12) H += 12; if (ap === 'AM' && H === 12) H = 0;
  return H < 24 && +m[2] < 60 ? { H, M: +m[2], S: +(m[3] || 0) } : null;
}
const pad = n => String(n).padStart(2, '0');
const isoDT = p => `${p.y}-${pad(p.m)}-${pad(p.d)} ${pad(p.H)}:${pad(p.M)}:${pad(p.S)}`;
const isoD = p => `${p.y}-${pad(p.m)}-${pad(p.d)}`;

/** Guess the column mapping from header names (or use the saved one). */
function guessMapping(type, headers) {
  const saved = store.get('mapping.' + type, {});
  const norm = h => h.toLowerCase().replace(/[_\-.]+/g, ' ').replace(/\s+/g, ' ').trim();
  const nh = headers.map(norm);
  const map = {};
  const used = new Set();
  IMPORT_TYPES[type].fields.forEach(f => {
    if (saved[f.key] && headers.includes(saved[f.key])) { map[f.key] = saved[f.key]; used.add(saved[f.key]); return; }
    const i = nh.findIndex((h, j) => !used.has(headers[j]) && f.syn.map(norm).includes(h));
    if (i >= 0) { map[f.key] = headers[i]; used.add(headers[i]); }
  });
  // a single 'date' column that contains times is really the datetime column
  if (type === 'punches' && !map.punch_datetime && map.punch_date && !map.punch_time) { map.punch_datetime = map.punch_date; delete map.punch_date; }
  return map;
}

/** Validate + normalise all rows in the browser (the server validates again). */
function validate() {
  const T = IMPORT_TYPES[imp.type];
  const map = imp.map, mode = $('#dateFmt').value;
  const idx = k => map[k] ? imp.headers.indexOf(map[k]) : -1;
  const ix = Object.fromEntries(T.fields.map(f => [f.key, idx(f.key)]));
  const errors = [], out = [];
  let emptyRows = 0, future = 0, bad = 0;
  const now = new Date(Date.now() + 5 * 60000);
  const missing = T.fields.filter(f => f.required && ix[f.key] < 0 && !(f.key === 'punch_datetime' && ix.punch_date >= 0 && ix.punch_time >= 0));
  if (missing.length) return { fatal: `Please choose a column for: ${missing.map(f => f.label).join(', ')}` };
  imp.raw.forEach((r, n) => {
    const rowNo = n + 2;
    const get = k => ix[k] >= 0 ? String(r[ix[k]] ?? '').trim() : '';
    if (!r.some(v => String(v).trim() !== '')) { emptyRows++; return; }
    const err = msg => { bad++; if (errors.length < 200) errors.push(`Row ${rowNo}: ${msg}`); };
    if (imp.type === 'punches') {
      const emp = get('emp_id');
      if (!emp) return err('empty employee ID');
      let p;
      if (ix.punch_datetime >= 0) p = parseDT(get('punch_datetime'), mode);
      if ((!p || (ix.punch_time >= 0 && p.H === 0 && p.M === 0)) && ix.punch_date >= 0 && ix.punch_time >= 0) {
        const d = parseDT(get('punch_date'), mode), t = parseTime(get('punch_time'));
        p = d && t ? { ...d, ...t, dt: new Date(d.y, d.m - 1, d.d, t.H, t.M, t.S) } : null;
      }
      if (!p) return err(`cannot read date/time "${get('punch_datetime') || (get('punch_date') + ' ' + get('punch_time'))}"`);
      if (p.dt > now) { future++; return err(`future date ${isoDT(p)}`); }
      let ty = get('punch_type').toUpperCase();
      ty = /^(IN|I|CHECK.?IN|C\/IN|0)$/.test(ty) ? 'IN' : /^(OUT|O|CHECK.?OUT|C\/OUT|1)$/.test(ty) ? 'OUT' : '';
      out.push({ emp_id: emp, punch_datetime: isoDT(p), device_id: get('device_id'), punch_type: ty });
    } else if (imp.type === 'employees') {
      const emp = get('emp_id');
      if (!emp) return err('empty employee ID');
      const j = parseDT(get('join_date'), mode);
      if (!j) return err(`cannot read join_date "${get('join_date')}"`);
      const rs = get('resign_date');
      const rp = rs ? parseDT(rs, mode) : null;
      if (rs && !rp) return err(`cannot read resign_date "${rs}"`);
      if (!get('department')) return err('empty department');
      const o = {}; T.fields.forEach(f => { o[f.key] = get(f.key); });
      o.join_date = isoD(j); o.resign_date = rp ? isoD(rp) : '';
      out.push(o);
    } else {
      const d = parseDT(get('date'), mode);
      if (!d) return err(`cannot read date "${get('date')}"`);
      if (!get('name')) return err('empty holiday name');
      out.push({ date: isoD(d), name: get('name'), type: (get('type') || 'public').toLowerCase(), group: get('group') });
    }
  });
  const total = imp.raw.length - emptyRows;
  const dateKey = imp.type === 'punches' ? 'punch_datetime' : imp.type === 'employees' ? 'join_date' : 'date';
  const dates = out.map(o => o[dateKey]).sort();
  return {
    rows: out, errors, total, emptyRows, bad, future,
    from: dates[0], to: dates[dates.length - 1],
    unique: imp.type === 'holidays' ? null : new Set(out.map(o => o.emp_id)).size,
    tooBad: total === 0 || out.length === 0 || bad / total > MAX_BAD_SHARE,
  };
}

function toCSV(rows, keys) {
  const cell = v => { const s = String(v ?? ''); return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  return [keys.join(',')].concat(rows.map(r => keys.map(k => cell(r[k])).join(','))).join('\n') + '\n';
}
function b64(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}
function dhakaStamp() { return new Date(Date.now() + 6 * 3600 * 1000).toISOString().replace(/[-:]/g, '').replace('T', '_').slice(0, 15); }

/* GitHub API helpers */
function gh() { return store.get('gh', { owner: '', repo: '', branch: 'main', token: '' }); }
async function ghFetch(path, opts = {}) {
  const s = gh();
  const r = await fetch(`https://api.github.com/repos/${encodeURIComponent(s.owner)}/${encodeURIComponent(s.repo)}${path}`, {
    ...opts, headers: { Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', ...(s.token ? { Authorization: `Bearer ${s.token}` } : {}), ...(opts.headers || {}) },
  });
  let body = null; try { body = await r.json(); } catch { /* empty */ }
  if (!r.ok) throw new Error(`GitHub said ${r.status}: ${body?.message || r.statusText}`);
  return body;
}
/** Guess owner/repo from a GitHub Pages address like https://owner.github.io/repo/ */
function guessRepo() {
  const m = location.hostname.match(/^([^.]+)\.github\.io$/);
  return m ? { owner: m[1], repo: location.pathname.split('/').filter(Boolean)[0] || `${m[1]}.github.io` } : {};
}

let pollTimer = null;

screens.import = el => {
  const saved = Object.fromEntries(Object.entries(gh()).filter(([, v]) => v));   // ignore empty saved values
  const s = { branch: 'main', ...guessRepo(), ...saved };
  el.innerHTML = head('Import data', 'Upload a new punch export (or employee master / holiday calendar). It is checked here, sent to GitHub, and the models retrain automatically (about 3–6 minutes).') +
    `<div class="card"><h3>1 · GitHub connection <span class="muted small">(one-time setup)</span></h3>
      <div class="banner warn small">🔒 The token is stored <b>only in this browser</b>. On a shared PC press <b>Clear token</b> when you are done. Use a fine-grained token limited to this one repository with <b>Contents: Read and write</b> and <b>Actions: Read</b>.</div>
      <div class="toolbar">
        <label class="field">GitHub owner<input type="text" id="ghOwner" value="${esc(s.owner)}" placeholder="your-username" autocomplete="off"></label>
        <label class="field">Repository<input type="text" id="ghRepo" value="${esc(s.repo)}" placeholder="absentee-ai" autocomplete="off"></label>
        <label class="field" style="flex:0 1 110px">Branch<input type="text" id="ghBranch" value="${esc(s.branch || 'main')}"></label>
        <label class="field">Token<input type="password" id="ghToken" value="${esc(s.token)}" placeholder="github_pat_…" autocomplete="off"></label>
      </div>
      <div class="toolbar"><button class="btn" id="ghSave">Save</button><button class="btn secondary" id="ghTest">Test connection</button><button class="btn danger" id="ghClear">Clear token</button><span id="ghMsg" class="small"></span></div>
    </div>
    <div class="card"><h3>2 · Choose a file</h3>
      <div class="toolbar">
        <label class="field">What are you uploading?<select id="impType">${Object.entries(IMPORT_TYPES).map(([k, v]) => `<option value="${k}">${esc(v.label)}</option>`).join('')}</select></label>
        <label class="field">Date format in the file<select id="dateFmt"><option value="auto">Detect automatically</option><option value="ymd">YYYY-MM-DD</option><option value="dmy">DD/MM/YYYY (Bangladesh)</option><option value="mdy">MM/DD/YYYY (US)</option></select></label>
        <button class="btn secondary" id="tplBtn" style="align-self:flex-end">⬇ Template</button>
      </div>
      <div class="drop" id="drop"><p style="margin:.2rem 0 .6rem">Drag a <b>.csv</b> or <b>.xlsx</b> file here, or</p><input type="file" id="fileIn" accept=".csv,.xlsx,.xls,text/csv"></div>
      <div id="mapBox"></div>
    </div>
    <div class="card" id="checkCard" hidden><h3>3 · Check</h3><div id="checkBox"></div></div>
    <div class="card" id="upCard" hidden><h3>4 · Upload and retrain</h3><div id="upBox"></div></div>
    <div class="card"><div class="screen-head" style="margin:0"><h3>Import log <span class="muted small">(last 10)</span></h3><button class="btn secondary" id="logRefresh">↻ Refresh</button></div><div id="logBox"></div></div>`;

  const msg = (t, cls = '') => { $('#ghMsg').innerHTML = `<span class="chip ${cls}">${esc(t)}</span>`; };
  const save = () => {
    const v = { owner: $('#ghOwner').value.trim(), repo: $('#ghRepo').value.trim(), branch: $('#ghBranch').value.trim() || 'main', token: $('#ghToken').value.trim() };
    if (!store.set('gh', v)) msg('Could not save (browser storage blocked)', 'red');
    return v;
  };
  $('#ghSave').onclick = () => { save(); msg('Saved in this browser', 'green'); };
  $('#ghClear').onclick = () => { const v = gh(); v.token = ''; store.set('gh', v); $('#ghToken').value = ''; msg('Token removed from this browser', 'grey'); };
  $('#ghTest').onclick = async () => {
    const v = save();
    if (!v.owner || !v.repo || !v.token) return msg('Fill in owner, repository and token first', 'amber');
    msg('Testing…', 'grey');
    try {
      const repo = await ghFetch('');
      const canWrite = repo.permissions ? repo.permissions.push : null;
      let wf = '';
      try { await ghFetch('/actions/workflows/pipeline.yml'); wf = ' · workflow found'; } catch { wf = ' · ⚠ workflow pipeline.yml not readable (Actions: Read?)'; }
      msg(`Connected to ${repo.full_name}${canWrite === false ? ' · ⚠ token cannot write' : ''}${wf}`, canWrite === false ? 'amber' : 'green');
    } catch (e) { msg(e.message, 'red'); }
  };

  $('#impType').onchange = () => { imp.type = $('#impType').value; if (imp.file) handleFile(imp.file); };
  $('#dateFmt').onchange = () => { if (imp.headers.length) runCheck(); };
  $('#tplBtn').onclick = () => {
    const T = IMPORT_TYPES[$('#impType').value];
    const ex = { punches: [['E10001', '2026-11-19 07:52:10', 'D02', 'IN'], ['E10001', '2026-11-19 17:05:43', 'D02', 'OUT']],
      employees: [['E10001', 'Rina Akter', 'Linking', 'L1', 'Linking Operator', 'General', 'F', '2024-03-01', '', 'Rangpur']],
      holidays: [['2027-03-06', 'Eid al-Fitr closure', 'eid', 'Eid al-Fitr 2027'], ['2027-04-14', 'Pohela Boishakh', 'public', '']] }[$('#impType').value];
    const keys = T.fields.filter(f => !['punch_date', 'punch_time'].includes(f.key)).map(f => f.key);
    const blob = new Blob([toCSV(ex.map(r => Object.fromEntries(keys.map((k, i) => [k, r[i]]))), keys)], { type: 'text/csv' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = `${T.prefix}_template.csv`; a.click();
  };
  const drop = $('#drop');
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('over'); if (e.dataTransfer.files[0]) handleFile(e.dataTransfer.files[0]); });
  $('#fileIn').onchange = e => { if (e.target.files[0]) handleFile(e.target.files[0]); };
  $('#logRefresh').onclick = async () => { D.import_log = await loadJSON('import_log'); drawLog(); };
  drawLog();
  const pending = store.get('pendingRun');
  if (pending && Date.now() - pending.at < 3600e3) { showUpCard(); pollRun(pending.sha); }
};

function drawLog() {
  const box = $('#logBox'); if (!box) return;
  const L = (D.import_log || []).slice(0, 10);
  box.innerHTML = L.length ? `<div class="table-wrap"><table><thead><tr><th>Time</th><th>File</th><th>Status</th><th class="num">Rows added</th><th class="num">Duplicates</th><th>Dates</th><th>Notes</th></tr></thead><tbody>${L.map(e => `<tr>
    <td class="num">${esc(e.time)}</td><td>${esc(e.file)}<div class="muted small">${esc(e.type || '')}</div></td>
    <td>${e.status === 'accepted' ? chip('green', '✓ accepted') : chip('red', '✗ rejected')}</td>
    <td class="num">${fmt.num(e.rows_added)}</td><td class="num">${e.duplicates_skipped != null ? fmt.num(e.duplicates_skipped) : '—'}</td>
    <td class="small">${e.date_from ? `${fmt.date(e.date_from)} – ${fmt.date(e.date_to)}` : '—'}</td>
    <td class="small">${esc(e.reason || [e.unknown_emp_ids ? `${e.unknown_emp_ids} employee IDs not in the master (e.g. ${(e.unknown_examples || []).join(', ')})` : '', e.bad_dates ? `${e.bad_dates} unreadable dates dropped` : '', e.future_dates ? `${e.future_dates} future dates dropped` : '', e.rows_updated ? `${e.rows_updated} updated` : ''].filter(Boolean).join('; '))}</td></tr>`).join('')}</tbody></table></div>`
    : empty('No imports yet.');
}

async function handleFile(file) {
  imp.file = file;
  imp.type = $('#impType').value;
  $('#mapBox').innerHTML = '<div class="loading">Reading file…</div>';
  $('#checkCard').hidden = true; $('#upCard').hidden = true;
  try {
    const rows = await readFile(file);
    while (rows.length && !rows[0].some(v => String(v).trim())) rows.shift();       // skip blank top lines
    if (rows.length < 2) throw new Error('The file has no data rows.');
    imp.headers = rows[0].map((h, i) => String(h).trim() || `Column ${i + 1}`);
    imp.raw = rows.slice(1);
    imp.map = guessMapping(imp.type, imp.headers);
  } catch (e) {
    $('#mapBox').innerHTML = `<div class="banner bad">Could not read the file: ${esc(e.message)}</div>`;
    return;
  }
  const T = IMPORT_TYPES[imp.type];
  $('#mapBox').innerHTML = `<p class="small" style="margin:.8rem 0 0"><b>${esc(file.name)}</b> · ${fmt.num(imp.raw.length)} rows · ${(file.size / 1048576).toFixed(1)} MB. Match the columns (your choice is remembered for next time):</p>
    <div class="map-grid">${T.fields.map(f => `<label class="field">${esc(f.label)}${f.required ? ' *' : ''}<select data-field="${f.key}"><option value="">— not in file —</option>${imp.headers.map(h => `<option ${imp.map[f.key] === h ? 'selected' : ''}>${esc(h)}</option>`).join('')}</select></label>`).join('')}</div>`;
  $$('#mapBox select').forEach(sel => sel.onchange = () => { imp.map[sel.dataset.field] = sel.value || undefined; store.set('mapping.' + imp.type, imp.map); runCheck(); });
  runCheck();
}

function runCheck() {
  const r = validate();
  imp.result = r;
  $('#checkCard').hidden = false;
  const box = $('#checkBox');
  if (r.fatal) { box.innerHTML = `<div class="banner bad">${esc(r.fatal)}</div>`; $('#upCard').hidden = true; return; }
  const keys = Object.keys(r.rows[0] || {});
  box.innerHTML = `<div class="summary-grid">
      <div><span class="muted small">Rows</span><b>${fmt.num(r.total)}</b></div>
      <div><span class="muted small">Valid</span><b>${fmt.num(r.rows.length)}</b></div>
      <div><span class="muted small">Errors</span><b style="color:${r.bad ? 'var(--bad)' : 'inherit'}">${fmt.num(r.bad)}</b></div>
      <div><span class="muted small">Future dates</span><b>${fmt.num(r.future)}</b></div>
      <div><span class="muted small">Empty rows skipped</span><b>${fmt.num(r.emptyRows)}</b></div>
      ${r.unique != null ? `<div><span class="muted small">Unique employees</span><b>${fmt.num(r.unique)}</b></div>` : ''}
      <div><span class="muted small">Date range</span><b class="small">${r.from ? `${esc(r.from.slice(0, 10))} → ${esc(r.to.slice(0, 10))}` : '—'}</b></div></div>
    ${r.errors.length ? `<details ${r.tooBad ? 'open' : ''}><summary class="small">Show errors (${r.bad}${r.bad > r.errors.length ? `, first ${r.errors.length}` : ''})</summary><div class="errors">${r.errors.map(esc).join('<br>')}</div></details>` : ''}
    ${r.tooBad ? `<div class="banner bad" style="margin-top:.6rem">Too many problems: ${fmt.pct(r.bad / Math.max(1, r.total))} of rows are invalid (limit 20%). Check the column choices and date format above.</div>`
      : (r.bad ? `<div class="banner warn" style="margin-top:.6rem">${fmt.num(r.bad)} bad rows will be left out; the other ${fmt.num(r.rows.length)} rows can be uploaded.</div>` : `<div class="banner good" style="margin-top:.6rem">✓ All rows look fine.</div>`)}
    <h3 style="margin-top:1rem">Preview (first 20 rows, as they will be uploaded)</h3>
    <div class="table-wrap"><table><thead><tr>${keys.map(k => `<th>${esc(k)}</th>`).join('')}</tr></thead><tbody>${r.rows.slice(0, 20).map(o => `<tr>${keys.map(k => `<td>${esc(o[k])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  if (!r.tooBad) showUpCard(); else $('#upCard').hidden = true;
}

function showUpCard() {
  $('#upCard').hidden = false;
  const r = imp.result;
  $('#upBox').innerHTML = `${r ? `<p class="small">Ready to send <b>${fmt.num(r.rows.length)}</b> rows to <b>${esc(gh().owner)}/${esc(gh().repo)}</b>.</p><button class="btn" id="upBtn">⇪ Upload and retrain</button>` : ''}
    <div class="progress" hidden><div></div></div><div id="upMsg" class="small"></div>`;
  const b = $('#upBtn');
  if (b) b.onclick = upload;
}

async function upload() {
  const s = gh(), r = imp.result, T = IMPORT_TYPES[imp.type];
  const um = $('#upMsg');
  if (!s.owner || !s.repo || !s.token) { um.innerHTML = '<div class="banner warn">Set up the GitHub connection (step 1) first.</div>'; return; }
  $('#upBtn').disabled = true;
  const keys = Object.keys(r.rows[0]);
  // split by month if the file is too big for one upload
  let chunks = [{ name: '', rows: r.rows }];
  const full = toCSV(r.rows, keys);
  if (new Blob([full]).size > MAX_UPLOAD && imp.type === 'punches') {
    const by = {};
    r.rows.forEach(o => { const m = o.punch_datetime.slice(0, 7).replace('-', ''); (by[m] = by[m] || []).push(o); });
    chunks = Object.keys(by).sort().map(m => ({ name: '_' + m, rows: by[m] }));
  }
  const stamp = dhakaStamp();
  const bar = $('#upBox .progress'); bar.hidden = false;
  let sha = null;
  try {
    for (let i = 0; i < chunks.length; i++) {
      const c = chunks[i];
      const content = chunks.length === 1 ? full : toCSV(c.rows, keys);
      if (new Blob([content]).size > MAX_UPLOAD * 2.4) throw new Error(`Part ${c.name} is still too big; please export a shorter date range.`);
      const path = `data/incoming/${T.prefix}_${stamp}${c.name}.csv`;
      um.textContent = `Uploading ${chunks.length > 1 ? `part ${i + 1} of ${chunks.length}` : 'file'}…`;
      const res = await ghFetch(`/contents/${path}`, { method: 'PUT', body: JSON.stringify({ message: 'Import punch data from app', content: b64(content), branch: s.branch || 'main' }) });
      sha = res.commit.sha;
      bar.firstElementChild.style.width = `${((i + 1) / chunks.length) * 100}%`;
    }
  } catch (e) {
    um.innerHTML = `<div class="banner bad">Upload failed: ${esc(e.message)}. Check the token permissions (Contents: Read and write) and the repository name.</div>`;
    $('#upBtn').disabled = false;
    return;
  }
  store.set('pendingRun', { sha, at: Date.now() });
  pollRun(sha);
}

/** Poll GitHub Actions every 15 s until the retrain run for our commit finishes. */
function pollRun(sha) {
  clearTimeout(pollTimer);
  const um = $('#upMsg'); if (!um) return;
  const started = Date.now();
  const tick = async () => {
    if (!document.body.contains(um)) return;        // user left the screen
    const mins = Math.floor((Date.now() - started) / 60000);
    try {
      const runs = await ghFetch(`/actions/runs?head_sha=${sha}&per_page=5`);
      const run = (runs.workflow_runs || []).find(x => /pipeline/i.test(x.path || x.name)) || runs.workflow_runs?.[0];
      if (!run) {
        um.innerHTML = `<div class="banner info"><span class="loading" style="padding:0"></span> Uploaded ✓ — waiting for GitHub to start the retrain…</div>`;
      } else if (run.status !== 'completed') {
        um.innerHTML = `<div class="banner info"><span class="loading" style="padding:0"></span> <b>Retraining…</b> (${esc(run.status.replace('_', ' '))}, ${mins} min) · <a href="${esc(run.html_url)}" target="_blank" rel="noopener">watch on GitHub</a></div>`;
      } else {
        store.del('pendingRun');
        if (run.conclusion === 'success') {
          um.innerHTML = `<div class="banner good">✓ Retrain finished. Loading the new predictions… <a href="${esc(run.html_url)}" target="_blank" rel="noopener">run details</a></div>`;
          setTimeout(async () => { await loadAll(); drawLog(); um.innerHTML = `<div class="banner good">✓ Done — the app now shows data up to <b>${fmt.date(D.summary?.data_end)}</b>. <a href="${esc(run.html_url)}" target="_blank" rel="noopener">run details</a></div>`; }, 20000);
        } else {
          um.innerHTML = `<div class="banner bad">The retrain run ended with "${esc(run.conclusion)}". <a href="${esc(run.html_url)}" target="_blank" rel="noopener">Open the run on GitHub</a> to see what went wrong. A rejected file is listed in the import log below.</div>`;
          loadAll().then(drawLog);
        }
        return;
      }
    } catch (e) {
      um.innerHTML = `<div class="banner warn">Could not read the run status (${esc(e.message)}). Will retry…</div>`;
    }
    if (Date.now() - started < 45 * 60000) pollTimer = setTimeout(tick, 15000);
    else um.innerHTML = '<div class="banner warn">Still not finished after 45 minutes — check the Actions tab on GitHub.</div>';
  };
  tick();
}

/* ---------------------------------------------------------- 6. Router / start-up */
function route() {
  const name = (location.hash || '#overview').slice(1);
  const screen = screens[name] ? name : 'overview';
  charts.splice(0).forEach(c => c.destroy());
  const main = $('#main');
  main.innerHTML = '';
  try { screens[screen](main); } catch (e) {
    console.error(e);
    main.innerHTML = head('Something went wrong') + `<div class="banner bad">This screen could not be drawn: ${esc(e.message)}</div>`;
  }
  $$('#nav a').forEach(a => a.classList.toggle('active', a.dataset.screen === screen));
  $('#nav').classList.remove('open');
  $('#menuBtn').setAttribute('aria-expanded', 'false');
  document.title = `${$(`#nav a[data-screen=${screen}]`).textContent.trim().slice(1)} · Absentee AI`;
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

document.addEventListener('DOMContentLoaded', async () => {
  $('#menuBtn').onclick = () => { const o = $('#nav').classList.toggle('open'); $('#menuBtn').setAttribute('aria-expanded', String(o)); };
  window.addEventListener('hashchange', route);
  await loadAll();
  route();
});
