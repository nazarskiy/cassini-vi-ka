// sse.js: incremental Server-Sent Events parser and a fetch()-based POST stream reader.
// Pure: no DOM access, importable in node.

function newCur() {
  return { event: null, id: null, data: [], retry: null, hasData: false, hasField: false, hasComment: false, raw: "" };
}

export class SseParser {
  constructor() {
    this.buf = "";
    this.cur = newCur();
    this.first = true;
  }

  // Feed a text chunk, get the frames completed by it.
  push(textChunk) {
    let chunk = String(textChunk ?? "");
    if (this.first && chunk.length) {
      this.first = false;
      if (chunk.charCodeAt(0) === 0xfeff) chunk = chunk.slice(1);
    }
    this.buf += chunk;
    const out = [];
    let i = 0;
    const b = this.buf;
    for (;;) {
      let idx = -1;
      for (let j = i; j < b.length; j++) {
        const c = b.charCodeAt(j);
        if (c === 10 || c === 13) { idx = j; break; }
      }
      if (idx < 0) break;
      // a lone CR at the very end may be the first half of CRLF: wait for more input
      if (b.charCodeAt(idx) === 13 && idx === b.length - 1) break;
      const term = b.charCodeAt(idx) === 13 && b.charCodeAt(idx + 1) === 10 ? "\r\n" : b[idx];
      const line = b.slice(i, idx);
      i = idx + term.length;
      const f = this._line(line, term);
      if (f) out.push(f);
    }
    this.buf = b.slice(i);
    return out;
  }

  // End of input: an unterminated final frame is returned only when it carries data.
  flush() {
    const out = [];
    if (this.buf.length) {
      const line = this.buf.replace(/\r$/, "");
      this.buf = "";
      const f = this._line(line, "");
      if (f) out.push(f);
    }
    const c = this.cur;
    this.cur = newCur();
    if (c.hasData) out.push(this._make(c));
    return out;
  }

  _make(c) {
    const comment = !c.hasField && c.hasComment;
    return {
      event: comment ? null : c.event,
      id: c.id,
      data: comment ? "" : c.data.join("\n"),
      retry: c.retry,
      comment,
      raw: c.raw,
    };
  }

  _line(line, term) {
    const c = this.cur;
    c.raw += line + term;
    if (line === "") {
      const has = c.hasField || c.hasComment;
      this.cur = newCur();
      return has ? this._make(c) : null;
    }
    if (line[0] === ":") { c.hasComment = true; return null; }
    const colon = line.indexOf(":");
    let field = line, value = "";
    if (colon >= 0) {
      field = line.slice(0, colon);
      value = line.slice(colon + 1);
      if (value[0] === " ") value = value.slice(1);
    }
    switch (field) {
      case "event": c.event = value; c.hasField = true; break;
      case "id": c.id = value; c.hasField = true; break;
      case "data": c.data.push(value); c.hasData = true; c.hasField = true; break;
      case "retry": if (/^\d+$/.test(value)) { c.retry = parseInt(value, 10); } c.hasField = true; break;
      default: break; // unknown fields are ignored
    }
    return null;
  }
}

const now = () => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now());

// fetch() + ReadableStream + SseParser. Resolves when the stream ends.
export async function postStream(url, { method = "POST", headers, body, signal, onOpen, onFrame, onError, onClose } = {}) {
  const t0 = now();
  const tOff = () => Math.round(now() - t0);
  let status = 0;
  try {
    const res = await fetch(url, { method, headers, body, signal });
    status = res.status;
    onOpen && onOpen({ status: res.status, headers: res.headers });
    const ct = (res.headers && res.headers.get && res.headers.get("content-type")) || "";
    if (!/text\/event-stream/i.test(ct)) {
      const text = await res.text();
      onFrame && onFrame({ event: "json", id: null, data: text, retry: null, comment: false, raw: text }, tOff());
      onClose && onClose({ status });
      return { status };
    }
    const parser = new SseParser();
    if (!res.body || !res.body.getReader) {
      const text = await res.text();
      for (const f of [...parser.push(text), ...parser.flush()]) onFrame && onFrame(f, tOff());
    } else {
      const reader = res.body.getReader();
      const dec = new TextDecoder("utf-8");
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        for (const f of parser.push(dec.decode(value, { stream: true }))) onFrame && onFrame(f, tOff());
      }
      const tail = dec.decode();
      const frames = tail ? parser.push(tail) : [];
      for (const f of [...frames, ...parser.flush()]) onFrame && onFrame(f, tOff());
    }
    onClose && onClose({ status });
  } catch (e) {
    if (e && e.name === "AbortError") {
      onClose && onClose({ status, aborted: true });
    } else {
      onError && onError(e);
      onClose && onClose({ status, error: String((e && e.message) || e) });
    }
  }
  return { status };
}
