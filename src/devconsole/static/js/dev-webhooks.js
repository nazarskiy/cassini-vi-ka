import { registerTab, api, h, store, navigate, sseConnect, renderJson, getConfig, randomToken, hmacSha256Hex, timingSafeEqualHex, hasSubtle, parseJsonSafe, fmtTime, fmtAge, shortId, fmtMs, toast } from "./core.js";

const TYPES = ["airport_disruption", "watchlist_flight"];
const csv = (s) => String(s || "").split(",").map((x) => x.trim()).filter(Boolean);
const errMsg = (r) => { const d = r.data && (r.data.detail || r.data); return `${r.status || "network"}: ${(d && (d.message || (typeof d === "string" ? d : JSON.stringify(d)))) || r.error || "failed"}${r.status === 401 || r.status === 503 ? " (set the layer API key in Settings)" : ""}`; };

function filterEditor(prefix) {
  const v = { type: [], airfield: "", icao24: "", h3: "", bbox: "", min_score: "", min_confidence: "" };
  const inp = (k, label, attrs = {}) => { const i = h("input", { id: `${prefix}-${k}`, type: "text", ...attrs }); i.addEventListener("input", () => { v[k] = i.value; }); return h("label", { class: "field", for: `${prefix}-${k}` }, label, i); };
  const types = h("div", { class: "chips", role: "group", "aria-label": "event types" }, TYPES.map((t) => { const c = h("input", { type: "checkbox" }); c.addEventListener("change", () => { v.type = c.checked ? [...v.type, t] : v.type.filter((x) => x !== t); }); return h("label", { class: "check" }, c, t); }));
  const node = h("div", {}, types, h("div", { class: "form-grid" }, inp("airfield", "airfield (comma list)"), inp("icao24", "icao24 (comma list)"), inp("h3", "h3 (comma list)"), inp("bbox", "bbox"), inp("min_score", "min score", { type: "number", min: 0, max: 1, step: 0.01 }), inp("min_confidence", "min confidence", { type: "number", min: 0, max: 1, step: 0.01 })));
  const get = () => {
    const f = {};
    if (v.type.length) f.type = v.type;
    for (const k of ["airfield", "icao24", "h3"]) if (csv(v[k]).length) f[k] = csv(v[k]);
    if (v.bbox.trim()) f.bbox = v.bbox.trim();
    if (v.min_score !== "") f.min_score = Number(v.min_score);
    if (v.min_confidence !== "") f.min_confidence = Number(v.min_confidence);
    return f;
  };
  return { node, get };
}
const filterSummary = (f) => { const s = Object.entries(f || {}).filter(([, x]) => x != null && !(Array.isArray(x) && !x.length)).map(([k, x]) => `${k}=${Array.isArray(x) ? x.join(",") : x}`).join(" "); return s || "(all events)"; };

function deliveryLog(init) {
  const eid = h("input", { id: "dl-event", type: "text", value: init || "" }), sid = h("input", { id: "dl-sub", type: "text" });
  const body = h("tbody"), msg = h("div", { "aria-live": "polite" });
  const load = async () => {
    const r = await api("console", "/api/data/deliveries", { query: { event_id: eid.value.trim() || null, subscription_id: sid.value.trim() || null, limit: 200 } });
    if (!r.ok) return msg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: errMsg(r) }));
    if (!r.data.configured) { body.replaceChildren(); return msg.replaceChildren(h("div", { class: "empty", text: "Data directory not configured (CONSOLE_LAYER_DATA_DIR)." })); }
    const items = r.data.items || [];
    msg.replaceChildren(items.length ? "" : h("div", { class: "empty", text: "No delivery records match." }));
    body.replaceChildren(...items.map((d) => h("tr", {}, h("td", { class: "mono", text: fmtTime(d.ts) }), h("td", { class: "mono", text: shortId(d.subscription_id) }), h("td", { class: "mono", text: shortId(d.event_id) }), h("td", { class: "num", text: d.attempt }),
      h("td", {}, h("span", { class: "badge " + (d.outcome === "delivered" ? "ok" : d.outcome === "gave_up" ? "bad" : ""), text: d.outcome })), h("td", { class: "num", text: d.http_status ?? "-" }), h("td", { text: d.error || "" }), h("td", { class: "num", text: d.elapsed_ms != null ? fmtMs(d.elapsed_ms) : "-" }))));
  };
  const node = h("section", { class: "panel stack", id: "delivery-log" }, h("h2", { text: "Delivery log (layer side, from data directory)" }),
    h("div", { class: "form-grid" }, h("label", { class: "field", for: "dl-event" }, "event id", eid), h("label", { class: "field", for: "dl-sub" }, "subscription id", sid)),
    h("div", {}, h("button", { class: "btn", type: "button", text: "Refresh", onClick: load })), msg,
    h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Webhook delivery log" }),
      h("thead", {}, h("tr", {}, ["ts", "subscription", "event", "attempt", "outcome", "http", "error", "elapsed"].map((x) => h("th", { scope: "col", text: x })))), body)));
  load();
  return { node, setEvent(id) { eid.value = id || ""; load(); } };
}

function mount(root, params) {
  let alive = true, stream = null;
  const entries = new Map(); // id -> full entry
  const verdicts = new Map(); // id -> {badge, cls}
  let tagFilter = "", selectedId = null;

  // ----- section 1: subscriptions
  const subsBody = h("tbody"), subsMsg = h("div", { "aria-live": "polite" });
  const loadSubs = async () => {
    const r = await api("layer", "/v1/subscriptions");
    if (!alive) return;
    if (!r.ok) { subsMsg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: errMsg(r) })); return; }
    subsMsg.replaceChildren();
    const local = store.getJson("subs", {}) || {};
    const rows = Array.isArray(r.data) ? r.data : r.data.items || [];
    if (!rows.length) subsBody.replaceChildren(h("tr", {}, h("td", { colspan: 5, class: "muted", text: "No subscriptions." })));
    else subsBody.replaceChildren(...rows.map((s) => h("tr", {}, h("td", { class: "mono", text: s.id }), h("td", { class: "mono", text: s.url }), h("td", { text: filterSummary(s.filter) }), h("td", { class: "mono", text: fmtTime(s.created_at) }),
      h("td", {}, local[s.id] ? h("span", { class: "badge ok", text: "has local secret" }) : h("span", { class: "badge", text: "no local secret" }), " ",
        h("button", { class: "btn small danger", type: "button", text: "Delete", onClick: async () => {
          if (!confirm(`Delete subscription ${s.id}?`)) return;
          const d = await api("layer", "/v1/subscriptions/" + encodeURIComponent(s.id), { method: "DELETE", as: "none" });
          toast(d.status === 204 || d.ok ? "Deleted" : errMsg(d), d.ok ? "ok" : "error"); loadSubs();
        } })))));
  };
  const fe1 = filterEditor("sub"), urlIn = h("input", { id: "sub-url", type: "url", placeholder: "https://…" }), secIn = h("input", { id: "sub-secret", type: "text", autocomplete: "off" });
  const createMsg = h("div", { "aria-live": "polite" });
  const createSub = async () => {
    const secret = secIn.value;
    if (secret.length < 16) return createMsg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: "Secret must be at least 16 characters." }));
    const r = await api("layer", "/v1/subscriptions", { method: "POST", json: { url: urlIn.value.trim(), filter: fe1.get(), secret } });
    if (!r.ok) return createMsg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: errMsg(r) }));
    const subs = store.getJson("subs", {}) || {}; subs[r.data.id] = { secret, tag: null, url: urlIn.value.trim(), createdAt: r.data.created_at }; store.setJson("subs", subs);
    createMsg.replaceChildren(h("div", { class: "notice", text: `Created ${r.data.id}` })); loadSubs();
  };
  const testFe = filterEditor("test"), testMsg = h("div", { "aria-live": "polite" });
  const createTest = async () => {
    let cfg; try { cfg = await getConfig(); } catch { return testMsg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: "Console config unavailable." })); }
    const tag = "t" + randomToken(6), secret = randomToken(16), url = cfg.webhook_url_base + tag;
    const r = await api("layer", "/v1/subscriptions", { method: "POST", json: { url, filter: testFe.get(), secret } });
    if (!r.ok) return testMsg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: errMsg(r) }));
    const subs = store.getJson("subs", {}) || {}; subs[r.data.id] = { secret, tag, url, createdAt: r.data.created_at }; store.setJson("subs", subs);
    tagFilter = tag; tagSel.value = ""; refreshTags(); tagSel.value = tag;
    testMsg.replaceChildren(h("div", { class: "notice warn", text: `Created ${r.data.id} -> ${url}. The layer must be able to POST to ${cfg.public_url}; on one machine this works, across hosts set CONSOLE_PUBLIC_URL.` }));
    loadSubs(); renderReceived();
  };

  // ----- section 3: received
  const recBody = h("tbody"), recMsg = h("div", { "aria-live": "polite" }), recDetail = h("div", { class: "stack" });
  const tagSel = h("select", { id: "rec-tag" }, h("option", { value: "", text: "all tags" }));
  tagSel.addEventListener("change", () => { tagFilter = tagSel.value; renderReceived(); });
  const refreshTags = () => {
    const tags = new Set(Object.values(store.getJson("subs", {}) || {}).map((s) => s.tag).filter(Boolean));
    for (const e of entries.values()) if (e.tag) tags.add(e.tag);
    const cur = tagSel.value;
    tagSel.replaceChildren(h("option", { value: "", text: "all tags" }), ...[...tags].map((t) => h("option", { value: t, text: t })));
    tagSel.value = tags.has(cur) ? cur : "";
  };
  const parseBody = (e) => { if (e.request_body == null) return null; const p = parseJsonSafe(e.request_body); return p.ok && p.value && typeof p.value === "object" ? p.value : null; };
  async function verify(e) {
    const pb = parseBody(e);
    if (e.request_body == null || e.request_body_b64 || e.request_body_truncated) return { text: "not verifiable (body truncated or not UTF-8)", cls: "warn" };
    if (!hasSubtle()) return { text: "unavailable (open the console on http://127.0.0.1:<port>)", cls: "warn" };
    const subs = store.getJson("subs", {}) || {};
    const sub = (pb && subs[pb.subscription_id]) || Object.values(subs).find((s) => s.tag && s.tag === e.tag);
    if (!sub || !sub.secret) return { text: "no local secret", cls: "" };
    const sig = ((e.request_headers || {})["x-signature"] || "").replace(/^sha256=/, "");
    const calc = await hmacSha256Hex(sub.secret, e.request_body);
    return timingSafeEqualHex(calc, sig) ? { text: "verified", cls: "ok" } : { text: "INVALID signature", cls: "bad" };
  }
  function renderReceived() {
    const list = [...entries.values()].filter((e) => !tagFilter || e.tag === tagFilter).sort((a, b) => b.seq - a.seq);
    const counts = new Map(), seen = new Map();
    [...list].reverse().forEach((e) => { const pb = parseBody(e), id = pb && pb.event && pb.event.id; if (id) { seen.set(e.id, (counts.get(id) || 0) + 1); counts.set(id, seen.get(e.id)); } });
    recMsg.replaceChildren(list.length ? "" : h("div", { class: "empty", text: "No deliveries received yet. Create a test subscription above, then wait for a matching event (or run the layer with --demo-replay XX-SYN01)." }));
    recBody.replaceChildren(...list.map((e) => {
      const pb = parseBody(e) || {}, v = verdicts.get(e.id), n = seen.get(e.id) || 1;
      const tr = h("tr", { class: "clickable" + (selectedId === e.id ? " selected" : ""), tabindex: 0 }, h("td", { class: "mono", text: fmtTime(e.ts) }), h("td", { class: "mono", text: e.tag || "-" }), h("td", { class: "mono", text: shortId(pb.subscription_id) }), h("td", { class: "mono", text: shortId(pb.delivery_id) }),
        h("td", { class: "mono", text: shortId(pb.event && pb.event.id) }), h("td", { text: (pb.event && pb.event.type) || "-" }),
        h("td", {}, v ? h("span", { class: "badge " + v.cls, text: v.text }) : h("span", { class: "badge", text: "checking…" })),
        h("td", {}, n > 1 ? h("span", { class: "badge warn", text: `duplicate x${n}` }) : h("span", { class: "muted", text: "-" })));
      const open = () => { selectedId = e.id; showDetail(e); renderReceived(); };
      tr.addEventListener("click", open); tr.addEventListener("keydown", (k) => { if (k.key === "Enter") open(); });
      return tr;
    }));
  }
  function showDetail(e) {
    const pb = parseBody(e);
    recDetail.replaceChildren(h("section", { class: "panel stack" }, h("h3", { text: `Delivery ${e.id}` }), h("h3", { text: "Headers" }), renderJson(e.request_headers || {}), h("h3", { text: "Raw body" }),
      h("pre", { class: "pre", text: e.request_body ?? "(no body stored)" }), pb && pb.event ? h("div", {}, h("h3", { text: "Parsed event" }), renderJson(pb.event, { collapsed: true }), h("button", { class: "btn", type: "button", text: "Open in Events", onClick: () => navigate("#dev/events", { id: pb.event.id }) })) : h("span")));
  }
  async function ingest(summary) {
    if (!summary || summary.channel !== "webhook" || summary.direction !== "inbound") return;
    if (summary.state !== "done") return;
    const r = await api("console", "/api/traffic/" + encodeURIComponent(summary.id));
    if (!alive || !r.ok) return;
    entries.set(r.data.id, r.data);
    verdicts.set(r.data.id, await verify(r.data));
    refreshTags(); renderReceived();
  }

  // ----- layout
  const dlog = deliveryLog(params && params.event_id);
  root.append(h("div", { class: "view-head" }, h("h1", { text: "Webhooks" })),
    h("div", { class: "stack" },
      h("section", { class: "panel stack" }, h("h2", { text: "Layer subscriptions" }), subsMsg, h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Subscriptions" }),
        h("thead", {}, h("tr", {}, ["id", "url", "filter", "created", ""].map((x) => h("th", { scope: "col", text: x })))), subsBody)),
        h("h3", { text: "Create subscription" }), h("label", { class: "field", for: "sub-url" }, "url", urlIn),
        h("label", { class: "field", for: "sub-secret" }, "secret (min 16 chars)", secIn, h("span", { class: "hint" }, "Stored only in this browser; the layer never returns it.")),
        h("button", { class: "btn", type: "button", text: "Generate secret", onClick: () => { secIn.value = randomToken(16); } }), fe1.node,
        h("div", {}, h("button", { class: "btn primary", type: "button", text: "Create subscription", onClick: createSub })), createMsg),
      h("section", { class: "panel stack" }, h("h2", { text: "Test subscription to this console" }), h("p", { class: "muted", text: "Creates a subscription whose URL is this console's webhook receiver, with a random tag and secret kept in your browser." }), testFe.node,
        h("div", {}, h("button", { class: "btn primary", type: "button", text: "Create test subscription", onClick: createTest })), testMsg),
      h("section", { class: "panel stack" }, h("h2", { text: "Received deliveries" }), h("label", { class: "field", for: "rec-tag" }, "tag", tagSel), recMsg,
        h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Received webhook deliveries" }),
          h("thead", {}, h("tr", {}, ["received", "tag", "subscription", "delivery", "event", "type", "signature", "duplicate"].map((x) => h("th", { scope: "col", text: x })))), recBody)), recDetail),
      dlog.node));
  loadSubs(); refreshTags();
  // subscribe first, then list
  stream = sseConnect("/console/api/traffic/stream", { onEvent: (name, data) => { if (name === "entry") ingest(data); } }, { events: ["entry", "frame", "cleared"] });
  api("console", "/api/traffic", { query: { channel: "webhook", limit: 100, include: "body" } }).then(async (r) => {
    if (!alive || !r.ok) return;
    for (const e of r.data.items || []) if (!entries.has(e.id)) { entries.set(e.id, e); verdicts.set(e.id, await verify(e)); }
    refreshTags(); renderReceived();
  });
  return { stop() { alive = false; stream && stream.close(); }, setEvent: dlog.setEvent };
}

let inst = null;
registerTab({
  id: "webhooks", title: "Webhooks", group: "dev", order: 50,
  mount(el, params) { inst = mount(el, params); },
  update(params) { inst && inst.setEvent(params && params.event_id); },
  unmount() { inst && inst.stop(); inst = null; },
});
