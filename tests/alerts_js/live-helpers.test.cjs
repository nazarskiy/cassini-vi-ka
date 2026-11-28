const test = require("node:test");
const assert = require("node:assert/strict");
const H = require("../../src/alertsapp/static/board-helpers.js");

const B = { west: -9.6, south: 38.2, east: -8.6, north: 39.2 };

test("liveAircraftQuery builds url and rejects bad bounds", () => {
  assert.equal(H.liveAircraftQuery(B, 120), "/api/live/aircraft?bbox=-9.60000,38.20000,-8.60000,39.20000&max_age_s=120");
  assert.equal(H.liveAircraftQuery(null, 120), null);
  assert.equal(H.liveAircraftQuery({ west: 1, south: 1, east: 1, north: 2 }, 120), null);
  assert.equal(H.liveAircraftQuery({ west: NaN, south: 1, east: 2, north: 2 }, 120), null);
});

test("liveVesselQuery uses max_age 600", () => {
  assert.match(H.liveVesselQuery(B, H.LIVE_VESSEL_MAX_AGE_S), /^\/api\/live\/vessels\?bbox=.*&max_age_s=600$/);
  assert.match(H.liveVesselQuery(B), /max_age_s=600$/);
});

test("liveShipZoomOk boundary at 8; liveUseCircles; livePortugalView", () => {
  assert.equal(H.liveShipZoomOk(7), false);
  assert.equal(H.liveShipZoomOk(8), true);
  assert.equal(H.liveShipZoomOk(null), false);
  assert.equal(H.liveUseCircles(600), false);
  assert.equal(H.liveUseCircles(601), true);
  assert.deepEqual(H.livePortugalView(), { center: [38.72, -9.14], zoom: 9 });
});

test("aircraftKey / vesselKey normalise and reject malformed", () => {
  assert.equal(H.aircraftKey({ icao24: "4951A3" }), "4951a3");
  assert.equal(H.aircraftKey({ icao24: "~00A1B2" }), "~00a1b2");
  assert.equal(H.aircraftKey({ icao24: "" }), null);
  assert.equal(H.aircraftKey({ icao24: "xyz123" }), null);
  assert.equal(H.aircraftKey(null), null);
  assert.equal(H.vesselKey({ mmsi: "273312345" }), "273312345");
  assert.equal(H.vesselKey({ mmsi: "12345" }), null);
  assert.equal(H.vesselKey({}), null);
});

test("mergeLive drops bad points and duplicate keys", () => {
  const items = [
    { icao24: "aaaaaa", point: [1, 2], n: 1 },
    { icao24: "bbbbbb", point: [181, 2] },
    { icao24: "cccccc", point: ["1", "2"] },
    { point: [1, 2] },
    null,
    { icao24: "aaaaaa", point: [3, 4], n: 2 },
    { icao24: "dddddd", point: [1, 91] },
  ];
  const out = H.mergeLive(items, H.aircraftKey);
  assert.equal(out.length, 1);
  assert.equal(out[0].n, 2);
  assert.deepEqual(H.mergeLive("nope", H.aircraftKey), []);
});

test("diffLive add update remove", () => {
  const items = [{ icao24: "aaaaaa" }, { icao24: "bbbbbb" }];
  const d = H.diffLive(["aaaaaa", "cccccc"], items, H.aircraftKey);
  assert.deepEqual(d.add.map(H.aircraftKey), ["bbbbbb"]);
  assert.deepEqual(d.update.map(H.aircraftKey), ["aaaaaa"]);
  assert.deepEqual(d.remove, ["cccccc"]);
});

test("aircraftClass priorities", () => {
  assert.equal(H.aircraftClass({ watchlisted: true, alt_ft: 100 }), "live-watch");
  assert.equal(H.aircraftClass({ on_ground: true, alt_ft: null }), "live-ground");
  assert.equal(H.aircraftClass({ alt_ft: 7999 }), "live-low");
  assert.equal(H.aircraftClass({ alt_ft: 8000 }), "live-neutral");
  assert.equal(H.aircraftClass({ alt_ft: null }), "live-neutral");
});

test("shipClass watchlisted red else neutral", () => {
  assert.equal(H.shipClass({ watchlisted: true }), "live-watch");
  assert.equal(H.shipClass({ watchlisted: false }), "live-neutral");
  assert.equal(H.shipClass({}), "live-neutral");
});

test("aircraftRotation normalises", () => {
  assert.equal(H.aircraftRotation({ track_deg: -10 }), 350);
  assert.equal(H.aircraftRotation({ track_deg: 361 }), 1);
  assert.equal(H.aircraftRotation({ track_deg: 214 }), 214);
  assert.equal(H.aircraftRotation({ track_deg: null }), null);
  assert.equal(H.aircraftRotation({ track_deg: NaN }), null);
  assert.equal(H.aircraftRotation({ track_deg: "90" }), null);
});

test("shipRotation prefers heading then cog", () => {
  assert.equal(H.shipRotation({ heading: 90, cog_deg: 10 }), 90);
  assert.equal(H.shipRotation({ heading: null, cog_deg: 78 }), 78);
  assert.equal(H.shipRotation({ heading: 511, cog_deg: 78 }), 78);
  assert.equal(H.shipRotation({ heading: null, cog_deg: 360 }), null);
  assert.equal(H.shipRotation({ heading: null, cog_deg: null }), null);
});

test("formatAlt and formatSpeed", () => {
  assert.equal(H.formatAlt(null, true), "on ground");
  assert.equal(H.formatAlt(3200, false), "3,200 ft");
  assert.equal(H.formatAlt(35000, false), "FL350");
  assert.equal(H.formatAlt(18000, false), "FL180");
  assert.equal(H.formatAlt(null, false), "-");
  assert.equal(H.formatSpeed(240, "kt"), "240 kt");
  assert.equal(H.formatSpeed(12.44, "kn"), "12.4 kn");
  assert.equal(H.formatSpeed(null, "kn"), "-");
});

test("navStatusLabel and humanize", () => {
  assert.equal(H.navStatusLabel("under_way_engine"), "Under way engine");
  assert.equal(H.navStatusLabel("towing_astern"), "Towing astern");
  assert.equal(H.navStatusLabel("at_anchor"), "At anchor");
  assert.equal(H.navStatusLabel("moored"), "Moored");
  assert.equal(H.navStatusLabel(0), "Under way engine");
  assert.equal(H.navStatusLabel(1), "At anchor");
  assert.equal(H.navStatusLabel(5), "Moored");
  assert.equal(H.navStatusLabel(15), "Undefined");
  assert.equal(H.navStatusLabel(99), "-");
  assert.equal(H.navStatusLabel(null), "-");
  assert.equal(H.humanize("tanker"), "Tanker");
  assert.equal(H.humanize(""), "");
  assert.equal(H.humanize(5), "");
});

test("riskLabel and ageLabel", () => {
  assert.equal(H.riskLabel("sanction"), "Sanctioned");
  assert.equal(H.riskLabel("shadow_fleet"), "Shadow fleet");
  assert.equal(H.riskLabel(null), "");
  const now = Date.parse("2026-11-28T15:20:00Z");
  assert.equal(H.ageLabel("2026-11-28T15:19:48Z", now), "12 s ago");
  assert.equal(H.ageLabel("2026-11-28T15:17:00Z", now), "3 min ago");
  assert.equal(H.ageLabel("garbage", now), "");
  assert.equal(H.ageLabel(null, now), "");
});

test("aircraftPopupModel callsign fallback chain and null rows omitted", () => {
  const now = Date.parse("2026-11-28T15:20:00Z");
  const full = H.aircraftPopupModel({ icao24: "4951a3", callsign: "TAP1234", registration: "CS-TNP", type_code: "A320",
    alt_ft: 3200, gs_kt: 180, track_deg: 214, vrate_fpm: -700, squawk: "1000", airfield: "LPPT",
    seen_at: "2026-11-28T15:19:58Z", source: "adsb.fi", watchlisted: false }, now);
  assert.equal(full.title, "TAP1234");
  assert.equal(full.subtitle, "CS-TNP · A320");
  const map = Object.fromEntries(full.rows);
  assert.equal(map.Altitude, "3,200 ft");
  assert.equal(map.Speed, "180 kt");
  assert.equal(map["Vertical rate"], "-700 fpm");
  assert.equal(map.Track, "214°");
  assert.equal(map.Seen, "2 s ago");
  assert.equal(full.source, "adsb.fi");
  assert.equal(H.aircraftPopupModel({ icao24: "4951a3", registration: "CS-X" }).title, "CS-X");
  const bare = H.aircraftPopupModel({ icao24: "4951a3", alt_ft: null, on_ground: false });
  assert.equal(bare.title, "4951a3");
  assert.equal(bare.source, null);
  assert.deepEqual(bare.rows.map((r) => r[0]), ["icao24"]);
  const xss = H.aircraftPopupModel({ icao24: "4951a3", callsign: "<img src=x onerror=alert(1)>" });
  assert.equal(xss.title, "<img src=x onerror=alert(1)>");
  assert.equal(H.aircraftPopupModel({ icao24: "4951a3", vrate_fpm: 1200 }).rows.find((r) => r[0] === "Vertical rate")[1], "+1,200 fpm");
});

test("vesselPopupModel name fallback and risk pill", () => {
  const m = H.vesselPopupModel({ mmsi: "273312345", name: "GELIOS", sog_kn: 11.2, cog_deg: 78, heading: null,
    nav_status: "under_way_engine", ship_type: "tanker", destination: "PRIMORSK", watchlisted: true, risk: "shadow_fleet", source: "digitraffic" });
  assert.equal(m.title, "GELIOS");
  assert.equal(m.subtitle, "Tanker");
  assert.equal(m.risk, "Shadow fleet");
  const map = Object.fromEntries(m.rows);
  assert.equal(map.Status, "Under way engine");
  assert.equal(map.Speed, "11.2 kn");
  assert.equal(map.Heading, undefined);
  const n = H.vesselPopupModel({ mmsi: "273312345", watchlisted: false, risk: null });
  assert.equal(n.title, "MMSI 273312345");
  assert.equal(n.risk, "");
  assert.equal(n.source, null);
});

test("liveStatusText", () => {
  const off = { on: false };
  let t = H.liveStatusText({ air: { on: true, count: 19, watch: 1 }, ship: off });
  assert.equal(t.text, "Flights: 19 (1 watchlisted)");
  t = H.liveStatusText({ air: { on: true, count: 0 }, ship: { on: true, count: 312, watch: 2 } });
  assert.equal(t.text, "No live aircraft in view · Ships: 312 (2 watchlisted)");
  t = H.liveStatusText({ air: off, ship: { on: true, count: 0 } });
  assert.equal(t.text, "No live ships in view");
  t = H.liveStatusText({ air: off, ship: { on: true, zoomHint: true } });
  assert.equal(t.text, "Zoom in to see ships (zoom 8+)");
  t = H.liveStatusText({ air: { on: true, count: 2000, truncated: true, clamped: true }, ship: off });
  assert.equal(t.text, "Flights: 2000 · showing first 2000, zoom in for more · centre of view only");
  t = H.liveStatusText({ air: { on: true, error: "boom" }, ship: { on: true, error: "x", count: 5 } });
  assert.equal(t.parts.length, 2);
  assert.ok(t.parts.every((p) => p.error));
  assert.equal(t.parts[0].text, "Flights unavailable (boom)");
  assert.equal(t.parts[1].text, "Ships unavailable (x)");
  assert.equal(H.liveStatusText({ air: off, ship: off }).text, "");
});

test("liveRequestGate", () => {
  assert.equal(H.liveRequestGate({ on: false, latestSeq: 3 }, 3), "drop");
  assert.equal(H.liveRequestGate({ on: true, latestSeq: 4 }, 3), "drop");
  assert.equal(H.liveRequestGate({ on: true, latestSeq: 3 }, 3), "apply");
});

test("liveShouldRun truth table", () => {
  const ok = { on: true, boardVisible: true, docHidden: false, mode: "leaflet" };
  assert.equal(H.liveShouldRun(ok), true);
  assert.equal(H.liveShouldRun({ ...ok, docHidden: true }), false);
  assert.equal(H.liveShouldRun({ ...ok, boardVisible: false }), false);
  assert.equal(H.liveShouldRun({ ...ok, mode: "canvas" }), false);
  assert.equal(H.liveShouldRun({ ...ok, on: false }), false);
});

test("liveInitialOn and liveIsStale", () => {
  assert.equal(H.liveInitialOn(null, "air"), true);
  assert.equal(H.liveInitialOn("junk", "air"), true);
  assert.equal(H.liveInitialOn(null, "ship"), false);
  assert.equal(H.liveInitialOn("0", "air"), false);
  assert.equal(H.liveInitialOn("1", "ship"), true);
  assert.equal(H.liveIsStale(null, 1000), true);
  assert.equal(H.liveIsStale(1000, 60000), false);
  assert.equal(H.liveIsStale(1000, 62000), true);
});
