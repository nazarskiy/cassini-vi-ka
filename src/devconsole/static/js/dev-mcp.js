// dev-mcp.js: MCP tab. Minimal streamable-HTTP client; the initialize/tools-list steps come from jsonrpc.js mcpProbe(),
// whose session (Mcp-Session-Id if any, negotiated protocol version) is reused for tools/call.
import { registerTab, h, renderJson, toast, injectStyle, navigate, fmtMs } from "./core.js";
import { mcpProbe, mcpRequest } from "./jsonrpc.js";

const STYLE = `
.mcp-steps{list-style:none;margin:0;padding:0;display:grid;gap:.25rem}
.mcp-steps li{display:flex;gap:.5rem;align-items:baseline;flex-wrap:wrap}
.mcp-form{display:grid;gap:.6rem;margin:.6rem 0}
.mcp-form .req{color:#a33;margin-left:.2rem}
.mcp-img{max-width:100%;height:auto;border:1px solid #dce2e7}
.mcp-raw{width:100%;min-height:8rem;font-family:ui-monospace,Menlo,monospace}
`;

let session = null; // result of the last mcpProbe()
let initializing = null;

async function ensureSession(force = false) {
  if (force) { session = null; initializing = null; }
  if (session && session.ok) return session;
  if (!initializing) {
    initializing = mcpProbe().then((r) => { session = r; initializing = null; return r; }, (e) => {
      initializing = null;
      session = { ok: false, error: String((e && e.message) || e), tools: [], steps: [] };
      return session;
    });
  }
  return initializing;
}

function simpleType(s) {
  if (!s || typeof s !== "object") return null;
  if (Array.isArray(s.enum)) return { kind: "enum", values: s.enum, s };
  const alts = s.anyOf || s.oneOf;
  if (Array.isArray(alts)) {
    const first = alts.find((a) => a && a.type !== "null");
    if (!first) return null;
    const r = simpleType(first);
    if (r) r.s = { ...first, default: s.default !== undefined ? s.default : first.default, description: s.description || first.description };
    return r;
  }
  switch (s.type) {
    case "string": return { kind: "string", s };
    case "integer": return { kind: "integer", s };
    case "number": return { kind: "number", s };
    case "boolean": return { kind: "boolean", s };
    case "array": return s.items && (s.items.type === "string" || Array.isArray(s.items.enum)) ? { kind: "list", s } : null;
    default: return null;
  }
}

// Builds {el, get, supported}; get() returns {value} or null (omit).
function buildField(name, schema, required, preset) {
  const t = simpleType(schema);
  const title = schema && schema.title ? schema.title : name;
  const labelText = [h("span", { text: title }), required ? h("span", { class: "req", text: "*", "aria-label": "required" }) : null,
    schema && schema.description ? h("span", { class: "muted", text: " " + schema.description }) : null];
  if (!t) return { supported: false, el: null, get: () => null, name };
  let dflt = preset !== undefined ? preset : (t.s && t.s.default !== undefined ? t.s.default : (schema && schema.default !== undefined ? schema.default : undefined));
  if (dflt === null) dflt = undefined; // a null default means "omit", never the text "null"
  let input, get, set;
  if (t.kind === "enum") {
    input = h("select", {}, !required ? h("option", { value: "", text: "(omit)" }) : null,
      t.values.map((v) => h("option", { value: String(v), text: String(v) })));
    if (dflt !== undefined) input.value = String(dflt); else if (!required) input.value = "";
    get = () => (input.value === "" ? null : { value: t.values.find((v) => String(v) === input.value) });
  } else if (t.kind === "boolean") {
    input = h("input", { type: "checkbox" });
    input.checked = dflt === true || dflt === "true";
    get = () => (input.checked || required || dflt !== undefined ? { value: input.checked } : null);
  } else if (t.kind === "integer" || t.kind === "number") {
    input = h("input", { type: "number", step: t.kind === "integer" ? "1" : "any" });
    if (t.s.minimum !== undefined) input.min = t.s.minimum;
    if (t.s.maximum !== undefined) input.max = t.s.maximum;
    if (dflt !== undefined && dflt !== null) input.value = String(dflt);
    get = () => (input.value === "" ? null : { value: Number(input.value) });
  } else if (t.kind === "list") {
    input = h("input", { type: "text", placeholder: "comma separated" });
    if (dflt !== undefined) input.value = Array.isArray(dflt) ? dflt.join(",") : String(dflt);
    get = () => {
      const items = input.value.split(",").map((x) => x.trim()).filter(Boolean);
      return items.length ? { value: items } : null;
    };
  } else {
    input = h("input", { type: "text" });
    if (dflt !== undefined && dflt !== null) input.value = String(dflt);
    get = () => (input.value === "" ? null : { value: input.value });
  }
  const label = h("label", { class: "field" }, h("span", {}, ...labelText), input);
  return { supported: true, el: label, get, name, input };
}

function formFor(tool, presets) {
  const schema = (tool && tool.inputSchema) || {};
  const props = schema.properties || {};
  const req = new Set(schema.required || []);
  const fields = Object.entries(props).map(([n, s]) => buildField(n, s, req.has(n), presets[n]));
  const unsupported = fields.filter((f) => !f.supported).map((f) => f.name);
  return {
    fields, unsupported,
    collect() {
      const args = {};
      for (const f of fields) {
        if (!f.supported) continue;
        const v = f.get();
        if (v) args[f.name] = v.value;
      }
      return args;
    },
  };
}

function tryJson(text) {
  try { return { ok: true, value: JSON.parse(text) }; } catch { return { ok: false }; }
}

function eventTable(rows) {
  const cols = ["id", "type", "start", "subject", "score", "confidence", "summary"];
  const subj = (s) => (s ? (s.airfield || s.icao24 || s.registration || s.callsign || s.kind || "") : "");
  return h("table", { class: "data" },
    h("caption", { class: "visually-hidden", text: "Events returned by query_events" }),
    h("thead", {}, h("tr", {}, cols.map((c) => h("th", { scope: "col", text: c })))),
    h("tbody", {}, rows.map((r) => h("tr", {},
      h("td", {}, h("a", { href: "#dev/events?id=" + encodeURIComponent(r.id), class: "mono", text: r.id,
        onClick: (e) => { e.preventDefault(); navigate("#dev/events", { id: r.id }); } })),
      h("td", { text: r.type ?? "" }),
      h("td", { class: "mono", text: (r.time && r.time.start) || "" }),
      h("td", { text: subj(r.subject) }),
      h("td", { text: r.score ?? "" }),
      h("td", { text: r.confidence ?? "" }),
      h("td", { text: r.summary ?? "" })))));
}

function renderResult(toolName, msg, ms) {
  const wrap = h("div", { class: "stack" });
  const result = msg && msg.result;
  if (!result) { wrap.append(h("div", { class: "notice bad", text: "No result in the reply" }), renderJson(msg)); return wrap; }
  wrap.append(h("div", { class: "muted", text: `done in ${fmtMs(ms)}` }));
  const content = Array.isArray(result.content) ? result.content : [];
  const texts = content.filter((c) => c && c.type === "text");
  if (result.isError) wrap.append(h("div", { class: "notice bad", role: "alert", text: "Tool error: " + texts.map((c) => c.text).join("\n") }));
  // query_events: one JSON row per text block
  if (toolName === "query_events" && !result.isError && texts.length && texts.length === content.length) {
    const rows = texts.map((c) => tryJson(c.text)).filter((j) => j.ok && j.value && typeof j.value === "object" && j.value.id).map((j) => j.value);
    if (rows.length === texts.length) wrap.append(eventTable(rows));
  }
  if (!wrap.querySelector("table") || result.isError) {
    for (const c of content) {
      if (!c) continue;
      if (c.type === "text") {
        if (result.isError) continue;
        const j = tryJson(c.text);
        if (j.ok && j.value && typeof j.value === "object") wrap.append(renderJson(j.value));
        else wrap.append(h("pre", { class: "pre", text: c.text }));
      } else if (c.type === "image") {
        const img = h("img", { class: "mcp-img", alt: "image returned by " + toolName });
        img.src = `data:${c.mimeType || "image/png"};base64,${c.data}`;
        wrap.append(img);
      } else {
        wrap.append(renderJson(c));
      }
    }
  }
  if (result.structuredContent !== undefined) {
    wrap.append(h("details", {}, h("summary", { text: "structuredContent" }), renderJson(result.structuredContent, { collapsed: true })));
  }
  wrap.append(h("details", {}, h("summary", { text: "Raw JSON-RPC reply" }), renderJson(msg, { collapsed: true })));
  return wrap;
}

let ui = null;

function mount(el, params = {}) {
  injectStyle("mcp", STYLE);
  const sessionBox = h("div", { class: "stack" });
  const toolBox = h("div", { class: "stack" });
  const resultBox = h("div", { class: "stack", "aria-live": "polite" });
  const reinit = h("button", { class: "btn", type: "button", text: "Re-initialize", onClick: () => { init(true); } });
  el.append(
    h("div", { class: "view-head" }, h("h1", { text: "MCP" }), h("div", { class: "toolbar" }, reinit)),
    h("p", { class: "muted", text: "Minimal streamable-HTTP MCP client against /proxy/layer/mcp. Every request is recorded in Traffic." }),
    h("div", { class: "split" },
      h("section", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Session" })), sessionBox),
      h("section", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Tool" })), toolBox, h("h3", { text: "Result" }), resultBox)));

  let currentParams = params;
  let toolSelect = null, currentTool = null, form = null, rawMode = false, rawArea = null, formHost = null;
  let alive = true;

  function renderSession(s) {
    sessionBox.replaceChildren();
    if (!s) { sessionBox.append(h("div", { class: "muted", text: "initializing..." })); return; }
    const steps = (s.steps || []).map((st) => h("li", {},
      h("span", { class: "badge " + (st.ok ? "ok" : "bad"), text: st.ok ? "ok" : "failed" }),
      h("span", { class: "mono", text: st.name }), h("span", { class: "muted", text: "HTTP " + st.status })));
    sessionBox.append(h("ul", { class: "mcp-steps" }, steps));
    if (s.ok) {
      sessionBox.append(h("dl", { class: "kv" },
        h("dt", { text: "server" }), h("dd", { text: s.serverInfo ? `${s.serverInfo.name} ${s.serverInfo.version || ""}` : "-" }),
        h("dt", { text: "protocol" }), h("dd", { class: "mono", text: s.protocolVersion || "-" }),
        h("dt", { text: "session id" }), h("dd", { class: "mono", text: s.sessionId || "none (stateless)" }),
        h("dt", { text: "tools" }), h("dd", { text: String(s.toolCount) })));
    } else {
      sessionBox.append(h("div", { class: "notice bad", role: "alert", text: s.error || "MCP unavailable" }));
    }
  }

  function renderTool(presets = {}) {
    formHost.replaceChildren();
    form = formFor(currentTool, presets);
    const wantRaw = rawMode || form.unsupported.length > 0;
    if (form.unsupported.length) formHost.append(h("div", { class: "notice warn", text: "Unsupported schema for: " + form.unsupported.join(", ") + ". Use the raw JSON editor." }));
    const grid = h("div", { class: "mcp-form" }, form.fields.filter((f) => f.supported).map((f) => f.el));
    rawArea = h("textarea", { class: "mcp-raw", "aria-label": "Raw JSON arguments", spellcheck: "false" });
    rawArea.value = JSON.stringify(form.collect(), null, 2);
    const toggle = h("input", { type: "checkbox" });
    toggle.checked = wantRaw;
    if (form.unsupported.length) toggle.disabled = true;
    rawMode = wantRaw;
    const apply = () => {
      rawMode = toggle.checked;
      grid.hidden = rawMode; rawArea.hidden = !rawMode;
      if (rawMode) rawArea.value = JSON.stringify(form.collect(), null, 2);
    };
    toggle.addEventListener("change", apply);
    formHost.append(grid, h("label", { class: "check" }, toggle, h("span", { text: " Raw JSON editor" })), rawArea);
    grid.hidden = wantRaw; rawArea.hidden = !wantRaw;
  }

  function presetsFrom(p) {
    const out = {};
    for (const [k, v] of Object.entries(p || {})) if (k !== "tool") out[k] = v;
    return out;
  }

  async function call() {
    if (!currentTool) return;
    let args;
    if (rawMode) {
      const j = tryJson(rawArea.value || "{}");
      if (!j.ok || typeof j.value !== "object" || j.value === null || Array.isArray(j.value)) {
        resultBox.replaceChildren(h("div", { class: "notice bad", role: "alert", text: "Arguments are not a valid JSON object" }));
        return;
      }
      args = j.value;
    } else args = form.collect();
    resultBox.replaceChildren(h("div", { class: "muted", text: "calling..." }));
    const s = await ensureSession();
    if (!s.ok) { resultBox.replaceChildren(h("div", { class: "notice bad", text: s.error || "MCP unavailable" })); return; }
    const t0 = performance.now();
    const r = await mcpRequest("tools/call", { name: currentTool.name, arguments: args }, { sessionId: s.sessionId, protocolVersion: s.protocolVersion });
    const ms = performance.now() - t0;
    resultBox.replaceChildren();
    if (!r.ok) {
      resultBox.append(h("div", { class: "notice bad", role: "alert", text: r.error || "call failed" }));
      if (r.msg) resultBox.append(renderJson(r.msg, { collapsed: true }));
      return;
    }
    resultBox.append(renderResult(currentTool.name, r.msg, ms));
  }

  function selectTool(name, presets) {
    const tools = (session && session.tools) || [];
    currentTool = tools.find((t) => t.name === name) || tools[0] || null;
    if (toolSelect && currentTool) toolSelect.value = currentTool.name;
    descBox.textContent = currentTool ? currentTool.description || "" : "";
    if (currentTool) renderTool(presets || {});
  }

  const descBox = h("p", { class: "muted" });
  formHost = h("div", {});

  function renderTools() {
    toolBox.replaceChildren();
    const s = session;
    if (!s || !s.ok) { toolBox.append(h("div", { class: "empty", text: s ? "No tools: MCP is not available." : "initializing..." })); return; }
    toolSelect = h("select", { "aria-label": "Tool" }, s.tools.map((t) => h("option", { value: t.name, text: t.name })));
    toolSelect.addEventListener("change", () => { rawMode = false; selectTool(toolSelect.value); });
    toolBox.append(h("label", { class: "field" }, h("span", { text: "Tool" }), toolSelect), descBox, formHost,
      h("div", { class: "toolbar" }, h("button", { class: "btn primary", type: "button", text: "Call tool", onClick: call })));
    selectTool(currentParams.tool, presetsFrom(currentParams));
  }

  async function init(force) {
    renderSession(null);
    toolBox.replaceChildren(h("div", { class: "muted", text: "initializing..." }));
    const s = await ensureSession(force);
    if (!alive) return;
    renderSession(s);
    renderTools();
    if (force) toast(s.ok ? "MCP re-initialized" : "MCP initialize failed", s.ok ? "ok" : "error");
  }

  ui = { update(p) { currentParams = p || {}; rawMode = false; if (session && session.ok) selectTool(currentParams.tool, presetsFrom(currentParams)); } };
  init(false);
  return () => { alive = false; ui = null; };
}

registerTab({
  id: "mcp", title: "MCP", group: "dev", order: 60,
  mount,
  update(params) { if (ui) ui.update(params); },
  unmount() { ui = null; },
});
