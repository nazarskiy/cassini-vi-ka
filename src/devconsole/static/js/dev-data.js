import { registerTab, api, h, renderJson, fmtTime, fmtAge, fmtBytes, fmtMs, shortId, fmtNum } from "./core.js";

const unconfigured = () => h("div", { class: "empty", text: "Data directory not configured. Start the console with CONSOLE_LAYER_DATA_DIR=<path to the layer data dir>." });
const errBox = (r) => h("div", { class: "notice bad", role: "alert", text: `Failed: ${r.status || r.error}` });
const kvList = (obj) => { const dl = h("dl", { class: "kv" }); for (const [k, v] of Object.entries(obj || {})) dl.append(h("dt", { text: k }), h("dd", {}, v !== null && typeof v === "object" ? renderJson(v, { collapsed: true }) : String(v))); return dl; };

function deliveryLog(initEvent) {
  const eid = h("input", { id: "dd-event", type: "text", value: initEvent || "" }), sid = h("input", { id: "dd-sub", type: "text" });
  const body = h("tbody"), msg = h("div", { "aria-live": "polite" });
  const load = async () => {
    const r = await api("console", "/api/data/deliveries", { query: { event_id: eid.value.trim() || null, subscription_id: sid.value.trim() || null, limit: 200 } });
    if (!r.ok) return msg.replaceChildren(errBox(r));
    if (!r.data.configured) { body.replaceChildren(); return msg.replaceChildren(unconfigured()); }
    const items = r.data.items || [];
    msg.replaceChildren(items.length ? "" : h("div", { class: "empty", text: "No delivery records match." }));
    body.replaceChildren(...items.map((d) => h("tr", {}, h("td", { class: "mono", text: fmtTime(d.ts) }), h("td", { class: "mono", text: shortId(d.subscription_id) }), h("td", { class: "mono", text: shortId(d.event_id) }), h("td", { class: "num", text: d.attempt }),
      h("td", {}, h("span", { class: "badge " + (d.outcome === "delivered" ? "ok" : d.outcome === "gave_up" ? "bad" : ""), text: d.outcome })), h("td", { class: "num", text: d.http_status ?? "-" }), h("td", { text: d.error || "" }), h("td", { class: "num", text: d.elapsed_ms != null ? fmtMs(d.elapsed_ms) : "-" }))));
  };
  load();
  return { setEvent(id) { eid.value = id || ""; load(); }, node: h("section", { class: "panel stack" }, h("h2", { text: "Delivery log" }),
    h("div", { class: "form-grid" }, h("label", { class: "field", for: "dd-event" }, "event id", eid), h("label", { class: "field", for: "dd-sub" }, "subscription id", sid)),
    h("div", {}, h("button", { class: "btn", type: "button", text: "Refresh", onClick: load })), msg,
    h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Delivery log" }),
      h("thead", {}, h("tr", {}, ["ts", "subscription", "event", "attempt", "outcome", "http", "error", "elapsed"].map((x) => h("th", { scope: "col", text: x })))), body))) };
}

function backtestPanel() {
  const root = h("section", { class: "panel stack" }, h("h2", { text: "Backtest" }), h("span", { class: "muted", text: "Loading…" }));
  api("console", "/api/data/backtest").then((r) => {
    if (!r.ok) return root.replaceChildren(h("h2", { text: "Backtest" }), errBox(r));
    if (!r.data.configured) return root.replaceChildren(h("h2", { text: "Backtest" }), unconfigured());
    const runs = r.data.runs || [];
    if (!runs.length) return root.replaceChildren(h("h2", { text: "Backtest" }), h("div", { class: "empty", text: "No backtest runs in the data directory." }));
    const sel = h("select", { id: "bt-run" }, runs.map((x) => h("option", { value: x.name, text: x.name })));
    const lbl = h("label", { class: "field", for: "bt-run" }, "run", sel);
    const body = h("div", { class: "stack" });
    const show = () => {
      const run = runs.find((x) => x.name === sel.value), s = run.summary;
      if (!s) return body.replaceChildren(h("div", { class: "empty", text: "No valid summary.json in this run." }));
      const yn = (v) => (v === true || v === "true" ? "yes" : v === false || v === "false" ? "no" : "");
      const cfg = s.config || {};
      body.replaceChildren(
        h("h3", { text: "Config" }), kvList({ run_id: s.run_id, schema_version: s.schema_version, control_start: cfg.control_start, control_end: cfg.control_end, events: cfg.events, match_tolerance_seconds: cfg.match_tolerance_seconds }),
        h("h3", { text: "Metrics" }), kvList(s.metrics),
        h("h3", { text: "Events" }), h("div", { class: "table-wrap" }, h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Backtest events" }),
          h("thead", {}, h("tr", {}, ["event", "airfield", "kind", "status", "hit", "onset offset (min)", "truth window", "archive hours", "baseline hours"].map((x) => h("th", { scope: "col", text: x })))),
          h("tbody", {}, (s.events || []).map((e) => h("tr", {}, h("td", { class: "mono", text: e.event_id }), h("td", { text: e.airfield }), h("td", { text: e.kind }),
            h("td", {}, h("span", { class: "badge " + (e.status === "evaluated" ? "ok" : "warn"), text: e.status })), h("td", { text: yn(e.hit) }),
            h("td", { class: "num", text: e.signed_onset_offset_minutes == null || e.signed_onset_offset_minutes === "" ? "" : fmtNum(e.signed_onset_offset_minutes, 0) }),
            h("td", { class: "mono", text: `${fmtTime(e.truth_start)} → ${fmtTime(e.truth_end)}` }), h("td", { class: "num", text: e.archive_covered_hours ?? "" }), h("td", { class: "num", text: e.baseline_eligible_hours ?? "" })))))),
        h("h3", { text: "Limitations" }), h("ul", {}, (s.limitations || []).map((l) => h("li", { text: typeof l === "string" ? l : JSON.stringify(l) }))),
        ...(run.docs || []).flatMap((d) => [h("h3", { text: d.name }), h("pre", { class: "pre", text: d.text })]));
    };
    sel.addEventListener("change", show);
    root.replaceChildren(h("h2", { text: "Backtest" }), lbl, body);
    show();
  });
  return root;
}

let inst = null;
registerTab({
  id: "data", title: "Data", group: "dev", order: 90,
  mount(root, params) {
    const tiles = h("div", { class: "stack" }, h("span", { class: "muted", text: "Loading…" }));
    const meta = h("div", {});
    api("console", "/api/data/summary").then((r) => {
      if (!r.ok) return tiles.replaceChildren(errBox(r));
      const d = r.data;
      if (!d.configured) return tiles.replaceChildren(unconfigured());
      tiles.replaceChildren(h("div", { class: "muted small", text: d.data_dir }), h("div", { class: "tiles" }, (d.stores || []).map((s) =>
        h("div", { class: "tile" }, h("b", { text: s.name }), h("span", { text: s.exists ? `${s.files} files · ${fmtBytes(s.bytes)}` : "missing" }), h("br"),
          h("span", { text: s.exists ? `${s.rows != null ? s.rows + " rows" : s.rows_timeout ? "rows: timeout" : "rows: n/a"} · ${fmtAge(s.newest_mtime)}${s.truncated ? " · truncated" : ""}` : "" })))));
      if (d.watchlist_meta) meta.replaceChildren(h("h3", { text: "Watchlist meta" }), kvList(d.watchlist_meta));
    });
    const dl = deliveryLog(params && params.event_id);
    root.append(h("div", { class: "view-head" }, h("h1", { text: "Data" })), h("div", { class: "stack" }, h("section", { class: "panel stack" }, h("h2", { text: "Layer data directory (read-only)" }), tiles, meta), dl.node, backtestPanel()));
    inst = dl;
  },
  update(params) { inst && inst.setEvent(params && params.event_id); },
  unmount() { inst = null; },
});
