import { registerTab, api, h, poll, pill, fmtAge, fmtBytes, fmtNum, getConfig, hasSubtle } from "./core.js";

function panel(title, ...body) {
  const slot = h("div", { class: "stack" }, ...body);
  return { el: h("section", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: title })), slot), slot };
}
function kv(rows) {
  const dl = h("dl", { class: "kv" });
  for (const [k, v] of rows) dl.append(h("dt", { text: k }), h("dd", {}, v === null || v === undefined || v === "" ? "-" : v));
  return dl;
}
const err = (msg) => h("div", { class: "notice bad", role: "alert", text: msg });

async function fillLayer(p) {
  const r = await api("layer", "/v1/health");
  if (!r.ok) {
    const hint = r.status === 401 || r.status === 503 ? " Set the layer API key in Settings (or CONSOLE_LAYER_API_KEY)." : "";
    return p.slot.replaceChildren(err(`Layer not reachable or rejected: ${r.status || r.error}.${hint}`));
  }
  const d = r.data || {};
  p.slot.replaceChildren(
    kv([["status", pill(d.status === "ok" ? "ok" : "warn", d.status)], ["last ingest", d.last_ingest_at ? `${d.last_ingest_at} (${fmtAge(d.last_ingest_at)})` : "-"], ["events total", String(d.events_total)]]),
    h("a", { href: "/proxy/layer/docs", target: "_blank", rel: "noopener", text: "OpenAPI docs (via proxy)" }),
  );
}
async function fillAlerts(p, cfg) {
  const r = await api("alerts", "/api/status");
  if (!r.ok) return p.slot.replaceChildren(err(`Alerts app not reachable: ${r.status || r.error}`));
  const d = r.data || {};
  p.slot.replaceChildren(
    kv([["layer connected", pill(d.layer_connected === false ? "warn" : "ok", String(d.layer_connected))], ["last webhook", d.last_webhook_at ? fmtAge(d.last_webhook_at) : "-"], ["last backfill", d.last_backfill_at ? fmtAge(d.last_backfill_at) : "-"], ["new alerts", String(d.alerts_new)], ["rules", String(d.rules_total)], ["last error", d.last_error]]),
    cfg ? h("a", { href: cfg.alerts_url, target: "_blank", rel: "noopener", text: "Open the full alerts app" }) : h("span"),
  );
}
async function fillA2a(p) {
  const r = await api("layer", "/.well-known/agent-card.json");
  if (r.status === 404) return p.slot.replaceChildren(h("div", { class: "empty", text: "A2A not available yet" }));
  if (!r.ok || !r.data || typeof r.data !== "object") return p.slot.replaceChildren(err(`Agent card error: ${r.status || r.error}`));
  const c = r.data;
  const urls = (c.supportedInterfaces || []).map((i) => i.url).concat(c.url ? [c.url] : []).join(", ");
  p.slot.replaceChildren(kv([["name", c.name], ["version", c.version], ["interface", urls], ["streaming", String(c.capabilities && c.capabilities.streaming)], ["push notifications", String(c.capabilities && c.capabilities.pushNotifications)], ["skills", (c.skills || []).map((s) => s.id).join(", ")]]));
}
async function fillMcp(p) {
  try {
    const m = await import("./jsonrpc.js");
    const r = await m.mcpProbe();
    if (!r || !r.ok) return p.slot.replaceChildren(err(`MCP probe failed: ${r && (r.error || r.status)}`));
    const si = r.serverInfo || {};
    p.slot.replaceChildren(kv([["server", `${si.name || "?"} ${si.version || ""}`], ["protocol", r.protocolVersion], ["tools", String(r.toolCount)], ["session", r.sessionId || "stateless"]]));
  } catch { p.slot.replaceChildren(h("div", { class: "empty", text: "MCP check unavailable" })); }
}
async function fillData(p) {
  const r = await api("console", "/api/data/summary");
  if (!r.ok) return p.slot.replaceChildren(err(`Data summary failed: ${r.status || r.error}`));
  const d = r.data || {};
  if (!d.configured) return p.slot.replaceChildren(h("div", { class: "empty", text: "Data directory not configured (set CONSOLE_LAYER_DATA_DIR)." }));
  p.slot.replaceChildren(h("div", { class: "tiles" }, (d.stores || []).map((s) =>
    h("div", { class: "tile" }, h("b", { text: s.name }), h("span", { text: s.exists ? `${s.files} files · ${fmtBytes(s.bytes)}${s.rows != null ? ` · ${s.rows} rows` : ""} · ${fmtAge(s.newest_mtime)}` : "missing" })))));
}

registerTab({
  id: "overview", title: "Overview", group: "dev", order: 10,
  mount(el) {
    el.append(h("div", { class: "view-head" }, h("h1", { text: "Overview" }), h("span", { class: "muted small", text: "refreshes every 10 s" })));
    const notices = h("div", {});
    const pl = panel("Layer"), pa = panel("Alerts app"), pc = panel("A2A agent"), pm = panel("MCP"), pd = panel("Data directory"), pe = panel("Endpoints");
    el.append(notices, h("div", { class: "grid cols-2" }, pl.el, pa.el, pc.el, pm.el), h("div", { class: "stack", style: "margin-top:14px" }, pd.el, pe.el));
    if (!hasSubtle()) notices.append(h("div", { class: "notice warn", text: "WebCrypto unavailable here: SHA-256 and HMAC checks are disabled. Open the console on http://127.0.0.1:<port>." }));
    let cfg = null;
    const stop = poll(async () => {
      try { cfg = await getConfig(); } catch { cfg = null; }
      await Promise.all([fillLayer(pl), fillAlerts(pa, cfg), fillA2a(pc), fillMcp(pm), fillData(pd)]);
      pe.slot.replaceChildren(
        cfg ? kv([["layer URL", cfg.layer_url], ["alerts URL", cfg.alerts_url], ["console public URL", cfg.public_url], ["layer key configured", String(cfg.layer_key_configured)], ["data dir configured", String(cfg.data_dir_configured)], ["webhook receiver base", cfg.webhook_url_base], ["A2A push receiver base", cfg.push_url_base], ["console version", cfg.version]]) : err("Config unavailable"),
        h("p", { class: "muted small", text: "About: only traffic that goes through this console is recorded. Clients that talk to the layer directly (the scripted customer agent, the alerts app, a direct curl) are invisible, except callbacks sent to console URLs. Recorded request bodies have secret and push token values replaced by ***; the UI keeps its own copies in localStorage, so Copy-as-curl bodies need those re-entered." }),
      );
    }, 10000);
    return stop;
  },
});
