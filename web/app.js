"use strict";

// RAM Health: polls /api/state every few seconds and draws it. The page skeleton is static (index.html), so the
// search box keeps its focus and text while the figures under it are redrawn.

const GB = 1024 ** 3;
const MB = 1024 ** 2;
const POLL_MS = 3000;
const APP_COLORS = ["#7c5cd6", "#d0648a", "#3aa0a0", "#c98a2e", "#5c8ad6", "#8aa04a"];
const GREY = "#98a2b3";
const STRIPES = "repeating-linear-gradient(135deg, #7c5cd6 0 3px, #c4b5ef 3px 7px)";
const SEG_COLORS = {
  apps: "#7c5cd6", compressed: STRIPES, kernel: GREY, shared: "#b3a3e6",
  modified: "#d9a441", cache: "#c3cad5", free: null,
};
const LIGHT = new Set(["#b3a3e6", "#c3cad5", "#d9a441", GREY]);   // segments that need dark text
const SHOW = ["10", "20", "50", "all"];
const KEYS = { show: "ramhealth:show:v1", sort: "ramhealth:sort:v1" };

const S = {
  state: null,
  show: "20",
  sort: null,          // {key, dir}; null: the platform's default
  query: "",
  open: new Set(),     // app names whose processes are listed
  appColor: new Map(), // app name -> colour, by rank in the largest-apps bar
  gpuOpen: new Set(),  // "<adapter>:<app>" whose GPU processes are listed
  gpuAll: new Set(),   // adapters whose whole app list is shown
  tab: "memory",       // "memory" | "gpu", from the address
};

// ------------------------------------------------------------------ helpers
const $ = (sel) => document.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
function fmt(b) {
  if (!b || b < 0) return "0 MB";
  if (b >= GB) return (b / GB).toFixed(b >= 10 * GB ? 1 : 2).replace(/\.?0+$/, "") + " GB";
  return Math.round(b / MB) + " MB";
}
function pct(part, whole) { return whole ? Math.round((100 * part) / whole) + "%" : "–"; }
function ago(t) {
  if (!t) return "";
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  return `${(s / 3600).toFixed(1)} h ago`;
}
function store(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* storage may be off */ } }
function load(key) { try { return JSON.parse(localStorage.getItem(key)); } catch (e) { return null; } }
async function api(path, body) {
  const opt = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-RAMHEALTH": "1" }, body: JSON.stringify(body),
  };
  const r = await fetch(path, opt);
  const j = await r.json().catch(() => ({ error: r.statusText }));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function toast(msg) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  $("#toast-root").appendChild(el);
  setTimeout(() => el.remove(), 3500);
}
function setHtml(sel, html) {
  const el = $(sel);
  if (el.dataset.html !== html) { el.innerHTML = html; el.dataset.html = html; }
}

// A bar of segments [{bytes, color, label, short, real}] against `total`; a segment with no colour is free space.
function bar(segs, total, tall = false) {
  const sum = Math.max(total, segs.reduce((a, s) => a + Math.max(0, s.bytes), 0)) || 1;
  return `<div class="bar${tall ? " tall" : ""}">` + segs.filter((s) => s.bytes > 0).map((s) => {
    const w = (100 * s.bytes) / sum;
    const text = tall && w > 8 ? esc(s.short ?? s.label) : "";
    return `<span class="${s.color ? (LIGHT.has(s.color) ? "ink" : "") : "free"}" style="width:${w}%;${s.color ? `background:${s.color}` : ""}" title="${esc(s.label)}: ${fmt(s.real ?? s.bytes)}">${text}</span>`;
  }).join("") + "</div>";
}
function legend(segs) {
  return `<div class="legend">` + segs.filter((s) => s.bytes > 0).map((s) =>
    `<span class="item"><span class="sw${s.color ? "" : " free"}" style="${s.color ? `background:${s.color}` : ""}"></span>${esc(s.label)} <b>${fmt(s.real ?? s.bytes)}</b></span>`).join("") + "</div>";
}
function spark(values, color) {
  if (!values || values.length < 2) return `<span class="muted small">collecting…</span>`;
  const w = 110, h = 24, max = Math.max(...values, 1), min = Math.min(...values);
  const lo = min > max * 0.5 ? min * 0.9 : 0;   // a flat-ish line still shows its wiggles
  const pts = values.map((v, i) => `${((i / (values.length - 1)) * w).toFixed(1)},${(h - 2 - ((v - lo) / (max - lo || 1)) * (h - 4)).toFixed(1)}`);
  const change = values[values.length - 1] - values[0];
  const tip = `${fmt(values[0])} → ${fmt(values[values.length - 1])} (lowest ${fmt(min)}, highest ${fmt(max)})`;
  const grew = change > Math.max(100 * MB, values[0] * 0.25);
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}"><title>${esc(tip)}</title>
    <polyline points="${pts.join(" ")}" fill="none" stroke="${color}" stroke-width="1.6" stroke-linejoin="round"/></svg>` +
    (grew ? `<span class="grew" title="Grew by ${fmt(change)} over this time">+${fmt(change)}</span>` : "");
}

// ------------------------------------------------------------------ header
function renderHeader(st) {
  $("#machine").textContent = `${st.os} · ${fmt(st.ram)} RAM`;
  const v = $("#verdict");
  v.className = `pill ${st.verdict}`;
  v.textContent = st.verdict === "ok" ? "Memory OK" : st.verdict === "warning" ? "Memory tight" : "Memory critical";
  $("#verdict-reason").textContent = st.verdict !== "ok" ? st.reason : "";
  $("#updated").textContent = st.updated ? `updated ${ago(st.updated)}` : "";
  renderVersion(st.version);
}

// The page code (web/) this page was loaded with. The server reads web/ from disk on every request, so a change
// there needs only a reload. A change to the server code (ramhealth/) needs a restart, reported as `stale`.
let pageBuild = null;
let serverStarted = 0;
function renderVersion(v) {
  if (!v) return;
  pageBuild ??= v.page.build;
  serverStarted = v.started;
  const when = (t) => new Date(t * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const el = $("#version");
  el.textContent = `v${v.version} · ${v.build}`;
  el.classList.toggle("stale", v.stale);
  el.title = `Version ${v.version}, build ${v.build}\nServer started ${when(v.started)}\n` +
    `Server code (ramhealth/) build ${v.server.build}\nPage code (web/) build ${v.page.build}`;
  const msgs = [];
  if (v.stale) msgs.push(`The server code changed on disk${v.version_on_disk !== v.version ? ` (<b>v${esc(v.version_on_disk)}</b>)` : ""}. Restart the server to load it.`);
  if (v.page.build !== pageBuild) msgs.push("The page changed. Reload to use the new page.");
  const acts = (v.stale ? `<button class="btn sm" id="restart-server">Restart server</button>` : "") +
    (v.page.build !== pageBuild && !v.stale ? `<button class="btn sm" id="reload-page">Reload</button>` : "");
  const msg = msgs.length ? `<span>${msgs.join(" ")}</span><span class="acts">${acts}</span>` : "";
  setHtml("#version-banner", msg);
  $("#version-banner").classList.toggle("hidden", !msg);
}
async function restartServer(btn) {
  const before = serverStarted;
  btn.disabled = true;
  btn.textContent = "Restarting…";
  try { await api("/api/restart", {}); } catch (err) { btn.disabled = false; btn.textContent = "Restart server"; return toast(err.message); }
  for (let i = 0; i < 60; i++) {
    await new Promise((r) => setTimeout(r, 500));
    try { if ((await api("/api/version")).started > before) return location.reload(); } catch (err) { /* down while it restarts */ }
  }
  btn.disabled = false;
  btn.textContent = "Restart server";
  toast("The server did not come back in 30 s. Start it again with the ram_health script.");
}

// ------------------------------------------------------------------ apps: sorting, colours, filtering
const SORT_KEYS = ["name", "processes", "in_ram", "out", "mem"];
function sortState(st) { return S.sort && SORT_KEYS.includes(S.sort.key) ? S.sort : { key: st.sort, dir: -1 }; }
function rankedApps(st) {
  // colours follow each app's rank by the platform's main figure, so the bar and the table agree
  const ranked = [...st.apps].sort((a, b) => b[st.sort] - a[st.sort]);
  S.appColor = new Map(ranked.slice(0, APP_COLORS.length).map((a, i) => [a.name, APP_COLORS[i]]));
  return ranked;
}
const colorOf = (name) => S.appColor.get(name) || GREY;

function matches(app, q) {
  if (!q) return { hit: true, viaProc: false };
  if (app.name.toLowerCase().includes(q)) return { hit: true, viaProc: false };
  const viaProc = app.procs.some((p) => p.name.toLowerCase().includes(q) || (p.path || "").toLowerCase().includes(q)
    || String(p.pid) === q);
  return { hit: viaProc, viaProc };
}

// The program file a process was started from, under its name; click copies it. Breaks are allowed after each
// folder separator (not inside a search <mark> tag) so a long path wraps between folders. No path: a service or
// protected process, which this user cannot open.
function procPath(p, mark = esc) {
  if (!p.path) return "";
  return `<span class="ppath" data-copy="${esc(p.path)}" title="Click to copy">${mark(p.path).replace(/([\\/])(?![^<]*>)/g, "$1<wbr>")}</span>`;
}

// ------------------------------------------------------------------ the RAM panel
function renderRam(st, ranked) {
  const segs = st.segments.map((s) => ({ ...s, color: SEG_COLORS[s.key] ?? GREY }));
  $("#ram-title").textContent = `Where the ${fmt(st.ram)} of RAM is`;
  $("#ram-sub").innerHTML = `in use <b>${fmt(st.used)}</b> (${pct(st.used, st.ram)}) · available <b>${fmt(st.available)}</b>`;
  setHtml("#ram-bar", bar(segs, st.ram, true));
  setHtml("#ram-legend", legend(segs));

  // the largest apps by the main figure; footprints that count compressed memory are scaled into the used RAM
  const key = st.sort;
  const top = ranked.slice(0, APP_COLORS.length);
  const appSegs = top.map((a) => ({ bytes: a[key], real: a[key], color: colorOf(a.name), label: a.name }));
  const rest = ranked.slice(APP_COLORS.length).reduce((x, a) => x + a[key], 0);
  appSegs.push({ bytes: rest, real: rest, color: GREY, label: "Everything else" });
  const sum = appSegs.reduce((x, s) => x + s.bytes, 0);
  if (sum > st.used && sum > 0) appSegs.forEach((s) => (s.bytes = (s.bytes * st.used) / sum));
  appSegs.push({ bytes: Math.max(0, st.ram - Math.max(sum, st.used)), label: "Not used by apps", free: true });
  setHtml("#apps-bar", bar(appSegs.map((s) => (s.free ? { ...s, color: null } : s)), st.ram));
  setHtml("#apps-legend", legend(appSegs.filter((s) => !s.free)));

  setHtml("#ram-stats", st.tiles.map((t) => `<div class="stat"${t.tip ? ` tabindex="0" data-tip="${esc(t.tip)}" data-key="${esc(t.key)}"` : ""}>
    <div class="v">${fmt(t.bytes)}</div><div class="k">${esc(t.label)}${t.tip ? `<span class="i" aria-hidden="true">i</span>` : ""}</div>
    ${t.hint ? `<div class="h">${esc(t.hint)}</div>` : ""}</div>`).join(""));
  refreshTip();
}

// ------------------------------------------------------------------ tooltips on the figure tiles
// One floating box, kept inside the window. Tiles are drawn again every few seconds, so the open tip follows
// its tile by key and takes the new text.
let tipKey = null;
function showTip(el) {
  const box = $("#tip");
  tipKey = el.dataset.key;
  box.textContent = el.dataset.tip;
  box.classList.remove("hidden");
  const r = el.getBoundingClientRect(), b = box.getBoundingClientRect(), pad = 8;
  const left = Math.min(Math.max(pad, r.left), window.innerWidth - b.width - pad);
  const below = r.bottom + 6, above = r.top - b.height - 6;
  box.style.left = `${left}px`;
  box.style.top = `${below + b.height + pad <= window.innerHeight || above < pad ? below : above}px`;
}
function hideTip() {
  tipKey = null;
  $("#tip").classList.add("hidden");
}
function refreshTip() {
  if (!tipKey) return;
  const el = document.querySelector(`.stat[data-key="${tipKey}"]`);
  el ? showTip(el) : hideTip();
}
const tipOf = (e) => e.target.closest?.("[data-tip]");
document.addEventListener("mouseover", (e) => { const el = tipOf(e); if (el) showTip(el); });
document.addEventListener("mouseout", (e) => { if (tipOf(e) && !tipOf({ target: e.relatedTarget || document.body })) hideTip(); });
document.addEventListener("focusin", (e) => { const el = tipOf(e); if (el) showTip(el); });
document.addEventListener("focusout", (e) => { if (tipOf(e)) hideTip(); });
window.addEventListener("scroll", hideTip, { passive: true });

// ------------------------------------------------------------------ the last hour
let chartPoints = [];
function renderChart(st) {
  const pts = st.history || [];
  chartPoints = pts;
  const el = $("#chart");
  const needLabel = st.platform === "windows" ? "Committed" : "Needed";
  const lines = [
    { key: "used", label: "In use", color: "#7c5cd6", area: true },
    { key: "compressed", label: "Compressed", color: "#b3a3e6", area: true },
    { key: "needed", label: needLabel, color: "#d0648a" },
  ];
  setHtml("#chart-legend", `<div class="legend">${lines.map((l) => `<span class="item"><span class="sw" style="background:${l.color}"></span>${l.label}</span>`).join("")}
    <span class="item"><span class="sw dash"></span>RAM ${fmt(st.ram)}</span></div>`);
  if (pts.length < 2) {
    setHtml("#chart", `<div class="empty">Collecting… the chart fills in over the next minutes (one point every ${st.history_every}s).</div>`);
    return;
  }
  const W = Math.max(300, el.clientWidth), H = 360, L = 46, R = 8, T = 8, B = 22;
  const t0 = pts[0].t, t1 = pts[pts.length - 1].t, span = Math.max(60, t1 - t0);
  const ymax = Math.max(st.ram, ...pts.map((p) => p.needed)) * 1.05;
  const x = (t) => L + ((t - t0) / span) * (W - L - R);
  const y = (v) => T + (1 - v / ymax) * (H - T - B);
  const path = (key) => pts.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p[key]).toFixed(1)}`).join("");
  const area = (key) => `${path(key)}L${x(t1).toFixed(1)},${y(0)}L${x(t0).toFixed(1)},${y(0)}Z`;
  const step = ymax > 64 * GB ? 16 * GB : ymax > 24 * GB ? 8 * GB : ymax > 8 * GB ? 4 * GB : GB;
  let grid = "";
  for (let v = 0; v <= ymax; v += step) grid += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${L - 6}" y="${y(v) + 4}" class="axis" text-anchor="end">${v / GB} GB</text>`;
  const mins = Math.round(span / 60);
  const xlabels = `<text x="${L}" y="${H - 6}" class="axis">${mins} min ago</text><text x="${W - R}" y="${H - 6}" class="axis" text-anchor="end">now</text>`;
  const svg = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" id="chart-svg">${grid}${xlabels}
    ${lines.filter((l) => l.area).map((l) => `<path d="${area(l.key)}" fill="${l.color}" fill-opacity=".28" stroke="${l.color}" stroke-width="1.5"/>`).join("")}
    ${lines.filter((l) => !l.area).map((l) => `<path d="${path(l.key)}" fill="none" stroke="${l.color}" stroke-width="2"/>`).join("")}
    <line x1="${L}" x2="${W - R}" y1="${y(st.ram)}" y2="${y(st.ram)}" class="ramline"/>
    <line id="chart-cross" x1="0" x2="0" y1="${T}" y2="${H - B}" class="cross hidden"/></svg>`;
  el.innerHTML = svg;
  el.dataset.geom = JSON.stringify({ W, L, R, t0, span });
}
function chartHover(e) {
  const el = $("#chart");
  const svg = $("#chart-svg");
  if (!svg || !chartPoints.length) return;
  const g = JSON.parse(el.dataset.geom);
  const r = svg.getBoundingClientRect();
  const px = ((e.clientX - r.left) / r.width) * g.W;
  const t = g.t0 + ((px - g.L) / (g.W - g.L - g.R)) * g.span;
  const p = chartPoints.reduce((best, q) => (Math.abs(q.t - t) < Math.abs(best.t - t) ? q : best), chartPoints[0]);
  const cx = g.L + ((p.t - g.t0) / g.span) * (g.W - g.L - g.R);
  const cross = $("#chart-cross");
  cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.classList.remove("hidden");
  const need = S.state.platform === "windows" ? "committed" : "needed";
  $("#chart-read").innerHTML = `${new Date(p.t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}: in use <b>${fmt(p.used)}</b> · compressed <b>${fmt(p.compressed)}</b> · ${need} <b>${fmt(p.needed)}</b>`;
}
function chartLeave() {
  $("#chart-cross")?.classList.add("hidden");
  $("#chart-read").textContent = "";
}

// ------------------------------------------------------------------ paging: now, soon, the last hour
const PAGING_PILL = { now: "critical", reading: "warning", soon: "warning", calm: "ok" };
function pagingWords(st) {
  const win = st.platform === "windows";
  return {
    win, swap: win ? "the page file" : "swap", Paging: win ? "Paging" : "Swapping",
    short: { now: win ? "Paging now" : "Swapping now", reading: win ? "Reading page file" : "Reading swap",
             soon: win ? "Paging soon" : "Swapping soon", calm: win ? "No paging" : "No swapping" },
  };
}
function renderPaging(st) {
  const p = st.paging;
  const panel = $("#paging-panel");
  const chip = $("#paging-pill");
  if (!p) { panel.classList.add("hidden"); chip.classList.add("hidden"); return; }
  const w = pagingWords(st);
  chip.className = `pill ${PAGING_PILL[p.state]}`;
  chip.textContent = w.short[p.state];
  chip.title = `${p.title}. ${p.detail}`;
  $("#paging-title").textContent = `${w.Paging} to disk`;
  const pill = $("#paging-state");
  pill.className = `pill ${PAGING_PILL[p.state]}`;
  pill.textContent = w.short[p.state];
  const head = $("#paging-head");
  head.className = `paging-head ${p.state}`;
  setHtml("#paging-head", `<span class="dot"></span>${esc(p.title)}`);
  $("#paging-detail").textContent = p.detail;

  const tiles = [
    { key: "pg-out", label: `Written to ${w.swap}`, bytes: p.written, hint: "in the last minute",
      tip: `Memory ${w.win ? "Windows" : "macOS"} moved out of RAM onto the disk in the last minute to make room. It happens when the RAM is full; above ${fmt(64 * MB)} a minute counts as ${w.win ? "paging" : "swapping"} now. The apps whose memory went out are slow the next time they touch it.` },
    { key: "pg-in", label: "Read back from disk", bytes: p.read, hint: "in the last minute",
      tip: p.exact_reads
        ? `Memory read back from swap in the last minute, because an app touched memory that had been swapped out. Each read waits on the disk, so a lot of it means apps are slow.`
        : `Memory read from disk in the last minute: from the page file, and also programs and files being loaded (Windows counts both in one figure). So it counts as paging only while RAM is short; when RAM is plentiful it is mostly apps starting and files being opened.` },
  ];
  if (w.win) {
    const eta = p.eta != null && p.eta > 0 ? `falling: paging in about ${Math.max(1, Math.round(p.eta / 60))} min` : `while over ${fmt(p.at)} is available`;
    tiles.push({ key: "pg-room", label: "Room before paging", bytes: p.headroom, hint: p.headroom ? eta : "RAM is short now",
      tip: `Available RAM (${fmt(p.available)}) above the point where Windows starts writing memory to the page file, about a tenth of the RAM (${fmt(p.at)}). When available RAM keeps falling, the panel says how many minutes are left at its pace over the last five minutes.` });
  } else {
    tiles.push({ key: "pg-swap", label: "Swap used", bytes: st.swap.used, hint: `of ${fmt(st.swap.total)}`,
      tip: "Memory sitting in swap now, mostly from earlier. It is no problem on its own: it stays there until the app needs it again." });
  }
  setHtml("#paging-stats", tiles.map((t) => `<div class="stat" tabindex="0" data-tip="${esc(t.tip)}" data-key="${esc(t.key)}">
    <div class="v">${fmt(t.bytes)}</div><div class="k">${esc(t.label)}<span class="i" aria-hidden="true">i</span></div>
    <div class="h">${esc(t.hint)}</div></div>`).join(""));

  const readLabel = p.exact_reads ? "Read back from swap" : "Read from disk (page file, programs and files)";
  setHtml("#paging-legend", `<div class="legend"><span class="item"><span class="sw" style="background:#d0648a"></span>Written to ${w.swap}</span>
    <span class="item"><span class="sw" style="background:#3aa0a0"></span>${esc(readLabel)}</span></div>`);
  renderPagingChart(st, w);
  const s = p.summary, bars = p.bars;
  const mins = bars.length ? Math.max(1, Math.round((bars[bars.length - 1].t - bars[0].t + st.history_every) / 60)) : 0;
  const lastMins = mins === 1 ? "the last minute" : `the last ${mins} minutes`;
  const at = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  let sum = !bars.length ? "Collecting… the paging history fills in over the next minutes." :
    s.minutes ? `${w.Paging} out in <b>${s.minutes}</b> ${s.minutes === 1 ? "minute" : "minutes"} of ${lastMins}, last at <b>${at(s.last)}</b>; ${fmt(s.out)} written in all.` :
    `No ${w.win ? "paging" : "swapping"} out in ${lastMins}.`;
  if (bars.length && s.in) sum += ` ${fmt(s.in)} ${p.exact_reads ? "read back from swap" : "read from disk, programs and files included"}.`;
  if (st.desktop) sum += ` A desktop notification appears when ${w.win ? "paging" : "swapping"} starts, also with this window closed (switch it in the tray icon's menu).`;
  setHtml("#paging-summary", sum);
}
function renderPagingChart(st, w) {
  const bars = st.paging.bars;
  const el = $("#paging-chart");
  if (bars.length < 2) { setHtml("#paging-chart", `<div class="empty">Collecting…</div>`); return; }
  const W = Math.max(300, el.clientWidth), H = 130, L = 52, R = 8, T = 6, B = 18;
  const t0 = bars[0].t - st.history_every, t1 = bars[bars.length - 1].t, span = Math.max(60, t1 - t0);
  const every = st.history_every || 10;
  const peak = Math.max(...bars.map((b) => Math.max(b.out, b.in)), 16 * MB);   // a quiet hour stays flat
  const mid = T + (H - T - B) / 2, half = (H - T - B) / 2;
  const x = (t) => L + ((t - t0) / span) * (W - L - R);
  const bw = Math.max(1, ((W - L - R) * every) / span - 0.5);
  const h = (v) => (v / peak) * half;
  const rate = (v) => `${fmt(v / every)}/s`;
  const time = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const loose = !st.paging.exact_reads;
  const rects = bars.map((b) => {
    const xs = (x(b.t) - bw).toFixed(1);
    const tip = `<title>${time(b.t)}: ${fmt(b.out)} written, ${fmt(b.in)} read (${rate(b.out)} out, ${rate(b.in)} in)</title>`;
    return (b.out > 0 ? `<rect class="out" x="${xs}" y="${(mid - h(b.out)).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, h(b.out)).toFixed(1)}">${tip}</rect>` : "") +
      (b.in > 0 ? `<rect class="in${loose ? " loose" : ""}" x="${xs}" y="${mid.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, h(b.in)).toFixed(1)}">${tip}</rect>` : "");
  }).join("");
  const mins = Math.round(span / 60);
  const svg = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">
    <line x1="${L}" x2="${W - R}" y1="${T}" y2="${T}" class="grid"/><line x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}" class="grid"/>
    <text x="${L - 6}" y="${T + 9}" class="axis" text-anchor="end">${rate(peak)}</text>
    <text x="${L - 6}" y="${mid + 4}" class="axis" text-anchor="end">0</text>
    <text x="${L - 6}" y="${H - B - 2}" class="axis" text-anchor="end">${rate(peak)}</text>
    <text x="${L}" y="${H - 4}" class="axis">${mins} min ago</text><text x="${W - R}" y="${H - 4}" class="axis" text-anchor="end">now</text>
    ${rects}<line x1="${L}" x2="${W - R}" y1="${mid}" y2="${mid}" class="zero"/></svg>`;
  setHtml("#paging-chart", svg);
}

// ------------------------------------------------------------------ the GPU tab
// One block per graphics adapter: its figures (memory, load, temperature, power, fan, clock), the last hour (main
// adapter only), what its memory holds (the largest apps, scaled into what is in use, since memory two processes
// share counts in both) and the apps using it.
const GPU_COLORS = ["#2a9d8f", "#4f8fd6", "#e07b39", "#b05cc9", "#b08a1a", "#d65c7a"];
const GPU_ROWS = 10;
const TEMP_COLOR = "#d0648a", POWER_COLOR = "#c98a2e", LOAD_COLOR = "#e07b39";
const pctText = (v) => `${Math.round(v || 0)}%`;
function gpuTiles(a, i) {
  return `<div class="stats gpu-stats">${a.tiles.map((t) => `<div class="stat" tabindex="0" data-tip="${esc(t.tip)}" data-key="g${i}:${esc(t.key)}">
    <div class="v">${t.text != null ? esc(t.text) : t.pct != null ? pctText(t.pct) : fmt(t.bytes)}</div><div class="k">${esc(t.label)}<span class="i" aria-hidden="true">i</span></div>
    ${t.hint ? `<div class="h">${esc(t.hint)}</div>` : ""}</div>`).join("")}</div>`;
}
function gpuBars(a, st) {
  if (a.unified) {
    const segs = [{ bytes: a.dedicated, color: GPU_COLORS[0], label: "Used by the GPU", short: "GPU" },
      { bytes: Math.max(0, st.ram - a.dedicated), color: null, label: "Rest of the RAM" }];
    return `<div class="small muted label-top first">GPU memory in the ${fmt(st.ram)} of RAM</div>${bar(segs, st.ram, true)}${legend(segs.slice(0, 1))}`;
  }
  const integrated = a.integrated || !a.dedicated_total;
  const used = integrated ? a.shared : a.dedicated;
  const total = integrated ? (a.shared_total || used) : a.dedicated_total;
  const key = integrated ? "shared" : "dedicated";
  const top = a.apps.filter((g) => g[key] > 0).slice(0, GPU_COLORS.length);
  const segs = top.map((g, j) => ({ bytes: g[key], real: g[key], color: GPU_COLORS[j], label: g.name, short: g.name }));
  const rest = a.apps.slice(top.length).reduce((x, g) => x + g[key], 0);
  if (rest > 0) segs.push({ bytes: rest, real: rest, color: GREY, label: "Other apps", short: "Other" });
  const sum = segs.reduce((x, s) => x + s.bytes, 0);
  if (sum > used && sum > 0) segs.forEach((s) => (s.bytes = (s.bytes * used) / sum));
  else if (used > sum) segs.push({ bytes: used - sum, real: used - sum, color: "#c3cad5", label: "Driver and Windows", short: "Driver" });
  const free = { bytes: Math.max(0, total - used), color: null, label: "Free" };
  let html = `<div class="small muted label-top first">${integrated ? `Shared GPU memory (in the RAM): ${fmt(used)} of ${fmt(total)}` : `What the card's memory holds: ${fmt(used)} of ${fmt(total)} in use`}</div>
    ${bar([...segs, free], total, true)}${legend(segs)}`;
  if (!integrated && a.shared_total) {
    const sh = [{ bytes: a.shared, color: "#7fb8b0", label: "Shared GPU memory in use" }, { bytes: Math.max(0, a.shared_total - a.shared), color: null, label: "" }];
    html += `<div class="small muted label-top">Borrowed from the RAM: ${fmt(a.shared)} of up to ${fmt(a.shared_total)}</div>${bar(sh, a.shared_total)}`;
  }
  return html;
}
function gpuTable(a, i) {
  if (a.unified) return `<p class="muted small gpu-note">macOS doesn't report GPU memory per app, nor the GPU's temperature or power without administrator rights. Apple GPUs work in the RAM, so the apps' GPU memory is counted in their memory on the Memory tab.</p>`;
  if (!a.apps.length) return `<p class="muted small gpu-note">No app is using this GPU.</p>`;
  const all = S.gpuAll.has(i);
  const rows = all ? a.apps : a.apps.slice(0, GPU_ROWS);
  const max = Math.max(...a.apps.map((g) => g.dedicated), 1);
  const color = (j) => (j < GPU_COLORS.length && a.apps[j].dedicated > 0 ? GPU_COLORS[j] : GREY);
  const body = rows.map((g, j) => {
    const id = `${i}:${g.name}`;
    const open = S.gpuOpen.has(id);
    const main = `<tr class="app gapp${open ? " open" : ""}" data-gapp="${esc(id)}">
      <td class="tog">${g.procs.length ? (open ? "▾" : "▸") : ""}</td>
      <td class="name"><span class="dot" style="background:${color(j)}"></span>${esc(g.name)}</td>
      <td class="right">${g.processes}</td>
      <td class="right nowrap strong">${fmt(g.dedicated)}</td>
      <td class="right nowrap">${fmt(g.shared)}</td>
      <td class="right nowrap">${pctText(g.load)}</td>
      <td class="splitcol"><div class="bar thin" style="width:${Math.max(2, (100 * g.dedicated) / max)}%"><span style="width:100%;background:${color(j)}"></span></div></td></tr>`;
    if (!open) return main;
    return main + g.procs.map((p) => `<tr class="proc"><td></td>
      <td class="name"><span class="pid">${p.pid}</span>${esc(p.name)}${procPath(p)}</td><td></td>
      <td class="right nowrap">${fmt(p.dedicated)}</td><td class="right nowrap">${fmt(p.shared)}</td>
      <td class="right nowrap">${pctText(p.load)}</td><td></td></tr>`).join("");
  }).join("");
  const more = a.apps.length > GPU_ROWS
    ? `<tr class="more"><td></td><td colspan="6"><button class="link" data-gpuall="${i}">${all ? "Show fewer" : `Show all ${a.apps.length} apps`}</button></td></tr>` : "";
  return `<div class="tablewrap"><table class="apps gpu-apps">
    <thead><tr><th class="tog"></th><th>App using the GPU</th><th class="right">Processes</th><th class="right">Dedicated</th><th class="right">Shared</th><th class="right">GPU load</th><th class="splitcol"></th></tr></thead>
    <tbody>${body}</tbody><tfoot>${more}</tfoot></table></div>
    <p class="muted small gpu-note"><b>Dedicated</b> is the app's memory on the graphics card and <b>Shared</b> what it keeps in the RAM for the GPU (Task Manager's GPU memory columns). Memory two programs share, such as a window's picture that Desktop Window Manager shows, counts in both, so the apps can add up to more than the card holds. <b>GPU load</b> is the app's busiest GPU engine.</p>`;
}
// The two charts of the main adapter: memory with load, and temperature with power.
function gpuCharts(a) {
  const s = a.sensors || {};
  const legendItem = (color, label, dash) => `<span class="item"><span class="sw${dash ? " dash" : ""}" style="${dash ? "" : `background:${color}`}"></span>${label}</span>`;
  const mem = `<div class="gpu-chartbox"><div class="small muted label-top first">Memory and load, the last hour <span id="gpu-read-mem" class="gpu-read"></span></div>
    <div id="gpu-chart-mem" class="paging-chart gpu-chart" data-chart="mem"></div>
    <div class="legend">${legendItem(GPU_COLORS[0], a.unified ? "GPU memory in use" : "Dedicated in use")}${legendItem(LOAD_COLOR, "GPU load (right axis)")}
    ${a.dedicated_total && !a.integrated ? legendItem(null, `On the card ${fmt(a.dedicated_total)}`, true) : ""}</div></div>`;
  if (s.temp == null && s.power_w == null && s.power_pct == null) return `<div class="gpu-charts one">${mem}</div>`;
  const heat = `<div class="gpu-chartbox"><div class="small muted label-top first">Temperature and power, the last hour <span id="gpu-read-heat" class="gpu-read"></span></div>
    <div id="gpu-chart-heat" class="paging-chart gpu-chart" data-chart="heat"></div>
    <div class="legend">${s.temp != null ? legendItem(TEMP_COLOR, "Temperature") : ""}${s.power_w != null || s.power_pct != null ? legendItem(POWER_COLOR, `Power draw (right axis${s.power_w != null ? "" : ", % of the limit"})`) : ""}
    ${s.temp != null ? legendItem(null, `Slows down at ${s.slowdown || "about 90"} °C`, true) : ""}</div></div>`;
  return `<div class="gpu-charts">${mem}${heat}</div>`;
}
function renderGpu(st) {
  const gpus = st.gpus || [];
  const chip = $("#gpu-pill");
  if (!gpus.length) { chip.classList.add("hidden"); return; }
  const main = gpus[0], s = main.sensors || {};
  chip.className = `pill link-pill ${main.level}`;
  const temp = s.temp != null ? ` · ${Math.round(s.temp)} °C` : "";
  chip.textContent = (main.unified ? `GPU ${pctText(main.load)}`
    : main.dedicated_total ? `GPU ${fmt(main.dedicated)} / ${fmt(main.dedicated_total)}` : `GPU ${fmt(main.dedicated)}`) + temp;
  chip.title = `${main.name}: ${main.state.title}. ${main.state.detail}${main.heat ? ` ${main.heat.detail}` : ""} Load ${pctText(main.load)}. Click to open the GPU tab.`;
  if (S.tab !== "gpu") return;
  $("#gpu-title").textContent = gpus.length > 1 ? `${gpus.length} GPUs` : main.name;
  $("#gpu-sub").textContent = gpus.length > 1 ? "" : main.unified ? "unified memory" : main.dedicated_total && !main.integrated ? `${fmt(main.dedicated_total)} of its own` : "";
  const pills = (a) => [a.state, a.heat].filter(Boolean).map((x) => `<span class="pill ${x.level}">${esc(x.title)}</span>`).join("");
  setHtml("#gpu-pills", gpus.length > 1 ? "" : pills(main));
  setHtml("#gpu-body", gpus.map((a, i) => `<div class="body gpu-block">
    ${gpus.length > 1 ? `<div class="gpu-name"><b>${esc(a.name)}</b> ${pills(a)}</div>` : ""}
    <p class="gpu-detail">${esc(a.state.detail)}${a.heat ? ` ${esc(a.heat.detail)}` : ""}</p>
    ${gpuTiles(a, i)}
    ${i === 0 ? gpuCharts(a) : ""}
    ${gpuBars(a, st)}
    ${gpuTable(a, i)}</div>`).join(""));
  renderGpuCharts(st);
  refreshTip();
}

// A chart of two figures over the last hour: one on the left axis (an area), one on the right axis (a line).
const gpuChartData = {};
function dualChart(id, pts, c) {
  const el = $(`#gpu-chart-${id}`);
  if (!el) return;
  gpuChartData[id] = { pts, c };
  if (pts.length < 2) { el.innerHTML = `<div class="empty">Collecting…</div>`; return; }
  const W = Math.max(300, el.clientWidth), H = 200, L = 52, R = 46, T = 8, B = 20;
  const t0 = pts[0].t, t1 = pts[pts.length - 1].t, span = Math.max(60, t1 - t0);
  const x = (t) => L + ((t - t0) / span) * (W - L - R);
  const yL = (v) => T + (1 - v / c.left.max) * (H - T - B);
  const yR = (v) => T + (1 - v / c.right.max) * (H - T - B);
  const has = (side) => pts.some((p) => p[c[side].key] != null);
  const line = (side, y) => pts.filter((p) => p[c[side].key] != null).map((p, k) => `${k ? "L" : "M"}${x(p.t).toFixed(1)},${y(p[c[side].key]).toFixed(1)}`).join("");
  let grid = "";
  for (const v of c.left.ticks) grid += `<line x1="${L}" x2="${W - R}" y1="${yL(v)}" y2="${yL(v)}" class="grid"/><text x="${L - 6}" y="${yL(v) + 4}" class="axis" text-anchor="end">${c.left.tick(v)}</text>`;
  if (has("right")) for (const v of c.right.ticks) grid += `<text x="${W - R + 6}" y="${yR(v) + 4}" class="axis">${c.right.tick(v)}</text>`;
  const leftPath = has("left") ? line("left", yL) : "";
  const leftShape = !leftPath ? "" : c.left.area
    ? `<path d="${leftPath}L${x(t1).toFixed(1)},${yL(0)}L${x(pts.find((p) => p[c.left.key] != null).t).toFixed(1)},${yL(0)}Z" fill="${c.left.color}" fill-opacity=".28" stroke="${c.left.color}" stroke-width="1.5"/>`
    : `<path d="${leftPath}" fill="none" stroke="${c.left.color}" stroke-width="2"/>`;
  const mins = Math.round(span / 60);
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">${grid}
    <text x="${L}" y="${H - 4}" class="axis">${mins} min ago</text><text x="${W - R}" y="${H - 4}" class="axis" text-anchor="end">now</text>
    ${leftShape}${has("right") ? `<path d="${line("right", yR)}" fill="none" stroke="${c.right.color}" stroke-width="1.5"/>` : ""}
    ${c.cap ? `<line x1="${L}" x2="${W - R}" y1="${yL(c.cap)}" y2="${yL(c.cap)}" class="capline"/>` : ""}
    <line x1="0" x2="0" y1="${T}" y2="${H - B}" class="cross hidden"/></svg>`;
  el.dataset.geom = JSON.stringify({ W, L, R, t0, span });
}
function ticks(max, steps) {
  const step = steps.find((s) => max / s <= 5) || steps[steps.length - 1];
  const out = [];
  for (let v = 0; v <= max + 1e-9; v += step) out.push(v);
  return out;
}
function renderGpuCharts(st) {
  const a = (st.gpus || [])[0];
  if (!a || S.tab !== "gpu") return;
  const s = a.sensors || {};
  const pts = (st.history || []).filter((p) => p.vram != null);
  const cap = a.dedicated_total && !a.integrated ? a.dedicated_total : 0;
  const memMax = Math.max(cap, ...pts.map((p) => p.vram * 1.25), 256 * MB);
  const percent = { max: 100, ticks: [0, 50, 100], tick: (v) => `${v}%` };
  dualChart("mem", pts, {
    left: { key: "vram", color: GPU_COLORS[0], area: true, max: memMax, ticks: ticks(memMax, [GB / 4, GB / 2, GB, 2 * GB, 4 * GB, 8 * GB, 16 * GB, 32 * GB]), tick: (v) => fmt(v).replace(" ", "\u00a0"), label: "in use", fmt },
    right: { ...percent, key: "gpu_load", color: LOAD_COLOR, label: "load", fmt: pctText },
    cap,
  });
  const watts = s.power_w != null;
  const tempMax = Math.max(100, s.shutdown || 0, ...pts.map((p) => p.gpu_temp || 0));
  const powerMax = watts ? Math.max(s.power_limit_w || 0, ...pts.map((p) => p.gpu_power || 0), 50) : 100;
  dualChart("heat", pts, {
    left: { key: "gpu_temp", color: TEMP_COLOR, max: tempMax, ticks: ticks(tempMax, [25, 50]), tick: (v) => `${v}\u00a0°C`, label: "temperature", fmt: (v) => `${Math.round(v)} °C` },
    right: watts ? { key: "gpu_power", color: POWER_COLOR, max: powerMax, ticks: ticks(powerMax, [50, 100, 200, 250, 500]), tick: (v) => `${v} W`, label: "power", fmt: (v) => `${Math.round(v)} W` }
      : { ...percent, key: "gpu_power_pct", color: POWER_COLOR, label: "power", fmt: pctText },
    cap: s.temp != null ? (s.slowdown || 90) : 0,
  });
}
function gpuHover(e) {
  const el = e.target.closest(".gpu-chart");
  const svg = el?.querySelector("svg");
  const d = el && gpuChartData[el.dataset.chart];
  if (!svg || !d || !d.pts.length) return;
  const g = JSON.parse(el.dataset.geom);
  const r = svg.getBoundingClientRect();
  const t = g.t0 + ((((e.clientX - r.left) / r.width) * g.W - g.L) / (g.W - g.L - g.R)) * g.span;
  const p = d.pts.reduce((best, q) => (Math.abs(q.t - t) < Math.abs(best.t - t) ? q : best), d.pts[0]);
  const cx = g.L + ((p.t - g.t0) / g.span) * (g.W - g.L - g.R);
  const cross = svg.querySelector(".cross");
  cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.classList.remove("hidden");
  const part = (side) => (p[d.c[side].key] != null ? `${d.c[side].label} <b>${d.c[side].fmt(p[d.c[side].key])}</b>` : "");
  $(`#gpu-read-${el.dataset.chart}`).innerHTML = `· ${new Date(p.t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}: ${[part("left"), part("right")].filter(Boolean).join(", ")}`;
}
function gpuLeave(e) {
  const el = e.target.closest(".gpu-chart");
  if (!el || e.relatedTarget?.closest?.(".gpu-chart") === el) return;
  el.querySelector(".cross")?.classList.add("hidden");
  const r = $(`#gpu-read-${el.dataset.chart}`);
  if (r) r.textContent = "";
}

// ------------------------------------------------------------------ tabs: Memory and GPU, in the address (#gpu)
function tabFromHash() { return location.hash === "#gpu" ? "gpu" : "memory"; }
function applyTab() {
  const st = S.state;
  const hasGpu = !!(st && st.ready && st.gpus && st.gpus.length);
  if (S.tab === "gpu" && st && st.ready && !hasGpu) S.tab = "memory";
  $("#tab-gpu-link").classList.toggle("hidden", !hasGpu);
  document.querySelectorAll("#tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === S.tab));
  $("#tab-memory").classList.toggle("hidden", S.tab !== "memory");
  $("#tab-gpu").classList.toggle("hidden", S.tab !== "gpu");
}

// ------------------------------------------------------------------ memory needed
function renderDemand(st) {
  const d = st.demand;
  const ratio = d.needed / d.ram;
  const pill = `<span class="pill ${ratio > 1.4 ? "critical" : ratio > 1 ? "warning" : "ok"}">${ratio.toFixed(1)}× the RAM</span>`;
  let html;
  if (st.platform === "windows") {
    const scale = Math.max(d.limit || 0, d.needed, d.ram) * 1.02;
    const segs = [
      { bytes: Math.min(d.needed, d.ram), color: "#7c5cd6", label: "Committed, fits in RAM", short: "Fits in RAM" },
      { bytes: Math.max(0, d.needed - d.ram), color: STRIPES, label: "Committed beyond the RAM", short: "Beyond the RAM" },
      { bytes: Math.max(0, (d.limit || 0) - d.needed), color: null, label: "Still free to commit", short: "Free to commit" },
    ];
    html = `<div class="head"><h2>Committed memory vs ${fmt(d.ram)} of RAM</h2><span class="spacer"></span>${pill}</div>
      <div class="body"><p class="lead">Programs have committed <b>${fmt(d.needed)}</b>: memory they asked Windows for and may use.
        Windows can hand out up to <b>${fmt(d.limit)}</b> (RAM + page file); at that limit programs can no longer get memory and fail.
        What doesn't fit in RAM is compressed (<b>${fmt(d.compressed_ram)}</b> of RAM holds the compressed data now), written to the page file
        (<b>${fmt(d.pagefile_used)}</b> used), or reserved and never touched.</p>
        <div class="bar-wrap">${bar(segs, scale, true)}
          <span class="mark" style="left:${(100 * d.ram) / scale}%"><b>${fmt(d.ram)} RAM</b></span>
          <span class="mark end" style="left:${(100 * d.limit) / scale}%"><b>limit ${fmt(d.limit)}</b></span></div>
        ${legend(segs)}</div>`;
  } else {
    const scale = Math.max(d.needed, d.ram);
    const need = [
      { bytes: d.in_ram, color: "#7c5cd6", label: "Programs, in RAM as is", short: "In RAM" },
      { bytes: d.wired, color: GREY, label: "macOS kernel (wired)", short: "Kernel" },
      { bytes: d.compressed_original, color: STRIPES, label: "Programs, compressed or swapped (original size)", short: "Compressed or swapped" },
    ];
    html = `<div class="head"><h2>Memory needed vs ${fmt(d.ram)} of RAM</h2><span class="spacer"></span>${pill}</div>
      <div class="body"><p class="lead">Everything running needs <b>${fmt(d.needed)}</b>, on a Mac with <b>${fmt(d.ram)}</b> of RAM.
        ${d.compressed_original ? `macOS fits it in by compressing <b>${fmt(d.compressed_original)}</b> into <b>${fmt(d.compressor_ram)}</b> of RAM, with <b>${fmt(st.swap.used)}</b> written to swap.` : ""}
        File cache is left out: macOS drops it as soon as memory is wanted.</p>
        <div class="bar-wrap" style="width:100%">${bar(need, scale, true)}<span class="mark" style="left:${(100 * d.ram) / scale}%"><b>${fmt(d.ram)} RAM</b></span></div>
        ${legend(need)}</div>`;
  }
  setHtml("#demand", html);
}

// ------------------------------------------------------------------ advice
function renderAdvice(st, ranked) {
  const key = st.sort;
  const big = ranked.slice(0, 3).map((a) => `<b>${esc(a.name)}</b> ${fmt(a[key])}`).join(", ");
  const swapWord = st.platform === "windows" ? "the page file" : "swap";
  const leftover = st.swap_leftover ? ` ${fmt(st.swap_leftover)} is left in ${swapWord} from earlier, but nothing is being written there now: it drains as apps use that memory again.` : "";
  const html = `<b>${esc(st.reason)}</b>${leftover} <span class="muted">Largest now:</span> ${big}.`;
  const el = $("#advice");
  el.className = `callout ${st.verdict}`;
  setHtml("#advice", html);
}

// ------------------------------------------------------------------ the apps table
function renderApps(st, ranked) {
  const cols = st.columns;
  const sort = sortState(st);
  const arrow = (k) => (sort.key === k ? (sort.dir < 0 ? " ▾" : " ▴") : "");
  const th = (k, label, cls = "right") => `<th class="${cls} sortable${sort.key === k ? " sorted" : ""}" data-sort="${k}" title="Sort by ${esc(label)}">${esc(label)}${arrow(k)}</th>`;
  setHtml("#apps-head", `<th class="tog"></th>${th("name", "App", "")}${th("processes", "Processes")}${th("in_ram", cols.in_ram)}${th("out", cols.out)}${th("mem", cols.mem)}<th class="splitcol">Split</th><th class="trendcol">Last hour</th>`);
  setHtml("#show", SHOW.map((n) => `<button data-show="${n}" class="${S.show === n ? "on" : ""}">${n === "all" ? `All ${st.apps.length}` : n}</button>`).join(""));

  const q = S.query.trim().toLowerCase();
  let rows = st.apps.map((a) => ({ a, m: matches(a, q) })).filter((r) => r.m.hit);
  const dir = sort.dir;
  rows.sort((x, y) => (sort.key === "name" ? x.a.name.localeCompare(y.a.name) * dir : (x.a[sort.key] - y.a[sort.key]) * dir));
  const shown = q || S.show === "all" ? rows : rows.slice(0, Number(S.show));
  const max = Math.max(...st.apps.map((a) => a.mem), 1);
  const unmeasured = (a) => !a.in_ram && !a.out;
  const cell = (a, k) => {
    if (unmeasured(a)) return `<span class="muted small" title="Not measured yet, or a system process that cannot be read">–</span>`;
    return `${a.estimated ? `<span class="muted" title="${fmt(a.estimated)} of this app is estimated from its measured processes">≈</span>` : ""}${fmt(a[k])}`;
  };
  const split = (a) => `<div class="bar thin" style="width:${Math.max(2, (100 * a.mem) / max)}%">${[
    { v: a.in_ram, c: "#7c5cd6" }, { v: a.out, c: STRIPES }, { v: a.unmeasured, c: "#c3cad5" }]
    .filter((s) => s.v > 0).map((s) => `<span style="width:${(100 * s.v) / a.mem}%;background:${s.c}"></span>`).join("")}</div>`;
  const hl = (text) => {
    const t = esc(text);
    if (!q) return t;
    const i = text.toLowerCase().indexOf(q);
    return i < 0 ? t : `${esc(text.slice(0, i))}<mark>${esc(text.slice(i, i + q.length))}</mark>${esc(text.slice(i + q.length))}`;
  };
  const body = shown.map(({ a, m }) => {
    const open = S.open.has(a.name) || m.viaProc;
    const main = `<tr class="app${open ? " open" : ""}" data-app="${esc(a.name)}">
      <td class="tog">${a.processes > 0 ? (open ? "▾" : "▸") : ""}</td>
      <td class="name"><span class="dot" style="background:${colorOf(a.name)}"></span>${hl(a.name)}</td>
      <td class="right">${a.processes}</td>
      <td class="right nowrap${sort.key === "in_ram" ? " strong" : ""}">${cell(a, "in_ram")}</td>
      <td class="right nowrap">${cell(a, "out")}</td>
      <td class="right nowrap${sort.key === "mem" ? " strong" : ""}">${fmt(a.mem)}</td>
      <td class="splitcol">${split(a)}</td>
      <td class="trendcol">${a.trend ? spark(a.trend, colorOf(a.name)) : ""}</td></tr>`;
    if (!open) return main;
    const procs = [...a.procs].sort((x, y) => (sort.key === "name" ? 0 : ((y[sort.key] ?? y.mem) - (x[sort.key] ?? x.mem))));
    const sub = procs.map((p) => `<tr class="proc"><td></td>
      <td class="name"><span class="pid">${p.pid}</span>${hl(p.name)}${procPath(p, hl)}</td><td></td>
      <td class="right nowrap">${p.in_ram == null ? `<span class="muted">–</span>` : fmt(p.in_ram)}</td>
      <td class="right nowrap">${p.out == null ? `<span class="muted">–</span>` : fmt(p.out)}</td>
      <td class="right nowrap">${fmt(p.mem)}</td><td colspan="2"></td></tr>`).join("");
    const more = a.processes > a.procs.length ? `<tr class="proc"><td></td><td colspan="7" class="muted small">and ${a.processes - a.procs.length} smaller processes</td></tr>` : "";
    return main + sub + more;
  }).join("");
  setHtml("#apps-body", body || `<tr><td colspan="8" class="empty">No app or process matches “${esc(S.query)}”.</td></tr>`);

  const t = st.total;
  const hidden = rows.length - shown.length;
  setHtml("#apps-foot", `${hidden > 0 ? `<tr class="more"><td></td><td colspan="7"><button class="link" data-show="all">Show ${hidden} more apps</button></td></tr>` : ""}
    <tr class="sum"><td></td><td><b>${esc(t.name)}</b></td><td class="right">${t.processes}</td>
    <td class="right nowrap"><b>${t.estimated ? "≈" : ""}${fmt(t.in_ram)}</b></td><td class="right nowrap"><b>${t.estimated ? "≈" : ""}${fmt(t.out)}</b></td>
    <td class="right nowrap"><b>${fmt(t.mem)}</b></td><td colspan="2" class="muted small">${t.unmeasured ? `${fmt(t.unmeasured)} not measured yet` : ""}</td></tr>`);

  setHtml("#apps-legend-2", `<div class="legend"><span class="item"><span class="sw" style="background:#7c5cd6"></span>${esc(cols.in_ram)}</span>
    <span class="item"><span class="sw" style="background:${STRIPES}"></span>${esc(cols.out)}</span>
    ${st.split ? `<span class="item"><span class="sw" style="background:#c3cad5"></span>Not measured yet</span>` : ""}</div>`);
  if (st.platform === "windows") {
    setHtml("#apps-note", `<b>In RAM</b> is each app's private working set (Task Manager's Memory column). <b>Committed</b> is its private bytes: what it asked Windows for, in RAM or not. The difference is compressed, in the page file, or reserved and never used. Helpers are counted with their app (WebView2 windows with the app that opened them). Click an app to see its processes. Memory shared between programs (program files, GPU) is not in any app; the RAM panel shows it as “Shared & other”.`);
  } else {
    const sp = st.split;
    setHtml("#apps-note", `<b>Footprint</b> is Activity Monitor's Memory column, helpers counted with their app. Its split into in RAM and compressed or swapped is measured with <code>vmmap</code> every ${Math.round(sp.every / 60)} minutes for each process over 80 MB; a process keeps its last measured share, and ≈ marks apps whose smaller processes take the share of their measured ones. Root processes such as WindowServer cannot be measured. Click an app to see its processes.`);
  }
  const info = $("#split-info");
  const btn = $("#measure");
  btn.classList.toggle("hidden", !st.split);
  info.textContent = st.split ? (st.split.updated ? `split measured ${ago(st.split.updated)}` : "measuring the split…") : "";
}

// ------------------------------------------------------------------ wiring
function render() {
  const st = S.state;
  if (!st) return;
  if (!st.ready) {
    renderVersion(st.version);
    $("#machine").textContent = `${st.os} · ${fmt(st.ram)} RAM`;
    $("#verdict").textContent = "Reading…";
    return;
  }
  const ranked = rankedApps(st);
  applyTab();
  renderHeader(st);
  renderAdvice(st, ranked);
  renderRam(st, ranked);
  renderChart(st);
  renderPaging(st);
  renderGpu(st);
  renderDemand(st);
  renderApps(st, ranked);
  const err = $("#error");
  err.classList.toggle("hidden", !st.error);
  err.textContent = st.error ? `Reading the memory failed: ${st.error}` : "";
}
async function poll() {
  try {
    S.state = await api("/api/state");
    render();
  } catch (e) {
    const err = $("#error");
    err.classList.remove("hidden");
    err.textContent = `RAM Health does not answer (${e.message}). Start it again with the ram_health script.`;
  }
}

document.addEventListener("click", (e) => {
  const c = e.target.closest("[data-copy]");
  if (c) {
    navigator.clipboard?.writeText(c.dataset.copy).then(() => toast("Path copied"), () => toast("Could not copy the path"));
    return;
  }
  const t = e.target.closest("button, th[data-sort], tr.app");
  if (!t) return;
  const d = t.dataset;
  if (d.show) {
    S.show = d.show;
    store(KEYS.show, S.show);
    return render();
  }
  if (d.sort) {
    const st = S.state;
    const cur = sortState(st);
    S.sort = cur.key === d.sort ? { key: d.sort, dir: -cur.dir } : { key: d.sort, dir: d.sort === "name" ? 1 : -1 };
    store(KEYS.sort, S.sort);
    return render();
  }
  if (d.gapp !== undefined) {
    S.gpuOpen.has(d.gapp) ? S.gpuOpen.delete(d.gapp) : S.gpuOpen.add(d.gapp);
    return render();
  }
  if (d.gpuall !== undefined) {
    const i = Number(d.gpuall);
    S.gpuAll.has(i) ? S.gpuAll.delete(i) : S.gpuAll.add(i);
    return render();
  }
  if (d.app !== undefined) {
    S.open.has(d.app) ? S.open.delete(d.app) : S.open.add(d.app);
    return render();
  }
  if (t.id === "reload-page") return location.reload();
  if (t.id === "restart-server") return restartServer(t);
  if (t.id === "measure") {
    t.disabled = true;
    return api("/api/measure", {}).then(() => toast("Measuring now; it takes about 20 seconds."))
      .catch((err) => toast(err.message)).finally(() => setTimeout(() => (t.disabled = false), 20000));
  }
});
$("#search").addEventListener("input", (e) => { S.query = e.target.value; render(); });
document.addEventListener("keydown", (e) => {
  if (e.key === "/" && document.activeElement !== $("#search")) { e.preventDefault(); $("#search").focus(); }
  if (e.key === "Escape") hideTip();
  if (e.key === "Escape" && document.activeElement === $("#search")) { $("#search").value = ""; S.query = ""; render(); }
});
$("#chart").addEventListener("mousemove", chartHover);
$("#chart").addEventListener("mouseleave", chartLeave);
$("#gpu-body").addEventListener("mousemove", (e) => { if (e.target.closest(".gpu-chart")) gpuHover(e); });
$("#gpu-body").addEventListener("mouseout", gpuLeave);
$("#gpu-pill").addEventListener("click", () => { location.hash = "#gpu"; });
window.addEventListener("hashchange", () => { S.tab = tabFromHash(); hideTip(); render(); window.scrollTo(0, 0); });
window.addEventListener("resize", () => { if (S.state && S.state.ready) { renderChart(S.state); if (S.state.paging) renderPagingChart(S.state); renderGpuCharts(S.state); } });

(function init() {
  S.tab = tabFromHash();
  const show = load(KEYS.show);
  if (SHOW.includes(show)) S.show = show;
  const sort = load(KEYS.sort);
  if (sort && typeof sort.key === "string" && (sort.dir === 1 || sort.dir === -1)) S.sort = sort;
  poll();
  setInterval(poll, POLL_MS);
})();
