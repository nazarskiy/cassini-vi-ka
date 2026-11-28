const test = require("node:test");
const assert = require("node:assert/strict");
const H = require("../../src/alertsapp/static/board-helpers.js");

const NOW = Date.parse("2026-11-28T14:00:00Z");
const okFeed = (domain) => ({ domain, last_ok_at: "2026-11-28T13:59:30Z", last_error: null });
const badFeed = (domain, ok = "2026-11-28T13:40:00Z") => ({ domain, last_ok_at: ok, last_error: "boom" });
const af = (status) => ({ icao: "EKCH", status });
const port = (status) => ({ locode: "FIHEL", status });

test("siteState basics", () => {
  const feeds = [okFeed("air"), okFeed("maritime")];
  assert.equal(H.siteState(af({ events_24h: 2, baseline_status: "ok" }), "airfields", feeds, NOW), "alert");
  assert.equal(H.siteState(af({ events_24h: 0, baseline_status: "no_baseline" }), "airfields", feeds, NOW), "no_baseline");
  assert.equal(H.siteState(af({ events_24h: 0, baseline_status: "ok" }), "airfields", feeds, NOW), "ok");
  assert.equal(H.siteState(port({ vessels_now: 0, events_24h: 0 }), "ports", feeds, NOW), "ok");
  assert.equal(H.siteState(af(null), "airfields", feeds, NOW), "no_baseline");
});

test("siteState down and unknown", () => {
  const feeds = [badFeed("air"), okFeed("maritime")];
  assert.equal(H.siteState(af({ events_24h: 0 }), "airfields", feeds, NOW), "down");
  assert.equal(H.siteState(af({ events_24h: 3 }), "airfields", feeds, NOW), "down");
  assert.equal(H.siteState(port({ events_24h: 3 }), "ports", feeds, NOW), "alert");
  // recent last_ok with an error is not down yet
  assert.equal(H.siteState(af({ events_24h: 0 }), "airfields", [badFeed("air", "2026-11-28T13:58:00Z")], NOW), "ok");
  // status failed, feeds fine: unknown, never down
  assert.equal(H.siteState(af(null), "airfields", [], NOW, "status unavailable"), "unknown");
  // feed error and status failed: down wins
  assert.equal(H.siteState(af(null), "airfields", feeds, NOW, "status unavailable"), "down");
  assert.equal(H.siteState(af({ events_24h: 1 }), "airfields", [okFeed("air")], NOW, "x"), "alert");
});

test("text builders", () => {
  assert.equal(H.formatAirfieldLine({ aircraft_now: 31, movements_last_hour: 22, expected_movements: 24.5, ratio: 0.9, baseline_status: "ok" }),
    "31 aircraft now · 22 movements last hour vs 24.5 expected (×0.90)");
  assert.match(H.formatAirfieldLine({ aircraft_now: 3, movements_last_hour: 22.46, expected_movements: null, ratio: null, baseline_status: "ok" }), /22\.5 movements last hour vs - expected \(×-\)/);
  assert.equal(H.formatAirfieldLine({ aircraft_now: 3, movements_last_hour: 2, expected_movements: null, baseline_status: "no_baseline" }),
    "3 aircraft now · 2 movements last hour · no baseline yet");
  assert.equal(H.formatPortLine({ vessels_now: 14, underway: 5, at_anchor: 2, moored: 7 }), "14 vessels · 5 underway · 2 at anchor · 7 moored");
  assert.ok(!H.formatPortLine({}).includes("NaN"));
  const five = Array.from({ length: 5 }, (_, i) => ({ mmsi: "27300000" + i, name: i === 1 ? null : "V" + i, risk: "sanction" }));
  assert.equal(H.formatWatchlisted(five), "Watchlisted now: V0 (sanction), 273000001 (sanction), V2 (sanction), +2 more");
  assert.equal(H.formatWatchlisted([]), "");
});

test("validateCustomSite", () => {
  assert.deepEqual(H.validateCustomSite("airfields", { id: "efhk" }), { ok: true, body: { icao: "EFHK" } });
  assert.deepEqual(H.validateCustomSite("ports", { id: "fiktk", name: "Kotka", lon: "26.95", lat: "60.46", radius_nm: "10" }),
    { ok: true, body: { locode: "FIKTK", name: "Kotka", point: [26.95, 60.46], radius_nm: 10 } });
  assert.equal(H.validateCustomSite("airfields", { id: "EFHK", name: "x" }).ok, false);
  assert.equal(H.validateCustomSite("airfields", { id: "EFHK", name: "x", lon: "181", lat: "1" }).ok, false);
  assert.equal(H.validateCustomSite("airfields", { id: "EFHK", radius_nm: "0" }).ok, false);
  assert.equal(H.validateCustomSite("airfields", { id: "EFHK", radius_nm: "251" }).ok, false);
  assert.equal(H.validateCustomSite("airfields", { id: "ek" }).error, "ICAO must be 4 letters");
  assert.equal(H.validateCustomSite("airfields", { id: "EK1H" }).ok, false);
  assert.equal(H.validateCustomSite("ports", { id: "FI" }).ok, false);
});

test("projectSites and nmToPixels", () => {
  const sites = [{ icao: "A", point: [10, 55], radius_nm: 30 }, { icao: "B", point: [11, 56], radius_nm: 30 }];
  const p = H.projectSites(sites, 800, 400);
  for (const pt of p.points) {
    assert.ok(pt.x > 0 && pt.x < 800 && pt.y > 0 && pt.y < 400);
    assert.ok(pt.x - pt.rPx >= 0 && pt.x + pt.rPx <= 800 && pt.y - pt.rPx >= 0 && pt.y + pt.rPx <= 400);
  }
  const single = H.projectSites([{ locode: "FIHEL", point: [24.9, 60.1], radius_nm: 0 }], 800, 400);
  assert.ok(Number.isFinite(single.points[0].x) && Number.isFinite(single.points[0].y) && Number.isFinite(single.scale));
  const oneDegree = p.project(10, 55)[1] - p.project(10, 56)[1];
  assert.ok(Math.abs(H.nmToPixels(60, p.scale) - oneDegree) < 1e-6);
  assert.equal(H.projectSites([], 10, 10).points.length, 0);
});

test("gridStep gives 4 to 8 lines", () => {
  for (const span of [0.3, 2, 9, 40]) {
    const lines = Math.floor(span / H.gridStep(span));
    assert.ok(lines >= 4 && lines <= 8, `span ${span} -> ${lines}`);
  }
});

test("describeWatchlistHit", () => {
  const hit = {
    mmsi: "273123456", static_imo: "9074729", match_kind: "mmsi+imo", samples: 12,
    first_seen: "2026-11-28T14:00:00Z", last_seen: "2026-11-28T14:20:00Z", port: "FIHEL",
    matches: [
      { entity_id: "e1", name: "EXAMPLE TANKER", imo: "9074729", mmsi: "273123456", flag: "RU", risk_class: "sanction",
        risk_tags: ["sanction"], match_kind: "mmsi+imo", datasets: ["eu_fsf"], source_url: "https://example.org/x", imo_conflict: true },
      { entity_id: "e2", name: "SHADOW", risk_class: "shadow_fleet", source_url: "http://insecure", datasets: [] }],
    watchlist: { dataset_version: "20261127", retrieved_at: "2026-11-27T00:00:00Z", license: "CC BY-NC 4.0" }
  };
  const d = H.describeWatchlistHit(hit);
  assert.equal(d.title, "Watchlist match (mmsi+imo)");
  assert.equal(d.synthetic, false);
  assert.deepEqual(d.facts[0], ["MMSI", "273123456"]);
  assert.ok(d.facts.some(([l, v]) => l === "Port" && v === "FIHEL"));
  assert.equal(d.matches[0].riskLabel, "Sanctioned");
  assert.equal(d.matches[0].imoConflict, true);
  assert.equal(d.matches[0].sourceUrl, "https://example.org/x");
  assert.equal(d.matches[1].riskLabel, "Shadow fleet");
  assert.equal(d.matches[1].sourceUrl, null);
  assert.equal(d.provenance, "20261127 · 2026-11-27T00:00:00Z · CC BY-NC 4.0");
  const bare = H.describeWatchlistHit({ mmsi: "1", match_kind: "mmsi", port: "FIHEL" });
  assert.equal(bare.matches.length, 0);
  assert.equal(bare.provenance, null);
  assert.equal(H.describeWatchlistHit({ ...hit, synthetic: true }).synthetic, true);
  assert.equal(H.describeWatchlistHit("x"), null);
  assert.equal(H.describeWatchlistHit(null), null);
});

test("alertMatchesSite", () => {
  const a = (subject) => ({ event: { subject } });
  assert.ok(H.alertMatchesSite(a({ airfield: "EKCH" }), "EKCH"));
  assert.ok(H.alertMatchesSite(a({ port: "FIHEL" }), "FIHEL"));
  assert.ok(!H.alertMatchesSite(a({ port: "FITKU" }), "FIHEL"));
  assert.ok(!H.alertMatchesSite({}, "FIHEL"));
  assert.ok(!H.alertMatchesSite(a({}), null));
});

test("siteState port watchlisted_now with events_24h 0 -> alert", () => {
  const feeds = [okFeed("air"), okFeed("maritime")];
  assert.equal(H.siteState(port({ events_24h: 0, watchlisted_now: [{ mmsi: "273000000" }] }), "ports", feeds, NOW), "alert");
});
test("siteState port watchlisted_now empty / null / missing -> ok", () => {
  const feeds = [okFeed("air"), okFeed("maritime")];
  for (const w of [[], null, undefined, "x"]) {
    assert.equal(H.siteState(port({ events_24h: 0, watchlisted_now: w }), "ports", feeds, NOW), "ok");
  }
});
test("siteState port watchlisted + feed down -> down", () => {
  const feeds = [okFeed("air"), badFeed("maritime")];
  assert.equal(H.siteState(port({ events_24h: 0, watchlisted_now: [{ mmsi: "1" }] }), "ports", feeds, NOW), "down");
});
test("siteState airfield with watchlisted_now ignored -> ok", () => {
  const feeds = [okFeed("air"), okFeed("maritime")];
  assert.equal(H.siteState(af({ events_24h: 0, baseline_status: "ok", watchlisted_now: [{ mmsi: "1" }] }), "airfields", feeds, NOW), "ok");
});

const al = (id, event_id, status, rule, detected, extra = {}) =>
  ({ id, event_id, status, rule_name: rule, created_at: "2026-11-28T10:00:00Z", event: { time: { detected_at: detected } }, ...extra });

test("groupAlertsByEvent two rules one event -> one group", () => {
  const g = H.groupAlertsByEvent([
    al("alr_B", "evt_1", "new", "Helsinki port activity", "2026-11-28T12:00:00Z"),
    al("alr_A", "evt_1", "new", "Watchlist vessel at any monitored port", "2026-11-28T12:00:00Z")]);
  assert.equal(g.length, 1);
  assert.equal(g[0].primary.id, "alr_A");
  assert.deepEqual(g[0].alerts.map((a) => a.id), ["alr_A", "alr_B"]);
  assert.equal(g[0].rule_names.length, 2);
  assert.deepEqual(g[0].new_ids, ["alr_A", "alr_B"]);
  assert.equal(g[0].status, "new");
});
test("groupAlertsByEvent mixed new/ack -> status new, new_ids only the new one", () => {
  const g = H.groupAlertsByEvent([al("alr_A", "evt_1", "ack", "R1", "2026-11-28T12:00:00Z"), al("alr_B", "evt_1", "new", "R2", "2026-11-28T12:00:00Z")]);
  assert.equal(g[0].status, "new");
  assert.deepEqual(g[0].new_ids, ["alr_B"]);
});
test("groupAlertsByEvent all ack -> status ack, new_ids empty", () => {
  const g = H.groupAlertsByEvent([al("alr_A", "evt_1", "ack", "R1", "2026-11-28T12:00:00Z"), al("alr_B", "evt_1", "ack", "R1", "2026-11-28T12:00:00Z")]);
  assert.equal(g[0].status, "ack");
  assert.deepEqual(g[0].new_ids, []);
  assert.deepEqual(g[0].rule_names, ["R1"]);
});
test("groupAlertsByEvent sorts groups newest first; alerts inside oldest id first", () => {
  const g = H.groupAlertsByEvent([
    al("alr_3", "evt_old", "new", "R", "2026-11-28T08:00:00Z"),
    al("alr_2", "evt_new", "new", "R", "2026-11-28T12:00:00Z"),
    al("alr_1", "evt_new", "new", "R2", "2026-11-28T12:00:00Z")]);
  assert.deepEqual(g.map((x) => x.event_id), ["evt_new", "evt_old"]);
  assert.deepEqual(g[0].alerts.map((a) => a.id), ["alr_1", "alr_2"]);
  assert.equal(g[0].sort_key, Date.parse("2026-11-28T12:00:00Z"));
});
test("groupAlertsByEvent missing event_id -> own group; empty -> []", () => {
  const g = H.groupAlertsByEvent([al("alr_1", undefined, "new", "R", "2026-11-28T12:00:00Z"), al("alr_2", undefined, "new", "R", "2026-11-28T12:00:00Z")]);
  assert.equal(g.length, 2);
  assert.deepEqual(H.groupAlertsByEvent([]), []);
});
