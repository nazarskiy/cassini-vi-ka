import { subjectLabel } from "./sites.js";
import { registerTab, api, h, store, navigate, renderJson, fmtTime, fmtNum, shortId, sha256Hex, hasSubtle, loadLeaflet, toast } from "./core.js";

const TYPES = ["airport_disruption", "watchlist_flight", "watchlist_vessel"];
const list = (s) => String(s || "").split(",").map((x) => x.trim()).filter(Boolean);
const dtl = (v) => (v ? (v.length === 16 ? v + ":00Z" : v.endsWith("Z") ? v : v + "Z") : null);

export function filterToQuery(f) {
  return {
    type: f.type && f.type.length ? f.type : null, airfield: list(f.airfield), icao24: list(f.icao24), h3: list(f.h3),
    domain: list(f.domain), port: list(f.port), mmsi: list(f.mmsi), imo: list(f.imo),
    bbox: f.bbox || null, since: dtl(f.since), until: dtl(f.until),
    min_score: f.min_score === "" ? null : f.min_score, min_confidence: f.min_confidence === "" ? null : f.min_confidence,
    limit: f.limit || 50,
  };
}
function emptyArr(q) { for (const k of Object.keys(q)) if (Array.isArray(q[k]) && !q[k].length) q[k] = null; return q; }

function errText(r) {
  const d = r.data;
  const det = d && (d.detail || d);
  const m = det && (det.message || (typeof det === "string" ? det : JSON.stringify(det)));
  let hint = "";
  if (r.status === 401 || r.status === 503) hint = " Set the layer API key in Settings.";
  return `${r.status || "network"}: ${m || r.error || "request failed"}${hint}`;
}

function meter(label, v, cls) {
  const pct = Math.max(0, Math.min(1, Number(v) || 0)) * 100;
  return h("div", {}, h("div", { class: "small" }, `${label} `, h("b", { text: fmtNum(v) })),
    h("div", { class: "meter " + cls, role: "meter", "aria-label": label, "aria-valuemin": 0, "aria-valuemax": 1, "aria-valuenow": v }, h("i", { style: `width:${pct}%` })));
}

function trackSvg(fc) {
  const pts = [], lines = [];
  for (const f of fc.features || []) {
    const g = f.geometry || {};
    if (g.type === "LineString") lines.push(g.coordinates);
    else if (g.type === "Point") pts.push(g.coordinates);
    else if (g.type === "MultiLineString") g.coordinates.forEach((c) => lines.push(c));
  }
  const all = pts.concat(...lines);
  if (!all.length) return h("p", { class: "muted", text: "No coordinates in track." });
  const xs = all.map((c) => c[0]), ys = all.map((c) => c[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const W = 600, H = 240, pad = 12, sx = (W - 2 * pad) / Math.max(x1 - x0, 1e-6), sy = (H - 2 * pad) / Math.max(y1 - y0, 1e-6), s = Math.min(sx, sy);
  const P = (c) => `${(pad + (c[0] - x0) * s).toFixed(1)},${(H - pad - (c[1] - y0) * s).toFixed(1)}`;
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("class", "track-svg"); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", "Schematic track, no basemap");
  for (const l of lines) { const p = document.createElementNS(NS, "polyline"); p.setAttribute("points", l.map(P).join(" ")); p.setAttribute("fill", "none"); p.setAttribute("stroke", "#2f6f9f"); p.setAttribute("stroke-width", "2"); svg.append(p); }
  for (const c of pts) { const [cx, cy] = P(c).split(","); const e = document.createElementNS(NS, "circle"); e.setAttribute("cx", cx); e.setAttribute("cy", cy); e.setAttribute("r", "3"); e.setAttribute("fill", "#bd7918"); svg.append(e); }
  const coords = all.slice(0, 40).map((c) => `${c[1].toFixed(4)}, ${c[0].toFixed(4)}`).join("\n");
  return h("div", {}, h("div", { class: "small muted", text: "schematic, no basemap" }), svg, h("details", {}, h("summary", { text: `Coordinates (lat, lon), first ${Math.min(all.length, 40)} of ${all.length}` }), h("pre", { class: "pre", text: coords })));
}

async function trackMap(fc) {
  const box = h("div", {}, h("div", { class: "muted small", text: "Loading map…" }));
  loadLeaflet().then((L) => {
    if (!L) { box.replaceChildren(trackSvg(fc)); return; }
    const mapEl = h("div", { class: "track-map" });
    box.replaceChildren(mapEl);
    const map = L.map(mapEl);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap contributors" }).addTo(map);
    const layer = L.geoJSON(fc, { pointToLayer: (f, ll) => L.circleMarker(ll, { radius: 4, color: "#bd7918" }), style: () => ({ color: "#2f6f9f", weight: 3 }) }).addTo(map);
    try { map.fitBounds(layer.getBounds(), { padding: [20, 20] }); } catch { map.setView([50, 10], 4); }
  });
  return box;
}

export function mountEvents(el, params) {
  let selected = null, cursor = null, items = [], blobUrl = null, alive = true;
  const filter = Object.assign({ type: [], airfield: "", icao24: "", h3: "", domain: "", port: "", mmsi: "", imo: "", bbox: "", since: "", until: "", min_score: "", min_confidence: "", limit: 50 }, store.getJson("events.filter", {}) || {});

  const inp = (name, label, attrs = {}) => {
    const i = h("input", { id: "f-" + name, type: "text", value: filter[name] ?? "", ...attrs });
    i.addEventListener("input", () => { filter[name] = i.value; });
    return h("label", { class: "field", for: "f-" + name }, label, i);
  };
  const form = h("form", { class: "stack", "aria-label": "Event filter", style: "gap:6px" });
  const typeBox = h("fieldset", { class: "field" }, h("legend", { text: "type" }), TYPES.map((t) => {
    const c = h("input", { type: "checkbox", checked: (filter.type || []).includes(t) });
    c.addEventListener("change", () => { filter.type = c.checked ? [...new Set([...(filter.type || []), t])] : (filter.type || []).filter((x) => x !== t); });
    return h("label", { class: "check" }, c, t);
  }));
  const since = inp("since", "since (UTC)", { type: "datetime-local" }), until = inp("until", "until (UTC)", { type: "datetime-local" });
  const last24 = h("button", { type: "button", class: "btn small", text: "last 24 h", onClick: () => {
    const n = new Date(), p = new Date(n - 864e5), f = (d) => d.toISOString().slice(0, 16);
    filter.since = f(p); filter.until = f(n); since.querySelector("input").value = filter.since; until.querySelector("input").value = filter.until;
  } });
  form.append(h("div", { class: "filter-grid" }, typeBox, inp("airfield", "airfield (ICAO list)", { placeholder: "EKCH,EBBR" }), inp("icao24", "icao24 (list)"), inp("port", "port (LOCODE list)", { placeholder: "FIHEL,FITKU" }), inp("mmsi", "mmsi (list)"), inp("imo", "imo (list)"), inp("domain", "domain (list)", { placeholder: "air,maritime" }), since, until,
    inp("min_score", "min score", { type: "number", min: 0, max: 1, step: 0.01 }), inp("min_confidence", "min confidence", { type: "number", min: 0, max: 1, step: 0.01 })),
    h("details", { class: "more" }, h("summary", { text: "More filters" }), h("div", { class: "filter-grid" }, inp("h3", "h3 cells (list)"),
      inp("bbox", "bbox", { placeholder: "minLon,minLat,maxLon,maxLat" }), inp("limit", "limit (1..100)", { type: "number", min: 1, max: 100 }))),
    h("div", { class: "toolbar" }, h("button", { class: "btn primary", type: "submit", text: "Search" }), last24, h("button", { class: "btn", type: "button", text: "Reset", onClick: () => { store.remove("events.filter"); inst && inst.stop(); el.replaceChildren(); inst = mountEvents(el, {}); } })));
  const msg = h("div", { "aria-live": "polite" });
  const tbody = h("tbody");
  const more = h("button", { class: "btn", type: "button", text: "Load more", hidden: true });
  const table = h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Events" }),
    h("thead", {}, h("tr", {}, ["time.start", "type", "subject", "score", "conf.", "summary"].map((t) => h("th", { scope: "col", text: t })))), tbody);
  const detail = h("div", { class: "stack" }, h("div", { class: "empty", text: "Select an event to see its detail and evidence." }));
  el.append(h("div", { class: "view-head" }, h("h1", { text: "Events" })),
    h("section", { class: "panel", style: "margin-bottom:12px" }, form),
    h("div", { class: "split", style: "grid-template-columns:minmax(560px,1.1fr) minmax(0,1fr)" }, h("div", { class: "stack" }, msg, h("section", { class: "panel table-wrap" }, table, more)), detail));

  const subj = (e) => subjectLabel(e.subject);
  function renderRows() {
    tbody.replaceChildren(...items.map((e) => {
      const tr = h("tr", { class: "clickable" + (selected === e.id ? " selected" : ""), tabindex: 0 },
        h("td", { class: "mono nowrap", text: fmtTime(e.time && e.time.start) }), h("td", { class: "nowrap", text: e.type }), h("td", { class: "nowrap", text: subj(e) }),
        h("td", { class: "num", text: fmtNum(e.score) }), h("td", { class: "num", text: fmtNum(e.confidence) }), h("td", {}, h("div", { class: "clamp2", title: e.summary, text: e.summary })));
      const open = () => navigate("#dev/events", { id: e.id, ev: "" });
      tr.addEventListener("click", open); tr.addEventListener("keydown", (k) => { if (k.key === "Enter") open(); });
      return tr;
    }));
    more.hidden = !cursor;
  }
  async function search(append) {
    store.setJson("events.filter", filter);
    const q = emptyArr(filterToQuery(filter)); if (append && cursor) q.cursor = cursor;
    msg.replaceChildren(h("span", { class: "muted small", text: "Loading…" }));
    const r = await api("layer", "/v1/events", { query: q });
    if (!alive) return;
    if (!r.ok) { msg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: errText(r) })); return; }
    items = append ? items.concat(r.data.items || []) : r.data.items || [];
    cursor = r.data.next_cursor || null;
    msg.replaceChildren(h("span", { class: "muted small", text: `${items.length} events${cursor ? " (more available)" : ""}` }));
    renderRows();
  }
  form.addEventListener("submit", (e) => { e.preventDefault(); search(false); });
  more.addEventListener("click", () => search(true));

  function revoke() { if (blobUrl) { URL.revokeObjectURL(blobUrl); blobUrl = null; } }
  async function openEvent(id, evId) {
    selected = id; renderRows(); revoke();
    detail.replaceChildren(h("div", { class: "muted", text: "Loading…" }));
    let e = items.find((x) => x.id === id);
    const r = await api("layer", "/v1/events/" + encodeURIComponent(id));
    if (!alive) return;
    if (r.ok) e = r.data;
    if (!e) { detail.replaceChildren(h("div", { class: "notice bad", role: "alert", text: errText(r) })); return; }
    const t = e.time || {}, s = e.subject || {}, loc = e.location || {}, b = e.baseline, pv = e.provenance || {};
    const kvs = (rows) => { const dl = h("dl", { class: "kv" }); rows.forEach(([k, v]) => v != null && v !== "" && dl.append(h("dt", { text: k }), h("dd", { text: String(v) }))); return dl; };
    const evBox = h("div", { class: "stack" });
    detail.replaceChildren(...[
      h("section", { class: "panel stack" },
        h("h2", { text: e.summary || e.id }), h("div", { class: "mono small", text: e.id }),
        h("div", { class: "grid cols-2" }, meter("score (how unusual)", e.score, "score"), meter("confidence (how sure)", e.confidence, "conf")),
        h("div", { class: "toolbar" },
          h("button", { class: "btn", type: "button", text: "Explain via MCP", onClick: () => navigate("#dev/mcp", { tool: "explain_event", id }) }),
          h("button", { class: "btn", type: "button", text: "Explain via A2A", onClick: () => navigate("#dev/a2a", { explain: id }) }),
          h("button", { class: "btn", type: "button", text: "Show webhook deliveries", onClick: () => navigate("#dev/webhooks", { event_id: id }) }))),
      h("section", { class: "panel" }, h("h3", { text: "Facts" }), kvs([["type", e.type], ["start", fmtTime(t.start)], ["end", fmtTime(t.end)], ["detected_at", fmtTime(t.detected_at)],
        ["subject kind", s.kind], ["airfield", s.airfield], ["icao24", s.icao24], ["registration", s.registration], ["callsign", s.callsign], ["operator", s.operator], ["name", s.name], ["mmsi", s.mmsi], ["imo", s.imo], ["flag", s.flag], ["port", s.port], ["type code", s.type_code],
        ["h3", loc.h3], ["point (lon, lat)", loc.point && loc.point.join(", ")]])),
      b ? h("section", { class: "panel" }, h("h3", { text: "Baseline" }), kvs([["metric", b.metric], ["observed", b.observed], ["expected", b.expected], ["ratio", b.ratio], ["window_days", b.window_days]])) : null,
      h("section", { class: "panel" }, h("h3", { text: "Provenance" }), kvs([["detector", pv.detector], ["run_id", pv.run_id], ["sources", (pv.sources || []).map((x) => `${x.name} (${x.license || "?"}) retrieved ${x.retrieved_at || "?"}`).join("; ")]])),
      (e.related || []).length ? h("section", { class: "panel" }, h("h3", { text: "Related" }), h("div", { class: "chips" }, e.related.map((rid) => h("a", { class: "chip", href: "#dev/events?id=" + encodeURIComponent(rid), text: shortId(rid) })))) : null,
      h("section", { class: "panel stack" }, h("h3", { text: "Evidence" }),
        (e.evidence || []).length ? h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Evidence" }),
          h("thead", {}, h("tr", {}, ["id", "kind", "source", "captured_at", "sha256", ""].map((x) => h("th", { scope: "col", text: x })))),
          h("tbody", {}, e.evidence.map((ev) => h("tr", {}, h("td", { text: ev.id }), h("td", { text: ev.kind }), h("td", { text: ev.source }), h("td", { class: "mono", text: fmtTime(ev.captured_at) }),
            h("td", { class: "mono", text: (ev.sha256 || "").slice(0, 12) }),
            h("td", {}, h("button", { class: "btn small", type: "button", text: "Open", onClick: () => openEvidence(e, ev, evBox) })))))) : h("p", { class: "muted", text: "No evidence." }), evBox),
      h("section", { class: "panel" }, h("h3", { text: "Raw JSON" }), renderJson(e, { collapsed: true }))].filter(Boolean));
    if (evId) { const ev = (e.evidence || []).find((x) => x.id === evId); if (ev) openEvidence(e, ev, evBox); }
  }

  async function openEvidence(e, ev, box) {
    revoke();
    box.replaceChildren(h("div", { class: "muted", text: "Fetching evidence…" }));
    const r = await api("layer", `/v1/events/${encodeURIComponent(e.id)}/evidence/${encodeURIComponent(ev.id)}`, { as: "arraybuffer" });
    if (!alive) return;
    if (!r.ok) {
      let body = ""; try { body = new TextDecoder().decode(r.data); } catch { /* ignore */ }
      box.replaceChildren(h("div", { class: "notice bad", role: "alert", text: `Evidence fetch failed (${r.status || r.error}) ${body.slice(0, 300)}` })); return;
    }
    const ct = (r.headers.get("content-type") || "").toLowerCase(), hdr = (r.headers.get("x-sha256") || "").toLowerCase(), decl = (ev.sha256 || "").toLowerCase();
    let comp = null, badge;
    if (hasSubtle()) { comp = await sha256Hex(r.data); badge = comp === hdr && comp === decl ? h("span", { class: "badge ok", text: "match" }) : h("span", { class: "badge bad", text: "MISMATCH" }); }
    else badge = h("span", { class: "badge warn", text: "unavailable (open the console on http://127.0.0.1:<port>)" });
    const text = (() => { try { return new TextDecoder().decode(r.data); } catch { return ""; } })();
    const out = [h("div", { class: "toolbar" }, h("b", { text: `${ev.id} · ${ev.kind}` }), badge),
      h("dl", { class: "kv" }, h("dt", { text: "X-Sha256 header" }), h("dd", { class: "mono", text: hdr || "-" }), h("dt", { text: "declared" }), h("dd", { class: "mono", text: decl || "-" }), h("dt", { text: "computed in browser" }), h("dd", { class: "mono", text: comp || "-" }))];
    if (ct.startsWith("image/")) {
      blobUrl = URL.createObjectURL(new Blob([r.data], { type: ct }));
      out.push(h("img", { class: "evidence-img", src: blobUrl, alt: `Evidence image ${ev.id}` }));
    } else {
      const p = (() => { try { return JSON.parse(text); } catch { return undefined; } })();
      if (ev.kind === "coverage" || (p && typeof p.schema === "string" && p.schema.startsWith("airport_disruption_coverage"))) {
        out.push(h("div", { class: "notice", text: "Coverage evidence, not a flight track" }), p !== undefined ? renderJson(p) : h("pre", { class: "pre", text }));
      } else if (p && p.type === "FeatureCollection" && (ev.kind === "track" || ct.includes("geo+json"))) {
        out.push(await trackMap(p), renderJson(p, { collapsed: true }));
      } else out.push(p !== undefined ? renderJson(p) : h("pre", { class: "pre", text: text.slice(0, 20000) }));
    }
    box.replaceChildren(...out);
  }

  const init = async () => {
    await search(false);
    if (params && params.id) openEvent(params.id, params.ev);
  };
  init();
  return { update(p) { if (p && p.id) openEvent(p.id, p.ev); }, stop() { alive = false; revoke(); } };
}

let inst = null;
registerTab({
  id: "events", title: "Events", group: "dev", order: 20,
  mount(el, params) { inst = mountEvents(el, params); },
  update(params) { inst && inst.update(params); },
  unmount() { inst && inst.stop(); inst = null; },
});
