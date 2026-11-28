import test from "node:test";
import assert from "node:assert/strict";
import { subjectLabel, siteState, mergeSites, buildSiteBody, statusSummary } from "../../src/devconsole/static/js/sites.js";
import { filterToQuery } from "../../src/devconsole/static/js/dev-events.js";

const NOW = Date.parse("2026-11-28T12:00:00Z");
const feeds = (air = {}, mar = {}) => [
  { name: "adsb.fi", domain: "air", last_ok_at: "2026-11-28T11:59:00Z", last_error: null, ...air },
  { name: "digitraffic", domain: "maritime", last_ok_at: "2026-11-28T11:59:00Z", last_error: null, ...mar },
];

test("subjectLabel", () => {
  assert.equal(subjectLabel({ kind: "airfield", airfield: "EKCH" }), "EKCH");
  assert.equal(subjectLabel({ kind: "vessel", port: "FIHEL", name: "EXAMPLE TANKER", mmsi: "273123456", imo: "9074729" }), "FIHEL · EXAMPLE TANKER · 273123456 · IMO 9074729");
  assert.equal(subjectLabel({ kind: "area" }), "area");
  assert.equal(subjectLabel({}), "");
  assert.equal(subjectLabel(null), "");
});

test("siteState", () => {
  const ok = { status: { events_24h: 0, baseline_status: "ok" } };
  assert.equal(siteState(ok, "airfields", feeds(), NOW), "ok");
  assert.equal(siteState(ok, "airfields", feeds({ last_error: "x", last_ok_at: "2026-11-28T11:50:00Z" }), NOW), "down");
  assert.equal(siteState(ok, "airfields", feeds({ last_error: "x", last_ok_at: "2026-11-28T11:58:00Z" }), NOW), "ok");
  assert.equal(siteState(ok, "airfields", feeds({ last_error: "x", last_ok_at: null }), NOW), "down");
  assert.equal(siteState({ status: null, status_error: true }, "airfields", feeds(), NOW), "unknown");
  assert.equal(siteState({ status: null, status_error: true }, "airfields", feeds({ last_error: "x", last_ok_at: "2026-11-28T11:00:00Z" }), NOW), "down");
  assert.equal(siteState({ status: { events_24h: 2, baseline_status: "ok" } }, "airfields", feeds(), NOW), "alert");
  assert.equal(siteState({ status: { events_24h: 2, baseline_status: "ok" } }, "airfields", feeds({ last_error: "x", last_ok_at: "2026-11-28T10:00:00Z" }), NOW), "down");
  assert.equal(siteState({ status: { events_24h: 0, baseline_status: "no_baseline" } }, "airfields", feeds(), NOW), "no_baseline");
  assert.equal(siteState({ status: { events_24h: 1, baseline_status: "no_baseline" } }, "airfields", feeds(), NOW), "alert");
  assert.equal(siteState({ status: { vessels_now: 0, events_24h: 0 } }, "ports", feeds(), NOW), "ok");
  assert.equal(siteState({ status: null, status_error: false }, "airfields", feeds(), NOW), "no_baseline");
  // port uses the maritime feed
  assert.equal(siteState({ status: { events_24h: 0 } }, "ports", feeds({ last_error: "x", last_ok_at: null }), NOW), "ok");
  assert.equal(siteState({ status: { events_24h: 0 } }, "ports", feeds({}, { last_error: "x", last_ok_at: null }), NOW), "down");
});

test("mergeSites", () => {
  const af = [{ icao: "EKCH" }, { icao: "EBBR" }, { icao: "EFHK" }];
  const ports = [{ locode: "FIHEL" }];
  const st = { airfields: [{ icao: "EKCH", aircraft_now: 3 }, { icao: "EBBR" }], ports: [] };
  const m = mergeSites(af, ports, st);
  assert.deepEqual(m.airfields.map((s) => s.icao), ["EBBR", "EFHK", "EKCH"]);
  assert.equal(m.airfields[2].status.aircraft_now, 3);
  assert.equal(m.airfields[1].status, null);
  assert.equal(m.airfields[1].status_error, false);
  assert.equal(m.ports[0].status, null);
  const bad = mergeSites(af, ports, null);
  assert.ok(bad.airfields.every((s) => s.status === null && s.status_error === true));
  assert.deepEqual(mergeSites(null, null, null), { airfields: [], ports: [] });
});

test("buildSiteBody", () => {
  assert.deepEqual(buildSiteBody("airfields", { id: "efhk" }), { ok: true, body: { icao: "EFHK" } });
  assert.deepEqual(buildSiteBody("airfields", { id: " ekch ", name: "Copenhagen", lon: "12.65", lat: "55.6", radius_nm: "30" }), { ok: true, body: { icao: "EKCH", name: "Copenhagen", point: [12.65, 55.6], radius_nm: 30 } });
  assert.deepEqual(buildSiteBody("ports", { id: "FIKTK", name: "Kotka", lon: "26.95", lat: "60.46", radius_nm: "10" }), { ok: true, body: { locode: "FIKTK", name: "Kotka", point: [26.95, 60.46], radius_nm: 10 } });
  assert.equal(buildSiteBody("airfields", { id: "EK1H" }).error, "ICAO must be 4 letters");
  assert.equal(buildSiteBody("ports", { id: "FIH" }).error, "LOCODE must be 5 characters, e.g. FIHEL");
  assert.equal(buildSiteBody("ports", { id: "FIHEL", name: "x" }).error, "name, lon and lat go together");
  assert.equal(buildSiteBody("ports", { id: "FIHEL", name: "x", lon: "1" , lat: ""}).error, "name, lon and lat go together");
  assert.equal(buildSiteBody("ports", { id: "FIHEL", name: "x", lon: "181", lat: "1" }).error, "lon must be between -180 and 180");
  assert.equal(buildSiteBody("ports", { id: "FIHEL", name: "x", lon: "1", lat: "91" }).error, "lat must be between -90 and 90");
  assert.equal(buildSiteBody("ports", { id: "FIHEL", radius_nm: "0" }).ok, false);
  assert.equal(buildSiteBody("ports", { id: "FIHEL", radius_nm: "251" }).ok, false);
  assert.equal(buildSiteBody("ports", { id: "FIHEL", radius_nm: "abc" }).ok, false);
  assert.equal(buildSiteBody("ports", { id: "FIHEL", name: "x", lon: "abc", lat: "1" }).ok, false);
});

test("statusSummary", () => {
  const status = {
    feeds: feeds(),
    airfields: [
      ...Array.from({ length: 5 }, (_, i) => ({ icao: "A" + i, events_24h: 0, baseline_status: "ok" })),
      { icao: "NB", events_24h: 0, baseline_status: "no_baseline" },
      { icao: "AL", events_24h: 1, baseline_status: "ok" },
    ],
    ports: [
      { locode: "FIHEL", vessels_now: 5, events_24h: 0, watchlisted_now: [{ mmsi: "1", name: "X", risk: "sanction" }] },
      { locode: "FITKU", vessels_now: 7, events_24h: 0, watchlisted_now: [] },
      { locode: "EEMUG", vessels_now: 0, events_24h: 0 }, { locode: "SESTO", vessels_now: 0, events_24h: 0 },
    ],
  };
  const s = statusSummary(status, NOW);
  assert.equal(s.text, "7 airfields (5 ok, 1 no baseline, 1 alert) · 4 ports (3 ok, 1 alert) · 12 vessels in view · 1 watchlisted now");
  assert.deepEqual(s.airfields, { total: 7, ok: 5, noBaseline: 1, alert: 1, down: 0, unknown: 0 });
  assert.equal(s.vessels_now, 12);
  assert.deepEqual(s.watchlisted, [{ locode: "FIHEL", name: "X", risk: "sanction" }]);
  for (const empty of [null, {}, { airfields: [], ports: [] }]) {
    const e = statusSummary(empty, NOW);
    assert.equal(e.text, "0 airfields · 0 ports");
    assert.equal(e.airfields.total, 0); assert.equal(e.vessels_now, 0);
  }
});

test("filterToQuery maritime fields", () => {
  const q = filterToQuery({ type: [], airfield: "", icao24: "", h3: "", port: "FIHEL, FITKU", mmsi: "", imo: "9074729", domain: "maritime", bbox: "", since: "", until: "", min_score: "", min_confidence: "", limit: 50 });
  assert.deepEqual(q.port, ["FIHEL", "FITKU"]);
  assert.deepEqual(q.domain, ["maritime"]);
  assert.deepEqual(q.imo, ["9074729"]);
  assert.deepEqual(q.mmsi, []);
});

test("siteState port with watchlisted_now and events_24h 0 is alert", async () => {
  const { siteState: ss } = await import("../../src/devconsole/static/js/sites.js");
  const port = (w) => ({ status: { events_24h: 0, watchlisted_now: w } });
  assert.equal(ss(port([{ mmsi: "273000000" }]), "ports", feeds(), NOW), "alert");
  assert.equal(ss(port([]), "ports", feeds(), NOW), "ok");
  assert.equal(ss(port(null), "ports", feeds(), NOW), "ok");
  assert.equal(ss(port([{ mmsi: "1" }]), "ports", feeds({}, { last_error: "x", last_ok_at: null }), NOW), "down");
  assert.equal(ss({ status: { events_24h: 0, watchlisted_now: [{}], baseline_status: "ok" } }, "airfields", feeds(), NOW), "ok");
});

test("orderSites: alert, down, unknown, rest; ties by id; no cap", async () => {
  const { orderSites } = await import("../../src/devconsole/static/js/sites.js");
  const items = [{ id: "B", state: "ok" }, { id: "C", state: "down" }, { id: "A", state: "ok" }, { id: "Z", state: "alert" }, { id: "Y", state: "unknown" }, { id: "X", state: "alert" }];
  assert.deepEqual(orderSites(items).map((i) => i.id), ["X", "Z", "C", "Y", "A", "B"]);
  const many = Array.from({ length: 20 }, (_, i) => ({ id: "S" + String(i).padStart(2, "0"), state: "ok" }));
  assert.equal(orderSites(many).length, 20);
  assert.deepEqual(orderSites(null), []);
});
