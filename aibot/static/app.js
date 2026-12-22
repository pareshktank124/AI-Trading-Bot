(() => {
'use strict';
// Every value from the server (including model text and headlines) is rendered with textContent only.
const $ = (id) => document.getElementById(id);
const stepIndex = (i, d, n) => (n <= 0 ? 0 : (((i + d) % n) + n) % n);
if (typeof module !== 'undefined') module.exports = { stepIndex };
if (typeof document === 'undefined') return;

const S = { view: 'real', sel: 0, state: null, pinned: false, nextAt: null, busyUntil: 0 };

function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') e.className = v; else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return e;
}
const fmtP = (v) => v == null ? '–' : (v >= 1000 ? v.toFixed(2) : v >= 100 ? v.toFixed(3) : v >= 10 ? v.toFixed(4) : v.toFixed(5));
const fmtM = (v, c) => v == null ? 'unavailable' : v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + (c ? ' ' + c : '');
const fmtT = (iso) => iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : 'never';
const signed = (el, v, c) => { el.textContent = v == null ? 'unavailable' : (v > 0 ? '+' : '') + fmtM(v, c); el.className = 'v mono ' + (v == null ? '' : v < 0 ? 'neg' : v > 0 ? 'pos' : ''); };

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AiBot-Control': '1' }, body: JSON.stringify(body) });
  let j = {}; try { j = await r.json(); } catch (e) { /* ignore */ }
  if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}

function say(text, bad) { const m = $('ctl-msg'); m.textContent = text; m.className = 'msg mono' + (bad ? ' bad' : ''); }

async function poll() {
  try {
    S.state = await api(S.view === 'real' ? '/api/state' : '/api/sim/state');
    render();
  } catch (e) {
    $('chip-conn').textContent = 'dashboard offline'; $('chip-conn').className = 'chip mono bad';
  }
  setTimeout(poll, S.view === 'sim' && S.state && S.state.running ? 600 : 2000);
}

function render() {
  const st = S.state, real = S.view === 'real';
  document.body.dataset.view = S.view;
  $('real-controls').hidden = !real; $('sim-controls').hidden = real;
  const a = st.account || {};
  $('a-bal').textContent = a.available ? fmtM(a.balance, a.currency) : 'unavailable';
  $('a-eq').textContent = a.available ? fmtM(a.equity, a.currency) : 'unavailable';
  signed($('a-float'), a.available ? a.floating_pnl : null, a.currency);
  signed($('a-real'), a.available ? a.realized_pnl_today : null, a.currency);

  const banner = $('banner'), msgs = [];
  if (real) {
    $('chip-mode').textContent = 'mode ' + st.mode;
    const c = st.connection || {};
    $('chip-conn').textContent = c.status === 'connected' ? 'MT5 connected · ' + (c.account_type || '') + ' ' + (c.account_ref || '') : c.status === 'preview' ? 'preview data' : (c.status || '') + (c.detail ? ' · ' + c.detail : '');
    $('chip-conn').className = 'chip mono ' + (c.status === 'connected' || c.status === 'preview' ? 'ok' : 'bad');
    if (st.execution_halted) msgs.push(['bad', st.execution_halted]);
    if (c.execution_ok === false && c.detail && !st.execution_halted) msgs.push(['bad', c.detail]);
    (st.warnings || []).forEach((w) => msgs.push(['', w]));
    if (st.telegram && st.telegram.last_error) msgs.push(['bad', st.telegram.last_error]);
    const d = st.risk && st.risk.daily;
    if (d && d.stopped) msgs.push(['bad', 'Daily loss stop hit: equity is ' + Math.abs(d.pnl_pct).toFixed(2) + '% below today\'s start. No new trades until 00:00 UTC; open positions keep their stops.']);
    if (st.mode === 'preview') msgs.push(['', 'Preview mode: synthetic data and a local stand-in model. No credentials are used and no broker is contacted.']);
    const sc = st.scheduler;
    $('in-interval').min = sc.min_interval; $('in-interval').max = sc.max_interval;
    $('in-risk').min = sc.min_risk; $('in-risk').max = sc.max_risk;
    for (const [id, v] of [['in-interval', sc.interval_minutes], ['in-risk', sc.risk_percent]]) if (document.activeElement !== $(id)) $(id).value = v;
    $('b-start').disabled = sc.running; $('b-pause').disabled = !sc.running; $('b-scan').disabled = sc.scanning;
    S.nextAt = sc.next_run_at; $('last-scan').textContent = fmtT(sc.last_scan_at);
    if (sc.scanning) $('next-scan').textContent = 'scanning: ' + (sc.stage || '…');
  } else {
    $('chip-mode').textContent = 'SIM · mock data'; $('chip-conn').textContent = 'simulation'; $('chip-conn').className = 'chip mono ok';
    msgs.push(['', 'Simulation: mock candles, balances and fills. It never calls DeepSeek, MT5 or Telegram and never changes the real bot.']);
    const rs = st.real_scheduler || {};
    $('sim-note').textContent = 'The background scheduler is ' + (rs.running ? 'running' : 'paused') + (rs.scanning ? ' and scanning' : '') + '. Viewing or running Sim does not start, pause or change it.';
    $('b-sim').disabled = !!st.running; $('b-sim').textContent = st.running ? 'Simulation running…' : 'Run simulation';
    S.nextAt = null; $('last-scan').textContent = st.cycle ? fmtT(st.cycle.finished_at) : 'never'; $('next-scan').textContent = 'n/a in Sim';
  }
  banner.hidden = !msgs.length;
  banner.replaceChildren(...msgs.map(([cls, t]) => h('div', { class: cls }, t)));
  banner.className = 'banner' + (msgs.some((m) => m[0] === 'bad') ? ' bad' : '');

  $('pipe').replaceChildren(...st.pipeline.map((p, i) => h('li', { class: 'stage ' + p.status },
    h('div', { class: 'dot', 'aria-hidden': 'true' }, p.status === 'done' ? '✓' : i + 1),
    h('h3', {}, p.name), h('p', { 'aria-label': p.name + ' ' + p.status }, p.status === 'idle' ? 'Idle' : (p.summary || p.status)))));
  renderWatch(st); renderBrief(st); renderPositions(st); renderLog(st);
  if (real) { renderRisk(st); renderScore(st); }
}

const pct = (v, dp = 2) => v == null ? '–' : v.toFixed(dp) + '%';
const sgnPct = (v) => v == null ? '–' : (v > 0 ? '+' : '') + v.toFixed(2) + '%';
const fmtR = (v) => v == null ? '–' : (v > 0 ? '+' : '') + v.toFixed(2) + 'R';
const stat = (k, v, cls) => h('div', { class: 'stat' }, h('span', { class: 'k' }, k), h('span', { class: 'v mono ' + (cls || '') }, v));

function renderRisk(st) {
  const r = st.risk, body = $('risk-body');
  if (!r) { body.replaceChildren(h('p', { class: 'dim' }, 'Waiting for the first account refresh.')); return; }
  const L = r.limits || {}, d = r.daily, tr = st.trailing || [];
  const locked = tr.filter((t) => t.locked).length;
  const kids = [h('div', { class: 'rgrid' },
    stat('Positions', (r.positions == null ? '–' : r.positions) + ' / ' + L.max_open_positions, r.positions >= L.max_open_positions ? 'bad' : ''),
    stat('Open risk', pct(r.total_pct) + ' / ' + L.max_total_risk_percent + '%', r.total_pct >= L.max_total_risk_percent ? 'bad' : ''),
    stat('Today (UTC)', d ? sgnPct(d.pnl_pct) + ' · stop −' + d.stop_pct + '%' : 'unavailable', d && d.stopped ? 'bad' : d && d.pnl_pct < 0 ? 'neg' : d && d.pnl_pct > 0 ? 'pos' : ''),
    stat('Calendar', r.calendar_age_minutes == null ? 'unavailable' : Math.round(r.calendar_age_minutes) + ' min old', r.calendar_age_minutes == null ? 'bad' : ''),
    stat('Stops locked', tr.length ? locked + ' of ' + tr.length + ' positions' : 'no positions', locked ? 'pos' : ''))];
  if (r.error) kids.push(h('p', { class: 'msg bad' }, r.error));
  const cap = L.max_currency_risk_percent, groups = Object.entries(r.groups || {});
  kids.push(h('h3', { class: 'k' }, 'Net exposure by currency / asset (cap ' + cap + '%)'));
  kids.push(groups.length ? h('div', { class: 'bars' }, ...groups.map(([g, v]) => {
    const w = Math.min(100, Math.abs(v) / cap * 100), bad = Math.abs(v) > 0.8 * cap;
    return h('div', { class: 'barrow mono' }, h('span', {}, g), h('div', { class: 'track' }, h('div', { class: 'fill' + (bad ? ' bad' : ''), style: 'width:' + w.toFixed(0) + '%' })), h('span', { class: bad ? 'bad' : '' }, sgnPct(v)));
  })) : h('p', { class: 'dim' }, 'No open exposure.'));
  const bl = r.blackouts || [];
  kids.push(h('h3', { class: 'k' }, 'News blackouts (next 3 h)'));
  kids.push(bl.length ? h('ul', { class: 'blist mono' }, ...bl.map((b) => h('li', { class: b.active ? 'bad' : '' }, (b.active ? 'ACTIVE · ' : '') + b.currency + ' ' + b.title + ' at ' + fmtT(b.at)))) : h('p', { class: 'dim' }, 'None scheduled.'));
  body.replaceChildren(...kids);
}

function renderScore(st) {
  const j = st.journal, body = $('score-body');
  if (!j) { body.replaceChildren(h('p', { class: 'dim' }, 'No setups recorded yet.')); return; }
  const row = (name, r) => h('tr', {}, h('td', {}, name), h('td', { class: 'num' }, r.signals), h('td', { class: 'num' }, r.win_rate == null ? '–' : pct(r.win_rate * 100, 0)),
    h('td', { class: 'num' }, fmtR(r.avg_r)), h('td', { class: 'num' }, fmtR(r.total_r)), h('td', { class: 'num' }, fmtR(r.trail_avg_r)), h('td', { class: 'num' }, fmtR(r.trail_total_r)));
  const rows = [row('All setups', j.overall), row('Taken', j.taken), row('Not taken', j.not_taken), ...Object.entries(j.by_instrument || {}).map(([n, r]) => row(n, r))];
  body.replaceChildren(h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, ''), h('th', { class: 'num' }, 'Scored'), h('th', { class: 'num' }, 'Win rate'), h('th', { class: 'num' }, 'Avg R'), h('th', { class: 'num' }, 'Total R'), h('th', { class: 'num' }, 'Trail avg R'), h('th', { class: 'num' }, 'Trail total R'))),
    h('tbody', {}, ...rows)), h('p', { class: 'note' }, j.open + ' setup' + (j.open === 1 ? '' : 's') + ' still open.'));
}

function newsCell(n) { if (!n) return h('span', { class: 'st dim' }, '–'); const c = n.bias === 'BULLISH' ? 'bull' : n.bias === 'BEARISH' ? 'bear' : n.bias === 'UNAVAILABLE' ? 'bad' : ''; return h('span', { class: 'st ' + c }, n.bias); }
function techCell(t, ok) {
  if (!ok) return h('span', { class: 'st dim' }, 'skipped');
  if (!t) return h('span', { class: 'st dim' }, '–');
  const c = t.setup === 'LONG' ? 'long' : t.setup === 'SHORT' ? 'short' : ['REJECTED', 'INVALID', 'MISSING'].includes(t.setup) ? 'bad' : 'dim';
  return h('span', { class: 'st ' + c }, t.setup);
}

function renderWatch(st) {
  const tb = document.querySelector('#watch tbody');
  tb.replaceChildren(...st.instruments.map((i, idx) => {
    const tr = h('tr', { tabindex: '0', 'aria-selected': idx === S.sel ? 'true' : 'false', 'data-i': idx },
      h('td', {}, h('b', {}, i.canonical), i.broker_symbol ? h('div', { class: 'dim st' }, i.broker_symbol) : null),
      h('td', { class: 'num' }, fmtP(i.bid)), h('td', {}, newsCell(i.news)), h('td', {}, techCell(i.technical, i.eligibility.ok)),
      h('td', {}, h('div', { class: 'clip', title: i.status_text }, i.status_text)));
    const pick = () => { S.sel = idx; render(); };
    tr.addEventListener('click', pick);
    tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
    return tr;
  }));
}

function chartSVG(i) {
  const W = 640, H = 250, P = 8, cs = i.candles || [], t = i.technical || {};
  const ex = t.setup === 'LONG' || t.setup === 'SHORT' ? [t.entry, t.sl, t.tp] : [];
  const vals = cs.flatMap((c) => [c.h, c.l]).concat(ex);
  const lo = Math.min(...vals), hi = Math.max(...vals), pad = (hi - lo) * 0.06 || 1;
  const y = (v) => P + (H - 2 * P) * (1 - (v - (lo - pad)) / (hi - lo + 2 * pad));
  const bw = (W - 2 * P) / cs.length, NS = 'http://www.w3.org/2000/svg';
  const s = document.createElementNS(NS, 'svg'); s.setAttribute('viewBox', `0 0 ${W} ${H}`); s.setAttribute('class', 'chart'); s.setAttribute('role', 'img');
  s.setAttribute('aria-label', 'M15 candles for ' + i.canonical);
  const add = (n, a) => { const e = document.createElementNS(NS, n); for (const k in a) e.setAttribute(k, a[k]); s.append(e); return e; };
  cs.forEach((c, k) => {
    const x = P + k * bw + bw / 2, up = c.c >= c.o, col = up ? '#bdff3c' : '#8e978c';
    add('line', { x1: x, x2: x, y1: y(c.h), y2: y(c.l), stroke: col, 'stroke-width': 1 });
    add('rect', { x: x - bw * 0.32, width: bw * 0.64, y: Math.min(y(c.o), y(c.c)), height: Math.max(1, Math.abs(y(c.o) - y(c.c))), fill: up ? '#bdff3c' : '#0f120f', stroke: col });
  });
  const line = (v, col, label, dash) => { if (v == null) return; add('line', { x1: P, x2: W - P, y1: y(v), y2: y(v), stroke: col, 'stroke-width': 1, 'stroke-dasharray': dash }); const tx = add('text', { x: W - P - 2, y: y(v) - 3, fill: col, 'text-anchor': 'end', 'font-size': 10, 'font-family': 'DM Mono, monospace' }); tx.textContent = label + ' ' + fmtP(v); };
  if (ex.length) { line(t.entry, '#ecefe9', 'Entry', '4 3'); line(t.sl, '#8e978c', 'SL', '2 3'); line(t.tp, '#bdff3c', 'TP', '6 3'); }
  return s;
}
function rsiSVG(series) {
  const W = 640, H = 56, pts = (series || []).map((v, k) => [k, v]).filter((p) => p[1] != null), NS = 'http://www.w3.org/2000/svg';
  const s = document.createElementNS(NS, 'svg'); s.setAttribute('viewBox', `0 0 ${W} ${H}`); s.setAttribute('class', 'chart'); s.setAttribute('role', 'img'); s.setAttribute('aria-label', 'RSI 14');
  const n = Math.max(1, (series || []).length - 1), X = (k) => 8 + (W - 16) * k / n, Y = (v) => 4 + (H - 8) * (1 - v / 100);
  for (const g of [30, 70]) { const l = document.createElementNS(NS, 'line'); for (const [k, v] of Object.entries({ x1: 8, x2: W - 8, y1: Y(g), y2: Y(g), stroke: '#2e352e', 'stroke-dasharray': '3 3' })) l.setAttribute(k, v); s.append(l); }
  const pl = document.createElementNS(NS, 'polyline'); pl.setAttribute('fill', 'none'); pl.setAttribute('stroke', '#bdff3c'); pl.setAttribute('stroke-width', '1.4');
  pl.setAttribute('points', pts.map((p) => X(p[0]).toFixed(1) + ',' + Y(p[1]).toFixed(1)).join(' ')); s.append(pl);
  return s;
}
const reasonBlock = (title, text) => h('div', { class: 'reason' }, h('h4', {}, title), h('p', {}, text));

function renderBrief(st) {
  const n = st.instruments.length; S.sel = Math.min(S.sel, n - 1);
  $('b-count').textContent = (S.sel + 1) + ' / ' + n;
  const i = st.instruments[S.sel], t = i.technical || {}, body = [];
  body.push(h('div', { class: 'bt' }, h('b', {}, i.canonical), h('span', { class: 'mono' }, i.broker_symbol || 'no broker symbol'),
    h('span', { class: 'mono' }, 'bid ' + fmtP(i.bid) + ' · ask ' + fmtP(i.ask))));
  if (!i.eligibility.ok) body.push(h('div', { class: 'empty' }, 'Skipped. ' + i.eligibility.reason));
  else {
    if (i.candles && i.candles.length) body.push(chartSVG(i), h('div', { class: 'mono dim', style: 'font-size:12px;margin-top:6px' }, 'RSI 14: ' + (i.rsi == null ? '–' : i.rsi.toFixed(1))), rsiSVG(i.rsi_series));
    if (t.setup === 'LONG' || t.setup === 'SHORT') {
      const lv = (k, v, cls) => h('div', {}, h('span', { class: 'k' }, k), h('span', { class: 'v mono ' + (cls || '') }, v));
      body.push(h('div', { class: 'levels' }, lv('Entry', fmtP(t.entry)), lv('Stop loss', fmtP(t.sl)), lv('Take profit', fmtP(t.tp), 'pos'),
        lv('Reward:risk', t.rr + ' : 1' + (t.confidence != null ? ' · ' + t.confidence.toFixed(0) + '% (AI estimate)' : ''))));
    }
    body.push(reasonBlock('News', i.news ? i.news.bias + ' · ' + i.news.reason : 'Not assessed in this scan.'));
    body.push(reasonBlock('Technical', t.setup ? (t.setup + ' · ' + (t.reason || '') + (t.reject_reason ? ' Rejected: ' + t.reject_reason : '')) : 'Not assessed in this scan.'));
    body.push(reasonBlock('Risk manager', i.decision ? i.decision.action + ' · ' + i.decision.reason : 'No decision: needs a valid LONG or SHORT setup first.'));
    const ex = i.execution;
    if (ex) {
      const bad = ['REJECTED', 'UNKNOWN', 'BLOCKED', 'REVERSE_FAILED', 'CLOSE_FAILED', 'CLOSE_UNCONFIRMED', 'REVERSE_CLOSED_ONLY'].includes(ex.status);
      const bits = [ex.status + (ex.mock ? ' (mock)' : '') + ' · ' + (ex.detail || '')];
      if (ex.fill_price != null) bits.push(`${ex.side} ${ex.lots} lots @ ${fmtP(ex.fill_price)} · SL ${fmtP(ex.sl)} · TP ${fmtP(ex.tp)} · deal ${ex.deal}${ex.protection_verified === false ? ' · protection not confirmed' : ''}`);
      body.push(h('div', { class: 'result ' + (bad ? 'bad' : ex.status === 'NO_ORDER' ? '' : 'ok') }, bits.map((b) => h('div', {}, b))));
    }
  }
  $('brief-body').replaceChildren(...body);
}

function renderPositions(st) {
  const tb = document.querySelector('#pos tbody'), ps = st.positions || [];
  tb.replaceChildren(...(ps.length ? ps.map((p) => h('tr', {}, h('td', {}, p.symbol), h('td', {}, p.direction), h('td', { class: 'num' }, p.volume), h('td', { class: 'num' }, fmtP(p.open_price)),
    h('td', { class: 'num' }, p.sl ? fmtP(p.sl) : '–'), h('td', { class: 'num' }, p.tp ? fmtP(p.tp) : '–'), h('td', { class: 'num ' + (p.profit < 0 ? 'neg' : 'pos') }, fmtM(p.profit)))) :
    [h('tr', {}, h('td', { colspan: 7, class: 'dim' }, st.account && st.account.available === false ? 'Positions unavailable: no MT5 account data.' : 'No open positions for this bot.'))]));
}
function renderLog(st) {
  const l = $('log'); const items = (st.log || []).slice().reverse();
  l.replaceChildren(...(items.length ? items.map((e) => h('li', { class: e.level === 'warn' ? 'warn' : '' }, h('span', { class: 't' }, fmtT(e.t)), e.msg)) : [h('li', { class: 'dim' }, 'No activity yet.')]));
}

function tick() {
  if (S.view === 'real' && S.state && !S.state.scheduler.scanning) {
    const sc = S.state.scheduler;
    $('next-scan').textContent = sc.running && S.nextAt ? (() => { const s = Math.max(0, Math.round((new Date(S.nextAt) - Date.now()) / 1000)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); })() : (sc.running ? 'due' : 'scheduler paused');
  }
}

async function act(fn) { try { await fn(); say('Done.'); poll_now(); } catch (e) { say(e.message, true); } }
let pollTimer = null; function poll_now() { clearTimeout(pollTimer); pollTimer = setTimeout(async () => { try { S.state = await api(S.view === 'real' ? '/api/state' : '/api/sim/state'); render(); } catch (e) { /* next poll retries */ } }, 150); }

$('v-real').onclick = () => setView('real'); $('v-sim').onclick = () => setView('sim');
function setView(v) { S.view = v; S.state = null; for (const [id, w] of [['v-real', 'real'], ['v-sim', 'sim']]) { $(id).classList.toggle('on', v === w); $(id).setAttribute('aria-pressed', v === w); } poll_now(); }
$('b-start').onclick = () => act(() => api('/api/scheduler/start', {}));
$('b-pause').onclick = () => act(() => api('/api/scheduler/pause', {}));
$('b-scan').onclick = () => act(() => api('/api/scan', {}));
$('b-sim').onclick = () => act(() => api('/api/sim/run', {}));
$('b-apply').onclick = () => act(() => api('/api/settings', { interval_minutes: parseInt($('in-interval').value, 10), risk_percent: parseFloat($('in-risk').value) }));
const move = (d) => { if (S.state) { S.sel = stepIndex(S.sel, d, S.state.instruments.length); render(); } };
$('b-prev').onclick = () => move(-1); $('b-next').onclick = () => move(1);
document.addEventListener('keydown', (e) => {
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.altKey || e.ctrlKey || e.metaKey) return;
  if (e.key === 'ArrowLeft') move(-1); else if (e.key === 'ArrowRight') move(1);
});
setInterval(tick, 1000);
poll();
})();
