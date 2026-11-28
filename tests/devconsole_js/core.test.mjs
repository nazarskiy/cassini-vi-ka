import test from "node:test";
import assert from "node:assert/strict";
import * as core from "../../src/devconsole/static/js/core.js";

test("import in node does not throw and exports contract", () => {
  for (const n of ["api","proxyUrl","parseJsonSafe","sseConnect","store","registerTab","navigate","currentRoute","onRoute","start","h","renderJson","toast","announce","copyText","injectStyle","poll","loadLeaflet","pill","getConfig","parseHash","buildHash","hasSubtle","fmtTime","fmtAge","fmtBytes","fmtMs","fmtNum","shortId","randomToken","sha256Hex","hmacSha256Hex","timingSafeEqualHex"]) {
    assert.ok(n in core, n);
  }
  assert.equal(core.CONSOLE_VERSION, "0.1.0");
});

test("sha256 and hmac vectors", async () => {
  assert.equal(await core.sha256Hex("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  assert.equal(await core.hmacSha256Hex("key", "The quick brown fox jumps over the lazy dog"), "f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8");
});

test("timingSafeEqualHex", () => {
  assert.equal(core.timingSafeEqualHex("abcd", "abcd"), true);
  assert.equal(core.timingSafeEqualHex("abcd", "abce"), false);
  assert.equal(core.timingSafeEqualHex("abc", "abcd"), false);
});

test("parseHash / buildHash", () => {
  assert.deepEqual(core.parseHash("#dev/a2a?explain=evt_1&x=a%20b"), { mode: "dev", tab: "a2a", params: { explain: "evt_1", x: "a b" } });
  assert.deepEqual(core.parseHash("#customer"), { mode: "customer", tab: "customer", params: {} });
  assert.deepEqual(core.parseHash(""), { mode: "dev", tab: "overview", params: {} });
  for (const [m, t, p] of [["dev", "events", { id: "evt_1", ev: "ev 1" }], ["customer", "customer", {}], ["dev", "overview", {}]]) {
    assert.deepEqual(core.parseHash(core.buildHash(m, t, p)), { mode: m, tab: t, params: p });
  }
});

test("formatters", () => {
  assert.equal(core.fmtTime(null), "-");
  assert.equal(core.fmtTime("2026-11-28T12:30:01.500Z"), "2026-11-28 12:30:01Z");
  const now = Date.parse("2026-11-28T12:00:00Z");
  assert.equal(core.fmtAge("2026-11-28T11:59:48Z", now), "12 s ago");
  assert.equal(core.fmtAge("2026-11-28T11:57:00Z", now), "3 min ago");
  assert.equal(core.fmtAge("2026-11-28T10:00:00Z", now), "2 h ago");
  assert.equal(core.fmtAge("2026-11-23T12:00:00Z", now), "5 d ago");
  assert.equal(core.fmtAge(null), "-");
  assert.equal(core.fmtBytes(1229), "1.2 KiB");
  assert.equal(core.fmtMs(12), "12 ms");
  assert.equal(core.fmtMs(1400), "1.4 s");
  assert.equal(core.shortId("evt_01M8GTABCDEFGHYC"), "evt_01M8GT…YC");
});

test("proxyUrl and query", () => {
  assert.equal(core.proxyUrl("layer", "/v1/events", { type: ["a", "b"], x: null, limit: 5 }), "/proxy/layer/v1/events?type=a&type=b&limit=5");
  assert.equal(core.proxyUrl("console", "/api/traffic"), "/console/api/traffic");
});

test("randomToken", () => {
  const a = core.randomToken(16), b = core.randomToken(16);
  assert.match(a, /^[0-9a-f]{32}$/);
  assert.notEqual(a, b);
});

test("api never throws on network error", async () => {
  const orig = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error("boom"); };
  const r = await core.api("layer", "/v1/health");
  globalThis.fetch = orig;
  assert.equal(r.ok, false); assert.equal(r.status, 0); assert.match(r.error, /boom/);
});

test("without crypto.subtle", async () => {
  const desc = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  Object.defineProperty(globalThis, "crypto", { value: { getRandomValues: globalThis.crypto.getRandomValues.bind(globalThis.crypto) }, configurable: true });
  try {
    assert.equal(core.hasSubtle(), false);
    await assert.rejects(core.sha256Hex("x"), /crypto\.subtle unavailable/);
    assert.equal(core.randomToken(4).length, 8);
  } finally {
    Object.defineProperty(globalThis, "crypto", desc);
  }
});
