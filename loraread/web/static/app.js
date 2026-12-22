/* LoRaRead web UI. Vanilla JS, no build step. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const enc = new TextEncoder();

const S = {
  status: null, mode: null, nodes: new Map(), conv: "all", convs: [], feed: [], unread: 0,
  activeTab: "dashboard", sortKey: "last_seen", sortDir: -1, nodeFilter: "all",
  settings: null, cy: null, map: null, mapLayers: null, graphLayout: "cose", cfg: null,
  // which network the tabs show (the flip switch); every API call says so in X-LoRaRead-Net
  net: localStorage.getItem("loraread.net") || null, otherNew: {}, netSeq: 0, overview: null,
};

// ---------------------------------------------------------------- helpers
async function api(path, opts = {}) {
  const o = { headers: {}, ...opts };
  if (S.net) o.headers["X-LoRaRead-Net"] = S.net;
  if (o.body && typeof o.body !== "string") { o.body = JSON.stringify(o.body); o.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path.replace(/^\//, ""), o); // relative: works at / and under a proxy path
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.error) || data.detail || r.statusText);
  return data;
}
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : "");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), err ? 6000 : 3000);
}
function ago(ts) {
  if (!ts) return "never";
  const s = Date.now() / 1000 - ts;
  if (s < 0) return "now";
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${(s / 3600).toFixed(1)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const fmtDate = (ts) => new Date(ts * 1000).toLocaleDateString([], { weekday: "short", year: "numeric", month: "short", day: "numeric" });
const num = (v, d = 1, unit = "") => (v === null || v === undefined || v === "") ? "–" : `${(+v).toFixed(d)}${unit}`;
const fmtDist = (km) => km == null ? "–" : km < 1 ? `${Math.round(km * 1000)} m` : `${km.toFixed(km < 10 ? 2 : 1)} km`;
function nodeName(id) {
  if (!id) return "?";
  if (id === "^all") return "Broadcast";
  const n = S.nodes.get(id);
  return (n && (n.long_name || n.short_name)) || id;
}
function shortName(id) { const n = S.nodes.get(id); return (n && n.short_name) || (id || "?").slice(-4); }
function freshness(n) {
  const a = n.last_seen ? Date.now() / 1000 - n.last_seen : Infinity;
  return a < 3600 ? "on" : a < 6 * 3600 ? "mid" : "off";
}
const isManual = () => !!(S.mode && S.mode.manual);

// ---------------------------------------------------------------- websocket
let ws, wsRetry = 1000;
function connectWS() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${location.pathname.replace(/[^/]*$/, "")}ws`);
  ws.onopen = () => { wsRetry = 1000; };
  ws.onclose = () => {
    if (S.stopping) {  // wait for LoRaRead to come back (relaunch / autostart), then reload
      const poll = setInterval(async () => { try { await api("/api/status"); clearInterval(poll); location.reload(); } catch {} }, 4000);
      return;
    }
    setPill("web: reconnecting…", "bad"); setTimeout(connectWS, wsRetry); wsRetry = Math.min(wsRetry * 2, 15000);
  };
  ws.onopen = () => { wsRetry = 1000; $("#stopped").classList.add("hidden"); };
  ws.onmessage = (ev) => handleEvent(JSON.parse(ev.data));
}
// an event from either network: keep the switch lamps and the Dashboard's columns and feed current
function noteNetEvent(e) {
  const n = S.status && S.status.networks && S.status.networks[e.net];
  if (n && e.type === "radio") n.radio = e.data;
  if (n && e.type === "mode") n.mode = e.data;
  if (e.type === "radio" || e.type === "mode") renderSwitch();
  if (e.net !== S.net && e.type === "message" && e.data.direction === "in") {
    S.otherNew[e.net] = true; renderSwitch();
    if (e.data.is_dm) toast(`${NET_NAMES[e.net]} DM from ${e.data.sender_name || e.data.from_name || e.data.from_id}: ${e.data.text}`);
  }
  if (["radio", "mode", "message", "message_status", "reply_status", "probe", "gap", "node"].includes(e.type)) scheduleOverview();
}
async function applyHello(d) {
  // the socket's hello describes the default network; the switch may be showing the other one
  if (S.net && d.network !== S.net && d.networks && d.networks[S.net]) {
    try { return applyStatus(await api("/api/status")); } catch {}
  }
  applyStatus(d);
}
function wsSend(obj) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); }

function handleEvent(e) {
  const d = e.data;
  if (e.net) {
    noteNetEvent(e);                          // lamps and the Dashboard columns follow both networks
    if (S.net && e.net !== S.net) return;     // everything else is about the network the switch shows
  }
  switch (e.type) {
    case "hello": applyHello(d); break;
    case "unreadable_dm": toast(`${d.name || "Someone"} sent you a DM the radio can't read. Add them on the Nodes tab.`, true); break;
    case "radio": {
      const was = S.status && S.status.radio && S.status.radio.state;
      if (S.status) { S.status.radio = d; renderRadio(); }
      if (S.activeTab === "flash") loadFlashTab();
      if (d.state === "connected" && was !== "connected") { refreshNodes(); S.cfg = null; if (S.activeTab === "radio") showTab("radio"); }
      break;
    }
    case "mode": S.mode = d; renderMode(); break;
    case "message": onMessage(d); break;
    case "message_status": updateBubbleStatus(d.id, d.status); break;
    case "reply_status": updateReplyStatus(d.id, d.reply_status); break;
    case "gap": toast(`Coverage gap: ${Math.round((d.end - d.start) / 60)} min (${d.reason}). DMs sent then were not logged.`, true); renderStats(); break;
    case "packet": addFeed(d); break;
    case "node": if (d && d.node_id) { S.nodes.set(d.node_id, { ...(S.nodes.get(d.node_id) || {}), ...d }); scheduleNodesRender(); } break;
    case "position": case "telemetry": case "nodes_synced": scheduleNodeRefresh(); break;
    case "links": if (S.activeTab === "graph") scheduleGraph(); break;
    case "traceroute": onTraceroute(d); break;
    case "discover": renderDiscover(d); break;
    case "probe": onProbe(d); break;
    case "settings": S.settings = d; renderFilterTag(d.reply_filter); break;
    case "llm_call": onLlmCall(d); break;
    case "llm_error": toast(`LLM reply failed, so a canned phrase was sent instead: ${d.error}`, true); break;
    case "shutdown": S.stopping = true; $("#stopped").classList.remove("hidden"); break;
  }
}

// ---------------------------------------------------------------- status / mode
function setPill(text, cls) { const p = $("#radioPill"); p.textContent = text; p.className = "pill " + (cls || ""); }
// ---- Ctrl+F5 reminder: the page knows the UI version it was loaded with; the server reports the current one
const PAGE_UI = (document.querySelector('meta[name="ui-version"]') || {}).content || "";
function checkUiVersion(st) {
  const stale = !!(st && st.ui_version && PAGE_UI && !PAGE_UI.startsWith("__") && st.ui_version !== PAGE_UI);
  const box = $("#uiRefresh"); if (!box || box.classList.contains("stale") === stale) return;
  box.classList.toggle("stale", stale);
  $("#uiRefreshText").innerHTML = stale
    ? "<b>LoRaRead's web page was updated.</b> Press <kbd>Ctrl</kbd>+<kbd>F5</kbd> (or Reload) to load the new version."
    : "Page looks out of date? Press <kbd>Ctrl</kbd>+<kbd>F5</kbd> to reload it fresh.";
  if (stale) toast("LoRaRead's web page was updated – press Ctrl+F5 to load it");
}
$("#uiRefreshBtn").onclick = () => location.reload();
const NET_NAMES = { meshtastic: "Meshtastic", meshcore: "MeshCore" };
const isMC = () => S.network === "meshcore";
const caps = () => (S.status && S.status.capabilities) || {};
function applyNetwork(st) {
  S.network = st.network || "meshtastic";
  if (!S.net) S.net = S.network;
  document.body.dataset.network = S.network;
  $("#netTag").textContent = NET_NAMES[S.network];
  $$(".net-name").forEach((el) => (el.textContent = NET_NAMES[S.network]));
  renderSwitch();
  $("#composeText").oninput();
}

// ---------------------------------------------------------------- the flip switch (which network the tabs show)
const RADIO_WORDS = { connected: "connected", connecting: "connecting", starting: "starting", no_device: "no board", disabled: "off",
  paused: "port released", error: "error" };
const lampClass = (r) => !r ? "off" : r.state === "connected" ? "ok" : r.state === "error" ? "bad"
  : ["connecting", "starting", "paused"].includes(r.state) ? "warn" : "off";
function renderSwitch() {
  const nets = (S.status && S.status.networks) || {};
  const two = Object.keys(nets).length > 1;
  $("#netSwitch").classList.toggle("hidden", !two);
  $("#netTag").classList.toggle("hidden", two);
  $$("#netSwitch [role=radio]").forEach((b) => {
    const on = b.dataset.sw === S.net;
    b.setAttribute("aria-checked", String(on)); b.tabIndex = on ? 0 : -1;
    b.querySelector(".dot-new").classList.toggle("hidden", on || !S.otherNew[b.dataset.sw]);
  });
  for (const net of Object.keys(NET_NAMES)) {
    const lamp = $(`#lamp-${net}`), r = nets[net] && nets[net].radio;
    const label = `${NET_NAMES[net]} radio: ${r ? RADIO_WORDS[r.state] || r.state : "not running"}${r && r.state === "connected" && r.port ? ` on ${r.port}` : ""}`;
    lamp.className = `lamp ${lampClass(r)}`;
    lamp.setAttribute("aria-label", label); lamp.title = label + (r && r.error ? ` – ${r.error}` : "");
  }
}
$$("#netSwitch [role=radio]").forEach((b) => {
  b.onclick = () => switchNetwork(b.dataset.sw);
  b.onkeydown = (e) => {   // a radio group: the arrow keys move the choice
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
    e.preventDefault();
    const other = $$("#netSwitch [role=radio]").find((x) => x !== b);
    other.focus(); switchNetwork(other.dataset.sw);
  };
});
// forget everything that belongs to the network we're leaving
function resetNetworkState() {
  S.nodes = new Map(); S.convs = []; S.conv = "all"; S.feed = []; $("#liveFeed").innerHTML = "";
  S.cfg = null; S.settings = null; S.probes = null; S.probeState = null; S.meshLinks = [];
  S.llm = new Map(); S.llmLoaded = false; S.llmUnread = 0; renderLlmBadge();
  S.unread = 0; renderUnread(); closeDrawer();
  if (S.cy) { S.cy.destroy(); S.cy = null; }
  if (S.mapLayers) S.mapLayers.clearLayers();
  S.mapFitted = false;
}
async function switchNetwork(net) {
  if (net === S.net || !(S.status && S.status.networks && S.status.networks[net])) return;
  const seq = ++S.netSeq;
  S.net = net; localStorage.setItem("loraread.net", net); S.otherNew[net] = false;
  renderSwitch();                         // the rocker tips over now; the data follows
  resetNetworkState();
  try { const st = await api("/api/status"); if (seq !== S.netSeq) return; applyStatus(st); } catch (e) { toast(e.message, true); }
  await refreshNodes(); if (seq !== S.netSeq) return;
  try { S.convs = await api("/api/conversations"); } catch {}
  await loadLiveFeed(); if (seq !== S.netSeq) return;
  loadProbeSummary(); fillDestSelect();
  showTab(S.activeTab);
  renderOverview();
}
async function loadLiveFeed() {
  try { (await api("/api/messages?conv=all&limit=30")).forEach((m) => addFeed({ ...m, portnum: "TEXT_MESSAGE_APP", from_name: m.from_name })); } catch {}
}
function applyStatus(st) {
  S.status = st; S.mode = st.mode; applyNetwork(st); checkUiVersion(st);
  renderRadio(); renderMode(); renderStats(); renderFilterTag(st.reply_filter);
}
// top bar: shows when automatic replies are limited to ★ (and ◆) senders
function renderFilterTag(f) {
  const tag = $("#filterTag"); const txt = { mine: "★ only", mine_friends: "★ + ◆ only" }[f];
  tag.classList.toggle("hidden", !txt); if (txt) tag.textContent = `replies: ${txt}`;
}
$("#filterTag").onclick = () => showTab("settings");
function renderRadio() {
  const r = S.status.radio || {};
  const map = { connected: ["ok", `● ${r.short_name || r.my_id || "radio"} on ${r.port}`], connecting: ["warn", "◌ connecting…"],
    no_device: ["bad", "○ no radio"], disabled: ["warn", "○ radio disabled (demo)"], paused: ["warn", "⏸ port released"], error: ["bad", "✕ radio error"], starting: ["warn", "◌ starting"] };
  let [cls, txt] = map[r.state] || ["", r.state];
  if (r.state === "connected" && r.needs_setup) { cls = "bad"; txt += " · REGION NOT SET"; }
  $("#setupNeeded").classList.toggle("hidden", !(r.state === "connected" && r.needs_setup));
  setPill(txt, cls);
  $("#radioPill").title = r.error || "";
  $("#noDevice").classList.toggle("hidden", r.state === "connected");
  const rows = isMC() ? [
    ["State", r.state + (r.error ? ` – ${r.error}` : "")], ["Node", r.long_name || "–"], ["ID", r.my_id || "–"],
    ["Hardware", r.hw_model || "–"], ["Firmware", r.firmware || "–"], ["Port", r.port || "–"],
    ["Radio", r.radio ? `${r.radio.freq} MHz · BW ${r.radio.bw} · SF${r.radio.sf} · CR${r.radio.cr} · ${r.radio.tx_power} dBm` : "–"],
    ["Contacts", r.contacts ? `${r.contacts.used} of ${r.contacts.max ?? "?"}` : "–"],
    ["Battery", r.battery_mv ? `${(r.battery_mv / 1000).toFixed(2)} V` : "–"],
    ["Home", S.status.home ? S.status.home.map((v) => v.toFixed(5)).join(", ") : "not set (Settings)"],
    ["TX queue", r.queue ?? 0], ["Last packet", r.last_rx ? ago(r.last_rx) : "–"],
  ] : [
    ["State", r.state + (r.error ? ` – ${r.error}` : "")], ["Node", r.long_name ? `${r.long_name} (${r.short_name})` : "–"],
    ["ID", r.my_id || "–"], ["Hardware", r.hw_model || "–"], ["Firmware", r.firmware || "–"], ["Port", r.port || "–"],
    ["Region", r.region || "–"], ["Preset", r.modem_preset || "–"], ["Hop limit", r.hop_limit ?? "–"], ["Role", r.role || "–"],
    ["Home", S.status.home ? S.status.home.map((v) => v.toFixed(5)).join(", ") : "not set (Settings)"],
    ["TX queue", r.queue ?? 0], ["Last packet", r.last_rx ? ago(r.last_rx) : "–"],
  ];
  const gaps = S.status.gaps || [];
  const dur = (g) => { const m = (g.end - g.start) / 60; return m < 1 ? `${Math.round(g.end - g.start)} s` : m < 120 ? `${Math.round(m)} min` : `${(m / 60).toFixed(1)} h`; };
  $("#gapList").innerHTML = gaps.length ? gaps.map((g) => `<div class="gap"><b>${dur(g)}</b> ${new Date(g.start * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })} → ${new Date(g.end * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} <span class="muted">${esc(g.reason)}</span></div>`).join("") : `<span class="muted">None recorded.</span>`;
  $("#radioInfo").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");
}
function renderMode() {
  const m = S.mode; if (!m) return;
  $$("#autoModeSeg button").forEach((b) => b.classList.toggle("active", b.dataset.mode === m.auto_mode));
  $("#autoModeSeg").classList.toggle("dim", m.manual);
  const btn = $("#manualBtn");
  btn.classList.toggle("on", m.manual);
  btn.textContent = m.manual ? "Manual – return to auto" : "Take manual control";
  $("#manualTimer").classList.toggle("hidden", !m.manual);
  S.manualDeadline = m.manual && m.remaining_s != null ? Date.now() + m.remaining_s * 1000 : null;
  tickTimer();
  // compose + radio write controls
  $("#composeText").disabled = !m.manual; $("#sendBtn").disabled = !m.manual; $("#composeDest").disabled = !m.manual;
  $("#composeText").placeholder = m.manual ? "Type a message (Enter to send)" : "Take manual control to transmit";
  $$(".needs-manual").forEach((b) => (b.disabled = !m.manual));
  $("#radioManualNote").classList.toggle("hidden", m.manual);
  $$(".cfg-save").forEach((b) => (b.disabled = !m.manual));
}
function tickTimer() {
  if (!S.manualDeadline) return;
  const s = Math.max(0, Math.round((S.manualDeadline - Date.now()) / 1000));
  $("#manualTimer").textContent = `auto in ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
setInterval(tickTimer, 1000);

// activity in manual mode resets the idle timer (throttled)
let lastTouch = 0;
function activity() {
  if (!isManual()) return;
  const now = Date.now();
  if (now - lastTouch < 15000) { if (S.mode) S.manualDeadline = now + S.mode.idle_timeout_s * 1000; return; }
  lastTouch = now; wsSend({ type: "touch", net: S.net });
  S.manualDeadline = now + S.mode.idle_timeout_s * 1000;
}
["keydown", "pointerdown", "wheel"].forEach((ev) => document.addEventListener(ev, activity, { passive: true }));

$("#manualBtn").onclick = async () => {
  try { S.mode = await api("/api/mode", { method: "POST", body: { manual: !isManual() } }); renderMode(); }
  catch (e) { toast(e.message, true); }
};
$$("#autoModeSeg button").forEach((b) => (b.onclick = async () => {
  try { S.mode = await api("/api/mode", { method: "POST", body: { auto_mode: b.dataset.mode } }); renderMode(); toast(`Automatic mode: ${b.textContent}`); }
  catch (e) { toast(e.message, true); }
}));

// ---------------------------------------------------------------- tabs
$$("#tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));
function showTab(name) {
  S.activeTab = name;
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${name}`));
  location.hash = name;
  if (name === "dashboard") loadOverview();
  if (name === "messages") { S.unread = 0; renderUnread(); loadConvs(); loadThread(); }
  if (name === "nodes") { renderNodes(); if (isMC()) loadDiscover(); }
  if (name === "graph") loadGraph();
  if (name === "map") loadMap();
  if (name === "export") fillExportConvs();
  if (name === "settings") loadSettings();
  if (name === "radio") (isMC() ? loadMcRadio : loadRadioTab)();
  if (name === "llm") { S.llmUnread = 0; renderLlmBadge(); loadLlmConsole(); }
  if (name === "flash") { loadFlashTab(); loadRepeaterPorts(); }
  if (name === "about") $("#aboutVersion").textContent = (S.status && S.status.version) || "?";
}
// any button with data-goto="<tab>" jumps to that tab
document.addEventListener("click", (e) => { const b = e.target.closest("[data-goto]"); if (b) { e.preventDefault(); showTab(b.dataset.goto); } });

// ---------------------------------------------------------------- flash guide
async function loadFlashTab() {
  const nets = (S.status && S.status.networks) || { [S.network]: { radio: (S.status && S.status.radio) || {} } };
  $("#fRadio").innerHTML = Object.entries(nets).map(([net, n]) => {
    const r = n.radio || {};
    return `<div><span class="lamp ${lampClass(r)}" aria-hidden="true"></span><b>${NET_NAMES[net]}:</b> ` + (r.state === "connected"
      ? `${esc(r.long_name || r.my_id || "radio")} · ${esc(r.hw_model || "?")} · firmware ${esc(r.firmware || "?")} on <code>${esc(r.port || "?")}</code>`
      : `${esc(RADIO_WORDS[r.state] || r.state || "?")}${r.error ? ` – ${esc(r.error)}` : ""}`) + `</div>`;
  }).join("");
  const ps = (S.status && S.status.ports) || {}, owner = ps.owner || {}, found = ps.found || {};
  const what = (dev) => owner[dev] ? `in use by the ${NET_NAMES[owner[dev]]} radio` : found[dev] === "repeater" ? "MeshCore repeater firmware"
    : found[dev] ? `runs ${NET_NAMES[found[dev]] || found[dev]}` : "";
  try {
    const ports = await api("/api/ports");
    $("#fPorts").innerHTML = ports.length ? ports.map((p) => `<div>${p.likely_meshtastic ? "✅" : "▫️"} <code>${esc(p.device)}</code> ${esc(p.description)}${p.chip ? ` <span class="muted">(${esc(p.chip)})</span>` : ""}${what(p.device) ? ` · <b>${esc(what(p.device))}</b>` : ""}</div>`).join("")
      : "No serial ports found. Check the cable (it must carry data) and the CP210x driver.";
    if (ps.paused) $("#fPorts").insertAdjacentHTML("beforeend", `<p class="warn-text small">Ports released: LoRaRead isn't using or asking any port. Press Reconnect radios when the flasher is done.</p>`);
  } catch (e) { $("#fPorts").textContent = e.message; }
}
async function releaseRadio(release) {
  try { const st = await api("/api/radio/release", { method: "POST", body: { release } }); S.status.radio = st; renderRadio();
    await renderStats(); loadFlashTab();
    toast(release ? "Serial ports released – you can flash now" : "Reconnecting the radios…"); }
  catch (e) { toast(e.message, true); }
}
$("#fRelease").onclick = () => releaseRadio(true);
$("#fReconnect").onclick = () => releaseRadio(false);
$("#fPortsReload").onclick = loadFlashTab;

// ---------------------------------------------------------------- set up a new MeshCore repeater (USB)
async function loadRepeaterPorts() {
  try {
    const ports = await api("/api/ports"), sel = $("#rpPort"), cur = sel.value;
    const ps = (S.status && S.status.ports) || {}, owner = ps.owner || {}, rps = ps.repeater_ports || [];
    const free = ports.filter((p) => !owner[p.device]);
    sel.innerHTML = free.map((p) => `<option value="${esc(p.device)}">${esc(p.device)} – ${rps.includes(p.device) ? "repeater · " : ""}${esc(p.description)}</option>`).join("")
      || `<option value="">no free port: plug in the repeater</option>`;
    if (free.some((p) => p.device === cur)) sel.value = cur; else if (rps.length && free.some((p) => p.device === rps[0])) sel.value = rps[0];
  } catch {}
}
async function readRepeater() {
  const status = $("#rpStatus"); status.textContent = "Reading…";
  let d;
  try { d = await api("/api/repeater/read", { method: "POST", body: { port: $("#rpPort").value } }); }
  catch (e) { status.textContent = e.message; return; }
  status.textContent = `${d.board}, firmware ${d.version}, key ${d.public_key.slice(0, 12)}`;
  $("#rpName").value = d.name; $("#rpLat").value = d.lat; $("#rpLon").value = d.lon;
  $("#rpFreq").value = d.freq; $("#rpSf").value = d.sf; $("#rpCr").value = d.cr; $("#rpTx").value = d.tx_power;
  $("#rpBw").innerHTML = d.bandwidths.map((b) => `<option ${b === d.bw ? "selected" : ""}>${b}</option>`).join("");
  $("#rpPreset").innerHTML = `<option value="">keep as read</option>` + d.presets.map((p, i) => `<option value="${i}">${esc(p.name)} – ${p.freq} MHz, BW ${p.bw}, SF${p.sf}, CR${p.cr}</option>`).join("");
  $("#rpPreset").onchange = (e) => { const p = d.presets[e.target.value]; if (p) { $("#rpFreq").value = p.freq; $("#rpBw").value = String(p.bw); $("#rpSf").value = p.sf; $("#rpCr").value = p.cr; } };
  $("#rpForm").classList.remove("hidden");
}
$("#rpRead").onclick = readRepeater;
$("#rpScan").onclick = loadRepeaterPorts;
$("#rpHome").onclick = () => {
  const home = S.status && S.status.home;
  if (!home) return toast("Set a home position in Settings first", true);
  $("#rpLat").value = home[0]; $("#rpLon").value = home[1];
};
$("#rpWrite").onclick = async () => {
  const admin = $("#rpAdmin").value;
  if (admin !== $("#rpAdmin2").value) return toast("The admin passwords do not match", true);
  if (!confirmInline(admin ? "Write these settings to the repeater?" : "No new admin password: if this repeater is new, anyone who knows the default can take it over. Write anyway?")) return;
  const changes = { name: $("#rpName").value.trim(), lat: $("#rpLat").value, lon: $("#rpLon").value, freq: $("#rpFreq").value,
    bw: $("#rpBw").value, sf: $("#rpSf").value, cr: $("#rpCr").value, tx_power: $("#rpTx").value,
    admin_password: admin, guest_password: $("#rpGuest").value, set_clock: $("#rpClock").checked };
  const btn = $("#rpWrite"); btn.disabled = true;
  try {
    if (!isManual()) { S.mode = await api("/api/mode", { method: "POST", body: { manual: true } }); renderMode(); }
    const r = await api("/api/repeater/apply", { method: "POST", body: { port: $("#rpPort").value, changes } });
    $("#rpAdmin").value = $("#rpAdmin2").value = $("#rpGuest").value = "";
    toast(`Wrote ${r.applied.length} setting(s)${r.rebooting ? ". The repeater is restarting…" : ""}`);
    if (r.rebooting) { $("#rpStatus").textContent = "Restarting, then reading it back…"; setTimeout(readRepeater, 6000); }
    else await readRepeater();
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; }
};
$("#rpDone").onclick = () => {
  $("#rpForm").classList.add("hidden");
  $("#rpStatus").textContent = "Done. You can unplug the repeater and put it up. Save its admin password on its node card (MeshCore → Nodes) to manage it over the air.";
};

// ---------------------------------------------------------------- dashboard
async function renderStats() {
  try { const st = await api("/api/status"); S.status = st; renderRadio(); renderSwitch(); checkUiVersion(st); } catch { return; }
  loadOverview();
}
setInterval(renderStats, 30000);

// ---- Dashboard: one column per network, and one message feed across them
let overviewT = null;
function scheduleOverview() { if (S.activeTab !== "dashboard") return; clearTimeout(overviewT); overviewT = setTimeout(loadOverview, 1200); }
async function loadOverview() {
  try { S.overview = await api("/api/overview?limit=40"); } catch { return; }
  renderOverview();
}
const MODE_WORDS = { auto: "Auto-reply", llm: "LLM replies", off: "Log only" };
function netColHtml(net, c) {
  const r = c.radio || {}, m = c.mode || {}, s = c.stats || {}, sel = net === S.net, pr = c.probes || {};
  const radio = r.state === "connected" ? `${esc(r.long_name || r.my_id || "radio")} on <code>${esc(r.port || "?")}</code>`
    : `${esc(RADIO_WORDS[r.state] || r.state || "off")}${r.error ? ` <span class="muted">– ${esc(r.error)}</span>` : ""}`;
  const mode = m.manual ? `<b class="warn-text">Manual control</b>` : esc(MODE_WORDS[m.auto_mode] || m.auto_mode || "?");
  const filt = { mine: " · replies to ★ only", mine_friends: " · replies to ★ + ◆ only" }[c.reply_filter] || "";
  const nums = [["Nodes 24h", s.nodes_24h], ["Messages 24h", s.messages_24h], ["DMs 24h", s.dms_24h], ["Replies 24h", s.replies_24h]];
  const mine = (c.mine || []).filter((n) => !n.is_self).sort((a, b) => (b.priority || 0) - (a.priority || 0));
  const node = (n) => {
    const p = pr[n.node_id] && pr[n.node_id].last;
    return `<div class="item"><span><span class="dot ${freshness(n)}"></span>${esc(n.long_name || n.short_name || n.node_id)}${n.alerts && n.alerts.length ? `<span class="al">${esc(n.alerts.join(", ").replace(/_/g, " "))}</span>` : ""}</span>
      <span class="meta">${n.battery != null ? `${n.battery}% · ` : ""}${ago(n.last_seen)} <span class="pb ${probeClass(p)}">${esc(probeLabel(p))}</span></span></div>`;
  };
  const gap = (c.gaps || [])[0];
  return `<section class="panel netcol${sel ? " selected" : ""}" data-col="${net}" aria-label="${NET_NAMES[net]}">
    <h3><span class="lamp ${lampClass(r)}" aria-hidden="true"></span>${NET_NAMES[net]}
      ${sel ? `<span class="muted small">shown in the tabs</span>` : `<button class="btn small" type="button" data-show="${net}">Show in tabs</button>`}</h3>
    <div class="small">${radio}</div>
    <div class="small muted">${mode}${filt}</div>
    <div class="nums">${nums.map(([l, v]) => `<div><b>${v ?? "–"}</b><span>${l}</span></div>`).join("")}</div>
    <h4>★ My nodes${c.alerts ? ` <span class="al">${c.alerts} alert${c.alerts > 1 ? "s" : ""}</span>` : ""}</h4>
    <div class="mini-list">${mine.length ? mine.map(node).join("") : `<p class="muted small">None yet. Star nodes on the Nodes tab.</p>`}</div>
    ${gap ? `<p class="muted small">Last coverage gap: ${Math.round((gap.end - gap.start) / 60)} min, ${ago(gap.end)} (${esc(gap.reason)})</p>` : ""}
  </section>`;
}
function convOf(m) { return m.is_dm ? `dm:${m.direction === "in" ? m.from_id : m.to_id}` : `ch:${m.channel}`; }
function mergedRowHtml(m, i) {
  const who = m.direction === "out" ? `me${m.source && m.source !== "manual" ? ` (${m.source})` : ""}` : (m.from_name || m.from_id);
  const where = m.is_dm ? (m.direction === "out" ? `→ ${m.to_name || m.to_id}` : "DM") : `ch ${m.channel}`;
  return `<button type="button" class="row mrow${m.is_dm ? " dm" : ""}" data-i="${i}" title="Open this conversation (${NET_NAMES[m.net]})">
    <span class="t">${fmtTime(m.rx_time)}</span><span class="nettag ${m.net}">${m.net === "meshcore" ? "MC" : "MT"}</span>
    <span class="who">${esc(who)} <span class="muted">${esc(where)}</span></span><span class="txt">${esc(m.text)}</span></button>`;
}
function renderOverview() {
  const ov = S.overview; if (!ov) return;
  const nets = Object.keys(ov.networks);
  $("#netCols").classList.toggle("single", nets.length < 2);
  $("#netCols").innerHTML = nets.map((n) => netColHtml(n, ov.networks[n])).join("");
  $$("#netCols [data-show]").forEach((b) => (b.onclick = () => switchNetwork(b.dataset.show)));
  $("#mergedFeed").innerHTML = ov.messages.length ? ov.messages.map(mergedRowHtml).join("") : `<p class="muted small">No messages yet.</p>`;
  $$("#mergedFeed .mrow").forEach((el) => (el.onclick = async () => {
    const m = ov.messages[+el.dataset.i];
    if (m.net !== S.net) await switchNetwork(m.net);
    S.conv = convOf(m); showTab("messages");
  }));
}

function addFeed(p) {
  S.feed.unshift(p); if (S.feed.length > 200) S.feed.pop();
  const el = document.createElement("div");
  const isText = p.portnum === "TEXT_MESSAGE_APP";
  const isDm = isText && S.status && p.to_id === (S.status.radio || {}).my_id;
  el.className = "row" + (isText ? " text" : "") + (isDm ? " dm" : "");
  const sig = [p.snr != null ? `SNR ${p.snr}` : "", p.rssi != null ? `${p.rssi} dBm` : "", p.hops != null ? `${p.hops} hop` : "", p.via_mqtt ? "MQTT" : ""].filter(Boolean).join(" · ");
  el.innerHTML = `<span class="t">${fmtTime(p.rx_time)}</span><span>${esc(p.from_name || p.from_id)}</span>` +
    `<span class="port">${esc(p.portnum.replace("_APP", "").toLowerCase())}${p.to_id && p.to_id !== "^all" ? " → " + esc(nodeName(p.to_id)) : ""} <span class="muted">${sig}</span></span>`;
  const feed = $("#liveFeed"); feed.prepend(el);
  while (feed.children.length > 200) feed.lastChild.remove();
}

const hopsText = (h) => h == null ? "hops ?" : h === 0 ? "direct" : `${h} hop${h > 1 ? "s" : ""}`;
function renderMyNodes() {
  const mine = [...S.nodes.values()].filter((n) => n.is_mine && !n.is_self).sort((a, b) => (b.priority || 0) - (a.priority || 0));
  const item = (n) => `<div class="item" data-id="${esc(n.node_id)}">
    <span><span class="dot ${freshness(n)}"></span>${esc(n.long_name || n.node_id)}${n.alerts && n.alerts.length ? `<span class="al">${n.alerts.join(", ")}</span>` : ""}</span>
    <span class="meta">${n.battery != null ? n.battery + "% · " : ""}${fmtDist(n.distance_km)} · <span title="Relays between this node and the base station, from the last packet heard (direct = none)">${hopsText(n.hops_away)}</span> · ${ago(n.last_seen)} ${sigHtml(nodeSignal(n.node_id), false)}${probeBadge(n.node_id)}</span></div>`;
  const friends = [...S.nodes.values()].filter((n) => n.is_friend && !n.is_self).sort((a, b) => (b.priority || 0) - (a.priority || 0) || (b.last_seen || 0) - (a.last_seen || 0));
  $("#myNodesList").innerHTML = mine.length ? mine.map(item).join("") : `<p class="muted small">None yet.</p>`;
  $("#friendsList").innerHTML = friends.length ? friends.map(item).join("") : `<p class="muted small">None yet.</p>`;
  $$("#myNodesList .item, #friendsList .item").forEach((el) => (el.onclick = () => openNode(el.dataset.id)));
  const alerts = mine.filter((n) => n.alerts && n.alerts.length);
  const bar = $("#alertBar");
  bar.classList.toggle("hidden", !alerts.length);
  renderMeshLinks();  // names come from S.nodes, which may load after the probe summary
  bar.innerHTML = alerts.map((n) => `<b>${esc(n.long_name || n.node_id)}</b>: ${n.alerts.join(", ").replace("_", " ")}`).join(" &nbsp;·&nbsp; ");
}

// ---------------------------------------------------------------- nodes
async function refreshNodes() {
  try {
    const list = await api("/api/nodes");
    S.nodes = new Map(list.map((n) => [n.node_id, n]));
    renderNodesAll();
  } catch (e) { console.warn(e); }
}
let nodeRefreshT = null, nodesRenderT = null;
function scheduleNodeRefresh() { clearTimeout(nodeRefreshT); nodeRefreshT = setTimeout(refreshNodes, 1500); }
function scheduleNodesRender() { clearTimeout(nodesRenderT); nodesRenderT = setTimeout(renderNodesAll, 300); }
function renderNodesAll() {
  renderMyNodes();
  if (S.activeTab === "nodes") renderNodes();
  if (S.activeTab === "map") renderMapLayers();
  fillDestSelect();
}

$$("#nodeFilter button").forEach((b) => (b.onclick = () => {
  S.nodeFilter = b.dataset.f; $$("#nodeFilter button").forEach((x) => x.classList.toggle("active", x === b)); renderNodes();
}));
$("#nodeSearch").oninput = () => renderNodes();
$$("#nodesTable th").forEach((th) => (th.onclick = () => {
  const k = th.dataset.k; if (S.sortKey === k) S.sortDir *= -1; else { S.sortKey = k; S.sortDir = k === "long_name" || k === "node_id" ? 1 : -1; }
  renderNodes();
}));

function renderNodes() {
  const q = $("#nodeSearch").value.trim().toLowerCase();
  const now = Date.now() / 1000;
  let list = [...S.nodes.values()].filter((n) => {
    if (S.nodeFilter === "mine" && !(n.is_mine || n.is_self)) return false;
    if (S.nodeFilter === "friends" && !n.is_friend) return false;
    if (S.nodeFilter === "others" && (n.is_mine || n.is_friend || n.is_self)) return false;
    if (S.nodeFilter === "recent" && !(n.last_seen && now - n.last_seen < 7200)) return false;
    if (S.nodeFilter === "pending" && n.contact_state !== "pending") return false;
    if (q && !`${n.long_name} ${n.short_name} ${n.node_id}`.toLowerCase().includes(q)) return false;
    return true;
  });
  const k = S.sortKey, dir = S.sortDir;
  list.sort((a, b) => {
    const pin = (b.is_self - a.is_self) || ((b.is_mine || 0) - (a.is_mine || 0)) || ((b.is_friend || 0) - (a.is_friend || 0)) || ((b.priority || 0) - (a.priority || 0));
    if (pin) return pin;
    const lv = (n) => { const sg = nodeSignal(n.node_id); return sg ? sg.level : null; };
    let va = k === "link_level" ? lv(a) : a[k], vb = k === "link_level" ? lv(b) : b[k];
    if (va == null && vb == null) return 0; if (va == null) return 1; if (vb == null) return -1;
    if (typeof va === "string") return va.localeCompare(vb) * dir;
    return (va - vb) * dir;
  });
  $("#nodeCount").textContent = `${list.length} node(s)`;
  const slots = S.status && S.status.radio && S.status.radio.contacts;
  $("#contactSlots").textContent = slots ? `${slots.used} of ${slots.max ?? "?"} contact slots used` : "";
  $("#nodesTable tbody").innerHTML = list.map((n) => `<tr data-id="${esc(n.node_id)}" class="${n.is_self ? "self" : n.is_mine ? "mine" : n.is_friend ? "friend" : ""}">
    <td><span class="star ${n.is_mine ? "on" : ""}" data-star="${esc(n.node_id)}" title="Mark as my node">${n.is_self ? "◉" : "★"}</span>${n.is_self ? "" : `<span class="friend-mark ${n.is_friend ? "on" : ""}" data-friend="${esc(n.node_id)}" title="Mark as a friend's node">◆</span>`}</td>
    <td class="nm"><span class="dot ${freshness(n)}"></span>${esc(n.long_name || "?")}${isMC() ? kindTag(n) : `<small>${esc(n.short_name || "")}</small>`}${n.alerts && n.alerts.length ? `<span class="al">${n.alerts.join(" ")}</span>` : ""}</td>
    <td><code>${esc(n.node_id)}</code></td><td>${n.hops_away ?? "–"}${n.via_mqtt ? " <span class='muted small'>mqtt</span>" : ""}</td>
    <td>${n.is_self ? "" : sigHtml(nodeSignal(n.node_id))}</td><td>${num(n.last_snr, 1)}</td><td>${n.last_rssi ?? "–"}</td><td>${fmtDist(n.distance_km)}</td>
    <td>${n.battery != null ? (n.battery > 100 ? "PWR" : n.battery + "%") : "–"}</td><td>${num(n.voltage, 2)}</td>
    <td>${num(n.ch_util, 1, "%")}</td><td>${num(n.air_util_tx, 1, "%")}</td><td>${num(n.temperature, 1, "°")}</td>
    <td class="muted small">${esc((n.hw_model || "").replace(/_/g, " "))}</td><td title="${n.last_seen ? new Date(n.last_seen * 1000).toLocaleString() : ""}">${ago(n.last_seen)}</td></tr>`).join("");
  $$("#nodesTable tbody tr").forEach((tr) => (tr.onclick = (ev) => {
    const star = ev.target.closest("[data-star]");
    if (star) { ev.stopPropagation(); const n = S.nodes.get(star.dataset.star); if (!n.is_self) setFlags(n.node_id, { is_mine: !n.is_mine }); return; }
    const fr = ev.target.closest("[data-friend]");
    if (fr) { ev.stopPropagation(); const n = S.nodes.get(fr.dataset.friend); setFlags(n.node_id, { is_friend: !n.is_friend }); return; }
    openNode(tr.dataset.id);
  }));
}
// ---------------------------------------------------------------- discover nodes (MeshCore)
async function loadDiscover() {
  try { renderDiscover(await api("/api/meshcore/discover")); } catch { /* radio not connected: the panel stays idle */ }
}
function renderDiscover(st) {
  if (!st) return;
  S.discover = st;
  const running = !!st.running;
  $("#dGo").classList.toggle("hidden", running);
  $("#dStop").classList.toggle("hidden", !running);
  const found = st.found || [];
  const fresh = found.filter((f) => f.new).length;
  $("#dStep").innerHTML = st.error ? `<span class="warn-text">Scan failed: ${esc(st.error)}</span>`
    : st.step ? `${running ? '<span class="spin" aria-hidden="true"></span>' : ""}${esc(st.step)}` : "";
  if (st.started && !running) $("#dSummary").textContent = `last scan ${ago(st.finished || st.started)}: ${found.length} found${fresh ? `, ${fresh} new` : ""}`;
  if (!st.started) { $("#dResults").innerHTML = ""; return; }
  const how = (f) => f.how === "answered" ? `answered${f.snr_in != null ? ` <span class="muted small" title="How well it heard this radio">(heard us ${num(f.snr_in, 1)} dB)</span>` : ""}`
    : `neighbour of <a href="#" data-open="${esc(f.via)}">${esc(f.via_name || nodeName(f.via))}</a>`;
  const rows = found.slice().sort((a, b) => (a.hops ?? 9) - (b.hops ?? 9) || (b.snr ?? -99) - (a.snr ?? -99)).map((f) => {
    const n = S.nodes.get(f.node_id) || {};
    const name = n.long_name || f.name;
    const state = n.contact_state || f.contact_state;
    return `<tr data-id="${esc(f.node_id)}"><td class="nm">${name ? esc(name) : `<code>${esc(f.node_id)}</code> <span class="muted small">name not heard yet</span>`}${f.new ? ' <span class="kind new">new</span>' : ""}</td>
      <td>${esc(n.kind || f.kind || "?")}</td><td>${f.hops ?? "–"}</td><td>${num(f.snr, 1)}</td><td>${how(f)}</td>
      <td>${state === "approved" ? "contact" : '<span class="muted">not added</span>'}</td></tr>`;
  }).join("");
  const asked = (st.asked || []).map((a) => `<li>${esc(a.name || a.node_id)}: ${a.ok
    ? `${a.neighbours} neighbour${a.neighbours === 1 ? "" : "s"}${a.remote_scan ? " (looked for them first)" : ""}`
    : `<span class="warn-text">${esc(a.error || "failed")}</span>`}</li>`).join("");
  const skipped = (st.skipped || []).map((x) => `<li>${esc(x.name || x.node_id)}: ${esc(x.reason)}</li>`).join("");
  const added = (st.added || []).map((x) => esc(x.name || x.node_id)).join(", ");
  $("#dResults").innerHTML = (found.length ? `<div class="table-wrap"><table class="nodes dtable"><thead><tr>
      <th>Name</th><th>Kind</th><th title="Repeaters between this radio and the node">Hops</th><th title="How well it was heard (by this radio, or by the repeater that lists it)">SNR</th><th>Found by</th><th>Radio</th></tr></thead>
      <tbody>${rows}</tbody></table></div>` : running ? "" : `<p class="muted small">Nothing answered. Repeaters need MeshCore firmware v1.9 or newer to answer; older ones only show up when they advertise.</p>`)
    + (asked ? `<details><summary>Repeaters asked (${(st.asked || []).length})</summary><ul class="small">${asked}</ul></details>` : "")
    + (skipped ? `<details><summary>Not explored (${(st.skipped || []).length})</summary><ul class="small">${skipped}</ul></details>` : "")
    + (added ? `<p class="small">Added as contacts: ${added}</p>` : "");
  $$("#dResults tr[data-id]").forEach((tr) => (tr.onclick = (ev) => {
    const a = ev.target.closest("[data-open]");
    ev.preventDefault();
    openNode(a ? a.dataset.open : tr.dataset.id);
  }));
}
const DISCOVER_LIMITS = { 4: "20 repeaters, 25 min", 5: "30 repeaters, 35 min", 6: "40 repeaters, 45 min", 7: "50 repeaters, 60 min" };
$("#dDepth").onchange = () => {
  const d = +$("#dDepth").value;
  $("#dDeepNote").classList.toggle("hidden", d < 4);
  $("#dLimit").textContent = DISCOVER_LIMITS[d] || "";
};
$("#dGo").onclick = async () => {
  const body = { depth: +$("#dDepth").value, advert: $("#dAdvert").value, remote_scan: $("#dRemote").checked, add_contacts: $("#dAdd").checked };
  try { renderDiscover(await api("/api/meshcore/discover", { method: "POST", body })); }
  catch (e) { toast(e.message, true); }
};
$("#dStop").onclick = async () => { try { renderDiscover(await api("/api/meshcore/discover/cancel", { method: "POST" })); } catch (e) { toast(e.message, true); } };

function kindTag(n) {
  if (n.is_self) return "";
  const kind = n.kind && n.kind !== "companion" ? `<span class="kind">${esc(n.kind)}</span>` : "";
  return kind + (n.contact_state === "pending" ? `<span class="kind" title="Not in the radio's contact list">not added</span>` : "");
}
async function setFlags(id, flags) {
  try { const n = await api(`/api/nodes/${encodeURIComponent(id)}/flags`, { method: "POST", body: flags }); S.nodes.set(id, n); renderNodesAll(); }
  catch (e) { toast(e.message, true); }
}

function sparkline(points, color = "#67e8a5") {
  if (points.length < 2) return `<div class="muted small">not enough data</div>`;
  const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const W = 400, H = 46, pad = 3;
  const sx = (x) => pad + ((x - x0) / (x1 - x0 || 1)) * (W - 2 * pad);
  const sy = (y) => H - pad - ((y - y0) / (y1 - y0 || 1)) * (H - 2 * pad);
  const d = points.map((p, i) => `${i ? "L" : "M"}${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join("");
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><path d="${d}" fill="none" stroke="${color}" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>`;
}

// refresh=true: re-render the card already open for this node (after a ping etc.), keeping scroll position.
// If the user is typing in Notes, only the live parts (link + check history) are updated so nothing is lost.
async function openNode(id, refresh = false) {
  const open = () => !$("#drawer").classList.contains("hidden") && S.drawerNode === id;
  if (refresh && !open()) return;
  const adminOpen = $("#dAdmin") && $("#dAdmin").open;   // don't wipe a remote-admin form mid-way
  if (refresh && (adminOpen || (document.activeElement && document.activeElement.id === "dNotes"))) {
    const dd = $("#dLinkVal"); if (dd) dd.innerHTML = linkCell(id);
    return loadNodeProbes(id);
  }
  let d;
  try { d = await api(`/api/nodes/${encodeURIComponent(id)}?hours=168`); } catch (e) { return refresh ? null : toast(e.message, true); }
  if (refresh && !open()) return;  // closed or switched while loading
  const scroll = [$("#drawer").scrollTop, $("#drawerBody").scrollTop];
  S.drawerNode = id;
  const n = d.node;
  const series = (kind, key) => d.telemetry.filter((t) => t.kind === kind && t.data[key] != null).map((t) => [t.time, t.data[key]]);
  const charts = [["Battery %", series("deviceMetrics", "batteryLevel"), "#67e8a5"], ["Voltage", series("deviceMetrics", "voltage"), "#3fb6ff"],
    ["Channel util %", series("deviceMetrics", "channelUtilization"), "#f5b84a"], ["Air util TX %", series("deviceMetrics", "airUtilTx"), "#c78bff"],
    ["Temperature °C", series("environmentMetrics", "temperature"), "#ff7b5c"], ["Humidity %", series("environmentMetrics", "relativeHumidity"), "#3fb6ff"],
    ["Pressure hPa", series("environmentMetrics", "barometricPressure"), "#8698a5"]].filter((c) => c[1].length);
  const kv = [["ID", n.node_id], ...(isMC() ? [["Public key", n.pubkey || "–"], ["Kind", n.kind || "–"]] : []), ["Hardware", n.hw_model], ["Role", n.role], ["Hops away", n.hops_away], ["SNR / RSSI (last heard)", `${num(n.last_snr)} dB / ${n.last_rssi ?? "–"} dBm`],
    ["Distance", fmtDist(n.distance_km) + (n.bearing_deg != null ? ` @ ${n.bearing_deg}°` : "")], ["Position", n.lat != null ? `${n.lat.toFixed(5)}, ${n.lon.toFixed(5)}${n.alt != null ? `, ${n.alt} m` : ""}` : "–"],
    ["Battery", n.battery != null ? `${n.battery}% (${num(n.voltage, 2)} V)` : "–"], ["Uptime", n.uptime ? `${(n.uptime / 3600).toFixed(1)} h` : "–"],
    ["First seen", n.first_seen ? new Date(n.first_seen * 1000).toLocaleString() : "–"], ["Last heard", ago(n.last_seen)]];
  $("#drawerBody").innerHTML = `
    <h3>${esc(n.long_name || n.node_id)} <span class="muted">${esc(n.short_name || "")}</span></h3>
    <div class="form row3">
      <label class="chk"><input type="checkbox" id="dMine" ${n.is_mine ? "checked" : ""} ${n.is_self ? "disabled" : ""}> ★ My node</label>
      <label class="chk"><input type="checkbox" id="dFriend" ${n.is_friend ? "checked" : ""} ${n.is_self ? "disabled" : ""}> ◆ Friend</label>
      <label>Priority <select id="dPrio">${[0, 1, 2, 3].map((p) => `<option ${p === (n.priority || 0) ? "selected" : ""}>${p}</option>`).join("")}</select></label>
    </div>
    ${isMC() && !n.is_self ? mcNodeControls(n) : ""}
    <dl class="kv">${kv.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v ?? "–")}</dd>`).join("")}${n.is_self ? "" : `<dt>Link (last ping)</dt><dd id="dLinkVal">${linkCell(id)}</dd>`}</dl>
    <div class="form row3" style="margin-top:12px">
      <button class="btn small" id="dDm">Message…</button>
      <button class="btn small" id="dPing" title="Send a ping that needs an ACK from the node itself">Ping</button>
      <button class="btn small" id="dTrace" title="Hop-by-hop route and SNR both ways">Traceroute</button>
      <button class="btn small" id="dPos" data-net="meshtastic">Request position</button>
    </div>
    <label class="small muted">Notes <textarea id="dNotes" rows="2">${esc(n.notes || "")}</textarea></label>
    <h4>Link checks</h4>
    <div id="dProbes" data-node="${esc(id)}"><p class="muted small">Loading…</p></div>
    <h4>Telemetry (7 days)</h4>
    ${charts.length ? charts.map(([l, pts, c]) => `<div class="spark-row"><div class="lbl"><span>${l}</span><b>${(+pts[pts.length - 1][1]).toFixed(2)}</b></div>${sparkline(pts, c)}</div>`).join("") : `<p class="muted small">No telemetry received yet.</p>`}
    <h4>Links</h4>
    ${d.links.length ? d.links.map((l) => `<div class="small">${esc(nodeName(l.from_id))} → ${esc(nodeName(l.to_id))} <span class="muted">${l.source}${l.snr != null ? `, SNR ${l.snr}` : ""}, ${ago(l.time)}</span></div>`).join("") : `<p class="muted small">None recorded.</p>`}
    <h4>Recent DMs</h4>
    ${d.messages.length ? d.messages.slice(-10).map((m) => `<div class="small"><span class="muted">${fmtTime(m.rx_time)}</span> <b>${m.direction === "in" ? esc(shortName(m.from_id)) : "me"}</b>: ${esc(m.text)}</div>`).join("") : `<p class="muted small">No DMs.</p>`}`;
  $("#drawer").classList.remove("hidden");
  if (refresh) { $("#drawer").scrollTop = scroll[0]; $("#drawerBody").scrollTop = scroll[1]; }
  wireMcNodeControls(id);
  if (isMC() && n.kind !== "repeater" && n.kind !== "room") $("#dTrace").classList.add("hidden");  // chat nodes can't be traced
  $("#dMine").onchange = (e) => setFlags(id, { is_mine: e.target.checked });
  $("#dFriend").onchange = (e) => setFlags(id, { is_friend: e.target.checked });
  $("#dPrio").onchange = (e) => setFlags(id, { priority: +e.target.value });
  $("#dNotes").onchange = (e) => setFlags(id, { notes: e.target.value });
  $("#dDm").onclick = () => { closeDrawer(); S.conv = `dm:${id}`; showTab("messages"); };
  $("#dTrace").onclick = () => traceroute(id);
  $("#dPing").onclick = () => ping(id);
  loadNodeProbes(id);
  $("#dPos").onclick = async () => { try { await api("/api/request_position", { method: "POST", body: { dest: id } }); toast("Position requested"); } catch (e) { toast(e.message, true); } };
}
// MeshCore: the radio's contact list, and the saved login of a repeater or room server
function mcNodeControls(n) {
  const added = n.contact_state === "approved";
  const server = n.kind === "repeater" || n.kind === "room" || n.kind === "sensor";
  return `<div class="form row3">
      <button class="btn small ${added ? "" : "primary"}" id="dContact" data-action="${added ? "remove" : "add"}">${added ? "Remove from radio" : "Add to radio"}</button>
      <span class="muted small">${added ? "In the radio's contacts." : "Not a contact: the radio cannot read its DMs."}</span>
    </div>` + (server ? `<div class="form row3">
      <label>${n.kind} password <input id="dPass" type="password" maxlength="15" autocomplete="off" placeholder="${n.has_password ? "saved" : "blank = guest without password"}"></label>
      <button class="btn small" id="dPassSave">Save login</button>
      ${n.has_password ? `<button class="btn small" id="dPassClear">Forget</button>` : ""}
    </div><p class="muted small" style="margin:0">${n.kind === "repeater" ? "Save the <b>admin</b> password to manage it below. " : ""}Used to read status and neighbors${n.kind === "room" ? " and to receive the room's posts" : ""}${n.kind === "repeater" ? ", and for remote admin" : ""}. Stored unencrypted on this computer.</p>` : "")
    + (n.kind === "repeater" && added ? adminHtml(n) : "");
}
// ---- remote admin of a repeater that is already up (over the air, logged in with the saved admin password)
function adminHtml(n) {
  return `<details class="admin" id="dAdmin"><summary>Remote admin (over the air)</summary>
    ${n.has_password ? "" : `<p class="callout small">Save the repeater's <b>admin</b> password above first.</p>`}
    <p class="muted small">Each action logs in and sends console commands over the mesh. A read takes about ten round trips:
      up to a minute or two at a distance. Saving a change takes manual control of MeshCore for you (its automatic replies pause
      until you hand back, or 10 minutes idle).</p>
    <div class="form row3"><button class="btn small" id="aRead" type="button">Read settings</button><span id="aStatus" class="small muted" role="status"></span></div>
    <div id="aForm" class="hidden">
      <div class="form row3">
        <label>Name <input id="aName" maxlength="31"></label>
        <label>Latitude <input id="aLat" type="number" step="any"></label>
        <label>Longitude <input id="aLon" type="number" step="any"></label>
        <label>TX power (dBm) <input id="aTx" type="number" min="1" max="22"></label>
        <label>Advert every (min, 0 = off) <input id="aAdv" type="number" min="0" max="240"></label>
      </div>
      <details><summary class="small">Radio settings (careful)</summary>
        <p class="callout bad small">A wrong radio setting takes the repeater off your mesh, and you can't reach it over the air to fix it:
          you'd have to bring it down and use USB. <b>Change the repeater first, then your companion</b> (Radio tab) to the same preset:
          once the companion has moved, it can no longer reach the repeater to change it.</p>
        <div class="form row3">
          <label>Preset <select id="aPreset"></select></label>
          <label>Frequency (MHz) <input id="aFreq" type="number" step="0.001"></label>
          <label>Bandwidth (kHz) <select id="aBw"></select></label>
          <label>SF <input id="aSf" type="number" min="5" max="12"></label>
          <label>CR <input id="aCr" type="number" min="5" max="8"></label>
        </div>
      </details>
      <div class="form row3">
        <button class="btn small primary" id="aSave" type="button">Save changes</button>
        <button class="btn small" id="aClock" type="button" title="Set its clock from this computer">Sync clock</button>
        <button class="btn small" id="aAdvert" type="button">Send advert now</button>
        <button class="btn small" id="aReboot" type="button">Reboot</button>
      </div>
      <details><summary class="small">Change a password</summary>
        <p class="callout bad small">If you mistype the new <b>admin</b> password you're locked out of the repeater until you bring it down and reset it over USB.
          LoRaRead saves the new admin password as this repeater's login and checks it by logging in again.</p>
        <div class="form row3">
          <label>Password <select id="aWhich"><option value="admin">admin</option><option value="guest">guest</option></select></label>
          <label>New password <input id="aPw1" type="password" maxlength="15" autocomplete="new-password"></label>
          <label>Type it again <input id="aPw2" type="password" maxlength="15" autocomplete="new-password"></label>
        </div>
        <label class="chk small"><input type="checkbox" id="aUnderstood"> I've written it down, and I understand a wrong admin password locks me out</label>
        <div class="form row3"><button class="btn small" id="aPwSave" type="button">Change password</button></div>
      </details>
    </div>
  </details>`;
}
// writes need manual control of this network; take it, as the USB repeater setup does, and say so
async function ensureManual() {
  if (isManual()) return;
  S.mode = await api("/api/mode", { method: "POST", body: { manual: true } }); renderMode();
  toast(`Took manual control of ${NET_NAMES[S.net] || "this network"}: its automatic replies pause until you hand back (or 10 min idle)`);
}
function wireAdmin(id) {
  if (!$("#aRead")) return;
  const url = `/api/meshcore/repeaters/${encodeURIComponent(id)}`, status = $("#aStatus");
  const busy = (on, text) => { $$("#dAdmin button").forEach((b) => (b.disabled = on)); status.textContent = text || ""; };
  const fill = (d) => {
    $("#aName").value = d.name; $("#aLat").value = d.lat; $("#aLon").value = d.lon; $("#aTx").value = d.tx_power;
    $("#aAdv").value = d.advert_interval ?? ""; $("#aFreq").value = d.freq; $("#aSf").value = d.sf; $("#aCr").value = d.cr;
    $("#aBw").innerHTML = d.bandwidths.map((b) => `<option ${b === d.bw ? "selected" : ""}>${b}</option>`).join("");
    const same = (p) => p.freq === d.freq && p.bw === d.bw && p.sf === d.sf && p.cr === d.cr;
    $("#aPreset").innerHTML = `<option value="">keep as read${d.presets.some(same) ? ` (${esc(d.presets.find(same).name)})` : ""}</option>`
      + d.presets.map((p, i) => `<option value="${i}">${esc(p.name)} – ${p.freq} MHz, BW ${p.bw}, SF${p.sf}, CR${p.cr}</option>`).join("");
    $("#aPreset").onchange = (e) => { const p = d.presets[e.target.value] || d;
      $("#aFreq").value = p.freq; $("#aBw").value = String(p.bw); $("#aSf").value = p.sf; $("#aCr").value = p.cr; };
    S.adminRead = d;
    status.textContent = `${d.board || "?"}, firmware ${d.version || "?"}${d.clock ? `, its clock: ${d.clock}` : ""}`;
    $("#aForm").classList.remove("hidden");
  };
  const read = async () => {
    busy(true, "Reading over the air…");
    try { fill(await api(url + "/settings")); } catch (e) { status.textContent = e.message; } finally { busy(false, status.textContent); }
  };
  $("#aRead").onclick = read;
  $("#aSave").onclick = async () => {
    const d = S.adminRead || {}, radioChanged = [["aFreq", "freq"], ["aBw", "bw"], ["aSf", "sf"], ["aCr", "cr"]].some(([el, k]) => +$("#" + el).value !== +d[k]);
    if (radioChanged && !confirmInline("Change the repeater's radio settings? It restarts on the new settings. Then set your companion to the same preset on the Radio tab, or you'll lose touch with the repeater. A wrong setting can only be fixed over USB.")) return;
    const changes = { name: $("#aName").value.trim(), lat: $("#aLat").value, lon: $("#aLon").value, tx_power: $("#aTx").value,
      advert_interval: $("#aAdv").value, ...(radioChanged ? { freq: $("#aFreq").value, bw: $("#aBw").value, sf: $("#aSf").value, cr: $("#aCr").value } : {}) };
    busy(true, "Writing over the air…");
    try {
      await ensureManual();
      const r = await api(url + "/settings", { method: "POST", body: { changes } });
      toast(r.applied.length ? `Changed ${r.applied.map((a) => a.field).join(", ")}` : "Nothing to change");
      if (r.settings) fill(r.settings);
      else status.textContent = "The repeater is restarting on the new radio settings. Now set your companion to the same preset on the Radio tab.";
    } catch (e) { status.textContent = e.message; } finally { busy(false, status.textContent); }
  };
  const action = (name, ask, done) => async () => {
    if (ask && !confirmInline(ask)) return;
    busy(true, "Sending…");
    try { await ensureManual(); const r = await api(`${url}/${name}`, { method: "POST", body: {} }); toast(done); status.textContent = r.reply || done; }
    catch (e) { status.textContent = e.message; } finally { busy(false, status.textContent); }
  };
  $("#aClock").onclick = action("clock", null, "Clock synced");
  $("#aAdvert").onclick = action("advert", null, "Advert sent");
  $("#aReboot").onclick = action("reboot", "Reboot the repeater? It's off the air for a few seconds.", "Rebooting");
  $("#aPwSave").onclick = async () => {
    const which = $("#aWhich").value, password = $("#aPw1").value, confirm = $("#aPw2").value;
    if (password !== confirm) return toast("The two passwords don't match", true);
    if (!$("#aUnderstood").checked) return toast("Tick the box first", true);
    busy(true, "Changing the password over the air…");
    try {
      await ensureManual();
      const r = await api(url + "/password", { method: "POST", body: { which, password, confirm, understood: true } });
      $("#aPw1").value = $("#aPw2").value = ""; $("#aUnderstood").checked = false;
      status.textContent = which === "admin" ? (r.verified ? "Admin password changed, saved, and checked by logging in again."
        : "The repeater accepted the new admin password and it's saved, but logging in again got no answer. Try Read settings in a moment.")
        : "Guest password changed.";
      toast("Password changed");
    } catch (e) { status.textContent = e.message; } finally { busy(false, status.textContent); }
  };
}
function wireMcNodeControls(id) {
  const post = async (path, body, done) => {
    try { const n = await api(`/api/nodes/${encodeURIComponent(id)}/${path}`, { method: "POST", body }); S.nodes.set(id, { ...S.nodes.get(id), ...n }); toast(done); renderNodesAll(); openNode(id, true); }
    catch (e) { toast(e.message, true); }
  };
  const c = $("#dContact"); if (c) c.onclick = () => post("contact", { action: c.dataset.action }, c.dataset.action === "add" ? "Added to the radio's contacts" : "Removed from the radio");
  const save = $("#dPassSave"); if (save) save.onclick = () => post("password", { password: $("#dPass").value }, "Login saved");
  const clear = $("#dPassClear"); if (clear) clear.onclick = () => post("password", { password: null }, "Login forgotten");
  wireAdmin(id);
}
function linkCell(id) { const sg = nodeSignal(id); return `${sigHtml(sg)} <span class="muted small">${esc(sigTitle(sg))}</span>`; }
function closeDrawer() { $("#drawer").classList.add("hidden"); S.drawerNode = null; }
$("#drawerClose").onclick = closeDrawer;
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

async function traceroute(id) {
  try { await api("/api/traceroute", { method: "POST", body: { dest: id } }); toast(`Traceroute sent to ${nodeName(id)} – waiting for reply…`); }
  catch (e) { toast(e.message, true); }
}
async function ping(id) {
  try { await api("/api/ping", { method: "POST", body: { dest: id } }); toast(`Ping sent to ${nodeName(id)} – waiting for its ACK…`); }
  catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- signal level (0-5) from the last ping/traceroute
// SNR is scored against the modem preset's demodulation floor (LongFast ≈ -17.5 dB), RSSI in dBm; the weaker one wins.
// A traceroute uses its weakest hop (both directions). A ping's SNR/RSSI is measured by this radio on the ACK's last hop.
const SIG_COLORS = ["#f2647a", "#ff8a4c", "#f5b84a", "#d8dd55", "#93e07a", "#3fd18a"];
const SIG_WORDS = ["no answer", "very weak", "weak", "fair", "good", "excellent"];
const SNR_FLOOR = { SHORT_TURBO: -7.5, SHORT_FAST: -7.5, SHORT_SLOW: -10, MEDIUM_FAST: -12.5, MEDIUM_SLOW: -15,
  LONG_FAST: -17.5, LONG_MODERATE: -17.5, LONG_TURBO: -17.5, LONG_SLOW: -20, VERY_LONG_SLOW: -20,
  SF5: -2.5, SF6: -5, SF7: -7.5, SF8: -10, SF9: -12.5, SF10: -15, SF11: -17.5, SF12: -20 };
function snrFloor() { const p = S.status && S.status.radio && S.status.radio.modem_preset; return SNR_FLOOR[p] ?? -17.5; }
// Every hop of a traceroute with the SNR measured by the receiving node ("out" = towards the node, "back" = to the base station)
function traceHops(r) {
  if (!r) return [];
  const out = [];
  [[r.route, r.snr_towards, "out"], [r.route_back, r.snr_back, "back"]].forEach(([path, snrs, dir]) => {
    (path || []).slice(0, -1).forEach((from, i) => {
      const snr = (snrs || [])[i];
      if (snr != null && snr > -32) out.push({ from, to: path[i + 1], snr, dir });  // -32 = unknown (old rows)
    });
  });
  return out;
}
function weakestHop(r) { const h = traceHops(r); return h.length ? h.reduce((a, b) => (b.snr < a.snr ? b : a)) : null; }
function snrLevel(snr) {
  if (snr == null) return null;
  const f = snrFloor();
  return snr >= f + 22.5 ? 5 : snr >= f + 17.5 ? 4 : snr >= f + 12.5 ? 3 : snr >= f + 7.5 ? 2 : 1;
}
const rssiLevel = (r) => r == null ? null : r >= -100 ? 5 : r >= -110 ? 4 : r >= -118 ? 3 : r >= -125 ? 2 : 1;  // LongFast sensitivity ≈ -134 dBm
const selfId = () => (S.status && S.status.radio && S.status.radio.my_id) || null;
const isDirectRoute = (r) => !!r && (r.route || []).length === 2 && (r.route_back || []).length <= 2;
// Signal of a node = its WEAKEST HOP on the way to/from the base station (that's the link that decides whether it gets through).
//  traceroute: weakest of all hops it measured, both directions.
//  ping: measures only the last hop into the base station, so the hops from the node's last good traceroute count too.
//   (For a node heard directly, only a traceroute that also went direct: a relayed route isn't the ping's path.)
//  latest check failed: level 0.
function signalOf(p, trace, relayed) {
  if (!p) return null;
  if (!probeOk(p)) return { level: 0, probe: p };
  const cands = [];
  if (p.kind === "traceroute") {
    const w = p.weak_from ? { from: p.weak_from, to: p.weak_to, snr: p.snr } : weakestHop(p.route);
    cands.push({ snr: w ? w.snr : null, rssi: null, from: w && w.from, to: w && w.to, src: p });
  } else {
    cands.push({ snr: p.snr, rssi: p.rssi, from: p.hops ? null : p.node_id, to: selfId(), src: p, lastHop: !!p.hops });
    if (trace && trace.snr != null && (relayed || p.hops || isDirectRoute(trace.route)))
      cands.push({ snr: trace.snr, rssi: null, from: trace.weak_from, to: trace.weak_to, src: trace });
  }
  const lv = (c) => { const a = snrLevel(c.snr), b = rssiLevel(c.rssi); return a == null && b == null ? 3 : Math.min(a ?? 5, b ?? 5); };
  const w = cands.reduce((x, y) => (lv(y) < lv(x) || (lv(y) === lv(x) && (y.snr ?? 99) < (x.snr ?? 99)) ? y : x));
  return { level: lv(w), snr: w.snr, rssi: w.rssi, from: w.from, to: w.to, lastHop: w.lastHop, src: w.src, probe: p };
}
function nodeSignal(id) {
  const sm = S.probes && S.probes[id]; if (!sm) return null;
  const n = S.nodes.get(id);
  return signalOf(sm.last_done, sm.last_trace, !!(n && n.hops_away));
}
function hopLabel(sg) {
  if (!sg || !sg.level) return "";
  if (sg.lastHop) return `last hop → ${shortName(sg.to)}`;
  return sg.from && sg.to ? `${shortName(sg.from)} → ${shortName(sg.to)}` : "";
}
function sigTitle(sg) {
  if (!sg) return "Not checked yet – press Ping";
  if (sg.title) return sg.title;
  const p = sg.probe, when = ago(p.done_time || p.time);
  if (!sg.level) return `${SIG_WORDS[0]} – last ${p.kind} ${when}${p.error ? ` (${p.error})` : ""}`;
  const parts = [sg.snr != null ? `SNR ${(+sg.snr).toFixed(2)} dB` : "", sg.rssi != null ? `RSSI ${sg.rssi} dBm` : ""].filter(Boolean);
  const hop = sg.lastHop ? `the last hop into ${shortName(sg.to)} (the ping went via ${p.hops} relay${p.hops > 1 ? "s" : ""}; no traceroute yet to see the others)`
    : sg.from && sg.to ? `${nodeName(sg.from)} → ${nodeName(sg.to)}, heard by ${nodeName(sg.to)}` : "";
  const src = sg.src && sg.src !== p ? ` – measured by the traceroute ${ago(sg.src.done_time || sg.src.time)}; last ${p.kind} ✓ ${when}` : ` – last ${p.kind} ${when}`;
  return `Level ${sg.level}/5 ${SIG_WORDS[sg.level]} – weakest hop${hop ? ` ${hop}` : ""}: ${parts.join(", ") || "no SNR/RSSI reported"}${src}`;
}
function sigBars(level) {
  return `<svg viewBox="0 0 22 13" aria-hidden="true">${[0, 1, 2, 3, 4].map((i) => { const h = 3 + i * 2.5;
    return `<rect x="${i * 4.5}" y="${13 - h}" width="3.2" height="${h}" rx="0.6" fill="${level != null && i < level ? "currentColor" : "none"}" stroke="currentColor" stroke-width="0.8" opacity="${level != null && i < level ? 1 : 0.45}"/>`; }).join("")}</svg>`;
}
function sigHtml(sg, withDb = true) {
  const cls = sg ? `s${sg.level}` : "none";
  const direct = sg && sg.probe && sg.from === sg.probe.node_id && sg.to === selfId();
  const hop = sg && !direct ? hopLabel(sg) : "";
  const db = !withDb || !sg ? "" : !sg.level ? "no answer" : (sg.snr != null ? `${(+sg.snr).toFixed(1)} dB${sg.rssi != null ? ` · ${sg.rssi} dBm` : ""}` : sg.rssi != null ? `${sg.rssi} dBm` : "") + (hop ? ` · ${hop}` : "");
  return `<span class="sig ${cls}" title="${esc(sigTitle(sg))}" aria-label="${esc(sigTitle(sg))}">${sigBars(sg ? sg.level : null)}${db ? `<span class="db">${esc(db)}</span>` : ""}</span>`;
}

// ---------------------------------------------------------------- link checks (ping / traceroute)
const PROBE_TEXT = { ok: "reachable", reached: "reachable (key/channel error)", timeout: "no answer", pending: "waiting", abandoned: "interrupted by restart – not counted" };
const probeOk = (p) => p && (p.status === "ok" || p.status === "reached");
function probeClass(p) { return !p || p.status === "abandoned" ? "none" : p.status === "pending" ? "wait" : probeOk(p) ? "ok" : "bad"; }
function probeLabel(p) {
  if (!p) return "not checked";
  if (p.status === "pending") return `${p.kind} ${p.relayed ? "relayed, waiting" : "waiting"}…`;
  const what = probeOk(p) ? (p.kind === "ping" && p.rtt_s != null ? `✓ ${p.rtt_s.toFixed(1)}s` : "✓")
    : (p.status === "timeout" ? "✕ no answer" : `✕ ${p.status.replace("failed:", "").toLowerCase().replace(/_/g, " ")}`);
  return `${p.kind === "traceroute" ? "trace" : "ping"} ${what} · ${ago(p.done_time || p.time)}`;
}
function probeBadge(id) {
  const sm = S.probes && S.probes[id]; const p = sm && sm.last;
  const rate = sm && sm.total ? ` – ${sm.ok}/${sm.total} OK in 24h${sm.avg_rtt_s != null ? `, avg ${sm.avg_rtt_s}s` : ""}` : "";
  return `<span class="pb ${probeClass(p)}" title="${esc(((p && p.error) || "") + rate)}">${esc(probeLabel(p))}</span>`;
}
async function loadProbeSummary() {
  try {
    const r = await api("/api/probes/summary"); S.probes = r.nodes; S.probeState = r.state; S.meshLinks = r.links || []; renderMyNodes(); renderMeshLinks();
    if (S.activeTab === "nodes") renderNodes();
    applyGraphSignal();
    if (S.drawerDirty) { const id = S.drawerDirty; S.drawerDirty = null; openNode(id, true); }
    const st = r.state, el = $("#probeState");
    if (el) el.textContent = st.in_flight || st.queued ? `Checking… ${st.in_flight + st.queued} left.`
      : st.next_run ? `Next automatic check ${new Date(st.next_run * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.`
      : "Automatic checks are off (Settings).";
  } catch {}
}
let probeT = null;
function onProbe(p) {
  // a finished check changes the node's link level, and its ACK/reply updated last heard + SNR/RSSI:
  // refresh the probe summary (dashboard, Nodes, graph), the node list, and an open card for that node
  if (S.drawerNode === p.node_id) {
    if (p.status === "pending") loadNodeProbes(p.node_id); else S.drawerDirty = p.node_id;  // re-rendered after the summary loads
  }
  if (p.status !== "pending") scheduleNodeRefresh();
  clearTimeout(probeT); probeT = setTimeout(loadProbeSummary, 400);
  if (p.trigger !== "manual" || p.status === "pending") return;
  if (p.kind === "traceroute" && p.status === "ok") return;  // the 'traceroute' event already shows the route
  const ok = probeOk(p);
  toast(`${p.kind === "ping" ? "Ping" : "Traceroute"} ${nodeName(p.node_id)}: ${ok
    ? `reachable${p.rtt_s != null ? ` – ${p.rtt_s.toFixed(1)} s round trip` : ""}${p.hops != null ? `, ${p.hops} hop(s)` : ""}${p.snr != null ? `, SNR ${p.snr}` : ""}`
    : (PROBE_TEXT[p.status] || p.status) + (p.error ? ` (${p.error})` : "")}`, !ok);
}
// ---- hops between my own nodes (e.g. relay r1 <-> r2), measured by the receiving node, from traceroutes
function dirSig(d, from, to, down) {
  if (!d || d.snr == null) return null;
  const level = down ? 0 : snrLevel(d.snr);
  return { level, snr: d.snr, rssi: null,
    title: `${nodeName(from)} → ${nodeName(to)}, heard by ${nodeName(to)}: SNR ${(+d.snr).toFixed(2)} dB (level ${snrLevel(d.snr)}/5 ${SIG_WORDS[snrLevel(d.snr)]}), measured ${ago(d.time)}${down ? " – no answer through this hop since" : ""}` };
}
// per direction: traceroute SNR if we have one, otherwise the receiving node's own NeighborInfo report
const heardOf = (l, k) => (l.heard && l.heard[k]) || {};
const bestDir = (l, k) => (l[k] && l[k].snr != null) ? l[k] : (heardOf(l, k).neighborinfo || null);
function linkLevel(l) {
  if (l.down_since) return 0;
  const lv = ["a_to_b", "b_to_a"].map((k) => bestDir(l, k)).filter((d) => d && d.snr != null).map((d) => snrLevel(d.snr));
  return lv.length ? Math.min(...lv) : null;
}
function linkTime(l) {
  const ts = [l.a_to_b, l.b_to_a].filter(Boolean).map((d) => d.time);
  ["a_to_b", "b_to_a"].forEach((k) => { const h = heardOf(l, k); if (h.neighborinfo) ts.push(h.neighborinfo.time); if (h.relay) ts.push(h.relay.time); });
  return ts.length ? Math.max(...ts) : null;
}
// "neighbor-info −12.5 dB 3 h ago · relayed 14× in 24 h, last 5 min ago"
function heardHtml(h, from, to) {
  const bits = [];
  if (h.neighborinfo && h.neighborinfo.snr != null)
    bits.push(`<span title="${esc(nodeName(to))}'s own NeighborInfo report: it hears ${esc(nodeName(from))} directly">neighbor-info ${(+h.neighborinfo.snr).toFixed(1)} dB ${ago(h.neighborinfo.time)}</span>`);
  if (h.relay)
    bits.push(`<span title="${esc(nodeName(to))} rebroadcast 1-hop packets from ${esc(nodeName(from))} to this radio, so it heard them directly (no SNR for that hop)">relayed${h.relay.count_24h ? ` ${h.relay.count_24h}× in 24 h,` : ","} last ${ago(h.relay.time)}</span>`);
  return bits.length ? `<div class="mlink-x muted small">${bits.join(" · ")}</div>` : "";
}
function renderMeshLinks() {
  const box = $("#meshLinks"); if (!box) return;
  const links = S.meshLinks || [];
  if (!links.length) { box.innerHTML = `<p class="muted small">No hops between your nodes measured yet. Automatic checks traceroute relayed nodes, or press Traceroute all. Relays and NeighborInfo reports show up here too.</p>`; return; }
  box.innerHTML = links.map((l) => {
    const lvl = linkLevel(l), measured = linkTime(l);
    const overall = lvl == null ? null : { level: lvl, snr: null, title: lvl === 0 ? `No answer through this hop since ${new Date(l.down_since * 1000).toLocaleTimeString()}` : `Weaker direction: level ${lvl}/5 ${SIG_WORDS[lvl]}` };
    const row = (d, from, to, h) => {
      const ni = (!d || d.snr == null) && h.neighborinfo && h.neighborinfo.snr != null;
      const sg = dirSig(ni ? h.neighborinfo : d, from, to, false);
      const none = h.relay ? `<span class="muted" title="Heard (it relayed), but no traceroute or NeighborInfo SNR yet">heard, no SNR</span>` : `<span class="muted">not measured</span>`;
      return `<div class="mlink-d"><span>${esc(shortName(from))} → ${esc(shortName(to))} <span class="muted">(heard by ${esc(shortName(to))})</span></span>${sg ? (ni ? `<span><span class="muted small" title="from the receiving node's NeighborInfo report">NI</span> ${sigHtml(sg)}</span>` : sigHtml(sg)) : none}</div>${heardHtml(h, from, to)}`;
    };
    return `<div class="mlink"><div class="mlink-h"><b>${esc(nodeName(l.a))} ⇄ ${esc(nodeName(l.b))}</b><span>${sigHtml(overall, false)} <span class="muted small">${ago(measured)}</span></span></div>
      ${row(l.a_to_b, l.a, l.b, heardOf(l, "a_to_b"))}${row(l.b_to_a, l.b, l.a, heardOf(l, "b_to_a"))}
      ${l.down_since ? `<div class="down">✕ no answer through this hop since ${new Date(l.down_since * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} – showing the last values measured</div>` : ""}</div>`;
  }).join("");
}

// "BASE →(5.8) RLY1 →(-13.8) RLY2 | back: RLY2 →(-17.8) RLY1 →(6.0) BASE", the weakest hop highlighted
function routeHtml(r) {
  const w = weakestHop(r);
  const leg = (path, snrs, dir) => (path || []).map((id, i) => {
    if (!i) return esc(shortName(id));
    const snr = (snrs || [])[i - 1], known = snr != null && snr > -32;
    const weak = w && known && w.dir === dir && w.from === path[i - 1] && w.to === id;
    const arrow = `→<sub>${known ? (+snr).toFixed(1) : "?"}</sub>`;
    return `${weak ? `<b class="weak-hop" title="weakest hop: ${esc(nodeName(path[i - 1]))} → ${esc(nodeName(id))}, heard by ${esc(nodeName(id))}">` : ""} ${arrow} ${esc(shortName(id))}${weak ? "</b>" : ""}`;
  }).join("");
  const back = r.route_back && r.route_back.length ? ` <span class="muted">| back:</span> ${leg(r.route_back, r.snr_back, "back")}` : "";
  return `<div class="trace-route">${leg(r.route, r.snr_towards, "out")}${back}</div>`;
}

async function loadNodeProbes(id) {
  const box = $("#dProbes"); if (!box) return;
  let rows; try { rows = await api(`/api/probes?node=${encodeURIComponent(id)}&limit=12`); } catch (e) { box.innerHTML = `<p class="muted small">${esc(e.message)}</p>`; return; }
  if (box.dataset.node !== id) return;
  const done = rows.filter((r) => r.status !== "pending" && r.status !== "abandoned"), ok = done.filter(probeOk).length;
  box.innerHTML = rows.length ? `<p class="small muted" style="margin:0 0 4px">${ok} of the last ${done.length} checks reached it.</p>` + rows.map((r) => {
    const trace = r.kind === "traceroute" && r.route && r.route.route ? routeHtml(r.route) : "";
    const snr = r.snr == null ? "" : r.kind === "traceroute" ? ` · weakest SNR ${r.snr} dB` : ` · SNR ${r.snr}`;
    return `<div class="small probe-row"><span><span class="pb ${probeClass(r)}">${esc(r.kind)}</span> ${esc(PROBE_TEXT[r.status] || r.status.replace("failed:", "failed: "))}${r.rtt_s != null ? ` · ${r.rtt_s.toFixed(1)} s` : ""}${r.hops != null ? ` · ${r.hops} hop` : ""}${esc(snr)}${trace}</span><span class="muted">${fmtTime(r.time)}${r.trigger === "scheduled" ? " · auto" : ""}</span></div>`;
  }).join("") : `<p class="muted small">Never checked. Press Ping.</p>`;
}
async function probeAll(kind, group = "mine") {
  try { const r = await api("/api/probes/run", { method: "POST", body: { kind, group } }); toast(`${kind === "ping" ? "Pinging" : "Tracerouting"} ${r.queued.length} node(s), one at a time…`); loadProbeSummary(); }
  catch (e) { toast(e.message, true); }
}
$("#probeAllPing").onclick = () => probeAll("ping");
$("#probeAllTrace").onclick = () => probeAll("traceroute");
$("#probeFriendsPing").onclick = () => probeAll("ping", "friends");
$("#probeFriendsTrace").onclick = () => probeAll("traceroute", "friends");
setInterval(loadProbeSummary, 60000);
loadProbeSummary();

// ---------------------------------------------------------------- LLM console (every Ollama call)
S.llm = new Map(); S.llmLoaded = false; S.llmUnread = 0;
const LLM_OUTCOME = {
  sent: ["sent", "▶ sent to"], canned_fallback: ["warn", "▶ LLM failed – canned phrase sent to"],
  test: ["dim", "■ Settings test – nothing transmitted"],
};
function llmEntryHtml(c) {
  const st = c.status === "running" ? `<span class="tag run">waiting for Ollama<span class="dots"></span></span>`
    : c.status === "ok" ? `<span class="tag ok">✓ ${c.latency_s != null ? c.latency_s.toFixed(2) + " s" : "ok"}</span>`
    : `<span class="tag err">✕ ${esc(c.http_status ? "HTTP " + c.http_status : "error")}</span>`;
  const who = c.kind === "test" ? "Settings test" : c.kind === "command" ? `Status command from ${esc(c.peer_name || c.peer_id || "?")}` : `DM from ${esc(c.peer_name || c.peer_id || "?")}`;
  if (c.kind === "command") {
    const out = c.outcome ? (c.outcome === "sent" ? `<div class="ln sent">▶ sent to ${esc(c.peer_name || c.peer_id || "")}: “${esc(c.sent_text || "")}”</div>` : `<div class="ln warn">■ not sent (${esc(c.outcome)})</div>`) : "";
    return `<div class="ce-h"><span class="t">[${new Date(c.time * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" })}]</span><span class="k">${who}</span><span class="tag dim">no LLM</span><span class="t">#${c.id}</span></div>
      <div class="ln in"><span class="ar">◀</span>DM: “${esc(c.prompt || "")}”</div><div class="ln res"><span class="ar">←</span>answered by LoRaRead from its own data</div>${out}`;
  }
  const req = c.request || {}, msgs = req.messages || [], opts = req.options || {};
  const lines = [];
  lines.push(`<div class="ln in"><span class="ar">◀</span>${c.kind === "test" ? "test message" : "DM"}: “${esc(c.prompt || "")}”</div>`);
  lines.push(`<div class="ln req"><span class="ar">→</span>POST ${esc(c.host || "")}/api/chat · model ${esc(c.model || "?")} · ${msgs.length} message${msgs.length === 1 ? "" : "s"}${opts.num_predict ? ` · max ${opts.num_predict} tokens` : ""}</div>`);
  const sysOpen = $("#llmShowSys").checked;
  if (msgs.length) lines.push(`<details class="msgs" open><summary>request messages (${msgs.length})</summary>${msgs.map((m) => m.role === "system"
    // system prompt: a one-line preview, click to expand ("show system prompt" expands them all)
    ? `<details class="m sys"${sysOpen ? " open" : ""}><summary><span class="role">system</span><span class="sys-prev">${esc((m.content || "").slice(0, 90))}${(m.content || "").length > 90 ? "…" : ""}</span><span class="sys-hint"> (${(m.content || "").length} chars – click to ${sysOpen ? "collapse" : "expand"})</span></summary><div class="sys-body">${esc(m.content)}</div></details>`
    : `<div class="m"><span class="role">${esc(m.role)}</span>${esc(m.content)}</div>`).join("")}</details>`);
  if (c.status === "running") lines.push(`<div class="ln warn"><span class="ar">←</span>waiting<span class="dots"></span></div>`);
  else if (c.status === "ok") {
    const s = c.stats || {};
    const parts = [s.load_s ? `load ${s.load_s.toFixed(2)} s` : "", s.prompt_tokens != null ? `prompt ${s.prompt_tokens} tok` : "",
      s.reply_tokens != null ? `reply ${s.reply_tokens} tok` : "", s.done_reason ? s.done_reason : ""].filter(Boolean).join(" · ");
    lines.push(`<div class="ln res"><span class="ar">←</span>${c.http_status || 200} in ${c.latency_s != null ? c.latency_s.toFixed(2) : "?"} s${parts ? ` (${parts})` : ""}</div>`);
    lines.push(`<div class="ln out">“${esc(c.response || "")}”</div>`);
    if (s.blocked) lines.push(s.blocked.where === "dm"
      ? `<div class="ln bad"><span class="ar">⛔</span>topic rule: the DM mentioned “${esc(s.blocked.matched)}” – the LLM was not asked; a fixed redirect was sent</div>`
      : `<div class="ln bad"><span class="ar">⛔</span>topic rule: first reply “${esc(s.blocked.first_reply)}” mentioned “${esc(s.blocked.matched)}” – ${s.blocked.fixed_by === "retry" ? "asked again without history with the rule stressed" : "replaced with a fixed redirect"}</div>`);
    if (s.retry) lines.push(`<div class="ln warn"><span class="ar">↻</span>first reply “${esc(s.retry.first_reply)}” ${s.retry.repeated.startsWith("(") ? esc(s.retry.repeated) : `repeated an earlier reply (“${esc(s.retry.repeated)}”)`} – asked again without history${s.retry.used_second ? "" : " (no better answer, kept the first)"}</div>`);
    if (s.trimmed) lines.push(`<div class="ln warn"><span class="ar">✂</span>trimmed ${s.raw_bytes} → ${s.bytes} bytes to fit the radio's ${(S.status && S.status.max_text_bytes) || 200}-byte limit</div>`);
  } else if (c.status === "error") lines.push(`<div class="ln bad"><span class="ar">←</span>${esc(c.error || "error")}${c.latency_s != null ? ` (after ${c.latency_s.toFixed(2)} s)` : ""}</div>`);
  if (c.outcome) {
    const [cls, label] = LLM_OUTCOME[c.outcome] || ["warn", `■ not sent (${c.outcome.replace("skipped:", "")} mode was switched on)`];
    const to = c.outcome === "sent" || c.outcome === "canned_fallback" ? ` ${esc(c.peer_name || c.peer_id || "")}: “${esc(c.sent_text || "")}”` : "";
    lines.push(`<div class="ln ${cls}">${label}${to}</div>`);
  }
  return `<div class="ce-h"><span class="t">[${new Date(c.time * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" })}]</span><span class="k">${who}</span>${st}<span class="t">#${c.id}</span></div>${lines.join("")}`;
}
function llmVisible(c) { return !$("#llmErrorsOnly").checked || c.status === "error" || c.outcome === "canned_fallback"; }
function renderLlmEntry(c, append) {
  const box = $("#llmConsole"); if (!box) return;
  let el = box.querySelector(`.ce[data-id="${c.id}"]`);
  if (!llmVisible(c)) { if (el) el.remove(); return; }
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  if (!el) { el = document.createElement("div"); el.className = "ce"; el.dataset.id = c.id; if (append !== false) { box.querySelector(".empty")?.remove(); box.appendChild(el); } }
  const open = el.querySelector("details.msgs"); const wasOpen = open ? open.open : true;
  const sysEl = el.querySelector("details.sys"); const sysWas = sysEl ? sysEl.open : null;
  el.innerHTML = llmEntryHtml(c);
  const d = el.querySelector("details.msgs"); if (d) d.open = wasOpen;
  const s2 = el.querySelector("details.sys"); if (s2 && sysWas !== null) s2.open = sysWas;  // keep what the user clicked
  if ($("#llmFollow").checked && (nearBottom || c.status === "running")) box.scrollTop = box.scrollHeight;
}
function renderLlmInfo() {
  const st = S.status || {}, llm = st.llm || {}, mode = (st.mode || {}).effective;
  const off = mode && mode !== "llm" ? ` · <span style="color:var(--warn)">LLM replies are off right now (mode: ${esc(mode)}) – only Settings tests will appear</span>` : "";
  $("#llmInfo").innerHTML = `Model <b>${esc(llm.model || (S.settings && S.settings.ollama_model) || "?")}</b>${llm.last_error ? ` · <span style="color:var(--bad)">last error: ${esc(llm.last_error)}</span>` : llm.last_latency_s ? ` · last reply ${llm.last_latency_s} s` : ""}${off}`;
}
function renderLlmAll() {
  const box = $("#llmConsole");
  const list = [...S.llm.values()].sort((a, b) => a.id - b.id).filter(llmVisible);
  box.innerHTML = list.length ? "" : `<div class="empty">No LLM calls yet. When a DM arrives in LLM mode, the request to Ollama and its answer appear here live.</div>`;
  list.forEach((c) => renderLlmEntry(c));
  $("#llmCount").textContent = `${S.llm.size} call(s) loaded`;
  box.scrollTop = box.scrollHeight;
}
async function loadLlmConsole() {
  renderLlmInfo();
  try { const rows = await api("/api/llm/calls?limit=200"); S.llm = new Map(rows.map((c) => [c.id, c])); S.llmLoaded = true; renderLlmAll(); }
  catch (e) { $("#llmConsole").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}
function onLlmCall(c) {
  const isNew = !S.llm.has(c.id);
  S.llm.set(c.id, c);
  if (S.activeTab === "llm" && S.llmLoaded) { renderLlmEntry(c); $("#llmCount").textContent = `${S.llm.size} call(s) loaded`; renderLlmInfo(); }
  else if (isNew) { S.llmUnread++; renderLlmBadge(); }
}
function renderLlmBadge() { const b = $("#llmBadge"); b.textContent = S.llmUnread; b.classList.toggle("hidden", !S.llmUnread); }
$("#llmErrorsOnly").onchange = renderLlmAll;
$("#llmShowSys").onchange = (e) => $$("#llmConsole details.sys").forEach((d) => (d.open = e.target.checked));
// keep each system prompt's "click to expand/collapse" hint in step with its state
$("#llmConsole").addEventListener("toggle", (e) => {
  const d = e.target; if (!d.classList || !d.classList.contains("sys")) return;
  const h = d.querySelector(".sys-hint"); if (h) h.textContent = h.textContent.replace(/click to \w+/, `click to ${d.open ? "collapse" : "expand"}`);
}, true);
$("#llmShowReq").onchange = (e) => $("#llmConsole").classList.toggle("hide-req", !e.target.checked);
$("#llmReload").onclick = loadLlmConsole;

function onTraceroute(d) {
  const w = weakestHop(d);
  toast(`Traceroute to ${nodeName(d.target)}: ${d.route.map(shortName).join(" → ")}${w ? ` – weakest hop ${shortName(w.from)} → ${shortName(w.to)} ${(+w.snr).toFixed(1)} dB` : ""}`, w ? snrLevel(w.snr) <= 1 : false);
  if (S.activeTab === "graph") scheduleGraph();
}

// ---------------------------------------------------------------- messages
async function loadConvs() {
  try { S.convs = await api("/api/conversations"); } catch { return; }
  const ch = S.convs.filter((c) => c.kind === "channel"), dm = S.convs.filter((c) => c.kind === "dm");
  const item = (key, name, sub, count) => `<div class="conv ${S.conv === key ? "active" : ""}" data-key="${esc(key)}"><div><div class="n">${esc(name)}</div>${sub ? `<div class="sub">${esc(sub)}</div>` : ""}</div><span class="c">${count ?? ""}</span></div>`;
  $("#convList").innerHTML = item("all", "All messages", "", "") +
    `<div class="conv-sep">Channels</div>` + (ch.length ? ch.map((c) => item(c.key, c.channel === 0 ? (isMC() ? "Public channel" : "Primary (LongFast)") : `Channel ${c.channel}`, ago(c.last_time), c.count)).join("") : `<div class="muted small" style="padding:6px">none yet</div>`) +
    `<div class="conv-sep">Direct messages</div>` + (dm.length ? dm.map((c) => item(c.key, nodeName(c.peer), `${c.peer} · ${ago(c.last_time)}`, c.count)).join("") : `<div class="muted small" style="padding:6px">none yet</div>`);
  $$("#convList .conv").forEach((el) => (el.onclick = () => { S.conv = el.dataset.key; loadConvs(); loadThread(); }));
  fillDestSelect();
}
function convTitle(key) {
  if (key === "all") return "All messages";
  const [k, v] = key.split(":");
  return k === "ch" ? (v === "0" ? (isMC() ? "Public channel" : "Primary channel (LongFast)") : `Channel ${v}`) : `DM · ${nodeName(v)}`;
}
async function loadThread() {
  $("#threadTitle").textContent = convTitle(S.conv);
  const q = $("#msgSearch").value.trim();
  let rows;
  try { rows = await api(`/api/messages?conv=${encodeURIComponent(S.conv)}&limit=500${q ? `&search=${encodeURIComponent(q)}` : ""}`); } catch (e) { return toast(e.message, true); }
  const body = $("#thread"); body.innerHTML = "";
  let lastDay = null;
  for (const m of rows) {
    const day = fmtDate(m.rx_time);
    if (day !== lastDay) { body.insertAdjacentHTML("beforeend", `<div class="day-sep">${day}</div>`); lastDay = day; }
    body.appendChild(bubble(m));
  }
  body.scrollTop = body.scrollHeight;
  fillDestSelect();
}
function bubble(m) {
  const el = document.createElement("div");
  el.className = `bubble ${m.direction} ${m.source || ""}`; el.dataset.id = m.id;
  const who = m.direction === "out" ? `me${m.source && m.source !== "manual" ? ` (${m.source})` : ""}` : m.sender_name || nodeName(m.from_id);
  const target = m.is_dm ? (m.direction === "out" ? `→ ${nodeName(m.to_id)}` : "DM") : `ch ${m.channel}`;
  const sig = m.direction === "in" ? [m.snr != null ? `SNR ${m.snr}` : "", m.hops != null ? `${m.hops} hop` : "", m.via_mqtt ? "MQTT" : ""].filter(Boolean).join(" · ") : "";
  const st = m.direction === "out" ? `<span class="st ${(m.status || "").split(":")[0]}" title="${esc(m.status)}">${esc((m.status || "").split(":")[0])}</span>` : replyTag(m);
  el.innerHTML = `<div class="h"><b data-peer="${esc(m.direction === "in" ? m.from_id : m.to_id)}">${esc(who)}</b><span>${target}</span><span>${fmtTime(m.rx_time)}</span><span>${sig}</span>${st}</div><div class="txt">${esc(m.text)}</div>`;
  el.querySelector("b").onclick = (e) => { const p = e.target.dataset.peer; if (p && p !== "^all" && p !== "null") openNode(p); };
  return el;
}
function msgInConv(m, conv) {
  if (conv === "all") return true;
  const [k, v] = conv.split(":");
  if (k === "ch") return !m.is_dm && String(m.channel) === v;
  return m.is_dm && (m.from_id === v || m.to_id === v);
}
function onMessage(m) {
  if (m.direction === "in") {
    if (S.activeTab !== "messages") { S.unread++; renderUnread(); }
    if (m.is_dm) toast(`DM from ${m.sender_name || nodeName(m.from_id)}: ${m.text}`);
  }
  if (S.activeTab === "messages") {
    if (msgInConv(m, S.conv) && !$("#msgSearch").value) {
      const body = $("#thread"); const near = body.scrollHeight - body.scrollTop - body.clientHeight < 80;
      body.appendChild(bubble(m)); if (near) body.scrollTop = body.scrollHeight;
    }
    clearTimeout(onMessage._t); onMessage._t = setTimeout(loadConvs, 800);
  }
}
const REPLY_LABELS = {
  queued: ["queued", "replying…"], replied: ["replied", "auto-replied"], deferred: ["deferred", "reply after cooldown"],
  batched: ["", "covered by next reply"], "replied:llm_failed": ["failed", "LLM failed - canned reply sent"], "skipped:manual": ["manual", "manual mode – no auto-reply"],
  "skipped:off": ["", "log-only mode"], "skipped:filter": ["", "not on reply list"], "skipped:mqtt": ["", "via MQTT – not replied"], failed: ["failed", "reply failed"],
};
function replyTag(m) {
  if (!m.is_dm || m.direction !== "in" || !m.reply_status) return "";
  const [cls, label] = REPLY_LABELS[m.reply_status] || ["", m.reply_status];
  return `<span class="rs ${cls}" title="${esc(m.reply_status)}">${esc(label)}</span>`;
}
function updateReplyStatus(id, rs) {
  const b = $(`#thread .bubble[data-id="${id}"] .h`); if (!b) return;
  const old = b.querySelector(".rs"); if (old) old.remove();
  b.insertAdjacentHTML("beforeend", replyTag({ is_dm: 1, direction: "in", reply_status: rs }));
}
function updateBubbleStatus(id, status) {
  const el = $(`#thread .bubble[data-id="${id}"] .st`);
  if (el) { const s = status.split(":")[0]; el.className = `st ${s}`; el.textContent = s; el.title = status; }
}
function renderUnread() { const b = $("#unreadBadge"); b.textContent = S.unread; b.classList.toggle("hidden", !S.unread); }
let searchT; $("#msgSearch").oninput = () => { clearTimeout(searchT); searchT = setTimeout(loadThread, 300); };

function fillDestSelect() {
  const sel = $("#composeDest"); const cur = sel.value;
  const chans = [...new Set([0, ...S.convs.filter((c) => c.kind === "channel").map((c) => c.channel)])].sort();
  const nodes = [...S.nodes.values()].filter((n) => !n.is_self).sort((a, b) => (b.is_mine || 0) - (a.is_mine || 0) || (b.is_friend || 0) - (a.is_friend || 0) || (b.last_seen || 0) - (a.last_seen || 0));
  sel.innerHTML = chans.map((c) => `<option value="ch:${c}">Broadcast · ch ${c}${c === 0 ? (isMC() ? " (Public)" : " (LongFast)") : ""}</option>`).join("") +
    `<optgroup label="Direct message">${nodes.map((n) => `<option value="dm:${esc(n.node_id)}">${n.is_mine ? "★ " : n.is_friend ? "◆ " : ""}${esc(n.long_name || n.node_id)}</option>`).join("")}</optgroup>`;
  if (S.conv !== "all" && [...sel.options].some((o) => o.value === S.conv)) sel.value = S.conv;
  else if (S.conv.startsWith("dm:")) { sel.insertAdjacentHTML("beforeend", `<option value="${esc(S.conv)}">${esc(nodeName(S.conv.slice(3)))}</option>`); sel.value = S.conv; }
  else if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
}
$("#composeText").oninput = () => {
  const n = enc.encode($("#composeText").value).length, max = S.status ? S.status.max_text_bytes : 200;
  const b = $("#byteCount"); b.textContent = `${n}/${max}`; b.classList.toggle("over", n > max);
};
$("#compose").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("#composeText").value.trim(); if (!text) return;
  const [k, v] = $("#composeDest").value.split(":");
  const body = k === "dm" ? { text, dest: $("#composeDest").value.slice(3), channel: 0 } : { text, dest: "^all", channel: +v };
  try { await api("/api/send", { method: "POST", body }); $("#composeText").value = ""; $("#composeText").oninput(); }
  catch (err) { toast(err.message, true); }
};
$("#threadExport").onclick = () => { showTab("export"); $("#exConv").value = S.conv; };

// ---------------------------------------------------------------- graph
let graphT; function scheduleGraph() { clearTimeout(graphT); graphT = setTimeout(loadGraph, 1500); }
$$("#graphLayout button").forEach((b) => (b.onclick = () => { S.graphLayout = b.dataset.l; $$("#graphLayout button").forEach((x) => x.classList.toggle("active", x === b)); loadGraph(); }));
$("#graphDays").onchange = loadGraph; $("#graphMineOnly").onchange = loadGraph; $("#graphRefresh").onclick = loadGraph;

async function loadGraph() {
  let g; try { g = await api(`/api/graph?days=${$("#graphDays").value}`); } catch (e) { return toast(e.message, true); }
  let nodes = g.nodes, edges = g.edges;
  if ($("#graphMineOnly").checked) {
    const keep = new Set(nodes.filter((n) => n.is_mine || n.is_self).map((n) => n.node_id));
    edges = edges.filter((e) => keep.has(e.source) || keep.has(e.target));
    edges.forEach((e) => { keep.add(e.source); keep.add(e.target); });
    nodes = nodes.filter((n) => keep.has(n.node_id));
  }
  const els = [
    ...nodes.map((n) => ({ data: { id: n.node_id, label: n.short_name || n.node_id.slice(-4), full: n.long_name || n.node_id,
      kind: n.is_self ? "self" : n.is_mine ? "mine" : n.is_friend ? "friend" : "other", hops: n.hops_away, lat: n.lat, lon: n.lon, fresh: freshness(n) } })),
    ...edges.map((e) => ({ data: { id: `${e.source}|${e.target}`, source: e.source, target: e.target, src: e.sources.includes("direct") ? "direct" : e.sources.includes("traceroute") ? "traceroute" : e.sources.includes("neighborinfo") ? "neighborinfo" : e.sources[0],
      km: e.distance_km, snr: e.snr, sources: e.sources.join(", "),
      label: [e.distance_km != null ? fmtDist(e.distance_km) : "", e.snr != null ? `${(+e.snr).toFixed(1)} dB` : ""].filter(Boolean).join(" · ") } })),
  ];
  if (!S.cy) {
    S.cy = cytoscape({
      container: $("#cy"), minZoom: 0.1, maxZoom: 4,
      style: [
        { selector: "node", style: { "background-color": "#7c8b96", label: "data(label)", color: "#e6eef3", "font-size": 11, "text-valign": "bottom", "text-margin-y": 4, width: 16, height: 16, "border-width": 2, "border-color": "#0f1418" } },
        { selector: "node[kind='mine']", style: { "background-color": "#f5c84a", width: 22, height: 22 } },
        { selector: "node[kind='friend']", style: { "background-color": "#4fd1c5", shape: "diamond", width: 22, height: 22 } },
        { selector: "node[kind='self']", style: { "background-color": "#ff7b5c", width: 28, height: 28, "font-weight": "bold" } },
        { selector: "node[fresh='off']", style: { opacity: 0.55 } },
        ...SIG_COLORS.map((c, i) => ({ selector: `node[sig = ${i}]`, style: { "border-color": c, "border-width": 4 } })),
        { selector: "node[siglabel]", style: { label: "data(siglabel)", "text-wrap": "wrap" } },
        ...SIG_COLORS.map((c, i) => ({ selector: `edge[sig = ${i}]`, style: { "line-color": c, width: 3.5, "line-style": "solid" } })),
        { selector: "edge", style: { width: 1.6, "line-color": "#3fb6ff", "curve-style": "bezier", label: "data(label)", "font-size": 9, color: "#8698a5", "text-rotation": "autorotate", "text-background-color": "#161d23", "text-background-opacity": 0.85, "text-background-padding": 1 } },
        { selector: "edge[src='direct']", style: { "line-color": "#67e8a5", width: 2.2 } },
        { selector: "edge[src='traceroute']", style: { "line-color": "#c78bff", "line-style": "dashed" } },
        { selector: "edge[src='relay']", style: { "line-color": "#e0a25a", "line-style": "dotted", width: 2 } },
        { selector: ":selected", style: { "border-color": "#fff", "line-color": "#fff" } },
      ],
    });
    S.cy.on("tap", "node", (ev) => graphInfoNode(ev.target.id()));
    S.cy.on("tap", "edge", (ev) => graphInfoEdge(ev.target.data()));
    S.cy.on("tap", (ev) => { if (ev.target === S.cy) $("#graphInfo").classList.add("hidden"); });
  }
  S.cy.elements().remove(); S.cy.add(els);
  applyGraphSignal();
  runGraphLayout(g.self);
}
function applyGraphSignal() {
  if (!S.cy) return;
  S.cy.nodes().forEach((n) => {
    const sg = n.data("kind") === "self" ? null : nodeSignal(n.id());
    if (sg) n.data({ sig: sg.level, siglabel: `${n.data("label")}\n${"▮".repeat(sg.level)}${"▯".repeat(5 - sg.level)}` });
    else { n.removeData("sig"); n.removeData("siglabel"); }
  });
  const byPair = new Map((S.meshLinks || []).map((l) => [[l.a, l.b].sort().join("|"), l]));
  S.cy.edges().forEach((e) => {
    const l = byPair.get([e.data("source"), e.data("target")].sort().join("|")), lv = l ? linkLevel(l) : null;
    if (lv != null) e.data({ sig: lv }); else e.removeData("sig");
  });
}
function runGraphLayout(selfId) {
  const cy = S.cy, L = S.graphLayout;
  if (L === "hops") {
    cy.layout({ name: "concentric", concentric: (n) => n.data("kind") === "self" ? 100 : 50 - (n.data("hops") ?? 8) * 5, levelWidth: () => 5, minNodeSpacing: 30, animate: false }).run();
  } else if (L === "geo") {
    const pos = cy.nodes().filter((n) => n.data("lat") != null);
    if (!pos.length) { toast("No node positions yet – using force layout"); S.graphLayout = "cose"; return runGraphLayout(selfId); }
    const lat0 = pos.map((n) => n.data("lat")).reduce((a, b) => a + b, 0) / pos.length;
    const k = Math.cos((lat0 * Math.PI) / 180);
    cy.nodes().forEach((n, i) => {
      if (n.data("lat") != null) n.position({ x: n.data("lon") * k * 4000, y: -n.data("lat") * 4000 });
      else n.position({ x: (i % 10) * 40, y: 99999 }); // parked; moved below
    });
    const bb = pos.boundingBox();
    cy.nodes().filter((n) => n.data("lat") == null).forEach((n, i) => n.position({ x: bb.x1 + (i % 12) * 45, y: bb.y2 + 80 + Math.floor(i / 12) * 40 }));
    cy.layout({ name: "preset", fit: true, padding: 40 }).run();
  } else {
    const kms = cy.edges().map((e) => e.data("km")).filter((v) => v != null);
    const maxKm = Math.max(1, ...kms);
    const lay = cy.layout({ name: "cose", animate: false, nodeRepulsion: () => 60000, padding: 30, randomize: true, componentSpacing: 120,
      nodeOverlap: 20, numIter: 2500, idealEdgeLength: (e) => e.data("km") != null ? 50 + 200 * Math.sqrt(e.data("km") / maxKm) : 120, edgeElasticity: () => 100 });
    lay.one("layoutstop", fitGraph);
    lay.run();
  }
  fitGraph();
}
function fitGraph() {
  const cy = S.cy; cy.resize(); cy.fit(undefined, 50);
  if (cy.zoom() > 1.6) { cy.zoom(1.6); cy.center(); }
}
function graphInfoNode(id) {
  const n = S.nodes.get(id) || { node_id: id };
  const box = $("#graphInfo"); box.classList.remove("hidden");
  box.innerHTML = `<b>${esc(n.long_name || id)}</b> <span class="muted">${esc(n.short_name || "")}</span><br><code>${esc(id)}</code><br>
    ${n.is_self ? "" : `<div style="margin:3px 0">${sigHtml(nodeSignal(id))}</div>`}
    Hops: ${n.hops_away ?? "–"} · SNR ${num(n.last_snr)} · ${fmtDist(n.distance_km)}<br>Battery: ${n.battery ?? "–"}% · heard ${ago(n.last_seen)}<br>
    <div style="margin-top:6px;display:flex;gap:6px"><button class="btn small" id="giOpen">Details</button><button class="btn small" id="giPing">Ping</button><button class="btn small" id="giTrace">Traceroute</button></div>`;
  $("#giOpen").onclick = () => openNode(id); $("#giTrace").onclick = () => traceroute(id); $("#giPing").onclick = () => ping(id);
}
function graphInfoEdge(d) {
  const box = $("#graphInfo"); box.classList.remove("hidden");
  box.innerHTML = `<b>${esc(nodeName(d.source))}</b> ↔ <b>${esc(nodeName(d.target))}</b><br>Distance: ${fmtDist(d.km)}<br>Best SNR: ${num(d.snr)} dB<br>Seen via: ${esc(d.sources)}`;
}

// ---------------------------------------------------------------- map
function loadMap() {
  if (!S.map) {
    S.map = L.map("map", { worldCopyJump: true }).setView([39.5, -98.35], 4);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap contributors" }).addTo(S.map);
    S.mapLayers = L.layerGroup().addTo(S.map);
    S.map.on("click", async (e) => {
      if (!e.originalEvent.altKey) return;
      try { await api("/api/settings", { method: "POST", body: { home_lat: +e.latlng.lat.toFixed(6), home_lon: +e.latlng.lng.toFixed(6) } }); toast("Home position set"); renderStats(); refreshNodes(); }
      catch (err) { toast(err.message, true); }
    });
    ["mapLinks", "mapTrails", "mapStale"].forEach((id) => ($("#" + id).onchange = renderMapLayers));
    $("#mapFit").onclick = () => fitMap(true);
    S.mapFitted = false;
  }
  setTimeout(() => { S.map.invalidateSize(); renderMapLayers(); }, 50);
}
async function renderMapLayers() {
  if (!S.map) return;
  const grp = S.mapLayers; grp.clearLayers();
  const now = Date.now() / 1000, stale = $("#mapStale").checked;
  const nodes = [...S.nodes.values()].filter((n) => n.lat != null && n.lon != null && (stale || n.is_mine || n.is_friend || n.is_self || (n.last_seen && now - n.last_seen < 86400)));
  const home = S.status && S.status.home;
  if (home) L.circleMarker(home, { radius: 6, color: "#ff7b5c", weight: 2, fillOpacity: 0, dashArray: "3" }).bindTooltip("Home").addTo(grp);
  if ($("#mapLinks").checked) {
    try {
      const g = await api(`/api/graph?days=7`);
      const pos = new Map(g.nodes.filter((n) => n.lat != null).map((n) => [n.node_id, [n.lat, n.lon]]));
      g.edges.forEach((e) => {
        if (!pos.has(e.source) || !pos.has(e.target)) return;
        const c = e.sources.includes("direct") ? "#67e8a5" : e.sources.includes("traceroute") ? "#c78bff" : e.sources.includes("neighborinfo") ? "#3fb6ff" : "#e0a25a";
        L.polyline([pos.get(e.source), pos.get(e.target)], { color: c, weight: 2, opacity: 0.7 })
          .bindTooltip(`${esc(nodeName(e.source))} ↔ ${esc(nodeName(e.target))}<br>${fmtDist(e.distance_km)}${e.snr != null ? ` · SNR ${e.snr}` : ""}`).addTo(grp);
      });
    } catch {}
  }
  if ($("#mapTrails").checked) {
    for (const n of nodes.filter((n) => n.is_mine)) {
      try { const d = await api(`/api/nodes/${encodeURIComponent(n.node_id)}`); if (d.positions.length > 1) L.polyline(d.positions.map((p) => [p.lat, p.lon]), { color: "#f5c84a", weight: 2, dashArray: "4 4" }).addTo(grp); } catch {}
    }
  }
  nodes.forEach((n) => {
    const color = n.is_self ? "#ff7b5c" : n.is_mine ? "#f5c84a" : n.is_friend ? "#4fd1c5" : "#9fb0bc";
    const m = L.circleMarker([n.lat, n.lon], { radius: n.is_self ? 9 : n.is_mine ? 8 : 6, color: "#0f1418", weight: 1.5, fillColor: color, fillOpacity: freshness(n) === "off" ? 0.45 : 0.95 });
    m.bindPopup(`<b>${esc(n.long_name || n.node_id)}</b> ${esc(n.short_name || "")}<br><code>${esc(n.node_id)}</code><br>
      ${fmtDist(n.distance_km)}${n.bearing_deg != null ? ` @ ${n.bearing_deg}°` : ""} · hops ${n.hops_away ?? "–"}<br>SNR ${num(n.last_snr)} · batt ${n.battery ?? "–"}%<br>heard ${ago(n.last_seen)}${n.pos_is_home ? "<br><i>(home position)</i>" : ""}`);
    m.bindTooltip(esc(n.short_name || n.node_id.slice(-4)), { permanent: !!(n.is_mine || n.is_self), direction: "right", className: "" });
    m.on("dblclick", () => openNode(n.node_id));
    m.addTo(grp);
  });
  $("#mapNote").textContent = `${nodes.length} node(s) with positions · Alt+click sets home · double-click a node for details`;
  if (!S.mapFitted) fitMap(false);
}
function fitMap(force) {
  const pts = []; S.mapLayers.eachLayer((l) => { if (l.getLatLng) pts.push(l.getLatLng()); });
  if (pts.length) { S.map.fitBounds(L.latLngBounds(pts).pad(0.2), { maxZoom: 13 }); S.mapFitted = true; }
  else if (force) toast("No positions to show yet");
}

// ---------------------------------------------------------------- export
async function fillExportConvs() {
  if (!S.convs.length) { try { S.convs = await api("/api/conversations"); } catch {} }
  const sel = $("#exConv"), cur = sel.value || S.conv;
  sel.innerHTML = `<option value="all">All messages</option>` + S.convs.map((c) => `<option value="${esc(c.key)}">${c.kind === "channel" ? (c.channel === 0 ? "Primary channel (LongFast)" : `Channel ${c.channel}`) : `DM · ${esc(nodeName(c.peer))}`} (${c.count})</option>`).join("");
  if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
}
$("#exGo").onclick = () => {
  const p = new URLSearchParams({ conv: $("#exConv").value, fmt: $("#exFmt").value });
  if ($("#exFrom").value) p.set("since", new Date($("#exFrom").value).getTime() / 1000);
  if ($("#exTo").value) p.set("until", new Date($("#exTo").value).getTime() / 1000);
  window.location = `api/export?${p}${S.net ? `&net=${encodeURIComponent(S.net)}` : ""}`;
};

// ---------------------------------------------------------------- settings
async function loadSettings() {
  let s; try { s = S.settings = await api("/api/settings"); } catch (e) { return toast(e.message, true); }
  $("#sHomeLat").value = s.home_lat ?? ""; $("#sHomeLon").value = s.home_lon ?? ""; $("#sHomeAlt").value = s.home_alt ?? 0;
  $("#sReplyFilter").value = s.reply_filter || "all"; $("#sCooldown").value = s.reply_cooldown_s; $("#sReplyMqtt").checked = !!s.reply_to_mqtt;
  $("#sIdle").value = `${Math.round(s.idle_timeout_s / 60)} min (config.toml)`;
  $("#sOffline").value = s.offline_alert_min; $("#sLowBatt").value = s.low_battery_pct;
  $("#sProbeInt").value = s.probe_interval_min ?? 30; $("#sProbeKind").value = s.probe_kind || "auto";
  $("#sFriendInt").value = s.friend_probe_interval_min ?? 360;
  $("#sPhrases").value = (s.canned_phrases || s.default_phrases).join("\n");
  loadOllamaModels(true);
  $("#sOllamaHost").value = s.ollama_host; $("#sOllamaModel").value = s.ollama_model; $("#sOllamaPrompt").value = s.ollama_system_prompt; $("#sOllamaHist").value = s.ollama_history; $("#sOllamaHistAge").value = s.ollama_history_max_age_min ?? 30;
  $("#sDmFallback").checked = !!s.ping_dm_fallback;
  $("#sStatusCmds").checked = !!s.status_commands; $("#sLlmStatus").checked = !!s.llm_status_context;
  const st = S.status || {};
  loadDesktop();
  $("#sServer").textContent = `Serving on ${(st.hosts || []).map((h) => `${h}:${st.port}`).join(", ")}`;
}
async function loadDesktop() {
  try { const d = await api("/api/desktop"); $("#dAutostart").checked = d.autostart; } catch {}
}
$("#dAutostart").onchange = async (e) => {
  try { const d = await api("/api/desktop", { method: "POST", body: { autostart: e.target.checked } }); e.target.checked = d.autostart; toast(d.autostart ? "LoRaRead will start when you log in" : "Autostart removed"); }
  catch (err) { e.target.checked = !e.target.checked; toast(err.message, true); }
};
$("#dShortcut").onclick = async () => {
  try { const d = await api("/api/desktop", { method: "POST", body: { desktop_shortcut: true } }); toast(`Shortcut created: ${d.shortcut}`); }
  catch (e) { toast(e.message, true); }
};
$("#dQuit").onclick = async () => {
  if (!window.confirm("Stop LoRaRead? Logging and auto-replies will stop until you start it again.")) return;
  try { S.stopping = true; await api("/api/shutdown", { method: "POST" }); $("#stopped").classList.remove("hidden"); }
  catch (e) { S.stopping = false; toast(e.message, true); }
};
$("#sPhrasesReset").onclick = () => { $("#sPhrases").value = S.settings.default_phrases.join("\n"); };
$("#sUseBrowserLoc").onclick = () => {
  if (!navigator.geolocation) return toast("Geolocation not available in this browser", true);
  navigator.geolocation.getCurrentPosition((p) => { $("#sHomeLat").value = p.coords.latitude.toFixed(6); $("#sHomeLon").value = p.coords.longitude.toFixed(6); if (p.coords.altitude) $("#sHomeAlt").value = Math.round(p.coords.altitude); toast("Location filled in – press Save"); },
    (e) => toast(`Location unavailable: ${e.message} (browsers only allow this on localhost/https)`, true));
};
async function loadOllamaModels(quiet) {
  try {
    const ms = await api("/api/ollama/models");
    $("#ollamaModels").innerHTML = ms.map((m) => `<option value="${esc(m)}">`).join("");
    const cur = $("#sOllamaModel").value.trim();
    if (cur && !ms.includes(cur) && !quiet) toast(`'${cur}' is not installed. Installed: ${ms.join(", ") || "none"}`, true);
    $("#sOllamaResult").textContent = `Installed models: ${ms.join(", ") || "none - run: ollama pull llama3.2:1b"}`;
    return ms;
  } catch (e) { $("#sOllamaResult").textContent = e.message; return []; }
}
$("#sOllamaTest").onclick = async () => {
  const btn = $("#sOllamaTest"); btn.disabled = true; btn.textContent = "Testing…";
  try {
    await api("/api/settings", { method: "POST", body: { ollama_host: $("#sOllamaHost").value.trim(), ollama_model: $("#sOllamaModel").value.trim(),
      ollama_system_prompt: $("#sOllamaPrompt").value, ollama_history: +$("#sOllamaHist").value || 0 } });
    const r = await api("/api/ollama/test", { method: "POST", body: { text: $("#sOllamaTestText").value } });
    $("#sOllamaResult").innerHTML = `<b>${esc(r.model)}</b> answered in <b>${r.latency_s}s</b> (${r.bytes} bytes):<br>“${esc(r.reply)}”`;
  } catch (e) { $("#sOllamaResult").innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; }
  finally { btn.disabled = false; btn.textContent = "Save & test model"; }
};
$("#sNetPreview").onclick = async () => {
  const out = $("#sNetPreviewOut"); out.classList.remove("hidden"); out.textContent = "Loading…";
  try {
    const r = await api("/api/netstatus");
    out.textContent = `DM "status" →\n${r.status}\n\nDM "links" →\n${r.links}\n\nDM "help" →\n${r.help}\n\nAdded to the LLM system prompt for my nodes' DMs:\n${r.llm_block}`;
  } catch (e) { out.textContent = e.message; }
};
$("#sOllamaList").onclick = async () => {
  try { await api("/api/settings", { method: "POST", body: { ollama_host: $("#sOllamaHost").value } }); const ms = await api("/api/ollama/models");
    $("#ollamaModels").innerHTML = ms.map((m) => `<option value="${esc(m)}">`).join(""); toast(`${ms.length} model(s): ${ms.join(", ")}`); }
  catch (e) { toast(e.message, true); }
};
$("#sSave").onclick = async () => {
  const phrases = $("#sPhrases").value.split("\n").map((s) => s.trim()).filter(Boolean);
  const same = JSON.stringify(phrases) === JSON.stringify(S.settings.default_phrases);
  const body = {
    home_lat: $("#sHomeLat").value === "" ? null : +$("#sHomeLat").value, home_lon: $("#sHomeLon").value === "" ? null : +$("#sHomeLon").value,
    home_alt: +$("#sHomeAlt").value || 0, reply_cooldown_s: +$("#sCooldown").value || 0, reply_filter: $("#sReplyFilter").value, reply_to_mqtt: $("#sReplyMqtt").checked,
    offline_alert_min: +$("#sOffline").value || 60, low_battery_pct: +$("#sLowBatt").value || 20,
    probe_interval_min: +$("#sProbeInt").value || 0, probe_kind: $("#sProbeKind").value, friend_probe_interval_min: +$("#sFriendInt").value || 0, canned_phrases: same ? null : phrases,
    ollama_host: $("#sOllamaHost").value.trim(), ollama_model: $("#sOllamaModel").value.trim(), ollama_system_prompt: $("#sOllamaPrompt").value, ollama_history: +$("#sOllamaHist").value || 0,
    status_commands: $("#sStatusCmds").checked, ping_dm_fallback: $("#sDmFallback").checked, llm_status_context: $("#sLlmStatus").checked,
    ollama_history_max_age_min: +$("#sOllamaHistAge").value || 0,
  };
  try { S.settings = await api("/api/settings", { method: "POST", body }); toast("Settings saved"); renderStats(); refreshNodes(); loadProbeSummary(); }
  catch (e) { toast(e.message, true); }
};

// ---------------------------------------------------------------- quick setup
const SETUP_LABELS = {
  region: "Region", modem_preset: "Modem preset", hop_limit: "Hop limit", tx_power: "TX power (dBm)", tx_enabled: "Transmit enabled",
  role: "Device role", node_info_broadcast_secs: "Name broadcast interval (s)", tzdef: "Timezone (POSIX)",
  position_broadcast_secs: "Position broadcast interval (s)", neighbor_enabled: "NeighborInfo module", neighbor_lora: "NeighborInfo over LoRa",
  neighbor_interval: "NeighborInfo interval (s)", device_telemetry: "Broadcast device telemetry", device_interval: "Device telemetry interval (s)",
  screen_on_secs: "Screen on (s)", bluetooth: "Bluetooth",
};
const TZ_PRESETS = [["EST5EDT,M3.2.0,M11.1.0", "US Eastern"], ["CST6CDT,M3.2.0,M11.1.0", "US Central"],
  ["MST7MDT,M3.2.0,M11.1.0", "US Mountain"], ["MST7", "US Arizona"], ["PST8PDT,M3.2.0,M11.1.0", "US Pacific"], ["AKST9AKDT,M3.2.0,M11.1.0", "Alaska"],
  ["HST10", "Hawaii"], ["GMT0BST,M3.5.0/1,M10.5.0", "UK"], ["CET-1CEST,M3.5.0,M10.5.0/3", "Central Europe"], ["AEST-10AEDT,M10.1.0,M4.1.0/3", "Sydney"]];
async function loadSetup() {
  const body = $("#setupBody");
  const r = (S.status && S.status.radio) || {};
  if (r.state !== "connected") { body.innerHTML = "Connect the radio to load its settings."; return; }
  let d; try { d = S.setup = await api("/api/radio/setup"); } catch (e) { body.textContent = e.message; return; }
  const home = S.status.home;
  const field = (f) => {
    const id = `su-${f.key}`, lbl = SETUP_LABELS[f.key] || f.field, help = `<span class="help">${esc(f.help)}</span>`;
    const need = f.key === "region" && f.value === "UNSET" ? "need" : "";
    if (f.kind === "bool") return `<label class="chk" title="${esc(f.help)}"><input type="checkbox" id="${id}" data-k="${f.key}" data-orig="${f.value}" ${f.value ? "checked" : ""}> ${lbl}</label>`;
    if (f.kind === "enum") return `<label>${lbl}<select id="${id}" class="${need}" data-k="${f.key}" data-orig="${esc(f.value)}">${f.options.map((o) => `<option ${o === f.value ? "selected" : ""}>${o}</option>`).join("")}</select>${help}</label>`;
    if (f.key === "tzdef") return `<label>${lbl}<input id="${id}" data-k="${f.key}" data-orig="${esc(f.value)}" value="${esc(f.value)}" list="tzList">${help}<datalist id="tzList">${TZ_PRESETS.map(([v, n]) => `<option value="${v}">${n}</option>`).join("")}</datalist></label>`;
    return `<label>${lbl}<input id="${id}" data-k="${f.key}" data-orig="${esc(f.value)}" value="${esc(f.value)}" ${f.kind === "int" ? 'type="number" step="1"' : ""}>${help}</label>`;
  };
  body.classList.remove("muted", "small");
  body.innerHTML = `
    <div class="grid-setup">
      <label>Long name<input id="suLong" maxlength="39" value="${esc(d.long_name || "")}" data-orig="${esc(d.long_name || "")}"><span class="help">Shown to other nodes, e.g. "Rooftop Base Station".</span></label>
      <label>Short name (max 4)<input id="suShort" maxlength="4" value="${esc(d.short_name || "")}" data-orig="${esc(d.short_name || "")}"><span class="help">Shown on maps and other nodes' screens.</span></label>
      ${d.fields.map(field).join("")}
      <label class="chk"><input type="checkbox" id="suFixed" ${home ? "" : "disabled"}> Set fixed position from home ${home ? `(${home[0].toFixed(4)}, ${home[1].toFixed(4)})` : "(set home in Settings first)"}</label>
    </div>
    <div class="actions">
      <button class="btn primary" id="suApply">Write to radio</button>
      <span class="muted small">${d.fixed_position ? "Fixed position is currently ON. " : ""}Changing region, preset, role or Bluetooth reboots the radio; LoRaRead reconnects automatically.</span>
    </div>`;
  $$("#setupBody input, #setupBody select").forEach((el) => (el.oninput = el.onchange = () => {
    if (el.dataset.orig === undefined) return;
    const v = el.type === "checkbox" ? String(el.checked) : el.value;
    el.classList.toggle("changed", v !== el.dataset.orig);
  }));
  $("#suApply").onclick = applySetup;
}
async function applySetup() {
  const changes = {};
  $$("#setupBody [data-k]").forEach((el) => {
    const v = el.type === "checkbox" ? String(el.checked) : el.value;
    if (v !== el.dataset.orig) changes[el.dataset.k] = el.type === "checkbox" ? el.checked : v;
  });
  const long = $("#suLong").value.trim(), short = $("#suShort").value.trim();
  const body = { changes, fixed_position_from_home: $("#suFixed").checked };
  if (long !== $("#suLong").dataset.orig) body.long_name = long;
  if (short !== $("#suShort").dataset.orig) body.short_name = short;
  if (!Object.keys(changes).length && !body.long_name && !body.short_name && !body.fixed_position_from_home) return toast("Nothing changed");
  if (changes.region === "UNSET") return toast("Choose your region (e.g. US).", true);
  const btn = $("#suApply"); btn.disabled = true; btn.textContent = "Writing...";
  try {
    if (!isManual()) { S.mode = await api("/api/mode", { method: "POST", body: { manual: true } }); renderMode(); }
    const r = await api("/api/radio/setup", { method: "POST", body });
    toast(`Wrote ${r.applied.length} setting(s)${r.fixed_position ? " + fixed position" : ""}.${r.reboot_expected ? " Radio is rebooting - reconnecting..." : ""}`);
    S.cfg = null;
    setTimeout(() => { renderStats(); loadRadioTab(); }, r.reboot_expected ? 15000 : 1500);
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; btn.textContent = "Write to radio"; }
}
$("#goSetup").onclick = () => showTab("radio");

// ---------------------------------------------------------------- radio tab (MeshCore)
async function loadMcRadio() {
  renderMode();
  const r = (S.status && S.status.radio) || {};
  try { const ports = await api("/api/ports"); $("#mcPorts").innerHTML = ports.map((p) => `<div>${p.likely_meshtastic ? "✅" : "▫️"} <code>${esc(p.device)}</code> ${esc(p.description)}</div>`).join("") || "<span class='muted'>No serial ports found.</span>"; } catch {}
  loadSettingsLog();
  if (r.state !== "connected") { $("#mcBody").textContent = "Connect the radio to load its settings."; $("#mcChannels").innerHTML = ""; return; }
  let d; try { d = await api("/api/meshcore/radio"); } catch (e) { $("#mcBody").textContent = e.message; return; }
  const modes = (cur) => Object.entries(d.telemetry_modes).map(([v, l]) => `<option value="${v}" ${+v === cur ? "selected" : ""}>${l}</option>`).join("");
  $("#mcBody").innerHTML = `<div class="form row3">
      <label>Name <input id="mcName" maxlength="31" value="${esc(d.name || "")}"></label>
      <label>TX power (dBm, max ${d.max_tx_power}) <input id="mcPower" type="number" min="1" max="${d.max_tx_power}" value="${d.tx_power}"></label>
      <label class="chk"><input type="checkbox" id="mcShare" ${d.share_position ? "checked" : ""}> Include position in adverts</label>
    </div>
    <div class="form row3">
      <label>Preset <select id="mcPreset"><option value="">choose…</option>${d.presets.map((p, i) => `<option value="${i}">${esc(p.name)} – ${p.freq} MHz, BW ${p.bw}, SF${p.sf}, CR${p.cr}</option>`).join("")}</select></label>
      <label>Frequency MHz <input id="mcFreq" type="number" step="0.001" value="${d.freq}"></label>
      <label>Bandwidth kHz <select id="mcBw">${d.bandwidths.map((b) => `<option ${b === d.bw ? "selected" : ""}>${b}</option>`).join("")}</select></label>
      <label>Spreading factor <input id="mcSf" type="number" min="5" max="12" value="${d.sf}"></label>
      <label>Coding rate 4/ <input id="mcCr" type="number" min="5" max="8" value="${d.cr}"></label>
    </div>
    <div class="form row3">
      <label>Telemetry: battery <select id="mcTel">${modes(d.telemetry_base)}</select></label>
      <label>Telemetry: location <select id="mcTelLoc">${modes(d.telemetry_location)}</select></label>
      <label>Telemetry: sensors <select id="mcTelEnv">${modes(d.telemetry_environment)}</select></label>
    </div>
    <button class="btn primary needs-manual" id="mcSave">Write to radio</button>`;
  $("#mcPreset").onchange = (e) => { const p = d.presets[e.target.value]; if (p) { $("#mcFreq").value = p.freq; $("#mcBw").value = String(p.bw); $("#mcSf").value = p.sf; $("#mcCr").value = p.cr; } };
  $("#mcSave").onclick = () => {
    const changes = { name: $("#mcName").value.trim(), tx_power: +$("#mcPower").value, share_position: $("#mcShare").checked,
      freq: +$("#mcFreq").value, bw: +$("#mcBw").value, sf: +$("#mcSf").value, cr: +$("#mcCr").value,
      telemetry_base: +$("#mcTel").value, telemetry_location: +$("#mcTelLoc").value, telemetry_environment: +$("#mcTelEnv").value };
    if (!confirmInline("Write these settings to the radio? A wrong frequency or preset cuts you off from your mesh.")) return;
    mcPost("radio", { changes }, "Saved");
  };
  $("#mcChannels").innerHTML = d.channels.map((c) => `<div><b>${c.index}</b> ${esc(c.name)}</div>`).join("") || "<span class='muted'>No channels set.</span>";
  renderMode();
}
async function mcPost(path, body, done) {
  try { const r = await api(`/api/meshcore/${path}`, { method: "POST", body }); toast(r.applied ? `Saved ${r.applied.length} change(s)` : done); setTimeout(loadMcRadio, 800); }
  catch (e) { toast(e.message, true); }
}
$("#mcReload").onclick = loadMcRadio;
$("#mcChSave").onclick = () => mcPost("channel", { index: +$("#mcChSlot").value, name: $("#mcChName").value.trim(), secret: $("#mcChKey").value.trim() }, "Channel saved");
$("#mcAdvert").onclick = () => mcPost("advert", { flood: false }, "Advert sent");
$("#mcFlood").onclick = () => mcPost("advert", { flood: true }, "Flood advert sent");
$("#mcPosHome").onclick = () => mcPost("radio", { position_from_home: true }, "Position set");
$("#mcReboot").onclick = () => { if (confirmInline("Reboot the radio?")) mcPost("reboot", {}, "Rebooting – LoRaRead will reconnect"); };

// ---------------------------------------------------------------- radio tab
async function loadSettingsLog() {
  try { const log = await api("/api/radio/settings_log"); $("#rLog").innerHTML = log.length ? log.map((l) => `<div><span class="muted">${new Date(l.time * 1000).toLocaleString()}</span> ${esc(l.scope)}.${esc(l.field)}: ${esc(l.old)} → ${esc(l.new)}</div>`).join("") : "<span class='muted'>No changes made from LoRaRead yet.</span>"; } catch {}
}
async function loadRadioTab() {
  renderMode();
  loadSetup();
  const r = (S.status && S.status.radio) || {};
  $("#rLong").value = r.long_name || ""; $("#rShort").value = r.short_name || "";
  try { const ports = await api("/api/ports"); $("#rPorts").innerHTML = ports.length ? ports.map((p) => `<div>${p.likely_meshtastic ? "✅" : "▫️"} <code>${esc(p.device)}</code> ${esc(p.description)}${p.chip ? ` <span class="muted">(${esc(p.chip)})</span>` : ""}</div>`).join("") : "<span class='muted'>No serial ports found.</span>"; } catch {}
  loadSettingsLog();
  if (r.state !== "connected") { $("#rChannels").innerHTML = "<span class='muted small'>Radio not connected.</span>"; $("#rConfig").innerHTML = ""; return; }
  try {
    const c = await api("/api/radio/channels");
    $("#rChannels").innerHTML = `<table class="nodes"><tr><th>#</th><th>Name</th><th>Role</th><th>Key</th></tr>${c.channels.map((ch) => `<tr><td>${ch.index}</td><td>${esc(ch.name)}</td><td>${ch.role}</td><td class="muted">${esc(ch.psk)}</td></tr>`).join("")}</table>`;
    $("#rChanUrl").value = c.url;
  } catch (e) { $("#rChannels").textContent = e.message; }
  if (!S.cfg) loadRadioConfig();
}
async function loadRadioConfig() {
  $("#rConfig").innerHTML = "<span class='muted small'>Loading…</span>";
  try { S.cfg = await api("/api/radio/config"); } catch (e) { $("#rConfig").textContent = e.message; return; }
  const out = [];
  for (const scope of ["local", "module"]) {
    out.push(`<h4>${scope === "local" ? "Device configuration" : "Modules"}</h4>`);
    for (const [sec, fields] of Object.entries(S.cfg[scope])) {
      const editable = fields.filter((f) => !f.readonly);
      if (!editable.length) continue;
      out.push(`<details class="cfg-sec" ${sec === "lora" ? "open" : ""}><summary>${sec.replace(/_/g, " ")}</summary><div class="cfg-fields" data-scope="${scope}" data-sec="${sec}">` +
        editable.map((f) => {
          const id = `cfg-${scope}-${sec}-${f.name}`, lbl = f.name.replace(/_/g, " ");
          if (f.kind === "bool") return `<label class="chk"><input type="checkbox" id="${id}" data-f="${f.name}" data-orig="${f.value}" ${f.value ? "checked" : ""}> ${lbl}</label>`;
          if (f.kind === "enum") return `<label>${lbl}<select id="${id}" data-f="${f.name}" data-orig="${esc(f.value)}">${f.options.map((o) => `<option ${o === f.value ? "selected" : ""}>${o}</option>`).join("")}</select></label>`;
          return `<label>${lbl}<input id="${id}" data-f="${f.name}" data-orig="${esc(f.value)}" value="${esc(f.value)}" ${f.kind === "int" || f.kind === "float" ? `type="number" step="${f.kind === "float" ? "any" : "1"}"` : ""} ${f.secret ? 'type="password" placeholder="unchanged"' : ""}></label>`;
        }).join("") + `</div><div class="cfg-actions"><button class="btn small primary cfg-save" data-scope="${scope}" data-sec="${sec}" ${isManual() ? "" : "disabled"}>Save ${sec.replace(/_/g, " ")}</button></div></details>`);
    }
  }
  $("#rConfig").innerHTML = out.join("");
  $$("#rConfig .cfg-fields input, #rConfig .cfg-fields select").forEach((el) => (el.oninput = el.onchange = () => {
    const v = el.type === "checkbox" ? String(el.checked) : el.value; el.classList.toggle("changed", v !== el.dataset.orig);
  }));
  $$("#rConfig .cfg-save").forEach((b) => (b.onclick = () => saveCfgSection(b.dataset.scope, b.dataset.sec)));
}
async function saveCfgSection(scope, sec) {
  const box = $(`.cfg-fields[data-scope="${scope}"][data-sec="${sec}"]`);
  const changes = {};
  $$("input, select", box).forEach((el) => {
    const v = el.type === "checkbox" ? String(el.checked) : el.value;
    if (v !== el.dataset.orig) changes[el.dataset.f] = el.type === "checkbox" ? el.checked : v;
  });
  if (!Object.keys(changes).length) return toast("No changes");
  if (!confirmInline(`Write ${Object.keys(changes).join(", ")} to the radio?`)) return;
  try { const r = await api("/api/radio/config", { method: "POST", body: { scope, section: sec, changes } }); toast(`Saved ${r.applied.length} change(s). ${r.note}`); S.cfg = null; setTimeout(loadRadioTab, 1500); }
  catch (e) { toast(e.message, true); }
}
// Native confirm() dialogs are OK for an explicit user action here.
function confirmInline(msg) { return window.confirm(msg); }
$("#rLoad").onclick = () => { S.cfg = null; loadRadioConfig(); };
$("#rOwnerSave").onclick = async () => {
  try { await api("/api/radio/owner", { method: "POST", body: { long_name: $("#rLong").value.trim(), short_name: $("#rShort").value.trim() } }); toast("Owner updated"); }
  catch (e) { toast(e.message, true); }
};
$("#rFixedPos").onclick = async () => {
  try { await api("/api/radio/fixed_position", { method: "POST", body: {} }); toast("Fixed position written to radio"); } catch (e) { toast(e.message, true); }
};
$("#rFixedRemove").onclick = async () => {
  try { await api("/api/radio/fixed_position", { method: "POST", body: { remove: true } }); toast("Fixed position removed"); } catch (e) { toast(e.message, true); }
};
$("#rChanUrlSet").onclick = async () => {
  if (!confirmInline("Replace the radio's channel configuration with this URL?")) return;
  try { await api("/api/radio/channel_url", { method: "POST", body: { url: $("#rChanUrl").value } }); toast("Channels updated"); setTimeout(loadRadioTab, 1500); } catch (e) { toast(e.message, true); }
};
$("#rReboot").onclick = async () => {
  if (!confirmInline("Reboot the radio?")) return;
  try { await api("/api/radio/reboot", { method: "POST" }); toast("Rebooting – LoRaRead will reconnect"); } catch (e) { toast(e.message, true); }
};

// ---------------------------------------------------------------- boot
(async function boot() {
  try { applyStatus(await api("/api/status")); }
  catch {                                 // the network remembered here isn't running any more: use the default
    S.net = null; localStorage.removeItem("loraread.net");
    try { applyStatus(await api("/api/status")); } catch {}
  }
  connectWS();
  await refreshNodes();
  try { S.convs = await api("/api/conversations"); } catch {}
  await loadLiveFeed();
  fillDestSelect();
  const tab = location.hash.slice(1);
  showTab($$("#tabs button").some((b) => b.dataset.tab === tab) ? tab : "dashboard");
  setInterval(() => { if (S.activeTab === "nodes") renderNodes(); renderMyNodes(); }, 30000);
})();
