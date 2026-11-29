const test = require("node:test");
const assert = require("node:assert/strict");
const H = require("../../src/alertsapp/static/board-helpers.js");

const POLY = { type: "Polygon", coordinates: [[[-8.1, 40.2], [-8.0, 40.2], [-8.0, 40.3], [-8.1, 40.2]]] };
const feat = (id, geometry = POLY, props = {}) => ({ type: "Feature", id, geometry, properties: { id, kind: "wildfire", ...props } });
const fc = (features) => ({ type: "FeatureCollection", features });

test("hazardsQuery", () => {
  assert.equal(H.hazardsQuery(), "/api/hazards/geojson?status=active&status=recent&limit=500");
});

test("hazardKindMeta covers the four kinds, unknown -> other", () => {
  assert.deepEqual(H.hazardKindMeta("wildfire"), { label: "Wildfire", color: "#d9480f" });
  assert.deepEqual(H.hazardKindMeta("burnt_area"), { label: "Burnt area", color: "#6b3e26" });
  assert.deepEqual(H.hazardKindMeta("flood"), { label: "Flood", color: "#1c7ed6" });
  assert.deepEqual(H.hazardKindMeta("other"), { label: "Other hazard", color: "#7950f2" });
  assert.deepEqual(H.hazardKindMeta("lava"), H.hazardKindMeta("other"));
  assert.deepEqual(H.hazardKindMeta(null), H.hazardKindMeta("other"));
});

test("hazardStyle by severity, null and past", () => {
  const hi = H.hazardStyle({ kind: "wildfire", severity: "high", status: "active" });
  assert.deepEqual(hi, { color: "#d9480f", weight: 3, fillColor: "#d9480f", fillOpacity: 0.45, dashArray: null });
  const med = H.hazardStyle({ kind: "flood", severity: "medium" });
  assert.equal(med.weight, 2); assert.equal(med.fillOpacity, 0.3); assert.equal(med.color, "#1c7ed6");
  for (const p of [{ kind: "flood", severity: "low" }, { kind: "flood" }, null, undefined]) {
    const s = H.hazardStyle(p); assert.equal(s.weight, 1.5); assert.equal(s.fillOpacity, 0.2);
  }
  const past = H.hazardStyle({ kind: "wildfire", severity: "high", status: "past" });
  assert.equal(past.dashArray, "4 4"); assert.equal(past.fillOpacity, 0.225);
});

test("hazardPointRadius", () => {
  assert.equal(H.hazardPointRadius({ severity: "high" }), 10);
  assert.equal(H.hazardPointRadius({ severity: "medium" }), 8);
  assert.equal(H.hazardPointRadius({ severity: "low" }), 6);
  assert.equal(H.hazardPointRadius(null), 6);
});

test("mergeHazards accepts Polygon, MultiPolygon and Point", () => {
  const multi = { type: "MultiPolygon", coordinates: [POLY.coordinates, POLY.coordinates] };
  const point = { type: "Point", coordinates: [-8.2, 40.1] };
  const out = H.mergeHazards(fc([feat("a", POLY), feat("b", multi), feat("c", point)]));
  assert.deepEqual(out.map((f) => f.id), ["a", "b", "c"]);
  assert.equal(out[1].geometry.type, "MultiPolygon");
});

test("mergeHazards drops non-collections, missing ids, bad geometry, NaN and out-of-range coordinates", () => {
  for (const bad of [null, undefined, [], "x", {}, { type: "Feature" }, { type: "FeatureCollection" }, { type: "FeatureCollection", features: {} }]) {
    assert.deepEqual(H.mergeHazards(bad), []);
  }
  const noId = { type: "Feature", geometry: POLY, properties: {} };
  const numId = { type: "Feature", id: 5, geometry: POLY, properties: {} };
  const line = feat("line", { type: "LineString", coordinates: [[0, 0], [1, 1]] });
  const nan = feat("nan", { type: "Point", coordinates: [NaN, 1] });
  const range = feat("range", { type: "Point", coordinates: [190, 1] });
  const lat = feat("lat", { type: "Point", coordinates: [1, 95] });
  const nested = feat("nested", { type: "MultiPolygon", coordinates: [POLY.coordinates, [[[0, 0], [1, Infinity], [1, 1], [0, 0]]]] });
  const emptyPoly = feat("emptyPoly", { type: "Polygon", coordinates: [] });
  const good = feat("good");
  const out = H.mergeHazards(fc([null, 5, noId, numId, line, nan, range, lat, nested, emptyPoly, good]));
  assert.deepEqual(out.map((f) => f.id), ["good"]);
});

test("mergeHazards: id from Feature.id, last wins on duplicates, cap 500", () => {
  const f1 = { type: "Feature", id: "fid", geometry: POLY, properties: { kind: "flood" } };
  const out = H.mergeHazards(fc([f1]));
  assert.equal(out[0].id, "fid"); assert.equal(out[0].properties.id, "fid");
  const dup = H.mergeHazards(fc([feat("x", POLY, { name: "first" }), feat("y"), feat("x", POLY, { name: "second" })]));
  assert.equal(dup.length, 2); assert.equal(dup.find((f) => f.id === "x").properties.name, "second");
  const big = Array.from({ length: 600 }, (_, i) => feat("h" + i));
  assert.equal(H.mergeHazards(fc(big)).length, 500);
});

test("mergeHazards: null geometry falls back to properties.point", () => {
  const ok = H.mergeHazards(fc([feat("p", null, { point: [-8.2, 40.1] })]));
  assert.equal(ok.length, 1);
  assert.deepEqual(ok[0].geometry, { type: "Point", coordinates: [-8.2, 40.1] });
  assert.deepEqual(H.mergeHazards(fc([feat("p", null)])), []);
  assert.deepEqual(H.mergeHazards(fc([feat("p", null, { point: [200, 40] })])), []);
  assert.deepEqual(H.mergeHazards(fc([feat("p", null, { point: "x" })])), []);
});

test("countHazardsByKind", () => {
  const list = H.mergeHazards(fc([feat("a", POLY, { kind: "wildfire" }), feat("b", POLY, { kind: "wildfire" }),
    feat("c", POLY, { kind: "flood" }), feat("d", POLY, { kind: "lava" })]));
  assert.deepEqual(H.countHazardsByKind(list), { wildfire: 2, burnt_area: 0, flood: 1, other: 1 });
  assert.deepEqual(H.countHazardsByKind(null), { wildfire: 0, burnt_area: 0, flood: 0, other: 0 });
});

test("formatArea", () => {
  assert.equal(H.formatArea(13000), "13,000 ha");
  assert.equal(H.formatArea(12.5), "12.5 ha");
  assert.equal(H.formatArea(1234.5), "1,235 ha");
  assert.equal(H.formatArea(null), "-");
  assert.equal(H.formatArea(NaN), "-");
});

test("formatHazardDistance", () => {
  assert.equal(H.formatHazardDistance(0), "inside the zone");
  assert.equal(H.formatHazardDistance(3.4), "3.4 km");
  assert.equal(H.formatHazardDistance(27.2), "27 km");
  assert.equal(H.formatHazardDistance(null), "-");
  assert.equal(H.formatHazardDistance(-1), "-");
});

test("hazardSafeUrl", () => {
  assert.equal(H.hazardSafeUrl("javascript:alert(1)"), null);
  assert.equal(H.hazardSafeUrl("/relative"), null);
  assert.equal(H.hazardSafeUrl("//evil.example"), null);
  assert.equal(H.hazardSafeUrl("https://effis.jrc.ec.europa.eu"), "https://effis.jrc.ec.europa.eu");
  assert.equal(H.hazardSafeUrl(null), null);
});

test("hazardPopupModel", () => {
  const now = Date.parse("2026-11-28T12:00:00Z");
  const m = H.hazardPopupModel({ kind: "burnt_area", status: "recent", name: "Pampilhosa da Serra", country: "PT", severity: "medium",
    area_ha: 1234.5, observed_at: "2026-11-27T10:41:00Z", updated_at: "2026-11-28T06:00:00Z",
    source: { name: "EFFIS", license: "CC BY 4.0", url: "https://effis.jrc.ec.europa.eu" } }, now);
  assert.equal(m.title, "Pampilhosa da Serra"); assert.equal(m.subtitle, "Burnt area · Recent");
  assert.deepEqual(m.rows, [["Country", "PT"], ["Severity", "Medium"], ["Area", "1,235 ha"],
    ["Observed", "27 Nov 10:41 UTC (1 d ago)"], ["Updated", "28 Nov 06:00 UTC (6 h ago)"]]);
  assert.equal(m.source, "EFFIS"); assert.equal(m.license, "CC BY 4.0"); assert.equal(m.url, "https://effis.jrc.ec.europa.eu");
});

test("hazardPopupModel omits nulls, keeps strings verbatim, drops unsafe urls", () => {
  const m = H.hazardPopupModel({ kind: "wildfire", name: "<img src=x onerror=alert(1)>", source: { name: "<b>GDACS</b>", url: "javascript:alert(1)" } });
  assert.equal(m.title, "<img src=x onerror=alert(1)>"); assert.equal(m.source, "<b>GDACS</b>");
  assert.equal(m.url, null); assert.deepEqual(m.rows, []); assert.equal(m.subtitle, "Wildfire");
  const u = H.hazardPopupModel(null);
  assert.equal(u.title, "Other hazard"); assert.equal(u.source, null);
  assert.equal(H.hazardPopupModel({ kind: "flood" }).title, "Flood");
});

test("sortHazards follows the layer order", () => {
  const list = [
    { id: "p", status: "past", distance_km: 1, severity: "high" },
    { id: "a40", status: "active", distance_km: 40, severity: "low" },
    { id: "r5", status: "recent", distance_km: 5 },
    { id: "a3b", status: "active", distance_km: 3, severity: "medium" },
    { id: "a3a", status: "active", distance_km: 3, severity: "medium" },
    { id: "a3h", status: "active", distance_km: 3, severity: "high" },
    { id: "anull", status: "active", distance_km: null, severity: "high" },
    { id: "unk", status: "weird", distance_km: 0 },
  ];
  assert.deepEqual(H.sortHazards(list).map((x) => x.id), ["a3h", "a3a", "a3b", "a40", "anull", "r5", "p", "unk"]);
  assert.deepEqual(H.sortHazards(null), []);
  assert.equal(list[0].id, "p");
});

test("hazardsStatusText", () => {
  const by = { wildfire: 2, burnt_area: 0, flood: 1, other: 0 };
  assert.equal(H.hazardsStatusText({ on: true, count: 3, byKind: by }), "Hazards: 3 (2 wildfire, 1 flood)");
  assert.equal(H.hazardsStatusText({ on: true, count: 3, byKind: by, truncated: true }), "Hazards: 3 (2 wildfire, 1 flood) (first 500)");
  assert.equal(H.hazardsStatusText({ on: true, count: 0, byKind: {} }), "No active or recent hazards in Europe");
  assert.equal(H.hazardsStatusText({ on: true, count: 1, byKind: { burnt_area: 1 } }), "Hazards: 1 (1 burnt area)");
  assert.equal(H.hazardsStatusText({ on: true, error: "layer has no hazards API" }), "Hazards unavailable (layer has no hazards API)");
  assert.equal(H.hazardsStatusText({ on: true, count: null }), "Hazards: loading…");
  assert.equal(H.hazardsStatusText({ on: false, count: 3, byKind: by }), "");
  assert.equal(H.hazardsStatusText(null), "");
});

test("hazardsShouldRun truth table", () => {
  const base = { on: true, boardVisible: true, docHidden: false, mode: "leaflet" };
  assert.equal(H.hazardsShouldRun(base), true);
  assert.equal(H.hazardsShouldRun({ ...base, on: false }), false);
  assert.equal(H.hazardsShouldRun({ ...base, boardVisible: false }), false);
  assert.equal(H.hazardsShouldRun({ ...base, docHidden: true }), false);
  assert.equal(H.hazardsShouldRun({ ...base, mode: "canvas" }), false);
  assert.equal(H.hazardsShouldRun(null), false);
});

test("hazardsInitialOn and constants", () => {
  assert.equal(H.hazardsInitialOn("1"), true);
  for (const v of ["0", null, undefined, "", "true"]) assert.equal(H.hazardsInitialOn(v), false);
  assert.equal(H.HAZARD_REFRESH_MS, 300000); assert.equal(H.HAZARD_LIMIT, 500);
  assert.deepEqual(H.HAZARD_KINDS, ["wildfire", "burnt_area", "flood", "other"]);
  assert.match(H.HAZARD_ATTRIBUTION, /EFFIS.*GDACS/);
});
