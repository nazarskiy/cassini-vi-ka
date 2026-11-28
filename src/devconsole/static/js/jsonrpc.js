// jsonrpc.js: A2A wire profiles (v1 = a2a-sdk 1.3.1 protobuf JSON, v0.3), a minimal MCP streamable-HTTP client,
// and askLayer(). No DOM access and no import of core.js, so it can be imported in node (tests stub globalThis.fetch).
import { SseParser } from "./sse.js";

const LAYER = "/proxy/layer";

export function randomId(bytes = 8) {
  const a = new Uint8Array(bytes);
  if (globalThis.crypto && globalThis.crypto.getRandomValues) globalThis.crypto.getRandomValues(a);
  else for (let i = 0; i < bytes; i++) a[i] = Math.floor(Math.random() * 256);
  return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
}

function overrideKey() {
  try {
    if (typeof localStorage !== "undefined") return localStorage.getItem("console.apiKey") || null;
  } catch { /* no storage */ }
  return null;
}

const STATES = ["submitted", "working", "input-required", "completed", "canceled", "failed", "rejected", "auth-required"];

export function normalizeState(raw) {
  if (typeof raw !== "string") return "unknown";
  let s = raw.trim();
  if (s.toUpperCase().startsWith("TASK_STATE_")) s = s.slice(11);
  s = s.toLowerCase().replace(/_/g, "-");
  if (s === "cancelled") s = "canceled";
  return STATES.includes(s) ? s : "unknown";
}

export function isTerminal(state) {
  const s = normalizeState(state);
  return s === "completed" || s === "canceled" || s === "failed" || s === "rejected";
}

function partsText(parts) {
  return (Array.isArray(parts) ? parts : [])
    .filter((p) => p && typeof p.text === "string")
    .map((p) => p.text)
    .join("\n");
}

function statusInfo(status) {
  const st = status || {};
  return { state: normalizeState(st.state), rawState: st.state ?? null, text: partsText(st.message && st.message.parts), message: st.message || null, timestamp: st.timestamp || null };
}

function unwrapV1(result) {
  const r = result && typeof result === "object" ? result : {};
  if (r.task && typeof r.task === "object") {
    const t = r.task;
    return { kind: "task", task: t, id: t.id ?? null, contextId: t.contextId ?? null, ...statusInfo(t.status), artifacts: t.artifacts || [] };
  }
  if (r.message && typeof r.message === "object") {
    return { kind: "message", message: r.message, text: partsText(r.message.parts) };
  }
  if (r.statusUpdate && typeof r.statusUpdate === "object") {
    const u = r.statusUpdate;
    const si = statusInfo(u.status);
    return { kind: "status", update: u, taskId: u.taskId ?? null, contextId: u.contextId ?? null, ...si, final: u.final === true || isTerminal(si.state) };
  }
  if (r.artifactUpdate && typeof r.artifactUpdate === "object") {
    const u = r.artifactUpdate;
    return { kind: "artifact", update: u, taskId: u.taskId ?? null, contextId: u.contextId ?? null, artifact: u.artifact || {}, append: !!u.append, lastChunk: !!u.lastChunk };
  }
  if (typeof r.id === "string" && r.status && typeof r.status === "object" && !r.kind) {
    // lenient: some servers return a bare Task (e.g. CancelTask) without the {task} wrapper
    return { kind: "task", task: r, id: r.id, contextId: r.contextId ?? null, ...statusInfo(r.status), artifacts: r.artifacts || [] };
  }
  return { kind: "unknown", raw: result };
}

function unwrapV03(result) {
  const r = result && typeof result === "object" ? result : {};
  switch (r.kind) {
    case "task":
      return { kind: "task", task: r, id: r.id ?? null, contextId: r.contextId ?? null, ...statusInfo(r.status), artifacts: r.artifacts || [] };
    case "message":
      return { kind: "message", message: r, text: partsText(r.parts) };
    case "status-update": {
      const si = statusInfo(r.status);
      return { kind: "status", update: r, taskId: r.taskId ?? null, contextId: r.contextId ?? null, ...si, final: r.final === true || isTerminal(si.state) };
    }
    case "artifact-update":
      return { kind: "artifact", update: r, taskId: r.taskId ?? null, contextId: r.contextId ?? null, artifact: r.artifact || {}, append: !!r.append, lastChunk: !!r.lastChunk };
    default:
      return { kind: "unknown", raw: result };
  }
}

export const PROFILES = {
  v1: {
    id: "v1",
    methods: {
      send: "SendMessage", stream: "SendStreamingMessage", get: "GetTask", list: "ListTasks", cancel: "CancelTask",
      subscribe: "SubscribeToTask",
      pushSet: "CreateTaskPushNotificationConfig", pushGet: "GetTaskPushNotificationConfig",
      pushList: "ListTaskPushNotificationConfigs", pushDelete: "DeleteTaskPushNotificationConfig",
      extendedCard: "GetExtendedAgentCard",
    },
    headers: { "A2A-Version": "1.0" },
    userRole: "ROLE_USER",
    text: (t) => ({ text: String(t) }),
    data: (d) => ({ data: d }),
    message: (parts) => ({ messageId: randomId(), role: "ROLE_USER", parts }),
    sendConfig({ push, returnImmediately } = {}) {
      const c = {};
      if (returnImmediately) c.returnImmediately = true;
      if (push) c.taskPushNotificationConfig = { url: push.url, token: push.token };
      return Object.keys(c).length ? c : null;
    },
    pushSetParams: (taskId, push) => ({ taskId, url: push.url, token: push.token }),
    unwrap: unwrapV1,
    normalizeState,
    isTerminal,
  },
  "v0.3": {
    id: "v0.3",
    methods: {
      send: "message/send", stream: "message/stream", get: "tasks/get", list: "tasks/list", cancel: "tasks/cancel",
      subscribe: "tasks/resubscribe",
      pushSet: "tasks/pushNotificationConfig/set", pushGet: "tasks/pushNotificationConfig/get",
      pushList: "tasks/pushNotificationConfig/list", pushDelete: "tasks/pushNotificationConfig/delete",
      extendedCard: "agent/getAuthenticatedExtendedCard",
    },
    headers: {},
    userRole: "user",
    text: (t) => ({ kind: "text", text: String(t) }),
    data: (d) => ({ kind: "data", data: d }),
    message: (parts) => ({ messageId: randomId(), role: "user", kind: "message", parts }),
    sendConfig({ push, returnImmediately } = {}) {
      const c = {};
      if (returnImmediately) c.blocking = false;
      if (push) { c.blocking = false; c.pushNotificationConfig = { url: push.url, token: push.token }; }
      return Object.keys(c).length ? c : null;
    },
    pushSetParams: (taskId, push) => ({ taskId, pushNotificationConfig: { url: push.url, token: push.token } }),
    unwrap: unwrapV03,
    normalizeState,
    isTerminal,
  },
};

export function getProfile(id) {
  return PROFILES[id] || PROFILES.v1;
}

export function detectProfile(card) {
  if (card && Array.isArray(card.supportedInterfaces) && card.supportedInterfaces.length > 0) return "v1";
  if (card && typeof card === "object" && (card.url || card.protocolVersion)) return "v0.3";
  return "v1";
}

export function buildUserMessage(profile, { text, data } = {}) {
  const p = typeof profile === "string" ? getProfile(profile) : profile;
  const parts = [];
  if (data !== undefined && data !== null) parts.push(p.data(data));
  if (text !== undefined && text !== null && String(text) !== "") parts.push(p.text(text));
  return p.message(parts);
}

export function buildRequest(profile, kind, params, id = randomId()) {
  const p = typeof profile === "string" ? getProfile(profile) : profile;
  const method = p.methods[kind] || kind;
  const req = { jsonrpc: "2.0", id, method };
  if (params !== undefined) req.params = params;
  return req;
}

function partKind(part) {
  if (!part || typeof part !== "object") return null;
  if (part.kind === "text" || typeof part.text === "string") return "text";
  if (part.kind === "data" || "data" in part) return "data";
  return null;
}

export function artifactSummary(artifact) {
  const a = artifact && typeof artifact === "object" ? artifact : {};
  const texts = [], datas = [], eventRows = [];
  for (const part of Array.isArray(a.parts) ? a.parts : []) {
    const k = partKind(part);
    if (k === "text") texts.push(part.text);
    else if (k === "data") {
      datas.push(part.data);
      const d = part.data;
      if (d && typeof d === "object" && Array.isArray(d.events)) eventRows.push(...d.events);
    }
  }
  const out = { name: a.name ?? null, id: a.artifactId ?? a.id ?? null, texts, datas };
  if (eventRows.length) out.eventRows = eventRows;
  return out;
}

// Key used to dedupe event artifacts across stream and push.
export function artifactDedupeKey(artifact) {
  const a = artifact && typeof artifact === "object" ? artifact : {};
  if (a.metadata && a.metadata.event_id) return String(a.metadata.event_id);
  if (a.artifactId) return String(a.artifactId);
  for (const part of Array.isArray(a.parts) ? a.parts : []) {
    if (part && part.data && part.data.event && part.data.event.id) return String(part.data.event.id);
  }
  return null;
}

// ---------------------------------------------------------------- HTTP helpers

async function readEnvelope(res, wantId) {
  const text = await res.text();
  const ct = (res.headers && res.headers.get && res.headers.get("content-type")) || "";
  let msg = null;
  if (/text\/event-stream/i.test(ct)) {
    const parser = new SseParser();
    const frames = [...parser.push(text), ...parser.flush()];
    for (const f of frames) {
      if (f.comment || !f.data) continue;
      try {
        const j = JSON.parse(f.data);
        if (j && typeof j === "object" && (wantId === undefined || wantId === null || j.id === wantId || j.id === undefined)) { msg = j; if (j.id === wantId) break; }
      } catch { /* skip non-JSON frame */ }
    }
  } else if (text) {
    try { msg = JSON.parse(text); } catch { /* non-JSON */ }
  }
  return { text, msg };
}

function httpHint(status) {
  if (status === 401) return "The layer rejected the console's key";
  if (status === 421) return "Host not allowed by the layer's MCP allowlist (use 127.0.0.1 in CONSOLE_LAYER_URL or add the host to SECLAYER_MCP_ALLOWED_HOSTS)";
  if (status === 403) return "Forbidden (403)";
  if (status === 502 || status === 503 || status === 0) return "The layer is not reachable";
  return `HTTP ${status}`;
}

// One MCP JSON-RPC POST. session = {sessionId, protocolVersion}. Returns {ok, status, headers, msg, text, error, sessionId}.
export async function mcpRequest(method, params, session = {}, { signal, notification = false } = {}) {
  const id = notification ? undefined : randomId();
  const body = { jsonrpc: "2.0", method };
  if (!notification) body.id = id;
  if (params !== undefined) body.params = params;
  const headers = { "Content-Type": "application/json", Accept: "application/json, text/event-stream" };
  if (session.sessionId) headers["Mcp-Session-Id"] = session.sessionId;
  if (session.protocolVersion) headers["Mcp-Protocol-Version"] = session.protocolVersion;
  const key = overrideKey();
  if (key) headers["X-API-Key"] = key;
  let res;
  try {
    res = await fetch(`${LAYER}/mcp`, { method: "POST", headers, body: JSON.stringify(body), signal });
  } catch (e) {
    return { ok: false, status: 0, headers: null, msg: null, text: "", error: "The layer is not reachable: " + String((e && e.message) || e), sessionId: session.sessionId || null };
  }
  const sessionId = (res.headers && res.headers.get && res.headers.get("mcp-session-id")) || session.sessionId || null;
  let env = { msg: null, text: "" };
  try { env = await readEnvelope(res, id); } catch (e) { /* body unreadable */ }
  if (!res.ok) {
    let detail = "";
    if (env.msg && env.msg.error) detail = ": " + (env.msg.error.message || JSON.stringify(env.msg.error));
    else if (env.msg && env.msg.detail) detail = ": " + (typeof env.msg.detail === "string" ? env.msg.detail : JSON.stringify(env.msg.detail));
    else if (env.msg && env.msg.message) detail = ": " + env.msg.message;
    return { ok: false, status: res.status, headers: res.headers, msg: env.msg, text: env.text, error: httpHint(res.status) + detail, sessionId };
  }
  if (!notification && env.msg && env.msg.error) {
    return { ok: false, status: res.status, headers: res.headers, msg: env.msg, text: env.text, error: `JSON-RPC ${env.msg.error.code}: ${env.msg.error.message}`, sessionId };
  }
  if (!notification && !env.msg) {
    return { ok: false, status: res.status, headers: res.headers, msg: null, text: env.text, error: "Unreadable MCP reply (not JSON-RPC)", sessionId };
  }
  return { ok: true, status: res.status, headers: res.headers, msg: env.msg, text: env.text, error: null, sessionId };
}

export const MCP_PROTOCOL_VERSION = "2025-06-18";

// The ONE implementation of MCP initialize + notifications/initialized + tools/list.
// Extra fields beyond the spec: tools (the listed tools), steps (log of each step for the MCP tab).
export async function mcpProbe({ signal, clientVersion = "0.1.0" } = {}) {
  const out = { ok: false, status: 0, serverInfo: null, protocolVersion: null, toolCount: null, sessionId: null, error: null, tools: [], steps: [] };
  const step = (name, r) => out.steps.push({ name, status: r.status, ok: r.ok, error: r.error, t: Date.now(), sessionId: r.sessionId || null });
  const init = await mcpRequest("initialize", {
    protocolVersion: MCP_PROTOCOL_VERSION, capabilities: {}, clientInfo: { name: "devconsole", version: clientVersion },
  }, {}, { signal });
  step("initialize", init);
  out.status = init.status;
  if (!init.ok) { out.error = init.error; return out; }
  const res = (init.msg && init.msg.result) || {};
  out.serverInfo = res.serverInfo || null;
  out.protocolVersion = res.protocolVersion || MCP_PROTOCOL_VERSION;
  out.sessionId = init.sessionId || null;
  const session = { sessionId: out.sessionId, protocolVersion: out.protocolVersion };
  const note = await mcpRequest("notifications/initialized", undefined, session, { signal, notification: true });
  step("notifications/initialized", note);
  if (!note.ok) { out.status = note.status; out.error = note.error; return out; }
  const list = await mcpRequest("tools/list", {}, session, { signal });
  step("tools/list", list);
  out.status = list.status;
  if (!list.ok) { out.error = list.error; return out; }
  const tools = (list.msg && list.msg.result && list.msg.result.tools) || [];
  out.tools = Array.isArray(tools) ? tools : [];
  out.toolCount = out.tools.length;
  out.ok = true;
  return out;
}

// ---------------------------------------------------------------- askLayer

let cardCache = null;

export function resetAskCache() { cardCache = null; }

async function layerProfile(signal) {
  if (cardCache) return cardCache;
  let card = null;
  try {
    const res = await fetch(`${LAYER}/.well-known/agent-card.json`, { headers: { Accept: "application/json" }, signal });
    if (res.ok) card = JSON.parse(await res.text());
  } catch { /* no card: default v1 */ }
  cardCache = getProfile(detectProfile(card));
  return cardCache;
}

function joinArtifactTexts(artifacts) {
  const out = [];
  for (const a of artifacts || []) out.push(...artifactSummary(a).texts);
  return out.join("\n");
}

export async function askLayer(text, { signal } = {}) {
  const fail = (error, extra = {}) => ({ ok: false, state: null, text: "", taskId: null, error, raw: null, ...extra });
  const profile = await layerProfile(signal);
  const req = buildRequest(profile, "send", { message: buildUserMessage(profile, { text }) });
  const headers = { "Content-Type": "application/json", Accept: "application/json", ...profile.headers };
  const key = overrideKey();
  if (key) headers["X-API-Key"] = key;
  let res;
  try {
    res = await fetch(`${LAYER}/a2a`, { method: "POST", headers, body: JSON.stringify(req), signal });
  } catch {
    return fail("The layer is not reachable");
  }
  let env = { msg: null, text: "" };
  try { env = await readEnvelope(res, req.id); } catch { /* ignore */ }
  const msg = env.msg;
  if (res.status === 401) return fail("The layer rejected the console's key", { raw: msg });
  if (res.status === 502 || res.status === 503 && !(msg && msg.jsonrpc)) return fail("The layer is not reachable", { raw: msg });
  if (res.status === 404) return fail("The layer does not offer the agent interface yet", { raw: msg });
  if (msg && msg.error) {
    if (msg.error.code === -32009) return fail("The layer needs a newer agent protocol version", { raw: msg });
    return fail(`The layer returned an error: ${msg.error.message || msg.error.code}`, { raw: msg });
  }
  if (!res.ok || !msg) return fail(`The layer answered HTTP ${res.status}`, { raw: msg });
  const u = profile.unwrap(msg.result);
  if (u.kind === "task") {
    const t = joinArtifactTexts(u.artifacts) || u.text || "";
    return { ok: true, state: u.state, text: t, taskId: u.id, error: null, raw: msg };
  }
  if (u.kind === "message") return { ok: true, state: "message", text: u.text, taskId: null, error: null, raw: msg };
  return fail("The layer sent a reply the console does not understand", { raw: msg });
}
