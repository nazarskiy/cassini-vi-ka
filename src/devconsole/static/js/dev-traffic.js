// dev-traffic.js: live recorder timeline over /console/api/traffic/stream, filters, detail pane, copy as curl.
import {
  registerTab, h, api, proxyUrl, sseConnect, renderJson, toast, announce, copyText, injectStyle,
  getConfig, fmtBytes, fmtMs, parseJsonSafe,
} from "./core.js";

const STYLE = `
.tr-list{max-height:70vh;overflow:auto}
.tr-list tr[data-id]{cursor:pointer}
.tr-list tr.sel{background:#fdf3e1}
.tr-list tr.err td.st{color:#a33;font-weight:600}
.tr-dot{display:inline-block;width:.6rem;height:.6rem;border-radius:50%;background:#bd7918;animation:tr-pulse 1.2s ease-in-out infinite}
@keyframes tr-pulse{0%,100%{opacity:1}50%{opacity:.25}}
@media (prefers-reduced-motion:reduce){.tr-dot{animation:none}}
.tr-filters{display:flex;flex-wrap:wrap;gap:.6rem;align-items:flex-end}
.tr-detail pre.pre{max-height:22rem;overflow:auto}
.tr-split{display:grid;grid-template-columns:minmax(0,3fr) minmax(0,2fr);gap:14px;align-items:start}
@media(max-width:900px){.tr-split{grid-template-columns:1fr}}
.tr-detail-panel{position:sticky;top:.5rem;max-height:calc(100vh - 1rem);overflow:auto}
.tr-list table.data{width:100%}
.tr-list td,.tr-list th{white-space:nowrap;padding:.15rem .4rem;font-size:.85rem;line-height:1.25}
.tr-list td.cut{max-width:13rem;overflow:hidden;text-overflow:ellipsis}
.tr-list td.cut.rpc{max-width:10rem}
.tr-detail table.data td{vertical-align:top;word-break:break-all}
`;

const MAX_ROWS = 500;
const entries = new Map();      // id -> summary (newest-first order is derived from seq)
const filters = { channel: "", upstream: "", status: "", direction: "", q: "" };
let selected = null;            // id
let detail = null;              // full entry
let detailMissing = false;
let paused = false;
let buffered = 0;
let conn = null;
let ui = null;

function pad(n, w = 2) { return String(n).padStart(w, "0"); }
function tOf(ts) {
  const d = new Date(ts);
  if (isNaN(d)) return ts || "-";
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}.${pad(d.getUTCMilliseconds(), 3)}`;
}

function statusClass(e) {
  if (e.state === "open") return "open";
  if (e.state === "error" || e.status === null || e.status === undefined) return "error";
  if (e.status >= 500) return "5xx";
  if (e.status >= 400) return "4xx";
  if (e.status >= 300) return "3xx";
  return "2xx";
}

function matches(e) {
  if (filters.channel && e.channel !== filters.channel) return false;
  if (filters.upstream && e.upstream !== filters.upstream) return false;
  if (filters.direction && e.direction !== filters.direction) return false;
  if (filters.status) {
    const c = statusClass(e);
    if (filters.status === "error" ? (c !== "error" && e.state !== "error") : c !== filters.status) return false;
  }
  if (filters.q) {
    const q = filters.q.toLowerCase();
    const hay = [e.path, e.query, e.method, e.jsonrpc && e.jsonrpc.method, e.tag].filter(Boolean).join(" ").toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function upsert(e) {
  const old = entries.get(e.id);
  if (old && old.seq > e.seq) return;
  entries.set(e.id, { ...(old || {}), ...e });
  if (entries.size > MAX_ROWS * 2) {
    const sorted = [...entries.values()].sort((a, b) => b.seq - a.seq).slice(0, MAX_ROWS);
    entries.clear();
    sorted.forEach((x) => entries.set(x.id, x));
  }
}

function sortedRows() {
  return [...entries.values()].filter(matches).sort((a, b) => b.seq - a.seq).slice(0, MAX_ROWS);
}

function qs() {
  const q = { limit: 200 };
  if (filters.channel) q.channel = filters.channel;
  if (filters.upstream) q.upstream = filters.upstream;
  if (filters.q) q.q = filters.q;
  return q;
}

async function loadList() {
  const r = await api("console", "/api/traffic", { query: qs() });
  if (!r.ok) { if (ui) ui.setError("Could not load traffic: " + (r.error || "HTTP " + r.status)); return; }
  if (ui) ui.setError(null);
  for (const e of (r.data && r.data.items) || []) upsert(e);
  if (ui) ui.renderList();
}

async function loadDetail(id) {
  detailMissing = false;
  const r = await api("console", "/api/traffic/" + encodeURIComponent(id));
  if (selected !== id) return;
  if (r.status === 404) { detail = null; detailMissing = true; }
  else if (r.ok) detail = r.data;
  else { detail = null; toast("Could not load entry: " + (r.error || "HTTP " + r.status), "error"); }
  if (ui) ui.renderDetail();
}

function select(id) {
  selected = id;
  detail = null;
  if (ui) { ui.renderList(); ui.renderDetail(); }
  if (id) loadDetail(id);
}

function onStreamEvent(name, data) {
  if (name === "entry" && data && typeof data === "object" && data.id) {
    const prev = entries.get(data.id);
    upsert(data);
    if (paused) buffered++;
    if (selected === data.id && (!prev || prev.state !== data.state) && data.state !== "open") loadDetail(data.id);
    if (ui) ui.scheduleList();
  } else if (name === "frame" && data && data.id && data.frame) {
    if (!entries.has(data.id)) return; // unknown id: ignore (consumer rule)
    const e = entries.get(data.id);
    e.frames_count = (e.frames_count || 0) + 1;
    if (selected === data.id && detail && detail.id === data.id) {
      detail.frames = detail.frames || [];
      if (!detail.frames.some((f) => f.i === data.frame.i)) detail.frames.push(data.frame);
      if (ui) ui.renderFrames();
    }
  } else if (name === "cleared") {
    entries.clear(); detail = null; selected = null; buffered = 0;
    if (ui) { ui.renderList(); ui.renderDetail(); }
  }
}

function connect() {
  if (conn) return;
  // subscribe before listing; upsert by id
  conn = sseConnect(proxyUrl("console", "/api/traffic/stream"), {
    onOpen: () => { if (ui) ui.setLive(true); loadList(); },
    onEvent: onStreamEvent,
    onError: () => { if (ui) ui.setLive(false); },
  }, { events: ["entry", "frame", "cleared"] });
  loadList();
}

function disconnect() {
  if (conn) { conn.close(); conn = null; }
}

// ---------------------------------------------------------------- curl

function shq(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'"; }

export function buildCurl(e, cfg) {
  const skip = new Set(["host", "content-length", "connection", "accept-encoding", "user-agent", "x-api-key", "authorization", "cookie",
    "x-a2a-notification-token", "transfer-encoding", "content-encoding"]);
  const hdrs = e.request_headers || {};
  const parts = ["curl -sS"];
  if (e.sse) parts.push("-N");
  parts.push("-X " + (e.method || "GET"));
  let url;
  if (e.direction === "inbound") url = ((cfg && cfg.public_url) || "http://127.0.0.1:8300") + e.path;
  else {
    const base = e.upstream === "alerts" ? cfg && cfg.alerts_url : cfg && cfg.layer_url;
    url = (base || "http://127.0.0.1:8000") + e.path;
  }
  if (e.query) url += "?" + e.query;
  parts.push(shq(url));
  if (e.direction !== "inbound" && e.upstream === "layer" && "x-api-key" in hdrs) parts.push('-H "X-API-Key: $SECLAYER_API_KEY"');
  let hasAccept = false;
  for (const [k, v] of Object.entries(hdrs)) {
    const lk = k.toLowerCase();
    if (skip.has(lk)) continue;
    if (lk === "accept") hasAccept = true;
    parts.push("-H " + shq(`${k}: ${v}`));
  }
  if (e.sse && !hasAccept) parts.push("-H 'Accept: text/event-stream'");
  if (e.request_body !== null && e.request_body !== undefined && e.request_body !== "") {
    parts.push("--data-raw " + shq(e.request_body));
  }
  let out = parts.join(" \\\n  ");
  const notes = [];
  if (e.request_body_truncated) notes.push("# request body was truncated in the recorder");
  if (e.direction !== "inbound" && /\*\*\*/.test(e.request_body || "")) notes.push("# secret/token values in the body are redacted (***): re-enter them");
  if (notes.length) out = notes.join("\n") + "\n" + out;
  return out;
}

// ---------------------------------------------------------------- rendering

function prettyBody(text, truncated) {
  if (text === null || text === undefined) return h("div", { class: "muted", text: "(no body)" });
  const j = parseJsonSafe(text);
  const wrap = h("div", { class: "stack" });
  if (truncated) wrap.append(h("div", { class: "notice warn", text: "Body truncated in the recorder (the true size is in the size field)." }));
  if (j.ok && j.value !== null && typeof j.value === "object") wrap.append(renderJson(j.value, { collapsed: false }));
  else wrap.append(h("pre", { class: "pre", text }));
  return wrap;
}

function headerTable(hdrs, caption) {
  const rows = Object.entries(hdrs || {});
  if (!rows.length) return h("div", { class: "muted", text: "(none)" });
  return h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: caption }),
    h("thead", {}, h("tr", {}, h("th", { scope: "col", text: "name" }), h("th", { scope: "col", text: "value" }))),
    h("tbody", {}, rows.map(([k, v]) => h("tr", {}, h("th", { scope: "row", class: "mono", text: k }), h("td", { class: "mono", text: v })))));
}

function framesTable(e) {
  const frames = e.frames || [];
  if (!frames.length) return h("div", { class: "muted", text: e.sse ? "no frames yet" : "(not an SSE response)" });
  const wrap = h("div", { class: "stack" });
  if (e.frames_dropped) wrap.append(h("div", { class: "notice warn", text: `${e.frames_dropped} further frame(s) not kept` }));
  wrap.append(h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "SSE frames" }),
    h("thead", {}, h("tr", {}, ["#", "+ms", "event", "id", "data"].map((c) => h("th", { scope: "col", text: c })))),
    h("tbody", {}, frames.map((f) => {
      const j = f.comment ? null : parseJsonSafe(f.data);
      return h("tr", {}, h("td", { text: f.i }), h("td", { text: f.t_offset_ms }), h("td", { text: f.comment ? "(comment)" : f.event || "message" }),
        h("td", { class: "mono", text: f.id || "" }),
        h("td", {}, f.comment ? h("span", { class: "muted", text: f.raw ? f.raw.trim() : ":" }) :
          (j && j.ok && typeof j.value === "object" && j.value ? renderJson(j.value, { collapsed: true, copy: false }) : h("span", { class: "mono", text: f.data }))));
    }))));
  return wrap;
}

function mount(el, params = {}) {
  injectStyle("traffic", STYLE);
  if (params.q !== undefined) filters.q = params.q;
  if (params.id) selected = params.id;

  const mkSel = (label, key, opts) => {
    const s = h("select", { "aria-label": label }, opts.map(([v, t]) => h("option", { value: v, text: t })));
    s.value = filters[key];
    s.addEventListener("change", () => { filters[key] = s.value; refilter(key === "channel" || key === "upstream"); });
    return h("label", { class: "field" }, h("span", { text: label }), s);
  };
  const qInput = h("input", { type: "search", placeholder: "path, method, rpc method" });
  qInput.value = filters.q;
  let qTimer = null;
  qInput.addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(() => { filters.q = qInput.value.trim(); refilter(true); }, 250); });

  const count = h("span", { class: "muted" });
  const livePill = h("span", { class: "pill muted", text: "connecting" });
  const errBox = h("div", { hidden: true, class: "notice bad", role: "alert" });
  const tbody = h("tbody", {});
  const table = h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Recorded traffic, newest first" }),
    h("thead", {}, h("tr", {}, ["time", "", "upstream", "channel", "method", "path", "rpc", "status", "dur"].map((c) => h("th", { scope: "col", text: c })))),
    tbody);
  const listWrap = h("div", { class: "tr-list", role: "log", "aria-live": "polite", "aria-relevant": "additions" }, table);
  const detailBox = h("div", { class: "tr-detail stack" });
  const pauseBtn = h("button", { class: "btn", type: "button", text: "Pause" });
  pauseBtn.addEventListener("click", () => {
    paused = !paused;
    pauseBtn.textContent = paused ? "Resume" : "Pause";
    if (!paused) { buffered = 0; renderList(); }
    announce(paused ? "Traffic paused" : "Traffic resumed");
  });
  const clearBtn = h("button", { class: "btn danger", type: "button", text: "Clear", onClick: async () => {
    const r = await api("console", "/api/traffic", { method: "DELETE" });
    if (r.ok) { toast("Cleared " + ((r.data && r.data.removed) ?? 0) + " entries", "ok"); entries.clear(); selected = null; detail = null; renderList(); renderDetail(); }
    else toast("Clear failed: " + (r.error || r.status), "error");
  } });

  el.append(
    h("div", { class: "view-head" }, h("h1", { text: "Traffic" }), h("div", { class: "toolbar" }, livePill, count, pauseBtn, clearBtn)),
    h("p", { class: "muted", text: "Only traffic that goes through this console is recorded. Clients that talk to the layer directly are invisible." }),
    h("div", { class: "tr-filters" },
      mkSel("channel", "channel", [["", "all"], ["rest", "rest"], ["mcp", "mcp"], ["a2a", "a2a"], ["webhook", "webhook"], ["a2a_push", "a2a_push"], ["other", "other"]]),
      mkSel("upstream", "upstream", [["", "all"], ["layer", "layer"], ["alerts", "alerts"], ["console", "console"]]),
      mkSel("status", "status", [["", "any"], ["2xx", "2xx"], ["3xx", "3xx"], ["4xx", "4xx"], ["5xx", "5xx"], ["error", "error"], ["open", "open"]]),
      mkSel("direction", "direction", [["", "any"], ["outbound", "outbound"], ["inbound", "inbound"]]),
      h("label", { class: "field" }, h("span", { text: "text filter" }), qInput)),
    errBox,
    h("div", { class: "tr-split" }, h("section", { class: "panel" }, listWrap), h("section", { class: "panel tr-detail-panel" }, detailBox)));

  let raf = null;
  function renderList() {
    const rows = sortedRows();
    count.textContent = paused ? `${rows.length} shown, ${buffered} new while paused` : `${rows.length} shown`;
    if (paused) return;
    tbody.replaceChildren(...rows.map((e) => {
      const c = statusClass(e);
      const pathTxt = e.path + (e.query ? "?" + e.query : "");
      const rpcTxt = (e.jsonrpc && e.jsonrpc.method) || (e.tag ? "tag " + e.tag : "");
      const tr = h("tr", { "data-id": e.id, tabindex: "0", class: (e.id === selected ? "sel " : "") + (c === "error" || c === "4xx" || c === "5xx" ? "err" : "") },
        h("td", { class: "mono", text: tOf(e.ts), title: String(e.ts) }),
        h("td", { text: e.direction === "inbound" ? "←" : "→", "aria-label": e.direction }),
        h("td", { text: e.upstream }),
        h("td", {}, h("span", { class: "badge", text: e.channel })),
        h("td", { text: e.method }),
        h("td", { class: "mono cut", text: pathTxt, title: pathTxt }),
        h("td", { class: "mono cut rpc", text: rpcTxt, title: rpcTxt }),
        h("td", { class: "st" }, e.state === "open" ? h("span", { class: "tr-dot", role: "img", "aria-label": "open stream", title: "open stream" }) : (e.status ?? "-")),
        h("td", { text: e.duration_ms === null || e.duration_ms === undefined ? "-" : fmtMs(e.duration_ms) }),
        );
      tr.addEventListener("click", () => select(e.id));
      tr.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(e.id); } });
      return tr;
    }));
    if (!rows.length) tbody.append(h("tr", {}, h("td", { colspan: 9, class: "empty", text: "No traffic recorded yet. Use another tab and calls appear here." })));
  }
  function scheduleList() { if (raf) return; raf = setTimeout(() => { raf = null; renderList(); }, 100); }

  function refilter(server) {
    if (server) { entries.clear(); loadList(); } else renderList();
  }

  let framesHost = null;
  function renderFrames() {
    if (framesHost && detail) framesHost.replaceChildren(framesTable(detail));
  }
  function renderDetail() {
    detailBox.replaceChildren();
    framesHost = null;
    if (!selected) { detailBox.append(h("div", { class: "empty", text: "Select an entry to see headers, bodies and SSE frames." })); return; }
    if (detailMissing) { detailBox.append(h("div", { class: "notice warn", text: "Entry no longer in buffer." })); return; }
    if (!detail) { detailBox.append(h("div", { class: "muted", text: "loading..." })); return; }
    const e = detail;
    const copyBtn = h("button", { class: "btn", type: "button", text: "Copy as curl", onClick: async () => {
      const cfg = await getConfig().catch(() => null);
      const ok = await copyText(buildCurl(e, cfg));
      toast(ok ? "curl command copied" : "Copy failed", ok ? "ok" : "error");
    } });
    detailBox.append(...[
      h("div", { class: "toolbar" }, h("strong", { class: "mono", text: e.id }), copyBtn),
      h("p", { class: "mono", text: `${e.method} ${e.path}${e.query ? "?" + e.query : ""}  ->  ${e.status ?? "-"}  (${e.state}${e.duration_ms !== null && e.duration_ms !== undefined ? ", " + fmtMs(e.duration_ms) : ""}${e.note ? ", " + e.note : ""})` }),
      e.error ? h("div", { class: "notice bad", text: "error: " + e.error }) : null,
      e.key_injected ? h("div", { class: "muted", text: "The console injected its configured layer key (shown as ***)." }) : null].filter(Boolean));
    if (e.jsonrpc) {
      const rows = [h("dt", { text: "method" }), h("dd", { class: "mono", text: e.jsonrpc.method ?? "-" }), h("dt", { text: "id" }), h("dd", { class: "mono", text: String(e.jsonrpc.id ?? "-") })];
      const jr = e.jsonrpc_response;
      if (jr) rows.push(h("dt", { text: "response" }), h("dd", { class: jr.error ? "notice bad" : "", text: jr.error ? `error ${jr.error.code}: ${jr.error.message}` : "result keys: " + (jr.result_keys || []).join(", ") }));
      detailBox.append(h("h3", { text: "JSON-RPC" }), h("dl", { class: "kv" }, rows));
    }
    detailBox.append(h("h3", { text: "Request headers" }), headerTable(e.request_headers, "Request headers"),
      h("h3", { text: `Request body (${fmtBytes(e.request_body_size ?? 0)})` }),
      e.request_body_b64 ? h("pre", { class: "pre", text: "base64: " + e.request_body_b64 }) : prettyBody(e.request_body, e.request_body_truncated),
      h("h3", { text: "Response headers" }), headerTable(e.response_headers, "Response headers"),
      h("h3", { text: `Response body (${fmtBytes(e.response_body_size ?? 0)})` }),
      e.binary ? h("div", { class: "muted", text: `binary, ${e.response_body_size ?? 0} bytes not stored` })
        : e.sse ? h("div", { class: "muted", text: "SSE stream: see frames below" })
          : prettyBody(e.response_body, e.response_body_truncated));
    if (e.sse) {
      framesHost = h("div", {});
      detailBox.append(h("h3", { text: "SSE frames" }), framesHost);
      renderFrames();
    }
  }

  ui = {
    renderList, renderDetail, renderFrames, scheduleList,
    setError(m) { errBox.hidden = !m; errBox.textContent = m || ""; },
    setLive(ok) { livePill.className = "pill " + (ok ? "ok" : "warn"); livePill.textContent = ok ? "live" : "reconnecting"; },
    update(p) {
      if (p && p.q !== undefined) { filters.q = p.q; qInput.value = p.q; refilter(true); }
      if (p && p.id) select(p.id);
    },
  };
  renderList();
  renderDetail();
  connect();
  if (selected) loadDetail(selected);
  return () => { clearTimeout(raf); raf = null; clearTimeout(qTimer); ui = null; disconnect(); };
}

registerTab({
  id: "traffic", title: "Traffic", group: "dev", order: 80,
  mount,
  update(params) { if (ui) ui.update(params); },
  unmount() { if (ui) ui = null; disconnect(); },
});
