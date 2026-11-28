import test from "node:test";
import assert from "node:assert/strict";
import { SseParser, postStream } from "../../src/devconsole/static/js/sse.js";

function all(chunks) {
  const p = new SseParser();
  const out = [];
  for (const c of chunks) out.push(...p.push(c));
  out.push(...p.flush());
  return out;
}

test("two frames in one chunk, multi-line data joined", () => {
  const f = all(["data: a\n\ndata: b\ndata: c\n\n"]);
  assert.equal(f.length, 2);
  assert.equal(f[0].data, "a");
  assert.equal(f[1].data, "b\nc");
  assert.equal(f[0].raw, "data: a\n\n");
});

test("split at every byte offset yields the same frames", () => {
  const text = "retry: 3000\n\nevent: x\nid: 7\ndata: {\"a\":1}\n\n: keepalive\n\ndata: z\r\n\r\ndata: y\r\rdata: w\n\n";
  const ref = all([text]);
  for (let i = 1; i < text.length; i++) {
    const got = all([text.slice(0, i), text.slice(i)]);
    assert.deepEqual(got, ref, `split at ${i}`);
  }
  // one char at a time
  assert.deepEqual(all(text.split("")), ref);
});

test("CRLF and CR line ends", () => {
  const f = all(["data: a\r\n\r\ndata: b\r\rdata: c\n\n"]);
  assert.deepEqual(f.map((x) => x.data), ["a", "b", "c"]);
});

test("event, id, retry fields; one leading space stripped", () => {
  const f = all(["event: ping\nid: 42\nretry: 1500\ndata:  two\n\n"]);
  assert.equal(f.length, 1);
  assert.equal(f[0].event, "ping");
  assert.equal(f[0].id, "42");
  assert.equal(f[0].retry, 1500);
  assert.equal(f[0].data, " two");
  assert.equal(f[0].comment, false);
});

test("comment frame", () => {
  const f = all([": keepalive\n\n"]);
  assert.equal(f.length, 1);
  assert.equal(f[0].comment, true);
  assert.equal(f[0].event, null);
  assert.equal(f[0].data, "");
});

test("flush returns unterminated frame only with data", () => {
  assert.deepEqual(all(["data: tail"]).map((x) => x.data), ["tail"]);
  assert.equal(all(["event: x"]).length, 0);
  assert.equal(all([": c"]).length, 0);
  assert.equal(all(["data: a\n\n"]).length, 1);
});

function sseResponse(chunks, ct = "text/event-stream") {
  const enc = new TextEncoder();
  const stream = new ReadableStream({
    start(c) { for (const x of chunks) c.enqueue(enc.encode(x)); c.close(); },
  });
  return new Response(stream, { status: 200, headers: { "content-type": ct } });
}

test("postStream reads SSE frames with offsets and closes", async () => {
  const orig = globalThis.fetch;
  globalThis.fetch = async () => sseResponse(["data: {\"a\"", ":1}\n\ndata: 2\n\n"]);
  try {
    const frames = [], ev = [];
    await postStream("/x", { body: "{}", onOpen: (o) => ev.push("open" + o.status), onFrame: (f, t) => frames.push([f, t]), onClose: () => ev.push("close") });
    assert.deepEqual(frames.map((x) => x[0].data), ["{\"a\":1}", "2"]);
    assert.ok(frames.every((x) => typeof x[1] === "number"));
    assert.deepEqual(ev, ["open200", "close"]);
  } finally { globalThis.fetch = orig; }
});

test("postStream turns a JSON response into one synthetic frame", async () => {
  const orig = globalThis.fetch;
  globalThis.fetch = async () => new Response("{\"ok\":true}", { status: 200, headers: { "content-type": "application/json" } });
  try {
    const frames = [];
    await postStream("/x", { onFrame: (f) => frames.push(f) });
    assert.equal(frames.length, 1);
    assert.equal(frames[0].event, "json");
    assert.equal(frames[0].data, "{\"ok\":true}");
  } finally { globalThis.fetch = orig; }
});

test("postStream reports network errors", async () => {
  const orig = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error("boom"); };
  try {
    let err = null;
    await postStream("/x", { onError: (e) => { err = e; } });
    assert.equal(err.message, "boom");
  } finally { globalThis.fetch = orig; }
});
