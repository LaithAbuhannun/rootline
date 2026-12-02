// Rootline dashboard: polls the collector every 2 s and redraws.
const $ = (s) => document.querySelector(s);
const COLORS = ['#60a5fa', '#c084fc', '#34d399', '#f59e0b'];
let LAYERS = ['dns', 'route', 'tcp', 'http', 'host'];
const LAYER_NAMES = { dns: 'DNS', route: 'Route', tcp: 'TCP', tls: 'TLS', http: 'HTTP', api: 'Backend', host: 'Host' };
let SITE = null; try { SITE = localStorage.getItem('rl-site'); } catch {}
const FAULT_ICONS = { app_crash: '⏻', firewall: '⛨', dns_wrong: '⌖', route_broken: '⤳', packet_loss: '⌁', disk_full: '▤' };
let probeColor = {};
let logSince = 0, logFilter = '', logPaused = false, allLogs = [];

// ---------- data source: the live collector, or a replay of a recorded lab run ----------
// GitHub Pages can only host static files, so there the page replays a real recording.
let DEMO = null;
const toPoint = (r) => ({ ts: r.ts, ok: !!r.http?.ok, http_ms: r.http?.ms, rtt_ms: r.ping?.rtt_ms, loss: r.ping?.loss,
  inode_pct: r.host?.inode_pct, mem_pct: r.host?.mem_pct, disk_pct: r.host?.disk_pct, load1: r.host?.load1 });
async function startDemo() {
  if (DEMO) return;
  const rec = await (await fetch('static/demo/recording.json')).json();
  DEMO = { rec, idx: 0, series: {} };
  DEMO.reset = (to = 0) => {
    DEMO.idx = to; DEMO.series = JSON.parse(JSON.stringify(rec.history));
    for (let i = 0; i <= to; i++) addFrame(rec.frames[i]);
    allLogs = []; logSince = 0;
  };
  const addFrame = (f) => Object.values(f.latest).forEach((r) => {
    const arr = DEMO.series[r.probe] || (DEMO.series[r.probe] = []);
    if (!arr.length || arr.at(-1).ts < r.ts) arr.push(toPoint(r));
  });
  DEMO.step = () => { if (++DEMO.idx >= rec.frames.length) DEMO.reset(0); else addFrame(rec.frames[DEMO.idx]); };
  DEMO.state = () => {
    const f = rec.frames[DEMO.idx], series = {};
    for (const [k, v] of Object.entries(DEMO.series)) series[k] = v.filter((p) => p.ts > f.now - 600);
    return { ...f, series };
  };
  DEMO.logs = () => rec.logs.filter((l) => l.id > logSince && l.ts <= rec.frames[DEMO.idx].now);
  DEMO.jump = (fault, action) => {
    let i = rec.marks[fault];
    if (action === 'recover') { while (i < rec.frames.length - 1 && rec.frames[i].faults.find((x) => x.name === fault)?.active) i++; }
    else { const j = rec.frames.findIndex((f, k) => k > i && f.diagnosis.status !== 'ok'); i = j > 0 ? j + 1 : i + 4; }
    DEMO.reset(Math.min(i, rec.frames.length - 1));
  };
  DEMO.reset(0);
  $('#replayPill').classList.remove('hide'); $('#livePill').classList.add('hide');
  document.querySelector('.top').insertAdjacentHTML('afterend', '<div class="scrub"><i id="scrub"></i></div>');
  setInterval(() => { DEMO.step(); }, 2000);
}
async function getState() {
  if (!DEMO) {
    try { const r = await fetch('api/state' + (SITE ? `?site=${SITE}` : '')); if (r.ok) return await r.json(); } catch {}
    await startDemo();
  }
  $('#scrub').style.width = `${100 * DEMO.idx / (DEMO.rec.frames.length - 1)}%`;
  return DEMO.state();
}
async function getLogs() {
  if (DEMO) return DEMO.logs();
  return await (await fetch(`api/logs?since=${logSince}`)).json();
}

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const fmtMs = (v) => v == null ? '–' : v < 1 ? `${v.toFixed(2)} ms` : v < 100 ? `${v.toFixed(1)} ms` : `${Math.round(v)} ms`;
const fmtDur = (s) => s == null ? '–' : s < 60 ? `${Math.round(s)}s` : s < 3600 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${(s / 3600).toFixed(1)}h`;
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour12: false });
const colorOf = (name) => probeColor[name] || (probeColor[name] = COLORS[Object.keys(probeColor).length % COLORS.length]);

const ICONS = {
  ok: '<svg viewBox="0 0 24 24" fill="none" stroke="#34d399" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
  degraded: '<svg viewBox="0 0 24 24" fill="none" stroke="#fbbf24" stroke-width="2.4" stroke-linecap="round"><path d="M12 7v6"/><circle cx="12" cy="17" r=".6" fill="#fbbf24"/></svg>',
  down: '<svg viewBox="0 0 24 24" fill="none" stroke="#f87171" stroke-width="2.4" stroke-linecap="round"><path d="M7 7l10 10M17 7L7 17"/></svg>',
  unknown: '<svg viewBox="0 0 24 24" fill="none" stroke="#7d8590" stroke-width="2.2"><circle cx="12" cy="12" r="6"/></svg>',
};

// ---------- per-layer status for the root-cause path ----------
function layerStates(r) {
  const st = {}, val = {};
  st.dns = r.dns?.ok ? 'ok' : 'bad';
  val.dns = r.dns?.ok ? `${r.dns.ip} · ${fmtMs(r.dns.ms)}` : (r.dns?.error || 'no answer');
  if (!r.dns?.ip) { ['route', 'tcp', 'tls', 'http', 'api', 'host'].forEach((l) => { st[l] = 'skip'; val[l] = 'skipped'; }); return { st, val }; }
  const p = r.ping || {}, rt = r.route || {};
  const answered = ['open', 'refused'].includes(r.tcp?.state);
  // Real sites often block ping/traceroute; if the server answers on TCP, the path clearly works.
  st.route = rt.reached ? ((p.loss >= 10 && p.loss < 100) || p.rtt_ms >= 150 ? 'warn' : 'ok') : answered ? 'ok' : 'bad';
  val.route = rt.reached ? `${rt.hops.length} hops · ${fmtMs(p.rtt_ms)}${p.loss ? ` · ${p.loss}% loss` : ''}`
    : answered ? `${(rt.hops || []).filter((h) => h !== '*').length} hops seen · ping ${p.loss === 100 ? 'blocked' : fmtMs(p.rtt_ms)}`
    : `stops at ${rt.hops?.filter((h) => h !== '*').slice(-1)[0] || 'checker'}`;
  const tcp = r.tcp?.state;
  st.tcp = tcp === 'open' ? 'ok' : 'bad';
  val.tcp = tcp === 'open' ? `open :${r.tcp.port || 8000} · ${fmtMs(r.tcp.ms)}` : tcp;
  if (r.tls) {
    st.tls = !r.tls.ok ? 'bad' : r.tls.days_left < 14 ? 'warn' : 'ok';
    val.tls = r.tls.ok ? `valid · ${r.tls.days_left} days left` : r.tls.error;
  } else { st.tls = 'skip'; val.tls = r.tcp?.state === 'open' ? 'not https' : 'skipped'; }
  const h = r.http || {};
  st.http = h.skipped ? 'skip' : h.ok ? (h.ms > 1000 ? 'warn' : 'ok') : 'bad';
  val.http = h.skipped ? 'skipped' : h.status ? `${h.status} · ${fmtMs(h.ms)}` : (h.error || 'no response');
  if (r.api) {
    st.api = r.api.ok ? (r.api.ms > 1000 ? 'warn' : 'ok') : 'bad';
    val.api = r.api.status ? `${r.api.status} · ${fmtMs(r.api.ms)}` : (r.api.error || 'no response');
  } else { st.api = 'skip'; val.api = 'not set'; }
  const ho = r.host || {};
  st.host = !ho.ok ? 'skip' : (!ho.app_up || ho.inode_pct >= 95 || ho.disk_pct >= 95) ? 'bad' : (ho.inode_pct >= 90 || ho.disk_pct >= 90) ? 'warn' : 'ok';
  val.host = !ho.ok ? (r.url ? 'no agent (not your server)' : 'agent unreachable') : !ho.app_up ? 'app process down' : `inodes ${ho.inode_pct}% · mem ${ho.mem_pct}%`;
  return { st, val };
}

function renderChains(latest, diag) {
  const names = Object.keys(latest).sort();
  const vals = Object.values(latest), hasApi = vals.some((r) => r.api);
  LAYERS = vals.some((r) => r.url) ? ['dns', 'route', 'tcp', 'tls', 'http', ...(hasApi ? ['api'] : []), 'host'] : ['dns', 'route', 'tcp', 'http', 'host'];
  $('#chains').innerHTML = names.map((n) => {
    const r = latest[n];
    const { st, val } = layerStates(r);
    const affected = diag.affected?.includes(n);
    let root = affected && diag.layer ? diag.layer : null;
    if (root && st[root] === 'ok') root = LAYERS.find((l) => st[l] === 'bad' || st[l] === 'warn') || null;
    const nodes = LAYERS.map((l, i) => {
      const link = i < LAYERS.length - 1 ? `<div class="link ${st[l] === 'ok' && st[LAYERS[i + 1]] !== 'skip' ? 'ok' : st[l] === 'bad' ? 'bad' : ''}"></div>` : '';
      return `<div class="step"><div class="node ${st[l]} ${root === l ? 'root' : ''}"><div class="n-t"><b></b>${LAYER_NAMES[l]}</div><div class="n-v" title="${esc(val[l])}">${esc(val[l])}</div></div>${link}</div>`;
    }).join('');
    return `<div class="chain"><div><div class="loc-name"><span class="dot" style="background:${colorOf(n)}"></span>${esc(n)}</div><div class="loc-sub">→ ${esc(r.target)}${r.dns?.ip ? ' · ' + esc(r.dns.ip) : ''}</div></div><div class="steps">${nodes}</div></div>`;
  }).join('') || '<div class="empty">Waiting for checkers…</div>';
}

// ---------- line chart (hand-made SVG) ----------
function lineChart(el, series, { unit = 'ms', min = 0, fmt = (v) => v } = {}) {
  const W = el.clientWidth, H = el.clientHeight, P = { l: 46, r: 8, t: 8, b: 22 };
  const pts = series.flatMap((s) => s.points);
  if (!pts.length) { el.innerHTML = '<div class="empty">No data yet</div>'; return; }
  const t0 = Math.min(...pts.map((p) => p.t)), t1 = Math.max(...pts.map((p) => p.t), t0 + 1);
  let vmax = Math.max(...pts.map((p) => p.v ?? 0), min);
  const step = niceStep(vmax / 4); vmax = Math.ceil(vmax / step) * step || 1;
  const x = (t) => P.l + (t - t0) / (t1 - t0) * (W - P.l - P.r);
  const y = (v) => H - P.b - v / vmax * (H - P.t - P.b);
  let g = '<defs>' + series.map((s, i) => `<linearGradient id="g${el.id}${i}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${s.color}" stop-opacity=".28"/><stop offset="1" stop-color="${s.color}" stop-opacity="0"/></linearGradient>`).join('') + '</defs>';
  for (let v = 0; v <= vmax + 1e-9; v += step) g += `<line class="gridline" x1="${P.l}" x2="${W - P.r}" y1="${y(v)}" y2="${y(v)}"/><g class="axis"><text x="${P.l - 8}" y="${y(v) + 3.5}" text-anchor="end">${fmt(v)}</text></g>`;
  for (let k = 0; k <= 4; k++) { const t = t0 + (t1 - t0) * k / 4; g += `<g class="axis"><text x="${x(t)}" y="${H - 4}" text-anchor="${k === 0 ? 'start' : k === 4 ? 'end' : 'middle'}">${(t1 - t0) < 900 ? clock(t) : clock(t).slice(0, 5)}</text></g>`; }
  series.forEach((s, i) => {
    const segs = []; let cur = [];
    s.points.forEach((p) => { if (p.v == null) { if (cur.length) segs.push(cur); cur = []; } else cur.push(p); });
    if (cur.length) segs.push(cur);
    segs.forEach((seg) => {
      const d = seg.map((p, j) => `${j ? 'L' : 'M'}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join('');
      g += `<path d="${d}L${x(seg.at(-1).t)},${y(0)}L${x(seg[0].t)},${y(0)}Z" fill="url(#g${el.id}${i})"/>`;
      g += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="1.8" stroke-linejoin="round"/>`;
    });
    s.points.filter((p) => p.fail).forEach((p) => { g += `<rect x="${x(p.t) - 1}" y="${P.t}" width="2" height="${H - P.t - P.b}" fill="#f87171" opacity=".18"/>`; });
  });
  g += `<line class="cross" id="x${el.id}" y1="${P.t}" y2="${H - P.b}" visibility="hidden"/>`;
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}">${g}</svg>`;
  const svg = el.querySelector('svg'), cross = el.querySelector(`#x${el.id}`), tip = $('#tip');
  svg.onmousemove = (e) => {
    const bx = e.clientX - svg.getBoundingClientRect().left;
    const t = t0 + (bx - P.l) / (W - P.l - P.r) * (t1 - t0);
    cross.setAttribute('x1', bx); cross.setAttribute('x2', bx); cross.setAttribute('visibility', 'visible');
    const rows = series.map((s) => { const p = s.points.reduce((a, b) => Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a, s.points[0]); return p ? `<div class="t-r"><span style="color:${s.color}">${esc(s.name)}</span><span>${p.v == null ? 'failed' : fmt(p.v) + ' ' + unit}</span></div>` : ''; }).join('');
    tip.innerHTML = `<div class="t-h">${clock(t)}</div>${rows}`; tip.style.opacity = 1;
    tip.style.left = Math.min(e.clientX + 14, innerWidth - 190) + 'px'; tip.style.top = e.clientY + 14 + 'px';
  };
  svg.onmouseleave = () => { tip.style.opacity = 0; cross.setAttribute('visibility', 'hidden'); };
}
function niceStep(raw) { if (raw <= 0) return 1; const p = 10 ** Math.floor(Math.log10(raw)); return [1, 2, 2.5, 5, 10].map((m) => m * p).find((s) => s >= raw); }

function ring(pct, color) {
  const r = 22, c = 2 * Math.PI * r, v = Math.max(0, Math.min(100, pct || 0));
  return `<svg viewBox="0 0 56 56"><circle cx="28" cy="28" r="${r}" fill="none" stroke="#1d2027" stroke-width="6"/><circle cx="28" cy="28" r="${r}" fill="none" stroke="${color}" stroke-width="6" stroke-linecap="round" stroke-dasharray="${c * v / 100} ${c}" ${v < 0.5 ? 'visibility="hidden"' : ''} transform="rotate(-90 28 28)"/></svg>`;
}
const level = (v, w = 75, b = 90) => v >= b ? '#f87171' : v >= w ? '#fbbf24' : '#34d399';

function renderGauges(latest) {
  const h = Object.values(latest).map((r) => r.host).find((x) => x?.ok);
  if (!h) { $('#gauges').innerHTML = `<div class="empty"><svg><use href="#i-server"/></svg>${Object.values(latest).some((r) => r.url) ? 'Disk, memory and load need the Rootline agent running on the server, so they only show for servers you run.' : 'Host agent unreachable'}</div>`; $('#hostState').textContent = ''; return; }
  $('#hostState').innerHTML = h.app_up ? '<span style="color:#34d399">● app running</span>' : '<span style="color:#f87171">● app process down</span>';
  const load = Math.min(100, h.load1 * 50);
  $('#gauges').innerHTML = [
    ['Inodes', h.inode_pct, `${h.inodes_free} free`, level(h.inode_pct)],
    ['Disk', h.disk_pct, '/data volume', level(h.disk_pct)],
    ['Memory', h.mem_pct, 'used', level(h.mem_pct, 80, 92)],
    ['Load', load, `load1 ${h.load1}`, level(load)],
  ].map(([l, v, s, c]) => `<div class="gauge">${ring(v, c)}<div><div class="g-l">${l}</div><div class="g-v">${Math.round(v)}%</div><div class="g-s">${s}</div></div></div>`).join('');
}

function renderStrips(series) {
  $('#strips').innerHTML = Object.keys(series).sort().map((n) => {
    const pts = series[n].slice(-60);
    const bars = Array(60 - pts.length).fill('<i class="none"></i>').join('') + pts.map((p) => `<i class="${p.ok ? '' : 'bad'}" title="${clock(p.ts)} · ${p.ok ? 'ok' : 'failed'}"></i>`).join('');
    const pct = pts.length ? (100 * pts.filter((p) => p.ok).length / pts.length).toFixed(1) : '–';
    return `<div class="strip"><div class="s-n"><span class="dot" style="background:${colorOf(n)}"></span>${esc(n)}</div><div class="bars">${bars}</div><div class="s-p">${pct}%</div></div>`;
  }).join('');
}

function renderFaults(faults) {
  $('#faults').innerHTML = faults.map((f) => `<div class="fault ${f.active ? 'active' : ''}"><div class="f-ic">${FAULT_ICONS[f.name] || '✦'}</div><div><div class="f-t">${esc(f.label)}</div><div class="f-d">${esc(f.desc)}</div></div><button data-fault="${f.name}" data-action="${f.active ? 'recover' : 'inject'}">${f.active ? 'Fix it' : 'Break'}</button></div>`).join('');
}
$('#faults').addEventListener('click', async (e) => {
  const b = e.target.closest('button[data-fault]'); if (!b) return;
  b.classList.add('busy'); b.textContent = b.dataset.action === 'inject' ? 'Breaking…' : 'Fixing…';
  if (DEMO) { DEMO.jump(b.dataset.fault, b.dataset.action); refresh(); pollLogs(); return; }
  await fetch(`api/faults/${b.dataset.fault}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: b.dataset.action }) });
  refresh(); pollLogs();
});

function renderIncidents(incs, now) {
  const open = incs.filter((i) => !i.resolved);
  $('#navInc').textContent = open.length; $('#navInc').classList.toggle('hide', !open.length);
  $('#incList').innerHTML = incs.map((i) => `<div class="inc">
      <div class="inc-id">INC-${String(i.id).padStart(3, '0')}</div>
      <div><div class="inc-t"><span class="sev ${i.status}">${i.status === 'down' ? 'Outage' : 'Degraded'}</span>${esc(i.title)}</div><div class="inc-s">${esc(i.summary)}</div></div>
      <div class="inc-m"><b>Affected</b>${esc(i.affected.join(', '))}</div>
      <div class="inc-m"><b>Detected in · lasted</b>${fmtDur(i.detected - i.started)} · ${fmtDur((i.resolved || now) - i.started)}</div>
      <div class="state ${i.resolved ? '' : 'active'}">${i.resolved ? 'Resolved' : 'Active'}</div></div>`).join('') || '<div class="empty">No incidents yet.</div>';
}

const STATUS_LABEL = { ok: 'Operational', degraded: 'Degraded', down: 'Outage', unknown: 'Waiting' };
function renderHero(d, latest, s) {
  const hero = $('#hero');
  hero.className = `card hero span-8 ${d.status}`;
  $('#heroIcon').innerHTML = ICONS[d.status] || ICONS.unknown;
  $('#heroTitle').textContent = d.title;
  $('#heroSummary').textContent = d.summary;
  $('#statusText').textContent = d.code === 'no_sites' ? 'No websites yet' : (STATUS_LABEL[d.status] || 'Waiting');
  const r = Object.values(latest)[0];
  const ago = r ? Math.max(0, Math.round(s.now - r.ts)) : null;
  $('#heroMeta').innerHTML = r ? `${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.url.replace(/^https?:\/\//, ''))}</a>` : esc(r.target)}${r.dns?.ip ? ' · ' + esc(r.dns.ip) : ''} · checked ${ago}s ago` : '';
  if (d.code === 'no_sites') {
    $('#heroEvidence').innerHTML = TRY.map((t) => `<span class="chip try-chip" data-try="${t}">+ ${t}</span>`).join('');
    return;
  }
  $('#heroEvidence').innerHTML = (d.affected || []).filter(() => Object.keys(latest).length > 1).map((a) => `<span class="chip loc" style="color:${colorOf(a)}">● ${esc(a)}</span>`).join('') + (d.evidence || []).map((e) => `<span class="chip">${esc(e)}</span>`).join('');
}
const TRY = ['github.com', 'expired.badssl.com', 'thisdoesnotexist12345.com'];

async function refresh() {
  let s;
  try { s = await getState(); } catch { $('#updated').textContent = 'collector offline'; return; }
  Object.keys(s.latest).sort().forEach(colorOf);
  renderHero(s.diagnosis, s.latest, s);
  renderChains(s.latest, s.diagnosis);
  renderGauges(s.latest);
  renderStrips(s.series);
  renderFaults(s.faults);
  const real = s.mode === 'real';
  document.body.classList.toggle('no-sites', real && !s.site);
  $('#hero').classList.toggle('span-12', real && !s.site);
  $('#modeTag').textContent = real ? 'real-site mode' : DEMO ? 'recorded replay' : 'lab mode';
  $('#everyTag').textContent = real ? 'checking every 10s' : 'checking every 4s';
  $('#chaos').classList.toggle('hide', real); $('#navChaos').classList.toggle('hide', real);
  $('#availCard').className = `card ${real ? 'span-12' : 'span-7'}`;
  const site = Object.values(s.latest)[0]?.target;
  if (s.mode === 'real' && !s.site) { $('#projName').textContent = 'No websites yet'; document.title = 'Rootline'; }
  if (site) { $('#projName').textContent = site; $('#crumbName').textContent = site; document.title = `Rootline · ${site}`; }
  renderIncidents(s.incidents, s.now);
  const names = Object.keys(s.series).sort();
  lineChart($('#latChart'), names.map((n) => ({ name: n, color: colorOf(n), points: s.series[n].map((p) => ({ t: p.ts, v: p.ok ? p.http_ms : null, fail: !p.ok })) })), { unit: 'ms', min: 5, fmt: (v) => v < 10 ? +v.toFixed(1) : Math.round(v) });
  lineChart($('#lossChart'), names.map((n) => ({ name: n, color: colorOf(n), points: s.series[n].map((p) => ({ t: p.ts, v: p.loss })) })), { unit: '%', min: 10, fmt: (v) => Math.round(v) });
  const leg = names.map((n) => `<span><b style="background:${colorOf(n)}"></b>${esc(n)}</span>`).join('');
  $('#latLegend').innerHTML = leg; $('#lossLegend').innerHTML = leg;
  const open = s.incidents.filter((i) => !i.resolved).length;
  $('#kUptime').textContent = s.uptime == null ? '–' : `${s.uptime}%`;
  $('#kUptime').className = 'k-v ' + (s.uptime == null ? '' : s.uptime >= 99 ? 'good' : s.uptime < 95 ? 'bad' : '');
  $('#kOpen').textContent = open; $('#kOpen').className = 'k-v ' + (open ? 'bad' : 'good');
  $('#kOpenS').textContent = `${s.incidents.length} in history`;
  $('#kMttd').textContent = s.mttd == null ? '–' : `${s.mttd}s`;
  const healthy = names.filter((n) => s.latest[n]?.http?.ok).length;
  $('#kLoc').textContent = `${healthy} / ${names.length}`;
  $('#probeList').innerHTML = names.map((n) => `<div class="pr"><span class="dot" style="background:${s.latest[n]?.http?.ok ? '#34d399' : '#f87171'}"></span>${esc(n)}<span class="ip">${s.now - s.latest[n].ts < 15 ? 'live' : 'stale'}</span></div>`).join('');
  $('#updated').textContent = `${DEMO ? 'recorded' : 'updated'} ${clock(s.now)}`;
  if (real) { if (s.site && String(s.site) !== SITE) saveSite(s.site); await refreshSites(); }
}


// ---------- websites panel: paste a link to start watching a site ----------
const saveSite = (id) => { SITE = String(id); try { localStorage.setItem('rl-site', SITE); } catch {} };
const STATUS_DOT = { ok: '#34d399', degraded: '#fbbf24', down: '#f87171', unknown: '#7d8590' };
async function refreshSites() {
  $('#sitesBox').classList.remove('hide'); $('#addForm').classList.remove('hide');
  let list = [];
  try { list = await (await fetch('api/sites')).json(); } catch { return; }
  $('#siteCount').textContent = list.length || '';
  $('#siteList').innerHTML = list.map((x) => `<div class="site ${String(x.id) === SITE ? 'on' : ''}" data-id="${x.id}" title="${esc(x.title)}">
    <span class="fav" style="background-image:url('https://www.google.com/s2/favicons?domain=${encodeURIComponent(x.host)}&sz=64')">${esc(x.host[0])}<i style="background:${STATUS_DOT[x.status] || STATUS_DOT.unknown}"></i></span>
    <span class="sn">${esc(x.host)}</span>
    <span class="su">${x.uptime == null ? '' : x.uptime + '%'}</span><button class="x" data-del="${x.id}" title="Stop watching">×</button></div>`).join('')
    || '<div class="sites-empty">Nothing yet. Paste a link above.</div>';
}
async function addSite(url) {
  $('#addBtn').disabled = true; $('#addErr').textContent = '';
  try {
    const r = await fetch('api/sites', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url, api_url: $('#addApi').value.trim() }) });
    const j = await r.json();
    if (!r.ok) $('#addErr').textContent = j.error || 'Could not add that site';
    else { saveSite(j.id); $('#addUrl').value = ''; $('#addApi').value = ''; await refresh(); }
  } catch { $('#addErr').textContent = 'Could not reach the server'; }
  $('#addBtn').disabled = false;
}
$('#siteList').addEventListener('click', async (e) => {
  const del = e.target.closest('[data-del]');
  if (del) { await fetch(`api/sites/${del.dataset.del}`, { method: 'DELETE' }); if (SITE === del.dataset.del) { SITE = null; try { localStorage.removeItem('rl-site'); } catch {} } return refresh(); }
  const it = e.target.closest('.site'); if (it) { saveSite(it.dataset.id); refresh(); }
});
$('#apiToggle').addEventListener('click', (e) => { e.preventDefault(); $('#addApi').classList.toggle('hide'); });
$('#addForm').addEventListener('submit', (e) => { e.preventDefault(); const u = $('#addUrl').value.trim(); if (u) addSite(u); });
$('#heroEvidence').addEventListener('click', (e) => { const t = e.target.closest('[data-try]'); if (t) addSite(t.dataset.try); });
addEventListener('keydown', (e) => {
  if (e.key === '/' && !/INPUT|TEXTAREA/.test(document.activeElement.tagName) && !$('#addForm').classList.contains('hide')) { e.preventDefault(); $('#addUrl').focus(); }
});

// ---------- logs ----------
async function pollLogs() {
  if (logPaused) return;
  try {
    const rows = await getLogs();
    if (rows.length) { logSince = rows.at(-1).id; allLogs = allLogs.concat(rows).slice(-800); drawLogs(true); }
  } catch {}
}
function drawLogs(stick) {
  const term = $('#term'), atBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 40;
  const q = $('#logSearch').value.toLowerCase();
  const rows = allLogs.filter((l) => (!logFilter || (logFilter === 'ERROR' ? l.level === 'ERROR' : l.source.startsWith(logFilter))) && (!q || (l.message + l.source).toLowerCase().includes(q)));
  term.innerHTML = rows.map((l) => {
    const extra = Object.entries(l.fields || {}).filter(([k]) => !['client'].includes(k)).map(([k, v]) => `${k}=${v}`).join(' ');
    return `<div class="ll ${l.level}"><span class="ts">${clock(l.ts)}</span><span class="lv ${l.level}">${l.level}</span><span class="src">${esc(l.source)}</span><span class="msg">${esc(l.message)} <em>${esc(extra)}</em></span></div>`;
  }).join('');
  if (stick && atBottom || !stick) term.scrollTop = term.scrollHeight;
}
$('#logFilter').addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  document.querySelectorAll('#logFilter button').forEach((x) => x.classList.toggle('on', x === b));
  logFilter = b.dataset.f; drawLogs(false);
});
$('#logSearch').addEventListener('input', () => drawLogs(false));
$('#logPause').addEventListener('click', (e) => { logPaused = !logPaused; e.target.textContent = logPaused ? 'Resume' : 'Pause'; });

// highlight the sidebar item for the section in view
const io = new IntersectionObserver((es) => es.forEach((en) => { if (en.isIntersecting) document.querySelectorAll('nav a').forEach((a) => a.classList.toggle('on', a.getAttribute('href') === '#' + en.target.id)); }), { rootMargin: '-40% 0px -55% 0px' });
['overview', 'path', 'metrics', 'incidents', 'logs', 'chaos'].forEach((id) => io.observe(document.getElementById(id)));

refresh(); pollLogs();
setInterval(refresh, 2000); setInterval(pollLogs, 2000);
addEventListener('resize', refresh);
