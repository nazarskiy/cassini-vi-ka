// dev-a2a.js: A2A tab. Agent Card viewer, composer, tasks, per-task timeline (requests, responses, stream frames,
// pushes with token and dedupe badges), raw JSON-RPC editor. Wire format comes from jsonrpc.js profiles.
import {
  registerTab, h, api, proxyUrl, sseConnect, renderJson, toast, announce, injectStyle, getConfig, randomToken,
  store, navigate, fmtAge, shortId, parseJsonSafe,
} from "./core.js";
import { PROFILES, getProfile, detectProfile, buildRequest, buildUserMessage, normalizeState, artifactSummary, artifactDedupeKey } from "./jsonrpc.js";
import { postStream } from "./sse.js";

const STYLE = `
.a2a-cols{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.4fr);gap:1rem;align-items:start}
@media (max-width:900px){.a2a-cols{grid-template-columns:1fr}}
.a2a-filter{display:grid;grid-template-columns:repeat(auto-fill,minmax(11rem,1fr));gap:.5rem}
.a2a-tl{list-style:none;margin:0;padding:0;display:grid;gap:.4rem}
.a2a-tl .tl-item{display:grid;grid-template-columns:4.5rem 1.2rem 9rem 1fr;gap:.4rem;align-items:baseline}
.a2a-tl .tl-item.err{border-left:3px solid #a33}
.a2a-tl details{grid-column:1 / -1}
.a2a-tl .badges{display:inline-flex;gap:.3rem;flex-wrap:wrap}
.a2a-raw{width:100%;min-height:10rem;font-family:ui-monospace,Menlo,monospace}
.a2a-tasks tr[data-id]{cursor:pointer}
.a2a-tasks tr.sel{background:#fdf3e1}
.a2a-chips button{margin:.15rem}
`;

const SKILLS = ["query_events", "explain_event", "watch"];
const EXAMPLE_TEXTS = ["watch icao24 4b1814", "events at EKCH last 24h", "explain evt_", "registration XX-SYN01"];
const RAW_KINDS = ["send", "stream", "get", "list", "cancel", "subscribe", "pushSet", "pushGet", "pushList", "pushDelete", "extendedCard"];

// ------------------------------------------------------------ module state (lives for the page)
let card = null;
let cardStatus = "loading"; // loading | ok | missing | error
let cardError = null;
let tryAnyway = false;
const tasks = new Map();
for (const r of store.getJson("a2a.tasks", []) || []) if (r && r.id) tasks.set(r.id, r);
const timelines = new Map();   // key -> {items: []}
const dedupe = new Map();      // task key -> Map(eventKey -> {count, vias: []})
const streams = new Map();     // key -> AbortController
const pushSeen = new Set();
let selectedKey = null;
let ui = null;
let pushConn = null;
const comp = { mode: "structured", skill: "query_events", delivery: "send", push: false, text: "", explainId: "", limit: "50", filter: {} };

function persistTasks() {
  const list = [...tasks.values()].filter((r) => !String(r.id).startsWith("req_") || true)
    .sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0)).slice(0, 50);
  store.setJson("a2a.tasks", list);
}

function activeProfile() {
  const pref = store.get("a2a.profile", "auto");
  if (pref === "v1" || pref === "v0.3") return getProfile(pref);
  return getProfile(card ? detectProfile(card) : "v1");
}

// ------------------------------------------------------------ timeline model
function timeline(key) {
  if (!timelines.has(key)) timelines.set(key, { items: [] });
  return timelines.get(key);
}

function addItem(key, item) {
  const tl = timeline(key);
  const it = { t: Date.now(), badges: [], cls: "", ...item };
  let i = tl.items.length;
  while (i > 0 && tl.items[i - 1].t > it.t) i--;
  tl.items.splice(i, 0, it);
  if (tl.items.length > 1000) tl.items.shift();
  if (ui) ui.timelineChanged(key);
  return it;
}

function learnTask(key, patch) {
  let rec = tasks.get(key);
  if (!rec) { rec = { id: key, createdAt: Date.now(), label: patch.label || "", mode: patch.mode || "", tag: null, token: null, lastState: "unknown" }; tasks.set(key, rec); }
  const before = rec.lastState;
  Object.assign(rec, Object.fromEntries(Object.entries(patch).filter(([, v]) => v !== undefined && v !== null)));
  rec.lastUpdate = Date.now();
  persistTasks();
  if (patch.lastState && patch.lastState !== before) announce(`task ${shortId(rec.id)} is ${patch.lastState}`);
  if (ui) ui.tasksChanged();
  return rec;
}

function adoptKey(oldKey, newId) {
  if (!newId || oldKey === newId) return newId || oldKey;
  const tl = timelines.get(oldKey);
  if (tl) {
    const dst = timeline(newId);
    dst.items.push(...tl.items);
    dst.items.sort((a, b) => a.t - b.t);
    timelines.delete(oldKey);
  }
  if (dedupe.has(oldKey)) { dedupe.set(newId, dedupe.get(oldKey)); dedupe.delete(oldKey); }
  const rec = tasks.get(oldKey);
  if (rec) {
    tasks.delete(oldKey);
    const existing = tasks.get(newId);
    tasks.set(newId, { ...(existing || {}), ...rec, id: newId, tag: rec.tag || (existing && existing.tag), token: rec.token || (existing && existing.token) });
  }
  if (streams.has(oldKey)) { streams.set(newId, streams.get(oldKey)); streams.delete(oldKey); }
  if (selectedKey === oldKey) selectedKey = newId;
  persistTasks();
  if (ui) { ui.tasksChanged(); ui.timelineChanged(newId); }
  return newId;
}

function noteArtifact(key, artifact, via) {
  const dk = artifactDedupeKey(artifact);
  if (!dk) return [];
  if (!dedupe.has(key)) dedupe.set(key, new Map());
  const m = dedupe.get(key);
  const rec = m.get(dk);
  if (!rec) { m.set(dk, { count: 1, vias: [via] }); return [{ text: "new", cls: "ok" }]; }
  rec.count++; rec.vias.push(via);
  return [{ text: `duplicate x${rec.count}`, cls: "bad" }, { text: "seen via " + [...new Set(rec.vias)].join("+"), cls: "" }];
}

function briefText(s, n = 110) { s = String(s || "").replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n) + "..." : s; }

function errHint(code, status) {
  if (code === -32009) return " (version not supported: use profile v1, header A2A-Version: 1.0)";
  if (status === 401) return " (set the layer API key in Settings)";
  return "";
}

// ctx = {key, via}; handles one JSON-RPC envelope {result|error}
function handleEnvelope(ctx, profile, env, via, extra = {}) {
  if (!env || typeof env !== "object") { addItem(ctx.key, { dir: "in", kind: "response", summary: "not JSON-RPC", raw: env, cls: "err" }); return; }
  if (env.error) {
    const e = env.error;
    addItem(ctx.key, { dir: "in", kind: via === "frame" ? "stream error" : "error response", cls: "err", summary: `${e.code} ${e.message || ""}${errHint(e.code)}`, raw: env, ...extra });
    return;
  }
  const u = profile.unwrap(env.result);
  const label = via === "frame" ? "frame" : "response";
  if (u.kind === "task") {
    if (u.id && ctx.key !== u.id) ctx.key = adoptKey(ctx.key, u.id);
    learnTask(ctx.key, { lastState: u.state, contextId: u.contextId });
    addItem(ctx.key, { dir: "in", kind: `${label} task`, summary: `${shortId(u.id)} ${u.state}${u.text ? " - " + briefText(u.text) : ""}`, raw: env, ...extra });
    for (const art of u.artifacts || []) {
      addItem(ctx.key, { dir: "in", kind: `${label} artifact`, summary: summaryOfArtifact(art), raw: art, artifact: art, badges: noteArtifact(ctx.key, art, via) });
    }
  } else if (u.kind === "message") {
    addItem(ctx.key, { dir: "in", kind: `${label} message`, summary: briefText(u.text) || "(no text)", raw: env, message: u.message, ...extra });
    learnTask(ctx.key, { lastState: "message" });
  } else if (u.kind === "status") {
    if (u.taskId && ctx.key !== u.taskId) ctx.key = adoptKey(ctx.key, u.taskId);
    learnTask(ctx.key, { lastState: u.state });
    addItem(ctx.key, { dir: "in", kind: "statusUpdate", summary: `${u.state}${u.final ? " (final)" : ""}${u.text ? " - " + briefText(u.text) : ""}`, raw: env,
      badges: u.final ? [{ text: "final", cls: "" }] : [], ...extra });
  } else if (u.kind === "artifact") {
    if (u.taskId && ctx.key !== u.taskId) ctx.key = adoptKey(ctx.key, u.taskId);
    addItem(ctx.key, { dir: "in", kind: "artifactUpdate", summary: summaryOfArtifact(u.artifact), raw: env, artifact: u.artifact, badges: noteArtifact(ctx.key, u.artifact, via), ...extra });
  } else {
    addItem(ctx.key, { dir: "in", kind: `${label} (unknown shape)`, summary: briefText(JSON.stringify(env.result)), raw: env, ...extra });
  }
}

function summaryOfArtifact(a) {
  const s = artifactSummary(a);
  return `${s.name || "artifact"} ${s.id ? shortId(s.id) : ""}${s.texts[0] ? " - " + briefText(s.texts[0], 80) : ""}`;
}

// ------------------------------------------------------------ transport
function plainHttpError(r) {
  const d = r.data;
  let code = "", msg = "";
  if (d && typeof d === "object") {
    const x = d.detail && typeof d.detail === "object" ? d.detail : d;
    code = x.code || ""; msg = x.message || (typeof d.detail === "string" ? d.detail : "");
  } else if (typeof d === "string") msg = d.slice(0, 200);
  return `HTTP ${r.status} ${code}${msg ? ": " + msg : ""}${errHint(null, r.status)}`;
}

async function rpcOnce(ctx, profile, req) {
  const r = await api("layer", "/a2a", { method: "POST", json: req, headers: profile.headers });
  if (r.status === 0) { addItem(ctx.key, { dir: "in", kind: "network error", cls: "err", summary: r.error || "request failed", raw: { error: r.error } }); return r; }
  if (r.data && typeof r.data === "object" && (r.data.jsonrpc || "result" in r.data || "error" in r.data)) {
    handleEnvelope(ctx, profile, r.data, "response");
  } else {
    addItem(ctx.key, { dir: "in", kind: "http response", cls: r.ok ? "" : "err", summary: plainHttpError(r), raw: r.data });
  }
  return r;
}

function overrideHeaders(profile, accept) {
  const hd = { "Content-Type": "application/json", Accept: accept, ...profile.headers };
  const key = store.get("apiKey", null);
  if (key) hd["X-API-Key"] = key;
  return hd;
}

async function rpcStream(ctx, profile, req) {
  const ac = new AbortController();
  streams.set(ctx.key, ac);
  let status = 0;
  await postStream(proxyUrl("layer", "/a2a"), {
    headers: overrideHeaders(profile, "text/event-stream"),
    body: JSON.stringify(req),
    signal: ac.signal,
    onOpen: (o) => { status = o.status; },
    onFrame: (f, tMs) => {
      if (f.comment) return;
      const j = parseJsonSafe(f.data);
      if (j.ok && j.value && typeof j.value === "object" && (j.value.jsonrpc || "result" in j.value || "error" in j.value)) {
        handleEnvelope(ctx, profile, j.value, "frame", { frameOffset: tMs });
      } else {
        addItem(ctx.key, { dir: "in", kind: "stream frame", cls: status >= 400 ? "err" : "", summary: status >= 400 ? `HTTP ${status}${errHint(null, status)}: ${briefText(f.data, 140)}` : briefText(f.data, 140), raw: j.ok ? j.value : f.data });
      }
    },
    onError: (e) => addItem(ctx.key, { dir: "in", kind: "stream closed", cls: "err", summary: "network error: " + ((e && e.message) || e) + ". The task stays working; use Resubscribe.", raw: { error: String(e) } }),
    onClose: (c) => {
      streams.delete(ctx.key);
      if (c && c.aborted) addItem(ctx.key, { dir: "in", kind: "stream closed", summary: "closed by the console", raw: c });
      else if (!c || !c.error) addItem(ctx.key, { dir: "in", kind: "stream closed", summary: "server ended the stream", raw: c });
    },
  });
}

// ------------------------------------------------------------ actions
function filterSummary(data) { return data ? `${data.skill}${data.id ? " " + shortId(data.id) : ""}${data.filter && Object.keys(data.filter).length ? " " + briefText(JSON.stringify(data.filter), 60) : ""}` : ""; }

async function sendCompose(getData, getText) {
  const profile = activeProfile();
  const data = comp.mode === "structured" ? getData() : null;
  const text = comp.mode === "text" ? getText() : null;
  if (comp.mode === "structured" && data.skill === "explain_event" && !data.id) { toast("Enter an event id", "error"); return; }
  if (comp.mode === "text" && !text) { toast("Enter some text", "error"); return; }
  const stream = comp.delivery === "stream";
  const cfg = await getConfig();
  const pushOn = comp.push;
  const tag = pushOn ? "a" + randomToken(6) : null;
  const token = pushOn ? randomToken(16) : null;
  const skill = data ? data.skill : (/^\s*watch\b/i.test(text || "") ? "watch" : null);
  const configuration = profile.sendConfig({
    push: pushOn ? { url: cfg.push_url_base + tag, token } : null,
    returnImmediately: pushOn && !stream && skill === "watch",
  });
  const params = { message: buildUserMessage(profile, { text, data }) };
  if (configuration) params.configuration = configuration;
  const req = buildRequest(profile, stream ? "stream" : "send", params);
  const key = "req_" + randomToken(4);
  const ctx = { key };
  learnTask(key, { label: data ? filterSummary(data) : briefText(text, 50), mode: stream ? "stream" : "send", tag, token, lastState: "submitted" });
  selectedKey = key;
  addItem(key, { dir: "out", kind: "request", summary: `${req.method} id=${req.id} ${data ? filterSummary(data) : briefText(text, 60)}${pushOn ? " +push" : ""}`, raw: req });
  if (ui) ui.selectKey(key);
  if (stream) await rpcStream(ctx, profile, req);
  else await rpcOnce(ctx, profile, req);
  if (ui) ui.selectKey(ctx.key);
}

async function taskAction(rec, kind) {
  const profile = activeProfile();
  const ctx = { key: rec.id };
  let params = { id: rec.id };
  if (kind === "pushSet") {
    const cfg = await getConfig();
    const tag = rec.tag || "a" + randomToken(6), token = rec.token || randomToken(16);
    rec = learnTask(rec.id, { tag, token });
    params = profile.pushSetParams(rec.id, { url: cfg.push_url_base + tag, token });
    if (profile.id === "v1") toast("Experimental: the v1 push-config params layout is a guess (see the raw editor)", "info");
  }
  const req = buildRequest(profile, kind, params);
  addItem(ctx.key, { dir: "out", kind: "request", summary: `${req.method} id=${req.id}`, raw: req });
  if (kind === "subscribe") await rpcStream(ctx, profile, req);
  else await rpcOnce(ctx, profile, req);
}

// ------------------------------------------------------------ push monitor
function processPush(entry) {
  if (!entry || pushSeen.has(entry.id)) return;
  pushSeen.add(entry.id);
  const body = parseJsonSafe(entry.request_body);
  if (!body.ok || !body.value || typeof body.value !== "object") return;
  let profile = activeProfile();
  let u = profile.unwrap(body.value);
  if (u.kind === "unknown") { profile = profile.id === "v1" ? PROFILES["v0.3"] : PROFILES.v1; u = profile.unwrap(body.value); }
  const bodyTaskId = u.kind === "task" ? u.id : u.kind === "status" || u.kind === "artifact" ? u.taskId : null;
  let rec = null;
  for (const r of tasks.values()) if (entry.tag && r.tag === entry.tag) { rec = r; break; }
  if (!rec && bodyTaskId) rec = tasks.get(bodyTaskId) || null;
  if (!rec) return;
  let key = rec.id;
  if (bodyTaskId && key !== bodyTaskId) key = adoptKey(key, bodyTaskId);
  const hdrs = entry.request_headers || {};
  const got = hdrs["x-a2a-notification-token"];
  const cur = tasks.get(key) || rec;
  const tokenBadge = !got ? { text: "no token", cls: "bad" } : cur.token && got === cur.token ? { text: "token ok", cls: "ok" } : { text: "token MISMATCH", cls: "bad" };
  const t = Date.parse(entry.ts) || Date.now();
  const kindLabel = u.kind === "status" ? "statusUpdate" : u.kind === "artifact" ? "artifactUpdate" : u.kind;
  if (u.kind === "status" || u.kind === "task") learnTask(key, { lastState: u.state });
  const badges = [tokenBadge];
  if (u.kind === "artifact") badges.push(...noteArtifact(key, u.artifact, "push"));
  addItem(key, {
    t, dir: "in", kind: "push received", badges, raw: body.value,
    summary: u.kind === "artifact" ? `${kindLabel} ${summaryOfArtifact(u.artifact)}` : `${kindLabel}${u.state ? " " + u.state : ""}`,
    artifact: u.kind === "artifact" ? u.artifact : undefined,
  });
}

async function fetchPushEntry(id) {
  if (pushSeen.has(id)) return;
  const r = await api("console", "/api/traffic/" + encodeURIComponent(id));
  if (r.ok && r.data) processPush(r.data);
}

function startPushMonitor() {
  if (pushConn) return;
  pushConn = sseConnect(proxyUrl("console", "/api/traffic/stream"), {
    onEvent: (name, data) => {
      if (name === "entry" && data && data.channel === "a2a_push" && data.state === "done") fetchPushEntry(data.id);
    },
    onError: () => {},
  }, { events: ["entry"] });
  api("console", "/api/traffic", { query: { channel: "a2a_push", include: "body", limit: 100 } }).then((r) => {
    if (r.ok && r.data && Array.isArray(r.data.items)) [...r.data.items].sort((a, b) => a.seq - b.seq).forEach(processPush);
  });
}

// ------------------------------------------------------------ rendering helpers
function badgeEl(b) { return h("span", { class: "badge " + (b.cls || ""), text: b.text }); }

function eventRowsTable(rows) {
  const subj = (s) => (s ? (s.airfield || s.icao24 || s.registration || s.callsign || "") : "");
  return h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Events in this artifact" }),
    h("thead", {}, h("tr", {}, ["id", "type", "start", "subject", "score", "confidence", "summary"].map((c) => h("th", { scope: "col", text: c })))),
    h("tbody", {}, rows.map((r) => h("tr", {},
      h("td", {}, h("a", { class: "mono", href: "#dev/events?id=" + encodeURIComponent(r.id), text: shortId(r.id || ""),
        onClick: (e) => { e.preventDefault(); navigate("#dev/events", { id: r.id }); } })),
      h("td", { text: r.type ?? "" }), h("td", { class: "mono", text: (r.time && r.time.start) || "" }), h("td", { text: subj(r.subject) }),
      h("td", { text: r.score ?? "" }), h("td", { text: r.confidence ?? "" }), h("td", { text: r.summary ?? "" })))));
}

function eventCard(ev) {
  return h("div", { class: "panel" },
    h("strong", { text: ev.summary || ev.id }),
    h("div", { class: "muted", text: `${ev.type || ""} score ${ev.score ?? "-"} confidence ${ev.confidence ?? "-"}` }),
    h("a", { href: "#dev/events?id=" + encodeURIComponent(ev.id), text: "Open in Events", onClick: (e) => { e.preventDefault(); navigate("#dev/events", { id: ev.id }); } }));
}

function renderArtifact(art) {
  const s = artifactSummary(art);
  const box = h("div", { class: "stack" });
  box.append(h("div", { class: "muted", text: `artifact ${s.name || ""} ${s.id || ""}` }));
  for (const t of s.texts) box.append(h("pre", { class: "pre", text: t }));
  for (const d of s.datas) {
    if (d && typeof d === "object" && Array.isArray(d.events)) {
      const rest = { ...d }; delete rest.events;
      box.append(eventRowsTable(d.events), h("details", {}, h("summary", { text: "other fields" }), renderJson(rest, { collapsed: true })));
    } else if (d && typeof d === "object" && d.event && typeof d.event === "object") box.append(eventCard(d.event));
    else box.append(renderJson(d, { collapsed: true }));
  }
  return box;
}

function renderItem(it, t0) {
  const det = h("details", {}, h("summary", { text: "details" }));
  if (it.artifact) det.append(renderArtifact(it.artifact));
  det.append(renderJson(it.raw === undefined ? null : it.raw, { collapsed: true }));
  return h("li", { class: "tl-item " + (it.dir === "out" ? "out" : "in") + (it.cls === "err" ? " err" : "") },
    h("span", { class: "tl-time mono", text: "+" + ((it.t - t0) / 1000).toFixed(2) + " s" }),
    h("span", { text: it.dir === "out" ? "→" : "←", "aria-label": it.dir === "out" ? "console to layer" : "layer to console" }),
    h("strong", { text: it.kind }),
    h("span", {}, it.summary || "", " ", h("span", { class: "badges" }, (it.badges || []).map(badgeEl)),
      it.frameOffset !== undefined ? h("span", { class: "muted", text: ` (+${it.frameOffset} ms)` }) : null),
    det);
}

function labelInput(label, input) { return h("label", { class: "field" }, h("span", { text: label }), input); }

function csv(v) { return v.split(",").map((x) => x.trim()).filter(Boolean); }

function filterForm(onChange) {
  const types = ["airport_disruption", "watchlist_flight"].map((t) => {
    const cb = h("input", { type: "checkbox", value: t });
    cb.addEventListener("change", onChange);
    return { t, cb, el: h("label", { class: "check" }, cb, h("span", { text: " " + t })) };
  });
  const mk = (ph) => { const i = h("input", { type: "text", placeholder: ph || "" }); i.addEventListener("input", onChange); return i; };
  const f = { airfield: mk("EKCH,EDDM"), icao24: mk("4b1814"), h3: mk("872a1072bffffff"), bbox: mk("minLon,minLat,maxLon,maxLat"),
    since: mk("2026-11-28T00:00:00Z"), until: mk("ISO UTC"), min_score: mk("0..1"), min_confidence: mk("0..1") };
  const el = h("div", { class: "stack" }, h("div", { class: "chips" }, types.map((x) => x.el)),
    h("div", { class: "a2a-filter" }, Object.entries(f).map(([k, i]) => labelInput(k, i))));
  return {
    el,
    get() {
      const o = {};
      const ts = types.filter((x) => x.cb.checked).map((x) => x.t);
      if (ts.length) o.type = ts;
      for (const k of ["airfield", "icao24", "h3"]) { const v = csv(f[k].value); if (v.length) o[k] = v; }
      const bb = csv(f.bbox.value);
      if (bb.length) o.bbox = bb.length === 4 && bb.every((x) => x !== "" && !isNaN(Number(x))) ? bb.map(Number) : f.bbox.value;
      for (const k of ["since", "until"]) if (f[k].value.trim()) o[k] = f[k].value.trim();
      for (const k of ["min_score", "min_confidence"]) if (f[k].value.trim() !== "" && !isNaN(Number(f[k].value))) o[k] = Number(f[k].value);
      return o;
    },
    set(o = {}) {
      types.forEach((x) => { x.cb.checked = Array.isArray(o.type) && o.type.includes(x.t); });
      for (const k of ["airfield", "icao24", "h3"]) f[k].value = Array.isArray(o[k]) ? o[k].join(",") : "";
      f.bbox.value = Array.isArray(o.bbox) ? o.bbox.join(",") : o.bbox || "";
      for (const k of ["since", "until", "min_score", "min_confidence"]) f[k].value = o[k] ?? "";
    },
  };
}

// ------------------------------------------------------------ card
function renderCard(box) {
  box.replaceChildren();
  if (cardStatus === "loading") { box.append(h("div", { class: "muted", text: "loading card..." })); return; }
  if (cardStatus !== "ok") {
    box.append(h("div", { class: "empty", text: cardStatus === "missing"
      ? "A2A not available yet: the layer does not serve an Agent Card (T16 not deployed in this layer process)."
      : "Could not read the Agent Card: " + (cardError || "unknown error") }));
    return;
  }
  const c = card;
  const ifaces = Array.isArray(c.supportedInterfaces) && c.supportedInterfaces.length
    ? c.supportedInterfaces.map((i) => `${i.url} (${i.protocolBinding || "?"} ${i.protocolVersion || ""})`)
    : [`${c.url || "-"} (protocol ${c.protocolVersion || "?"})`];
  const caps = c.capabilities || {};
  const sec = Object.entries(c.securitySchemes || {}).map(([k, v]) => {
    const a = (v && (v.apiKeySecurityScheme || v.apiKeySecurity || v)) || {};
    return `${k}: ${a.location || a.in || "?"} ${a.name || ""}`;
  });
  const nSk = (c.skills || []).length;
  const summary = `${c.name || "agent"} v${c.version || "?"} | streaming ${caps.streaming ? "yes" : "no"} | push ${caps.pushNotifications ? "yes" : "no"} | ${nSk} skill${nSk === 1 ? "" : "s"}`;
  const det = h("details", { class: "a2a-card" }, h("summary", { text: summary }));
  det.addEventListener("toggle", () => store.set("a2a.cardOpen", det.open ? "1" : "0"));
  det.open = store.get("a2a.cardOpen", "0") === "1";
  box.append(det);
  det.append(
    h("dl", { class: "kv" },
      h("dt", { text: "name" }), h("dd", { text: c.name || "-" }),
      h("dt", { text: "version" }), h("dd", { text: c.version || "-" }),
      h("dt", { text: "description" }), h("dd", { text: c.description || "-" }),
      h("dt", { text: "interfaces" }), h("dd", {}, ifaces.map((x) => h("div", { class: "mono", text: x }))),
      h("dt", { text: "capabilities" }), h("dd", {},
        h("span", { class: "badge " + (caps.streaming ? "ok" : ""), text: "streaming " + (caps.streaming ? "yes" : "no") }), " ",
        h("span", { class: "badge " + (caps.pushNotifications ? "ok" : ""), text: "push " + (caps.pushNotifications ? "yes" : "no") })),
      h("dt", { text: "security" }), h("dd", { class: "mono", text: sec.join("; ") || "-" }),
      h("dt", { text: "requirements" }), h("dd", { class: "mono", text: JSON.stringify(c.securityRequirements || c.security || []) }),
      h("dt", { text: "modes" }), h("dd", { class: "mono", text: `in ${(c.defaultInputModes || []).join(",")} / out ${(c.defaultOutputModes || []).join(",")}` })),
    h("h3", { text: "Skills" }),
    ...(c.skills || []).map((s) => h("div", { class: "stack" },
      h("strong", { text: `${s.id} - ${s.name || ""}` }), h("div", { class: "muted", text: s.description || "" }),
      h("div", { class: "muted", text: "tags: " + (s.tags || []).join(", ") }),
      h("div", { class: "chips a2a-chips" }, (s.examples || []).map((ex) => h("button", { class: "btn quiet", type: "button", text: ex, onClick: () => ui && ui.prefillText(ex) }))))),
    h("details", {}, h("summary", { text: "Raw card" }), renderJson(c, { collapsed: true })));
}

async function loadCard() {
  cardStatus = "loading";
  const r = await api("layer", "/.well-known/agent-card.json");
  if (r.status === 404) { cardStatus = "missing"; card = null; }
  else if (r.ok && r.data && typeof r.data === "object") { cardStatus = "ok"; card = r.data; }
  else { cardStatus = "error"; card = null; cardError = r.error || `HTTP ${r.status}`; }
  if (ui) ui.cardChanged();
}

// ------------------------------------------------------------ mount
function mount(el, params = {}) {
  injectStyle("a2a", STYLE);
  startPushMonitor();

  const cardBox = h("div", { class: "stack" });
  const profSel = h("select", { "aria-label": "Wire profile" }, ["auto", "v1", "v0.3"].map((v) => h("option", { value: v, text: v })));
  profSel.value = store.get("a2a.profile", "auto");
  const profDetail = h("span", {});
  const profNoteBody = h("p", { class: "muted", text: "Data-part numbers arrive as floats (5 shown as 5.0). A push is sent for every task event; only artifactUpdate carries events. A watch via SendMessage blocks until terminal unless returnImmediately is set (done automatically with push)." });
  const profNote = h("details", { class: "muted" }, h("summary", {}, profDetail), profNoteBody);
  const updProfNote = () => { profDetail.textContent = `wire profile active: ${activeProfile().id} (notes)`; };
  profSel.addEventListener("change", () => { store.set("a2a.profile", profSel.value); updProfNote(); fillRawTemplate(); });

  // composer
  const modeSel = h("select", { "aria-label": "Message form" }, h("option", { value: "structured", text: "Structured" }), h("option", { value: "text", text: "Free text" }));
  const skillSel = h("select", { "aria-label": "Skill" }, SKILLS.map((s) => h("option", { value: s, text: s })));
  const ff = filterForm(() => { comp.filter = ff.get(); preview(); });
  const limitIn = h("input", { type: "number", min: "1", max: "100" });
  const idIn = h("input", { type: "text", placeholder: "evt_..." });
  const recentSel = h("select", { "aria-label": "Pick from recent events" }, h("option", { value: "", text: "(pick from recent events)" }));
  const textArea = h("textarea", { rows: "3", "aria-label": "Free text message", placeholder: "watch icao24 4b1814" });
  const previewPre = h("pre", { class: "pre", "aria-label": "Data part preview" });
  const deliverySel = h("select", { "aria-label": "Delivery" }, h("option", { value: "send", text: "message send (one-shot)" }), h("option", { value: "stream", text: "message stream (SSE)" }));
  const pushChk = h("input", { type: "checkbox" });
  const structuredBox = h("div", { class: "stack" },
    labelInput("skill", skillSel),
    h("div", { id: "a2a-filter-box" }, ff.el),
    labelInput("limit (1..100)", limitIn),
    h("div", { class: "stack" }, labelInput("event id", idIn), recentSel),
    h("div", {}, h("div", { class: "muted", text: "data part preview" }), previewPre));
  const filterHost = structuredBox.children[1], limitHost = structuredBox.children[2], idHost = structuredBox.children[3];
  const chipsBox = h("div", { class: "chips a2a-chips" }, EXAMPLE_TEXTS.map((t) => h("button", { class: "btn quiet", type: "button", text: t, onClick: () => { textArea.value = t; comp.text = t; } })));
  const textBox = h("div", { class: "stack" }, labelInput("text", textArea), chipsBox);
  const sendBtn = h("button", { class: "btn primary", type: "button", text: "Send" });
  const fieldset = h("fieldset", { class: "stack" }, h("legend", { text: "Composer" }),
    labelInput("form", modeSel), structuredBox, textBox, labelInput("delivery", deliverySel),
    h("label", { class: "check" }, pushChk, h("span", { text: " Push to this console" })), sendBtn);

  const tryChk = h("input", { type: "checkbox" });
  const tryBox = h("label", { class: "check" }, tryChk, h("span", { text: " try anyway (no Agent Card)" }));
  tryChk.checked = tryAnyway;
  tryChk.addEventListener("change", () => { tryAnyway = tryChk.checked; applyEnabled(); });

  function currentData() {
    const d = { skill: comp.skill };
    if (comp.skill === "explain_event") { if (comp.explainId) d.id = comp.explainId; }
    else {
      const flt = ff.get();
      if (Object.keys(flt).length) d.filter = flt;
      if (comp.skill === "query_events" && comp.limit !== "" && !isNaN(Number(comp.limit))) d.limit = Number(comp.limit);
    }
    return d;
  }
  function preview() { previewPre.textContent = JSON.stringify(currentData(), null, 2); }
  function syncVisibility() {
    structuredBox.hidden = comp.mode !== "structured";
    textBox.hidden = comp.mode !== "text";
    filterHost.hidden = comp.skill === "explain_event";
    limitHost.hidden = comp.skill !== "query_events";
    idHost.hidden = comp.skill !== "explain_event";
  }
  function syncFromState() {
    modeSel.value = comp.mode; skillSel.value = comp.skill; deliverySel.value = comp.delivery;
    pushChk.checked = comp.push; limitIn.value = comp.limit; idIn.value = comp.explainId; textArea.value = comp.text;
    ff.set(comp.filter); syncVisibility(); preview();
  }
  modeSel.addEventListener("change", () => { comp.mode = modeSel.value; syncVisibility(); });
  skillSel.addEventListener("change", () => { comp.skill = skillSel.value; syncVisibility(); preview(); });
  deliverySel.addEventListener("change", () => { comp.delivery = deliverySel.value; });
  pushChk.addEventListener("change", () => { comp.push = pushChk.checked; });
  limitIn.addEventListener("input", () => { comp.limit = limitIn.value; preview(); });
  idIn.addEventListener("input", () => { comp.explainId = idIn.value.trim(); preview(); });
  textArea.addEventListener("input", () => { comp.text = textArea.value; });
  recentSel.addEventListener("change", () => { if (recentSel.value) { idIn.value = recentSel.value; comp.explainId = recentSel.value; preview(); } });
  sendBtn.addEventListener("click", async () => {
    sendBtn.disabled = true;
    try { await sendCompose(currentData, () => comp.text.trim()); } finally { sendBtn.disabled = false; applyEnabled(); }
  });
  api("layer", "/v1/events", { query: { limit: 20 } }).then((r) => {
    if (r.ok && r.data && Array.isArray(r.data.items)) {
      r.data.items.forEach((e) => recentSel.append(h("option", { value: e.id, text: `${shortId(e.id)} ${e.type} ${briefText(e.summary, 50)}` })));
    }
  });

  // tasks + conversation
  const tasksBox = h("div", {});
  const convBox = h("div", { class: "stack" });
  const tlList = h("ol", { class: "timeline a2a-tl", "aria-live": "polite", "aria-label": "Conversation timeline" });
  const convHead = h("div", { class: "toolbar" });

  function renderTasks() {
    const rows = [...tasks.values()].sort((a, b) => (b.lastUpdate || b.createdAt || 0) - (a.lastUpdate || a.createdAt || 0));
    if (!rows.length) { tasksBox.replaceChildren(h("div", { class: "empty", text: "No tasks yet. Send a message." })); return; }
    const act = (label, kind, rec) => h("button", { class: "btn quiet", type: "button", text: label, onClick: (e) => { e.stopPropagation(); selectKey(rec.id); taskAction(rec, kind); } });
    tasksBox.replaceChildren(h("table", { class: "data a2a-tasks" }, h("caption", { class: "visually-hidden", text: "Tasks known to this browser" }),
      h("thead", {}, h("tr", {}, ["task", "label", "state", "updated", "actions"].map((c) => h("th", { scope: "col", text: c })))),
      h("tbody", {}, rows.map((r) => {
        const tr = h("tr", { "data-id": r.id, tabindex: "0", class: r.id === selectedKey ? "sel" : "" },
          h("td", { class: "mono", text: String(r.id).startsWith("req_") ? "(pending)" : shortId(r.id) }),
          h("td", { text: r.label || "" }),
          h("td", {}, h("span", { class: "badge " + (r.lastState === "failed" || r.lastState === "rejected" ? "bad" : r.lastState === "completed" ? "ok" : ""), text: normalizeState(r.lastState) === "unknown" ? r.lastState || "unknown" : normalizeState(r.lastState) })),
          h("td", { text: r.lastUpdate ? fmtAge(new Date(r.lastUpdate).toISOString()) : "-" }),
          h("td", {}, act("Refresh", "get", r), act("Cancel", "cancel", r), act("Resubscribe", "subscribe", r),
            act("Set push config (experimental)", "pushSet", r)));
        tr.addEventListener("click", () => selectKey(r.id));
        tr.addEventListener("keydown", (e) => { if (e.key === "Enter") selectKey(r.id); });
        return tr;
      }))));
  }

  function renderConv() {
    const tl = selectedKey ? timelines.get(selectedKey) : null;
    const rec = selectedKey ? tasks.get(selectedKey) : null;
    convHead.replaceChildren(...[h("strong", { text: rec ? `Task ${shortId(rec.id)}` : "Conversation" }),
      rec && rec.tag ? h("span", { class: "muted mono", text: `push tag ${rec.tag}` }) : null,
      rec && streams.has(rec.id) ? h("button", { class: "btn quiet", type: "button", text: "Close stream", onClick: () => { const a = streams.get(rec.id); if (a) a.abort(); } }) : null].filter(Boolean));
    if (!tl || !tl.items.length) { tlList.replaceChildren(h("li", { class: "empty", text: selectedKey ? "No items recorded in this session." : "Select or send a task." })); return; }
    const t0 = tl.items[0].t;
    tlList.replaceChildren(...tl.items.map((it) => renderItem(it, t0)));
  }

  function selectKey(k) { selectedKey = k; renderTasks(); renderConv(); fillRawTemplate(); }

  // raw editor
  const rawSel = h("select", { "aria-label": "Method template" }, RAW_KINDS.map((k) => h("option", { value: k, text: k })));
  const rawArea = h("textarea", { class: "a2a-raw", "aria-label": "Raw JSON-RPC request", spellcheck: "false" });
  const rawOut = h("div", { class: "stack", "aria-live": "polite" });
  const rawSend = h("button", { class: "btn", type: "button", text: "Send as POST" });
  function selectedTaskId() { const k = selectedKey; return k && !String(k).startsWith("req_") ? k : "TASK_ID"; }
  function template(kind) {
    const p = activeProfile(); const id = selectedTaskId();
    let params;
    switch (kind) {
      case "send": case "stream": params = { message: buildUserMessage(p, { text: "events at EKCH last 24h" }) }; break;
      case "get": case "cancel": case "subscribe": params = { id }; break;
      case "list": case "extendedCard": params = {}; break;
      case "pushSet": params = p.pushSetParams(id, { url: ((cachedCfg && cachedCfg.push_url_base) || "http://127.0.0.1:8300/console/hooks/a2a-push/") + "rawtest", token: "tok-raw" }); break;
      case "pushGet": case "pushDelete": params = { taskId: id, id: "" }; break;
      case "pushList": params = { taskId: id }; break;
      default: params = {};
    }
    return buildRequest(p, kind, params);
  }
  let cachedCfg = null;
  getConfig().then((c) => { cachedCfg = c; }).catch(() => {});
  function fillRawTemplate() { rawArea.value = JSON.stringify(template(rawSel.value), null, 2); }
  rawSel.addEventListener("change", fillRawTemplate);
  rawSend.addEventListener("click", async () => {
    const j = parseJsonSafe(rawArea.value);
    if (!j.ok || !j.value || typeof j.value !== "object") { rawOut.replaceChildren(h("div", { class: "notice bad", role: "alert", text: "Not valid JSON: " + (j.error || "") })); return; }
    const profile = activeProfile();
    rawOut.replaceChildren(h("div", { class: "muted", text: "sending..." }));
    let status = 0, hdrs = null; const frames = [];
    await postStream(proxyUrl("layer", "/a2a"), {
      headers: overrideHeaders(profile, "application/json, text/event-stream"), body: JSON.stringify(j.value),
      onOpen: (o) => { status = o.status; hdrs = {}; if (o.headers && o.headers.forEach) o.headers.forEach((v, k) => { hdrs[k] = v; }); },
      onFrame: (f, t) => frames.push({ t, event: f.event, data: f.data, comment: f.comment }),
      onError: (e) => rawOut.replaceChildren(h("div", { class: "notice bad", role: "alert", text: "network error: " + ((e && e.message) || e) })),
    });
    if (!status) return;
    const parsed = frames.filter((f) => !f.comment).map((f) => ({ f, j: parseJsonSafe(f.data) }));
    rawOut.replaceChildren(h("dl", { class: "kv" }, h("dt", { text: "status" }), h("dd", { text: String(status) })),
      h("details", {}, h("summary", { text: "response headers" }), renderJson(hdrs || {}, { collapsed: true })),
      ...parsed.map(({ f, j: pj }) => h("div", {}, h("div", { class: "muted", text: `frame +${f.t} ms ${f.event || ""}` }), pj.ok && pj.value && typeof pj.value === "object" ? renderJson(pj.value) : h("pre", { class: "pre", text: f.data }))));
    // add to the conversation when a task id is present
    let tid = null;
    for (const { j: pj } of parsed) if (pj.ok && pj.value && pj.value.result) {
      const u = profile.unwrap(pj.value.result);
      tid = (u.kind === "task" ? u.id : u.taskId) || tid;
    }
    const pid = j.value.params && (j.value.params.id || j.value.params.taskId);
    tid = tid || (pid && pid !== "TASK_ID" ? pid : null);
    if (tid) {
      const ctx = { key: tid };
      learnTask(tid, { label: tasks.has(tid) ? undefined : "raw " + (j.value.method || ""), mode: "raw" });
      addItem(tid, { dir: "out", kind: "request (raw)", summary: String(j.value.method), raw: j.value });
      for (const { j: pj } of parsed) if (pj.ok && pj.value && typeof pj.value === "object") handleEnvelope(ctx, profile, pj.value, parsed.length > 1 ? "frame" : "response");
      selectKey(ctx.key);
    }
  });

  function applyEnabled() {
    const disabled = cardStatus !== "ok" && !tryAnyway;
    fieldset.disabled = disabled; rawSend.disabled = disabled; rawSel.disabled = disabled; rawArea.disabled = disabled;
    tryBox.hidden = cardStatus === "ok" || cardStatus === "loading";
  }

  el.append(
    h("div", { class: "view-head" }, h("h1", { text: "A2A" }), h("div", { class: "toolbar" }, labelInput("profile", profSel), tryBox)),
    profNote,
    h("div", { class: "a2a-cols" },
      h("div", { class: "stack" },
        h("section", { class: "panel" }, fieldset),
        h("section", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Tasks" })), tasksBox),
        h("section", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Agent Card" })), cardBox)),
      h("section", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Conversation" })), convHead, tlList)),
    h("section", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Raw JSON-RPC" })),
      h("div", { class: "toolbar" }, labelInput("template", rawSel), rawSend), rawArea, rawOut));

  function applyParams(p) {
    if (!p) return;
    if (p.explain) { comp.mode = "structured"; comp.skill = "explain_event"; comp.explainId = p.explain; }
    if (p.text) { comp.mode = "text"; comp.text = p.text; }
    if (p.watch) { comp.mode = "text"; comp.text = "watch icao24 " + p.watch; }
    syncFromState();
    if (p.task) { if (!tasks.has(p.task)) learnTask(p.task, { label: "(from link)", mode: "" }); selectKey(p.task); }
  }

  ui = {
    cardChanged() { renderCard(cardBox); updProfNote(); applyEnabled(); fillRawTemplate(); },
    tasksChanged() { renderTasks(); },
    timelineChanged(key) { if (key === selectedKey) renderConv(); },
    selectKey,
    prefillText(t) { comp.mode = "text"; comp.text = t; syncFromState(); },
    update: applyParams,
  };
  syncFromState();
  renderCard(cardBox); updProfNote(); applyEnabled();
  renderTasks(); renderConv(); fillRawTemplate();
  applyParams(params);
  loadCard();
  const ageTimer = setInterval(() => { if (typeof document === "undefined" || !document.hidden) renderTasks(); }, 15000);
  return () => { clearInterval(ageTimer); ui = null; };
}

registerTab({
  id: "a2a", title: "A2A", group: "dev", order: 70,
  mount,
  update(params) { if (ui) ui.update(params); },
  unmount() { ui = null; },
});
