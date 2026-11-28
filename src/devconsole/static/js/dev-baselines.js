import { registerTab, api, h, store, injectStyle, fmtNum, fmtTime } from "./core.js";

injectStyle("baselines", `
.bl-legend{display:flex;gap:16px;font-size:12px;color:#1b2938;margin:0 0 6px;align-items:center}
.bl-sw{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:6px;vertical-align:-1px;background:#257de0}
.bl-sw.line{height:3px;vertical-align:3px;background:#c46a00;border-radius:0}
`);
const METRICS = ["holds_per_hour", "movements_per_hour", "diversions_per_hour", "go_arounds_per_hour"];
const NS = "http://www.w3.org/2000/svg";
const el = (tag, attrs = {}, text) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v)); if (text !== undefined) e.textContent = text; return e; };

function niceMax(v) { if (v <= 0) return 1; const p = 10 ** Math.floor(Math.log10(v)); for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p; return 10 * p; }

export function drawChart(series, metric, airfield) {
  const W = 960, H = 300, L = 48, R = 12, T = 12, B = 40;
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart-svg", role: "img", "aria-labelledby": "bl-title bl-desc" });
  const n = series.length;
  const maxV = niceMax(Math.max(...series.map((p) => Math.max(p.observed, p.expected)), 0));
  const pw = W - L - R, ph = H - T - B, slot = pw / n;
  const y = (v) => T + ph - (v / maxV) * ph;
  const peak = series.reduce((a, p) => (p.observed > a.observed ? p : a), series[0]);
  svg.append(el("title", { id: "bl-title" }, `${metric} at ${airfield}: observed vs expected per hour`),
    el("desc", { id: "bl-desc" }, `${n} hourly points. Peak observed ${fmtNum(peak.observed)} at ${peak.t}. The table below lists every hour.`));
  for (let i = 0; i <= 4; i++) {
    const v = (maxV * i) / 4, yy = y(v);
    svg.append(el("line", { x1: L, x2: W - R, y1: yy, y2: yy, stroke: "#e3e8ec", "stroke-width": 1 }), el("text", { x: L - 6, y: yy + 4, "text-anchor": "end", "font-size": 11, fill: "#5d6b78" }, String(+v.toFixed(2))));
  }
  const bw = Math.max(1, slot - 2);
  series.forEach((p, i) => {
    const x = L + i * slot + 1, yy = y(p.observed), hh = T + ph - yy;
    if (hh > 0) {
      const r = Math.min(4, bw / 2, hh);
      svg.append(el("path", { d: `M${x},${T + ph} V${yy + r} Q${x},${yy} ${x + r},${yy} H${x + bw - r} Q${x + bw},${yy} ${x + bw},${yy + r} V${T + ph} Z`, fill: "#257de0" }));
    }
  });
  const pts = series.map((p, i) => `${(L + i * slot + slot / 2).toFixed(1)},${y(p.expected).toFixed(1)}`).join(" ");
  svg.append(el("polyline", { points: pts, fill: "none", stroke: "#c46a00", "stroke-width": 2, "stroke-linejoin": "round" }));
  const step = Math.max(1, Math.ceil(n / 12));
  series.forEach((p, i) => {
    if (i % step) return;
    const d = new Date(p.t), x = L + i * slot + slot / 2;
    svg.append(el("line", { x1: x, x2: x, y1: T + ph, y2: T + ph + 4, stroke: "#9aa7b2" }),
      el("text", { x, y: T + ph + 17, "text-anchor": "middle", "font-size": 10, fill: "#5d6b78" }, `${String(d.getUTCMonth() + 1).padStart(2, "0")}-${String(d.getUTCDate()).padStart(2, "0")}`),
      el("text", { x, y: T + ph + 29, "text-anchor": "middle", "font-size": 10, fill: "#5d6b78" }, `${String(d.getUTCHours()).padStart(2, "0")}:00`));
  });
  svg.append(el("line", { x1: L, x2: W - R, y1: T + ph, y2: T + ph, stroke: "#9aa7b2" }));
  return svg;
}

registerTab({
  id: "baselines", title: "Baselines", group: "dev", order: 30,
  mount(root, params) {
    const sel = (id, label, opts) => { const s = h("select", { id }, opts.map((o) => h("option", { value: o, text: o }))); return { s, f: h("label", { class: "field", for: id }, label, s) }; };
    const af = sel("bl-af", "airfield", []), mt = sel("bl-metric", "metric", METRICS);
    const custom = h("input", { id: "bl-custom", type: "text", placeholder: "or custom metric (a-z0-9_)" });
    const now = new Date(), f = (d) => d.toISOString().slice(0, 16);
    const since = h("input", { id: "bl-since", type: "datetime-local", value: f(new Date(now - 7 * 864e5)) }), until = h("input", { id: "bl-until", type: "datetime-local", value: f(now) });
    const out = h("div", { class: "stack", "aria-live": "polite" });
    const run = async () => {
      const metric = custom.value.trim() || mt.s.value;
      const si = new Date(since.value + "Z"), un = new Date(until.value + "Z");
      if (Number.isNaN(+si) || Number.isNaN(+un) || un <= si) return out.replaceChildren(h("div", { class: "notice bad", role: "alert", text: "Invalid range: until must be after since." }));
      if (un - si > 31 * 864e5) return out.replaceChildren(h("div", { class: "notice bad", role: "alert", text: "Range too long: at most 31 days." }));
      if (!af.s.value) return out.replaceChildren(h("div", { class: "notice bad", role: "alert", text: "No airfield selected." }));
      out.replaceChildren(h("span", { class: "muted", text: "Loading…" }));
      const r = await api("layer", "/v1/baselines", { query: { airfield: af.s.value, metric, since: si.toISOString().replace(".000", ""), until: un.toISOString().replace(".000", "") } });
      if (!r.ok) { const d = r.data && (r.data.detail || r.data); return out.replaceChildren(h("div", { class: "notice bad", role: "alert", text: `${r.status || "network"}: ${(d && d.message) || r.error || "failed"}${r.status === 401 ? " Set the layer API key in Settings." : ""}` })); }
      const series = (r.data && r.data.series) || [];
      if (!series.length) return out.replaceChildren(h("div", { class: "empty", text: "No baseline series for this airfield/metric (baseline not built for this data dir)" }));
      const legend = h("div", { class: "bl-legend" }, h("span", {}, h("i", { class: "bl-sw" }), "observed"), h("span", {}, h("i", { class: "bl-sw line" }), "expected"), h("span", { class: "muted", text: `window ${r.data.window_days} days · hours with ratio ≥ 3 highlighted in the table` }));
      const rows = series.map((p) => h("tr", { class: p.ratio != null && p.ratio >= 3 ? "hot" : "" }, h("td", { class: "mono", text: fmtTime(p.t) }), h("td", { class: "num", text: fmtNum(p.observed) }), h("td", { class: "num", text: fmtNum(p.expected) }), h("td", { class: "num", text: p.ratio == null ? "-" : fmtNum(p.ratio) })));
      out.replaceChildren(h("section", { class: "panel" }, h("h2", { text: `${af.s.value} · ${r.data.metric}` }), legend, drawChart(series, r.data.metric, af.s.value)),
        h("section", { class: "panel table-wrap" }, h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Hourly baseline series" }),
          h("thead", {}, h("tr", {}, ["t (UTC)", "observed", "expected", "ratio"].map((x, i) => h("th", { scope: "col", class: i ? "num" : "", text: x })))), h("tbody", {}, rows))));
    };
    root.append(h("div", { class: "view-head" }, h("h1", { text: "Baselines" })),
      h("section", { class: "panel" }, h("div", { class: "form-grid" }, af.f, mt.f), h("label", { class: "field", for: "bl-custom" }, "custom metric", custom),
        h("div", { class: "form-grid" }, h("label", { class: "field", for: "bl-since" }, "since (UTC)", since), h("label", { class: "field", for: "bl-until" }, "until (UTC)", until)),
        h("button", { class: "btn primary", type: "button", text: "Load", onClick: run })), out);
    api("layer", "/v1/airfields").then((r) => {
      if (!r.ok) return out.replaceChildren(h("div", { class: "notice bad", role: "alert", text: `Could not load airfields: ${r.status || r.error}` }));
      af.s.replaceChildren(...(r.data || []).map((a) => h("option", { value: a.icao, text: `${a.icao} · ${a.name}` })));
      const want = (params && params.airfield) || store.get("baselines.airfield");
      if (want) af.s.value = want;
      af.s.addEventListener("change", () => store.set("baselines.airfield", af.s.value));
      if (params && params.airfield) run();
    });
  },
  update(p) { if (p && p.airfield) { const s = document.getElementById("bl-af"); if (s) { s.value = p.airfield; document.querySelector("#view .btn.primary")?.click(); } } },
});
