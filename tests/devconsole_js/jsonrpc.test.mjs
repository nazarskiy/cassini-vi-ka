import test from "node:test";
import assert from "node:assert/strict";
import {
  PROFILES, detectProfile, buildRequest, buildUserMessage, normalizeState, artifactSummary,
  mcpProbe, askLayer, resetAskCache, artifactDedupeKey,
} from "../../src/devconsole/static/js/jsonrpc.js";

const J = (obj, status = 200, headers = {}) =>
  new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json", ...headers } });
const SSE = (obj, status = 200, headers = {}) =>
  new Response("event: message\ndata: " + JSON.stringify(obj) + "\n\n", { status, headers: { "content-type": "text/event-stream", ...headers } });

function stubFetch(handler) {
  const calls = [];
  const orig = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : null;
    calls.push({ url, init, body });
    return handler(url, init, body, calls.length);
  };
  return { calls, restore: () => { globalThis.fetch = orig; } };
}

function mcpHandler({ sse = false, session = null } = {}) {
  return (url, init, body) => {
    const wrap = (obj, extra = {}) => (sse ? SSE(obj, 200, extra) : J(obj, 200, extra));
    if (body.method === "initialize") {
      return wrap({ jsonrpc: "2.0", id: body.id, result: { protocolVersion: "2025-06-18", serverInfo: { name: "seclayer", version: "1" }, capabilities: {} } },
        session ? { "mcp-session-id": session } : {});
    }
    if (body.method === "notifications/initialized") return new Response(null, { status: 202 });
    if (body.method === "tools/list") return wrap({ jsonrpc: "2.0", id: body.id, result: { tools: [{ name: "query_events" }, { name: "get_event" }] } });
    return J({ jsonrpc: "2.0", id: body.id, error: { code: -32601, message: "nope" } });
  };
}

test("mcpProbe: JSON reply without session id", async () => {
  const s = stubFetch(mcpHandler());
  try {
    const r = await mcpProbe();
    assert.equal(r.ok, true);
    assert.equal(r.toolCount, 2);
    assert.equal(r.serverInfo.name, "seclayer");
    assert.equal(r.protocolVersion, "2025-06-18");
    assert.equal(r.sessionId, null);
    assert.equal(s.calls.length, 3);
    assert.equal(s.calls[0].url, "/proxy/layer/mcp");
    assert.equal(s.calls[0].init.headers.Accept, "application/json, text/event-stream");
    assert.equal(s.calls[1].body.id, undefined); // notification has no id
    assert.equal(s.calls[2].init.headers["Mcp-Protocol-Version"], "2025-06-18");
    assert.equal(s.calls[2].init.headers["Mcp-Session-Id"], undefined);
  } finally { s.restore(); }
});

test("mcpProbe: SSE reply with session id is reused", async () => {
  const s = stubFetch(mcpHandler({ sse: true, session: "sess-1" }));
  try {
    const r = await mcpProbe();
    assert.equal(r.ok, true);
    assert.equal(r.sessionId, "sess-1");
    assert.equal(r.toolCount, 2);
    assert.equal(s.calls[1].init.headers["Mcp-Session-Id"], "sess-1");
    assert.equal(s.calls[2].init.headers["Mcp-Session-Id"], "sess-1");
  } finally { s.restore(); }
});

test("mcpProbe: 421 gives the allowlist hint, network error is reported", async () => {
  let s = stubFetch(() => J({ detail: "Invalid Host" }, 421));
  try {
    const r = await mcpProbe();
    assert.equal(r.ok, false);
    assert.equal(r.status, 421);
    assert.match(r.error, /SECLAYER_MCP_ALLOWED_HOSTS/);
  } finally { s.restore(); }
  s = stubFetch(() => { throw new Error("down"); });
  try {
    const r = await mcpProbe();
    assert.equal(r.ok, false);
    assert.equal(r.status, 0);
    assert.match(r.error, /not reachable/);
  } finally { s.restore(); }
});

test("askLayer maps 401 and -32009 to plain language", async () => {
  resetAskCache();
  let s = stubFetch((url) => url.endsWith("agent-card.json") ? J({ supportedInterfaces: [{ url: "x" }] }) : J({ detail: { code: "invalid_api_key" } }, 401));
  try {
    const r = await askLayer("events at EKCH last 24h");
    assert.equal(r.ok, false);
    assert.equal(r.error, "The layer rejected the console's key");
    const send = s.calls.find((c) => c.url.endsWith("/a2a"));
    assert.equal(send.body.method, "SendMessage");
    assert.equal(send.init.headers["A2A-Version"], "1.0");
  } finally { s.restore(); }
  resetAskCache();
  s = stubFetch((url, init, body) => url.endsWith("agent-card.json") ? J({}, 404) : J({ jsonrpc: "2.0", id: body.id, error: { code: -32009, message: "VERSION_NOT_SUPPORTED" } }));
  try {
    const r = await askLayer("x");
    assert.equal(r.error, "The layer needs a newer agent protocol version");
  } finally { s.restore(); }
  resetAskCache();
  s = stubFetch((url) => url.endsWith("agent-card.json") ? J({}, 404) : J({ code: "upstream_unavailable" }, 502));
  try {
    assert.equal((await askLayer("x")).error, "The layer is not reachable");
  } finally { s.restore(); }
});

test("askLayer extracts artifact text and input-required guidance", async () => {
  resetAskCache();
  const task = { id: "t1", contextId: "c1", status: { state: "TASK_STATE_COMPLETED" },
    artifacts: [{ artifactId: "a", name: "events", parts: [{ text: "2 event(s)" }, { data: { events: [{ id: "evt_1" }] } }] }] };
  let s = stubFetch((url, init, body) => url.endsWith("agent-card.json") ? J({ supportedInterfaces: [{ url: "x" }] }) : J({ jsonrpc: "2.0", id: body.id, result: { task } }));
  try {
    const r = await askLayer("events at EKCH");
    assert.equal(r.ok, true);
    assert.equal(r.state, "completed");
    assert.equal(r.text, "2 event(s)");
    assert.equal(r.taskId, "t1");
  } finally { s.restore(); }
  resetAskCache();
  const task2 = { id: "t2", status: { state: "TASK_STATE_INPUT_REQUIRED", message: { parts: [{ text: "Try: watch icao24 4b1814" }] } } };
  s = stubFetch((url, init, body) => url.endsWith("agent-card.json") ? J({ supportedInterfaces: [{ url: "x" }] }) : J({ jsonrpc: "2.0", id: body.id, result: { task: task2 } }));
  try {
    const r = await askLayer("registration XX");
    assert.equal(r.state, "input-required");
    assert.match(r.text, /watch icao24/);
  } finally { s.restore(); }
});

test("buildRequest method names per profile", () => {
  const r = buildRequest(PROFILES.v1, "send", { a: 1 }, "7");
  assert.deepEqual(r, { jsonrpc: "2.0", id: "7", method: "SendMessage", params: { a: 1 } });
  assert.equal(buildRequest(PROFILES["v0.3"], "send", {}).method, "message/send");
  assert.equal(buildRequest(PROFILES.v1, "stream", {}).method, "SendStreamingMessage");
  assert.equal(buildRequest(PROFILES["v0.3"], "subscribe", {}).method, "tasks/resubscribe");
  assert.equal(buildRequest(PROFILES.v1, "pushSet", {}).method, "CreateTaskPushNotificationConfig");
  assert.deepEqual(PROFILES.v1.headers, { "A2A-Version": "1.0" });
  assert.deepEqual(PROFILES["v0.3"].headers, {});
});

test("buildUserMessage shapes", () => {
  const m1 = buildUserMessage(PROFILES.v1, { text: "hi", data: { skill: "watch" } });
  assert.equal(m1.role, "ROLE_USER");
  assert.ok(m1.messageId);
  assert.equal("kind" in m1, false);
  assert.deepEqual(m1.parts, [{ data: { skill: "watch" } }, { text: "hi" }]);
  assert.equal(m1.parts.some((p) => "kind" in p), false);
  const m2 = buildUserMessage(PROFILES["v0.3"], { text: "hi" });
  assert.equal(m2.role, "user");
  assert.equal(m2.kind, "message");
  assert.deepEqual(m2.parts, [{ kind: "text", text: "hi" }]);
  assert.notEqual(buildUserMessage(PROFILES.v1, { text: "a" }).messageId, buildUserMessage(PROFILES.v1, { text: "a" }).messageId);
});

test("sendConfig per profile", () => {
  const push = { url: "http://x/y", token: "tk" };
  assert.deepEqual(PROFILES.v1.sendConfig({ push, returnImmediately: true }), { returnImmediately: true, taskPushNotificationConfig: push });
  assert.equal(PROFILES.v1.sendConfig({}), null);
  assert.deepEqual(PROFILES["v0.3"].sendConfig({ push }), { blocking: false, pushNotificationConfig: push });
});

test("normalizeState", () => {
  assert.equal(normalizeState("TASK_STATE_INPUT_REQUIRED"), "input-required");
  assert.equal(normalizeState("working"), "working");
  assert.equal(normalizeState("TASK_STATE_AUTH_REQUIRED"), "auth-required");
  assert.equal(normalizeState("banana"), "unknown");
  assert.equal(normalizeState(null), "unknown");
  assert.equal(PROFILES.v1.isTerminal("TASK_STATE_CANCELED"), true);
  assert.equal(PROFILES.v1.isTerminal("TASK_STATE_WORKING"), false);
});

test("detectProfile", () => {
  assert.equal(detectProfile({ supportedInterfaces: [{ url: "x" }] }), "v1");
  assert.equal(detectProfile({ url: "x", protocolVersion: "0.3.0" }), "v0.3");
  assert.equal(detectProfile(null), "v1");
  assert.equal(detectProfile({}), "v1");
});

test("unwrap v1 shapes", () => {
  const u = PROFILES.v1.unwrap;
  const t = u({ task: { id: "t1", contextId: "c", status: { state: "TASK_STATE_SUBMITTED" } } });
  assert.equal(t.kind, "task"); assert.equal(t.id, "t1"); assert.equal(t.state, "submitted");
  const s = u({ statusUpdate: { taskId: "t1", status: { state: "TASK_STATE_WORKING", message: { parts: [{ text: "watching" }] } } } });
  assert.equal(s.kind, "status"); assert.equal(s.state, "working"); assert.equal(s.text, "watching"); assert.equal(s.final, false);
  const f = u({ statusUpdate: { taskId: "t1", status: { state: "TASK_STATE_CANCELED" } } });
  assert.equal(f.final, true);
  const a = u({ artifactUpdate: { taskId: "t1", artifact: { artifactId: "evt_1", parts: [] } } });
  assert.equal(a.kind, "artifact"); assert.equal(a.taskId, "t1"); assert.equal(a.artifact.artifactId, "evt_1");
  const m = u({ message: { messageId: "m", parts: [{ text: "Empty request." }] } });
  assert.equal(m.kind, "message"); assert.equal(m.text, "Empty request.");
  assert.equal(u({ weird: 1 }).kind, "unknown");
  assert.equal(u(null).kind, "unknown");
});

test("unwrap v0.3 shapes", () => {
  const u = PROFILES["v0.3"].unwrap;
  assert.equal(u({ kind: "task", id: "t", status: { state: "working" } }).state, "working");
  assert.equal(u({ kind: "status-update", taskId: "t", final: true, status: { state: "completed" } }).final, true);
  assert.equal(u({ kind: "artifact-update", taskId: "t", artifact: {} }).kind, "artifact");
  assert.equal(u({ kind: "message", parts: [{ kind: "text", text: "x" }] }).text, "x");
  assert.equal(u({ nope: 1 }).kind, "unknown");
});

test("artifactSummary on the T16 query artifact", () => {
  const art = { artifactId: "a1", name: "events", parts: [
    { text: "1 event(s), newest first:\n- evt_1" },
    { data: { count: 1.0, limit: 50.0, events: [{ id: "evt_1", type: "airport_disruption", score: 0.7 }] } },
  ] };
  const s = artifactSummary(art);
  assert.equal(s.name, "events");
  assert.equal(s.id, "a1");
  assert.equal(s.texts.length, 1);
  assert.equal(s.datas.length, 1);
  assert.equal(s.eventRows.length, 1);
  const v03 = artifactSummary({ parts: [{ kind: "text", text: "t" }, { kind: "data", data: { x: 1 } }] });
  assert.deepEqual(v03.texts, ["t"]); assert.equal(v03.datas.length, 1); assert.equal(v03.eventRows, undefined);
});

test("artifactDedupeKey prefers metadata.event_id", () => {
  assert.equal(artifactDedupeKey({ artifactId: "x", metadata: { event_id: "evt_9" } }), "evt_9");
  assert.equal(artifactDedupeKey({ artifactId: "evt_2" }), "evt_2");
  assert.equal(artifactDedupeKey({ parts: [{ data: { event: { id: "evt_3" } } }] }), "evt_3");
});
