// core.js - shared module for the dev/customer console (contract: specs/T17-dev-console.md section 9).
export const CONSOLE_VERSION = "0.1.0";

const HAS_DOC = typeof document !== "undefined";
const HAS_LS = (() => { try { return typeof localStorage !== "undefined"; } catch { return false; } })();

// ---------------------------------------------------------------- storage
const mem = new Map();
export const store = {
  get(key, dflt = null) {
    try {
      const v = HAS_LS ? localStorage.getItem("console." + key) : mem.get(key);
      return v === null || v === undefined ? dflt : v;
    } catch { return dflt; }
  },
  set(key, value) {
    try { if (HAS_LS) localStorage.setItem("console." + key, String(value)); else mem.set(key, String(value)); } catch { /* quota */ }
  },
  remove(key) { try { if (HAS_LS) localStorage.removeItem("console." + key); else mem.delete(key); } catch { /* ignore */ } },
  getJson(key, dflt = null) {
    const raw = store.get(key, null);
    if (raw === null) return dflt;
    try { return JSON.parse(raw); } catch { return dflt; }
  },
  setJson(key, value) { store.set(key, JSON.stringify(value)); },
};

// ---------------------------------------------------------------- HTTP
export function parseJsonSafe(text) {
  try { return { ok: true, value: JSON.parse(text), error: null }; }
  catch (e) { return { ok: false, value: null, error: String(e && e.message || e) }; }
}

function basePath(upstream) {
  if (upstream === "layer") return "/proxy/layer";
  if (upstream === "alerts") return "/proxy/alerts";
  if (upstream === "console") return "/console";
  throw new Error("unknown upstream " + upstream);
}

function queryString(query) {
  if (!query) return "";
  const parts = [];
  for (const [k, v] of Object.entries(query)) {
    const vals = Array.isArray(v) ? v : [v];
    for (const x of vals) {
      if (x === null || x === undefined) continue;
      parts.push(encodeURIComponent(k) + "=" + encodeURIComponent(String(x)));
    }
  }
  return parts.length ? "?" + parts.join("&") : "";
}

export function proxyUrl(upstream, path, query) {
  return basePath(upstream) + path + queryString(query);
}

export async function api(upstream, path, opts = {}) {
  const t0 = Date.now();
  let url = "";
  try {
    url = proxyUrl(upstream, path, opts.query);
    const headers = { ...(opts.headers || {}) };
    const key = store.get("apiKey", null);
    if (key && upstream === "layer" && !Object.keys(headers).some(h => h.toLowerCase() === "x-api-key")) headers["X-API-Key"] = key;
    let body = opts.body;
    if (opts.json !== undefined) {
      body = JSON.stringify(opts.json);
      if (!Object.keys(headers).some(h => h.toLowerCase() === "content-type")) headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(url, { method: opts.method || "GET", headers, body, signal: opts.signal });
    const ct = resp.headers.get("content-type") || "";
    let data = null, error = null;
    const as = opts.as || (/json/i.test(ct) ? "json" : "text");
    if (as === "none" || resp.status === 204) data = null;
    else if (as === "arraybuffer") data = await resp.arrayBuffer();
    else if (as === "blob") data = await resp.blob();
    else {
      const text = await resp.text();
      if (as === "json") {
        if (text === "") data = null;
        else {
          const p = parseJsonSafe(text);
          if (p.ok) data = p.value; else { data = text; error = "JSON parse error: " + p.error; }
        }
      } else data = text;
    }
    return { ok: resp.ok, status: resp.status, headers: resp.headers, data, ms: Date.now() - t0, url, error };
  } catch (e) {
    return { ok: false, status: 0, headers: null, data: null, ms: Date.now() - t0, url, error: String(e && e.message || e) };
  }
}

export function sseConnect(url, { onOpen, onEvent, onError } = {}, opts = {}) {
  if (typeof EventSource === "undefined") { onError && onError(new Error("EventSource unavailable")); return { close() {} }; }
  const es = new EventSource(url);
  const names = Array.from(new Set(["message", ...(opts.events || [])]));
  es.onopen = () => onOpen && onOpen();
  es.onerror = (e) => onError && onError(e);
  for (const n of names) {
    es.addEventListener(n, (ev) => {
      const p = parseJsonSafe(ev.data);
      onEvent && onEvent(n, p.ok ? p.value : ev.data, ev);
    });
  }
  return { close() { es.close(); } };
}

// ---------------------------------------------------------------- hash routing (pure)
export function parseHash(hash) {
  let s = String(hash || "");
  if (s.startsWith("#")) s = s.slice(1);
  const qi = s.indexOf("?");
  const pathPart = qi >= 0 ? s.slice(0, qi) : s;
  const queryPart = qi >= 0 ? s.slice(qi + 1) : "";
  const params = {};
  if (queryPart) {
    for (const piece of queryPart.split("&")) {
      if (!piece) continue;
      const ei = piece.indexOf("=");
      const dec = (x) => { try { return decodeURIComponent(x.replace(/\+/g, " ")); } catch { return x; } };
      const k = dec(ei >= 0 ? piece.slice(0, ei) : piece);
      params[k] = ei >= 0 ? dec(piece.slice(ei + 1)) : "";
    }
  }
  const segs = pathPart.split("/").filter(Boolean);
  if (segs[0] === "customer") return { mode: "customer", tab: "customer", params };
  if (segs.length === 0 || (segs[0] === "dev" && segs.length === 1)) return { mode: "dev", tab: "overview", params };
  if (segs[0] === "dev") return { mode: "dev", tab: segs[1], params };
  return { mode: "dev", tab: segs[0], params };
}

export function buildHash(mode, tab, params = {}) {
  const q = Object.entries(params || {})
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(String(v))).join("&");
  const base = mode === "customer" ? "#customer" : "#dev/" + tab;
  return base + (q ? "?" + q : "");
}

// ---------------------------------------------------------------- formatting
const pad = (n) => String(n).padStart(2, "0");
export function fmtTime(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(+d)) return String(iso);
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}Z`;
}
export function fmtAge(iso, now = Date.now()) {
  if (!iso) return "-";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "-";
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}
export function fmtBytes(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "-";
  n = Number(n);
  if (n < 1024) return `${n} B`;
  const u = ["KiB", "MiB", "GiB", "TiB"];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return `${n.toFixed(1)} ${u[i]}`;
}
export function fmtMs(n) {
  if (n === null || n === undefined) return "-";
  return n < 1000 ? `${Math.round(n)} ms` : `${(n / 1000).toFixed(1)} s`;
}
export function fmtNum(x, digits = 2) {
  if (x === null || x === undefined || Number.isNaN(Number(x))) return "-";
  return Number(x).toFixed(digits);
}
export function shortId(id) {
  if (!id) return "-";
  const s = String(id);
  return s.length <= 14 ? s : `${s.slice(0, 10)}…${s.slice(-2)}`;
}

// ---------------------------------------------------------------- crypto
const hex = (buf) => Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, "0")).join("");
export function hasSubtle() {
  return typeof globalThis.crypto !== "undefined" && !!globalThis.crypto.subtle;
}
function needSubtle() { if (!hasSubtle()) throw new Error("crypto.subtle unavailable"); }
const enc = (x) => (typeof x === "string" ? new TextEncoder().encode(x) : x instanceof ArrayBuffer ? new Uint8Array(x) : x);
export function randomToken(bytes = 16) {
  const a = new Uint8Array(bytes);
  globalThis.crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
}
export async function sha256Hex(data) {
  needSubtle();
  return hex(await globalThis.crypto.subtle.digest("SHA-256", enc(data)));
}
export async function hmacSha256Hex(secret, message) {
  needSubtle();
  const key = await globalThis.crypto.subtle.importKey("raw", enc(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await globalThis.crypto.subtle.sign("HMAC", key, enc(message)));
}
export function timingSafeEqualHex(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let r = 0;
  const x = a.toLowerCase(), y = b.toLowerCase();
  for (let i = 0; i < x.length; i++) r |= x.charCodeAt(i) ^ y.charCodeAt(i);
  return r === 0;
}

// ---------------------------------------------------------------- DOM helpers
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "value") el.value = v;
    else if (k === "hidden") el.hidden = !!v;
    else if (k === "checked" || k === "disabled" || k === "selected" || k === "required") el[k] = !!v;
    else if (k.length > 2 && k.startsWith("on") && typeof v === "function") el.addEventListener(k[2].toLowerCase() + k.slice(3), v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  const add = (c) => {
    if (c === null || c === undefined || c === false) return;
    if (Array.isArray(c)) c.forEach(add);
    else el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  };
  children.forEach(add);
  return el;
}

export function pill(state, text) {
  return h("span", { class: "pill " + (state || "muted"), text });
}

export function announce(message) {
  if (!HAS_DOC) return;
  const r = document.getElementById("live-region");
  if (r) { r.textContent = ""; setTimeout(() => { r.textContent = message; }, 20); }
}

export function toast(message, kind = "info", ms = 4000) {
  if (!HAS_DOC) return;
  const region = document.getElementById("toast-region");
  if (!region) return;
  const t = h("div", { class: "toast " + kind, text: message });
  region.append(t);
  setTimeout(() => t.remove(), ms);
}

export async function copyText(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(text); return true; }
  } catch { /* fall through */ }
  try {
    const ta = h("textarea", { class: "visually-hidden", "aria-hidden": "true" });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch { return false; }
}

export function injectStyle(id, css) {
  if (!HAS_DOC) return;
  const sid = "style-" + id;
  if (document.getElementById(sid)) return;
  const s = document.createElement("style");
  s.id = sid;
  s.textContent = css;
  document.head.append(s);
}

export function renderJson(value, { collapsed = false, maxDepth = 6, copy = true } = {}) {
  const pre = h("pre", { class: "json" });
  const build = (v, depth, key) => {
    const label = key === undefined ? [] : [h("span", { class: "jk", text: JSON.stringify(String(key)) + ": " })];
    if (v !== null && typeof v === "object") {
      const isArr = Array.isArray(v);
      const entries = isArr ? v.map((x, i) => [i, x]) : Object.entries(v);
      const open = isArr ? "[" : "{", close = isArr ? "]" : "}";
      if (!entries.length) return h("div", { class: "jl" }, ...label, open + close);
      if (depth >= maxDepth) return h("div", { class: "jl" }, ...label, `${open} … ${entries.length} items ${close}`);
      const det = h("details", { class: "jl" });
      if (!(collapsed && depth === 0) && depth < 2) det.open = true;
      det.append(h("summary", {}, ...label, `${open} ${entries.length} ${isArr ? "items" : "keys"} ${close}`));
      for (const [k, x] of entries) det.append(build(x, depth + 1, isArr ? undefined : k));
      return det;
    }
    const cls = typeof v === "string" ? "js" : v === null ? "jn" : "jv";
    return h("div", { class: "jl" }, ...label, h("span", { class: cls, text: JSON.stringify(v) }));
  };
  pre.append(build(value, 0));
  const wrap = h("div", { class: "json-wrap" }, pre);
  if (copy) {
    const btn = h("button", { class: "btn quiet small", type: "button", "aria-label": "Copy JSON", text: "Copy" });
    btn.addEventListener("click", async () => { toast((await copyText(JSON.stringify(value, null, 2))) ? "Copied" : "Copy failed", "info", 1500); });
    wrap.prepend(btn);
  }
  return wrap;
}

export function poll(fn, ms, { immediate = true } = {}) {
  let stopped = false, timer = null, running = false;
  const tick = async () => {
    if (stopped) return;
    if (!HAS_DOC || !document.hidden) {
      if (!running) { running = true; try { await fn(); } catch (e) { console.error("poll", e); } running = false; }
    }
    if (!stopped) timer = setTimeout(tick, ms);
  };
  if (immediate) tick(); else timer = setTimeout(tick, ms);
  return () => { stopped = true; if (timer) clearTimeout(timer); };
}

let leafletPromise = null;
export function loadLeaflet() {
  if (!HAS_DOC) return Promise.resolve(null);
  if (window.L) return Promise.resolve(window.L);
  if (leafletPromise) return leafletPromise;
  leafletPromise = new Promise((resolve) => {
    const timer = setTimeout(() => { leafletPromise = null; resolve(null); }, 8000);
    const css = h("link", { rel: "stylesheet", href: "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" });
    const js = h("script", { src: "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" });
    js.onload = () => { clearTimeout(timer); resolve(window.L || null); };
    js.onerror = () => { clearTimeout(timer); leafletPromise = null; resolve(null); };
    document.head.append(css, js);
  });
  return leafletPromise;
}

let configPromise = null;
export async function getConfig() {
  if (!configPromise) {
    configPromise = api("console", "/api/config").then((r) => {
      if (!r.ok || !r.data || typeof r.data !== "object") { configPromise = null; throw new Error("config unavailable: " + (r.error || r.status)); }
      return r.data;
    });
  }
  return configPromise;
}

// ---------------------------------------------------------------- tabs / router
const tabs = new Map();
const routeListeners = new Set();
let current = null; // {mode, tab, params}
let mounted = null; // {def, cleanup}

export function registerTab(def) { tabs.set(def.id, def); }
export function currentRoute() { return current ? { ...current } : parseHash(HAS_DOC ? location.hash : ""); }
export function onRoute(fn) { routeListeners.add(fn); return () => routeListeners.delete(fn); }

export function navigate(hash, params = {}) {
  const p = parseHash(hash);
  const merged = { ...p.params, ...params };
  const target = buildHash(p.mode, p.tab, merged);
  if (!HAS_DOC) return;
  if (target === location.hash) { render(); return; }
  location.hash = target;
}

function lastDevTab() { return store.get("devTab", "overview"); }

function unmountCurrent() {
  if (!mounted) return;
  try { mounted.def.unmount && mounted.def.unmount(); } catch (e) { console.error(e); }
  try { mounted.cleanup && mounted.cleanup(); } catch (e) { console.error(e); }
  mounted = null;
}

async function render() {
  const view = document.getElementById("view");
  if (!view) return;
  let route = parseHash(location.hash);
  if (!location.hash) route = { mode: store.get("mode", "dev") === "customer" ? "customer" : "dev", tab: "overview", params: {} };
  if (route.mode === "customer") route.tab = "customer";
  else if (!location.hash.startsWith("#dev") && location.hash === "") route.tab = lastDevTab();
  const prev = current;
  current = route;
  store.set("mode", route.mode);
  if (route.mode === "dev") store.set("devTab", route.tab);
  updateChrome();
  const def = tabs.get(route.tab);
  if (prev && mounted && mounted.def === def && prev.mode === route.mode && def.update) {
    try { def.update(route.params); } catch (e) { console.error(e); }
    routeListeners.forEach((f) => f(route));
    return;
  }
  unmountCurrent();
  view.replaceChildren();
  if (!def) {
    view.append(h("div", { class: "empty" }, h("h1", { text: "This tab failed to load" }), h("p", { class: "muted", text: `No module registered for "${route.tab}". Check the browser console.` })));
  } else {
    let cleanup;
    try { cleanup = def.mount(view, route.params); } catch (e) {
      console.error(e);
      view.append(h("div", { class: "notice bad", role: "alert", text: `Tab "${def.title}" crashed: ${e && e.message || e}` }));
    }
    if (cleanup && typeof cleanup.then === "function") cleanup.then((c) => { if (mounted && mounted.def === def && typeof c === "function") mounted.cleanup = c; }, () => {});
    mounted = { def, cleanup: typeof cleanup === "function" ? cleanup : null };
  }
  const hd = view.querySelector("h1");
  if (hd) { hd.tabIndex = -1; hd.focus({ preventScroll: true }); } else view.focus({ preventScroll: true });
  routeListeners.forEach((f) => f(route));
}

function updateChrome() {
  const route = current;
  const dev = route.mode === "dev";
  const bd = document.getElementById("mode-dev"), bc = document.getElementById("mode-customer");
  if (bd) bd.setAttribute("aria-pressed", String(dev));
  if (bc) bc.setAttribute("aria-pressed", String(!dev));
  const nav = document.getElementById("dev-nav");
  if (nav) {
    nav.hidden = !dev;
    for (const a of nav.querySelectorAll("a")) {
      if (a.dataset.tab === route.tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    }
  }
  const pm = document.getElementById("pill-mcp");
  if (pm) pm.hidden = !dev;
  const pa = document.getElementById("pill-a2a");
  if (pa) pa.hidden = !dev;
  document.body.dataset.mode = route.mode;
  document.title = (dev ? (tabs.get(route.tab)?.title || route.tab) : "Alerts") + " · Security Event Layer Console";
}

function buildNav() {
  const nav = document.getElementById("dev-nav");
  if (!nav) return;
  nav.replaceChildren();
  const defs = [...tabs.values()].filter((d) => d.group === "dev").sort((a, b) => a.order - b.order);
  for (const d of defs) nav.append(h("a", { href: "#dev/" + d.id, "data-tab": d.id, text: d.title }));
}

function setPill(id, state, text, label) {
  const el = document.getElementById(id);
  if (!el) return;
  el.className = "pill " + state;
  el.textContent = text;
  el.setAttribute("aria-label", label || text);
}

async function refreshPills() {
  const [lh, al, card] = await Promise.all([
    api("layer", "/v1/health"),
    api("alerts", "/api/status"),
    api("layer", "/.well-known/agent-card.json"),
  ]);
  if (lh.ok && lh.data) {
    const n = lh.data.events_total;
    setPill("pill-layer", lh.data.status === "ok" ? "ok" : "warn", `layer ${lh.data.status === "ok" ? "ok" : lh.data.status} · ${n} events`);
  } else if (lh.status === 401 || lh.status === 503) setPill("pill-layer", "warn", `layer key problem (${lh.status})`);
  else setPill("pill-layer", "bad", "layer unreachable");
  if (al.ok && al.data) setPill("pill-alerts", al.data.layer_connected === false ? "warn" : "ok", al.data.layer_connected === false ? "alerts: layer not connected" : "alerts ok");
  else setPill("pill-alerts", "bad", "alerts unreachable");
  if (card.ok && card.data) setPill("pill-a2a", "ok", `A2A card v${card.data.version || "?"}`);
  else if (card.status === 404) setPill("pill-a2a", "muted", "A2A not available yet");
  else setPill("pill-a2a", "bad", "A2A error");
  if (current && current.mode === "dev") {
    try {
      const m = await import("./jsonrpc.js");
      const r = await m.mcpProbe();
      if (r && r.ok) setPill("pill-mcp", "ok", `MCP ok · ${r.toolCount} tools`);
      else setPill("pill-mcp", "bad", "MCP error", "MCP error " + (r && r.error || ""));
    } catch { setPill("pill-mcp", "muted", "MCP unavailable"); }
  }
}

function setupSettings() {
  const dlg = document.getElementById("settings-dialog");
  const open = document.getElementById("btn-settings");
  const input = document.getElementById("input-api-key");
  if (!dlg || !open) return;
  open.addEventListener("click", () => {
    if (input) input.value = store.get("apiKey", "") || "";
    if (typeof dlg.showModal === "function") dlg.showModal(); else dlg.setAttribute("open", "");
  });
  const close = () => { if (typeof dlg.close === "function") dlg.close(); else dlg.removeAttribute("open"); open.focus(); };
  document.getElementById("btn-close-settings")?.addEventListener("click", close);
  document.getElementById("btn-save-settings")?.addEventListener("click", () => {
    const v = input ? input.value.trim() : "";
    if (v) { store.set("apiKey", v); toast("API key override saved in this browser", "ok"); } else { store.remove("apiKey"); toast("API key override removed", "info"); }
    close();
    refreshPills();
  });
  document.getElementById("btn-clear-key")?.addEventListener("click", () => { store.remove("apiKey"); if (input) input.value = ""; toast("API key override cleared", "info"); refreshPills(); });
  document.getElementById("btn-clear-traffic")?.addEventListener("click", async () => {
    const r = await api("console", "/api/traffic", { method: "DELETE" });
    toast(r.ok ? `Cleared ${r.data && r.data.removed != null ? r.data.removed : ""} recorded entries` : `Could not clear traffic (${r.status || r.error})`, r.ok ? "ok" : "error");
  });
}

let started = false;
export function start() {
  if (!HAS_DOC || started) return;
  started = true;
  buildNav();
  setupSettings();
  const setMode = (mode) => {
    store.set("mode", mode);
    location.hash = mode === "customer" ? "#customer" : "#dev/" + lastDevTab();
  };
  document.getElementById("mode-dev")?.addEventListener("click", () => setMode("dev"));
  document.getElementById("mode-customer")?.addEventListener("click", () => setMode("customer"));
  getConfig().catch(() => { const b = document.getElementById("boot-error"); if (b) b.hidden = false; });
  window.addEventListener("hashchange", render);
  render();
  poll(refreshPills, 10000);
}
