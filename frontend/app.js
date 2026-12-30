"use strict";
/* CAN Listener web UI.
 * Rows arrive over a WebSocket already merged in time order by the server:
 *   [seq, ts, port, id, flags, dataHex]
 */

const FLAG = { EXT: 1, FD: 2, BRS: 4, ESI: 8, RTR: 16, ERR: 32 };
const BITRATES = [10000, 20000, 50000, 83300, 100000, 125000, 250000, 500000, 750000, 1000000];
const DATA_BITRATES = [1000000, 2000000, 4000000, 5000000, 8000000];
const PORT_COLORS = ["#2563eb", "#d97706", "#059669", "#9333ea", "#db2777", "#0891b2", "#65a30d", "#dc2626"];
const MAX_VIEW_ROWS = 1_000_000;   // rows kept in the browser (server keeps everything for export)
const LS_KEY = "can_listener.config.v1";
const LS_SERVER = "can_listener.server.v1";

/* ---------------------------------------------------------------- backend connection
 * The page may be served by the backend itself (default: same origin), or be
 * opened from somewhere else and pointed at a backend with ?server=...&token=...
 * or the "後端" dialog.  The CAN hardware is attached to the backend machine.
 */
const backend = (() => {
  const q = new URLSearchParams(location.search);
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(LS_SERVER)) || {}; } catch {}
  let url = q.get("server") ?? saved.url ?? "";
  let token = q.get("token") ?? saved.token ?? "";
  const sameOriginOk = location.protocol === "http:" || location.protocol === "https:";
  const base = () => (url || (sameOriginOk ? location.origin : "http://127.0.0.1:8765")).replace(/\/+$/, "");
  return {
    get url() { return url; }, get token() { return token; },
    base,
    set(u, t) { url = u.trim(); token = t.trim(); localStorage.setItem(LS_SERVER, JSON.stringify({ url, token })); },
    http(path) { return base() + path; },
    ws(path) {
      const u = new URL(base() + path);
      u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
      if (token) u.searchParams.set("token", token);
      return u.toString();
    },
    headers(extra = {}) { return token ? { ...extra, Authorization: "Bearer " + token } : extra; },
    label() { return url ? new URL(base()).host : (sameOriginOk ? location.host : "127.0.0.1:8765"); },
  };
})();

const $ = (id) => document.getElementById(id);
const state = {
  interfaces: {},
  rows: [],            // all received rows (wire format)
  view: [],            // indices into rows that pass the filters
  firstTs: null,
  running: false,
  status: null,
  filter: { ports: null, ids: null, errOnly: false },
  pendingRender: false,
  rowsBase: 0,         // number of rows dropped from the front of `rows`
};

/* ---------------------------------------------------------------- config */
function defaultConfig() {
  return {
    channels: [{ port: 1, name: "CAN1", interface: "slcan", channel: "", bitrate: 500000,
                 fd: false, data_bitrate: 2000000, listen_only: true }],
    options: { ts_source: "aligned", reorder_ms: 300, max_records: 3000000, autosave: true },
  };
}
function loadConfig() {
  try { return JSON.parse(localStorage.getItem(LS_KEY)) || defaultConfig(); }
  catch { return defaultConfig(); }
}
function saveConfig() { localStorage.setItem(LS_KEY, JSON.stringify(readConfig())); }

function portColor(p) { return PORT_COLORS[(p - 1 + PORT_COLORS.length * 10) % PORT_COLORS.length]; }

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k in e && typeof v !== "string") e[k] = v;
    else e.setAttribute(k, v);
  }
  for (const c of children) e.append(c);
  return e;
}
function options(sel, list, value, fmt = (x) => x) {
  sel.innerHTML = "";
  for (const v of list) sel.append(el("option", { value: String(v) }, fmt(v)));
  sel.value = String(value);
}
const fmtRate = (r) => (r >= 1e6 ? r / 1e6 + "M" : r / 1e3 + "k");

function addPortRow(c) {
  const tr = el("tr");
  const port = el("input", { type: "number", min: "1", max: "99", class: "port", value: String(c.port) });
  const name = el("input", { class: "name", value: c.name || `CAN${c.port}` });
  const iface = el("select", { class: "iface" });
  options(iface, Object.keys(state.interfaces), c.interface, (k) => state.interfaces[k]);
  const chan = el("input", { class: "chan", list: "chanList", value: c.channel || "" });
  const br = el("select", { class: "br" });
  options(br, BITRATES, c.bitrate, fmtRate);
  const fd = el("input", { type: "checkbox", class: "fd" }); fd.checked = !!c.fd;
  const dbr = el("select", { class: "dbr" });
  options(dbr, DATA_BITRATES, c.data_bitrate || 2000000, fmtRate);
  const lo = el("input", { type: "checkbox", class: "lo" }); lo.checked = c.listen_only !== false;
  const del = el("button", { class: "icon", title: "移除" }, "✕");
  const dot = el("span", { class: "port-dot" });
  const st = el("td", { class: "st" });

  const sync = () => {
    dot.style.background = portColor(+port.value || 1);
    dbr.disabled = !fd.checked;
    const i = iface.value;
    chan.placeholder = { slcan: "COM3 / /dev/ttyACM0", pcan: "PCAN_USBBUS1", gs_usb: "0 (裝置索引)",
                         socketcan: "can0", demo: "bus" }[i] || "";
    br.disabled = i === "socketcan" || i === "demo";
    lo.disabled = i === "gs_usb" || i === "socketcan" || i === "demo";
  };
  for (const x of [port, name, iface, chan, br, fd, dbr, lo]) x.addEventListener("change", () => { sync(); saveConfig(); });
  del.addEventListener("click", () => { tr.remove(); saveConfig(); });
  sync();
  tr._sync = sync;

  tr.append(el("td", {}, dot, port), el("td", {}, name), el("td", {}, iface), el("td", {}, chan),
            el("td", {}, br), el("td", {}, fd), el("td", {}, dbr), el("td", {}, lo), st, el("td", {}, del));
  tr.dataset.port = c.port;
  $("cfgRows").append(tr);
}

function readConfig() {
  const channels = [...$("cfgRows").children].map((tr) => {
    const q = (s) => tr.querySelector(s);
    const port = +q(".port").value;
    tr.dataset.port = port;
    return {
      port, name: q(".name").value.trim() || `CAN${port}`, interface: q(".iface").value,
      channel: q(".chan").value.trim(), bitrate: +q(".br").value, fd: q(".fd").checked,
      data_bitrate: +q(".dbr").value, listen_only: q(".lo").checked,
    };
  });
  return {
    channels,
    options: {
      ts_source: $("optTsSource").value, reorder_ms: +$("optReorder").value,
      max_records: +$("optMax").value, autosave: $("optAutosave").checked,
    },
  };
}

function applyConfig(cfg) {
  $("cfgRows").innerHTML = "";
  cfg.channels.forEach(addPortRow);
  const o = cfg.options || {};
  $("optTsSource").value = o.ts_source || "aligned";
  $("optReorder").value = o.reorder_ms ?? 300;
  $("optMax").value = o.max_records ?? 3000000;
  $("optAutosave").checked = o.autosave !== false;
  buildPortFilters(cfg.channels);
}

/* ---------------------------------------------------------------- API */
async function api(path, body) {
  const r = await fetch(backend.http(path), body === undefined ? { headers: backend.headers() } : {
    method: "POST", headers: backend.headers({ "Content-Type": "application/json" }), body: JSON.stringify(body),
  });
  const j = await r.json();
  if (!r.ok || j.ok === false) throw new Error(j.error || r.statusText);
  return j;
}

async function start() {
  const cfg = readConfig();
  saveConfig();
  $("btnStart").disabled = true;
  try {
    const j = await api("/api/start", cfg);
    resetRows();
    buildPortFilters(cfg.channels);
    applyStatus(j.status);
  } catch (e) {
    alert("無法開始擷取：" + e.message);
    $("btnStart").disabled = false;
  }
}
async function stop() {
  $("btnStop").disabled = true;
  try { applyStatus((await api("/api/stop", {})).status); } catch (e) { alert(e.message); }
}
async function clearAll() {
  await api("/api/clear", {});
  resetRows();
}
async function scan() {
  $("scanResult").textContent = "掃描中…";
  try {
    const list = await api("/api/devices");
    const dl = $("chanList"); dl.innerHTML = "";
    for (const d of list) dl.append(el("option", { value: d.channel }, `${d.interface}: ${d.description}`));
    const likely = list.filter((d) => d.likely);
    $("scanResult").textContent = list.length
      ? `找到 ${list.length} 個（` + list.map((d) => `${d.interface}:${d.channel}${d.likely ? "★" : ""}`).join(", ") + "）"
      : "沒有找到裝置";
    if (likely.length) $("scanResult").title = "★ = 可能是 CANable / PCAN";
  } catch (e) { $("scanResult").textContent = "掃描失敗：" + e.message; }
}

/* ---------------------------------------------------------------- status */
function applyStatus(s) {
  state.status = s;
  state.running = s.running;
  $("btnStart").disabled = s.running;
  $("btnStop").disabled = !s.running;
  for (const x of $("cfgRows").querySelectorAll("input,select,button")) x.disabled = s.running;
  $("btnAddPort").disabled = s.running;
  if (!s.running) for (const tr of $("cfgRows").children) {
    tr._sync?.();   // re-apply per-interface enable rules
  }
  const rs = $("runState");
  rs.textContent = s.running ? "擷取中" : "停止";
  rs.className = "pill " + (s.running ? "running" : "idle");
  let tot = `已收 ${s.records.toLocaleString()} 筆`;
  if (s.late_frames) tot += ` · 延遲到達 ${s.late_frames}`;
  if (s.dropped) tot += ` · 超出上限丟棄 ${s.dropped}`;
  $("totals").textContent = tot;
  $("logPath").textContent = s.log_path ? `存檔：${s.log_path}` : "";

  const byPort = new Map((s.channels || []).map((c) => [c.port, c]));
  for (const tr of $("cfgRows").children) {
    const c = byPort.get(+tr.dataset.port);
    const td = tr.querySelector(".st");
    if (!c) { td.textContent = ""; continue; }
    td.innerHTML = "";
    td.append(el("span", { class: "pill " + c.state }, c.state),
              ` ${c.frames.toLocaleString()} 筆 · ${c.fps.toFixed(0)} fps · ERR ${c.error_frames}`);
    if (c.error) { td.append(el("div", { class: "err", title: c.error }, c.error)); }
  }
}

/* ---------------------------------------------------------------- rows / filter */
function resetRows() {
  state.rows = []; state.view = []; state.firstTs = null; state.rowsBase = 0;
  scheduleRender(true);
}

function buildPortFilters(channels) {
  const box = $("portFilters"); box.innerHTML = "";
  for (const c of channels) {
    const cb = el("input", { type: "checkbox", value: String(c.port) }); cb.checked = true;
    cb.addEventListener("change", updateFilter);
    const dot = el("span", { class: "port-dot" }); dot.style.background = portColor(c.port);
    box.append(el("label", {}, cb, dot, `${c.port} ${c.name}`));
  }
}

function updateFilter() {
  const cbs = [...$("portFilters").querySelectorAll("input")];
  const sel = cbs.filter((c) => c.checked).map((c) => +c.value);
  state.filter.ports = sel.length === cbs.length ? null : new Set(sel);
  const ids = $("idFilter").value.split(/[\s,;]+/).filter(Boolean).map((x) => parseInt(x, 16)).filter((x) => !isNaN(x));
  state.filter.ids = ids.length ? new Set(ids) : null;
  state.filter.errOnly = $("errOnly").checked;
  rebuildView();
}

function passes(r) {
  const f = state.filter;
  if (f.ports && !f.ports.has(r[2])) return false;
  if (f.ids && !f.ids.has(r[3])) return false;
  if (f.errOnly && !(r[4] & FLAG.ERR)) return false;
  return true;
}
function rebuildView() {
  const v = [];
  const rows = state.rows;
  for (let i = 0; i < rows.length; i++) if (passes(rows[i])) v.push(i);
  state.view = v;
  scheduleRender(true);
}

function addRows(rows) {
  if (!rows.length) return;
  const all = state.rows;
  if (state.firstTs === null) state.firstTs = rows[0][1];
  let outOfOrder = false;
  for (const r of rows) {
    if (all.length && r[1] < all[all.length - 1][1]) outOfOrder = true;
    all.push(r);
  }
  if (all.length > MAX_VIEW_ROWS) {
    const drop = all.length - MAX_VIEW_ROWS;
    all.splice(0, drop);
    state.rowsBase += drop;
    outOfOrder = true; // indices shifted, rebuild
  }
  if (outOfOrder) {
    // a frame that arrived after the re-order window: put it in place
    all.sort((a, b) => a[1] - b[1] || a[0] - b[0]);
    rebuildView();
    return;
  }
  const start = all.length - rows.length;
  for (let i = start; i < all.length; i++) if (passes(all[i])) state.view.push(i);
  scheduleRender(false);
}

/* ---------------------------------------------------------------- render */
const ROW_H = 22;
function pad(n, w = 2) { return String(n).padStart(w, "0"); }
function fmtTime(ts, prevTs) {
  switch ($("timeFmt").value) {
    case "unix": return ts.toFixed(6);
    case "rel": return (ts - (state.firstTs ?? ts)).toFixed(6);
    case "delta": return prevTs === null ? "0.000" : ((ts - prevTs) * 1000).toFixed(3);
    default: {
      const d = new Date(Math.floor(ts * 1000));
      const us = Math.round((ts - Math.floor(ts)) * 1e6) % 1e6;
      return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
             `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(us, 6)}`;
    }
  }
}
function fmtId(id, flags) { return id.toString(16).toUpperCase().padStart(flags & FLAG.EXT ? 8 : 3, "0"); }
function fmtType(f) {
  if (f & FLAG.ERR) return "ERR";
  if (f & FLAG.RTR) return "RTR";
  if (f & FLAG.FD) return f & FLAG.BRS ? "FD+B" : "FD";
  return "CAN";
}
function fmtData(hex) { return hex.replace(/(..)(?!$)/g, "$1 ").toUpperCase(); }
const portNames = () => new Map((state.status?.channels || []).map((c) => [c.port, c.name]));

function scheduleRender(force) {
  if ($("pauseView").checked && !force) return;
  if (state.pendingRender) return;
  state.pendingRender = true;
  requestAnimationFrame(render);
}
function render() {
  state.pendingRender = false;
  const vp = $("viewport");
  const n = state.view.length;
  $("spacer").style.height = n * ROW_H + "px";
  if ($("autoScroll").checked && !$("pauseView").checked) vp.scrollTop = vp.scrollHeight;
  const first = Math.max(0, Math.floor(vp.scrollTop / ROW_H) - 5);
  const last = Math.min(n, first + Math.ceil(vp.clientHeight / ROW_H) + 10);
  const box = $("rows");
  box.style.top = first * ROW_H + "px";
  const names = portNames();
  const parts = [];
  for (let k = first; k < last; k++) {
    const r = state.rows[state.view[k]];
    const prev = k > 0 ? state.rows[state.view[k - 1]][1] : null;
    const [seq, ts, port, id, flags, data] = r;
    const cls = flags & FLAG.ERR ? "row err" : "row";
    parts.push(
      `<div class="${cls}"><span class="c-no">${seq}</span><span class="c-time">${fmtTime(ts, prev)}</span>` +
      `<span class="c-port" style="color:${portColor(port)}">${port} ${names.get(port) ?? ""}</span>` +
      `<span class="c-id">${fmtId(id, flags)}</span><span class="c-type">${fmtType(flags)}</span>` +
      `<span class="c-dlc">${data.length / 2}</span><span class="c-data">${fmtData(data)}</span></div>`);
  }
  box.innerHTML = parts.join("");
  $("viewCount").textContent = `顯示 ${n.toLocaleString()} / ${state.rows.length.toLocaleString()} 筆`;
}

/* ---------------------------------------------------------------- websocket */
let socket = null;
function connect() {
  $("serverLabel").textContent = backend.label();
  const ws = new WebSocket(backend.ws("/ws"));
  socket = ws;
  ws.onopen = () => { $("conn").textContent = "已連線"; $("conn").className = "pill on"; };
  ws.onclose = () => {
    if (socket !== ws) return;            // replaced by a new connection
    $("conn").textContent = "未連線"; $("conn").className = "pill off";
    setTimeout(() => { if (socket === ws) connect(); }, 1500);
  };
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.type === "frames") {
      if (m.initial) resetRows();
      addRows(m.rows);
    } else if (m.type === "status") {
      applyStatus(m.status);
      if (m.status.channels?.length && !$("portFilters").children.length) buildPortFilters(m.status.channels);
    } else if (m.type === "reset") {
      resetRows();
    }
  };
}

/* ---------------------------------------------------------------- export */
function exportCsv() {
  const dlg = $("exportDlg");
  dlg.returnValue = "";
  dlg.showModal();
  dlg.onclose = () => {
    if (dlg.returnValue !== "ok") return;
    const time = dlg.querySelector("input[name=exTime]:checked").value;
    const p = new URLSearchParams({ time });
    if ($("exFilter").checked) {
      if (state.filter.ports) p.set("ports", [...state.filter.ports].join(","));
      if (state.filter.ids) p.set("ids", [...state.filter.ids].map((x) => x.toString(16)).join(","));
    }
    if (backend.token) p.set("token", backend.token);
    location.href = backend.http("/api/export.csv?" + p.toString());
  };
}

/* ---------------------------------------------------------------- server dialog */
async function probe(url, token) {
  const base = (url.trim() || backend.base()).replace(/\/+$/, "");
  const info = await (await fetch(base + "/api/info")).json();
  const r = await fetch(base + "/api/status", { headers: token ? { Authorization: "Bearer " + token } : {} });
  if (r.status === 401) throw new Error(`已連到 ${info.hostname}，但權杖不正確`);
  if (!r.ok) throw new Error(r.statusText);
  return info;
}
function serverDialog(message) {
  const dlg = $("serverDlg");
  $("srvUrl").value = backend.url;
  $("srvToken").value = backend.token;
  $("srvInfo").textContent = message || "";
  dlg.returnValue = "";
  dlg.showModal();
  $("srvTest").onclick = async () => {
    $("srvInfo").textContent = "測試中…";
    try {
      const i = await probe($("srvUrl").value, $("srvToken").value);
      $("srvInfo").textContent = `OK：${i.hostname}（${i.platform}）v${i.version}`;
    } catch (e) { $("srvInfo").textContent = "失敗：" + e.message; }
  };
  dlg.onclose = async () => {
    if (dlg.returnValue !== "ok") return;
    backend.set($("srvUrl").value, $("srvToken").value);
    const old = socket; socket = null; old?.close();
    resetRows();
    await init(true);
  };
}

/* ---------------------------------------------------------------- init */
let wired = false;
async function init(reconnect = false) {
  $("serverLabel").textContent = backend.label();
  $("btnServer").onclick = () => serverDialog();
  try {
    state.interfaces = await api("/api/interfaces");
  } catch (e) {
    $("conn").textContent = "未連線"; $("conn").className = "pill off";
    serverDialog(`無法連到後端 ${backend.label()}：${e.message}`);
    return;
  }
  applyConfig(loadConfig());
  connect();
  scan();
  if (wired) return;
  wired = true;
  $("btnAddPort").onclick = () => {
    const used = readConfig().channels.map((c) => c.port);
    const port = used.length ? Math.max(...used) + 1 : 1;
    addPortRow({ port, name: `CAN${port}`, interface: "slcan", bitrate: 500000, data_bitrate: 2000000, listen_only: true });
    saveConfig();
  };
  $("btnScan").onclick = scan;
  $("btnStart").onclick = start;
  $("btnStop").onclick = stop;
  $("btnClear").onclick = clearAll;
  $("btnExport").onclick = exportCsv;
  $("btnToggleConfig").onclick = () => {
    const c = $("config").classList.toggle("collapsed");
    $("btnToggleConfig").textContent = c ? "展開 ▼" : "收合 ▲";
  };
  for (const id of ["optTsSource", "optReorder", "optMax", "optAutosave"]) $(id).addEventListener("change", saveConfig);
  $("idFilter").addEventListener("input", updateFilter);
  $("errOnly").addEventListener("change", updateFilter);
  $("timeFmt").addEventListener("change", () => scheduleRender(true));
  $("pauseView").addEventListener("change", () => scheduleRender(true));
  const vp = $("viewport");
  vp.addEventListener("scroll", () => {
    const atBottom = vp.scrollTop + vp.clientHeight >= vp.scrollHeight - ROW_H * 2;
    if (!atBottom && $("autoScroll").checked && state.running) $("autoScroll").checked = false;
    scheduleRender(true);
  });
  $("autoScroll").addEventListener("change", () => scheduleRender(true));
  window.addEventListener("resize", () => scheduleRender(true));
}
init();
