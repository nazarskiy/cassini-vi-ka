const test = require("node:test");
const assert = require("node:assert/strict");
const H = require("../../src/alertsapp/static/board-helpers.js");

test("facilityKindMeta known and unknown kinds", () => {
  assert.deepEqual(H.facilityKindMeta("hospital"), { label: "Hospital", plural: "Hospitals", glyph: "H", color: "#c0392b" });
  assert.equal(H.facilityKindMeta("police").glyph, "P");
  assert.equal(H.facilityKindMeta("fire_station").label, "Fire station");
  assert.equal(H.facilityKindMeta("school").label, "school");
  assert.equal(H.facilityKindMeta("school").glyph, "•");
  assert.equal(H.facilityKindMeta(null).label, "Facility");
  assert.equal(H.facilityKindMeta("toString").label, "toString");
});

test("facilityClampBounds", () => {
  const same = H.facilityClampBounds({ west: 12, south: 49, east: 17.2, north: 51.5 });
  assert.equal(same.clamped, false);
  assert.equal(same.west, 12);
  const big = H.facilityClampBounds({ west: 10, south: 40, east: 20, north: 48 });
  assert.equal(big.clamped, true);
  assert.equal(big.east - big.west, 6);
  assert.equal(big.north - big.south, 4);
  assert.equal((big.west + big.east) / 2, 15);
  assert.equal((big.south + big.north) / 2, 44);
  assert.equal(H.facilityClampBounds({ west: NaN, south: 0, east: 1, north: 1 }), null);
  assert.equal(H.facilityClampBounds(null), null);
});

test("facilityRequestGate", () => {
  const s = { lastKey: "a", lastOk: true, latestSeq: 3, on: true };
  assert.equal(H.facilityRequestGate(s, "a", 3), "skip");
  assert.equal(H.facilityRequestGate(s, "b", 3), "fetch");
  assert.equal(H.facilityRequestGate({ ...s, lastOk: false }, "a", 3), "fetch");
  assert.equal(H.facilityRequestGate(s, "a", 2), "drop");
  assert.equal(H.facilityRequestGate({ ...s, on: false }, "a", 3), "drop");
});

test("facilityBboxParam formats, clamps and rejects", () => {
  assert.equal(H.facilityBboxParam({ west: 14.1, south: 50.02, east: 14.5, north: 50.18 }), "14.10000,50.02000,14.50000,50.18000");
  assert.equal(H.facilityBboxParam({ west: NaN, south: 0, east: 1, north: 1 }), null);
  assert.equal(H.facilityBboxParam({ west: 5, south: 0, east: 5, north: 1 }), null);
  assert.equal(H.facilityBboxParam({ west: 1, south: 5, east: 2, north: 4 }), null);
  assert.equal(H.facilityBboxParam({ west: 170, south: 0, east: 190, north: 1 }), "170.00000,0.00000,180.00000,1.00000");
});

test("facilityZoomOk threshold", () => {
  assert.equal(H.facilityZoomOk(8), false);
  assert.equal(H.facilityZoomOk(9), true);
  assert.equal(H.facilityZoomOk(NaN), false);
  assert.equal(H.facilityZoomOk(undefined), false);
});

test("facilityQuery builds url and rejects bad input", () => {
  const b = { west: 14.1, south: 50.02, east: 14.5, north: 50.18 };
  const url = H.facilityQuery(b, ["police", "hospital", "police", "school"], 500);
  assert.equal(url, "/api/facilities?bbox=14.10000,50.02000,14.50000,50.18000&kind=police&kind=hospital&limit=500");
  assert.equal(H.facilityQuery(b, [], 500), null);
  assert.equal(H.facilityQuery(b, ["school"], 500), null);
  assert.equal(H.facilityQuery({ west: 1, south: 1, east: 0, north: 2 }, ["hospital"], 500), null);
  assert.ok(H.facilityQuery(b, H.FACILITY_KINDS, 500).endsWith("limit=500"));
});

test("formatDistance", () => {
  assert.equal(H.formatDistance(0.65), "650 m");
  assert.equal(H.formatDistance(4.23), "4.2 km");
  assert.equal(H.formatDistance(23.4), "23 km");
  assert.equal(H.formatDistance(null), "-");
  assert.equal(H.formatDistance(NaN), "-");
});

test("specialityLabel", () => {
  assert.deepEqual(H.specialityLabel({ specialities: ["trauma", "surgery"], speciality_source: "osm" }), { text: "Trauma, surgery", inferred: false });
  assert.equal(H.specialityLabel({ specialities: ["a"], speciality_source: "inferred_from_name" }).inferred, true);
  assert.equal(H.specialityLabel({ specialities: ["a", "b", "c", "d", "e", "f"] }).text, "A, b, c, d +2");
  assert.deepEqual(H.specialityLabel({ specialities: null }), { text: "", inferred: false });
  assert.deepEqual(H.specialityLabel({ specialities: [] }), { text: "", inferred: false });
  assert.equal(H.specialityLabel({ specialities: ["child_health"] }).text, "Child health");
});

test("formatAddress", () => {
  assert.equal(H.formatAddress({ street: "Street", housenumber: "12", postcode: "160 00", city: "Praha" }), "Street 12, 160 00 Praha");
  assert.equal(H.formatAddress({ city: "Praha" }), "Praha");
  assert.equal(H.formatAddress(null), "");
});

test("telHref and safeUrl", () => {
  assert.equal(H.telHref("+420 266-081 (111)"), "tel:+420266081111");
  assert.equal(H.telHref("12"), null);
  assert.equal(H.telHref(null), null);
  assert.equal(H.safeUrl("javascript:alert(1)"), null);
  assert.equal(H.safeUrl("HTTP://x.cz"), "HTTP://x.cz");
  assert.equal(H.safeUrl("ftp://x"), null);
  assert.equal(H.safeUrl(" https://a.cz/x "), "https://a.cz/x");
});

test("facilityPopupModel omits empty and keeps source", () => {
  const p = H.facilityPopupModel({ id: "1", kind: "police", name: "Policie", subtype: "state", specialities: null, emergency: null, helipad: null, beds: null, phone: null, website: "javascript:x" });
  assert.equal(p.title, "Policie");
  assert.equal(p.kindLabel, "Police");
  assert.equal(p.subtype, "state");
  assert.equal(p.emergency, null);
  assert.equal(p.helipad, false);
  assert.equal(p.phone, null);
  assert.equal(p.website, null);
  assert.equal(p.speciality.text, "");
  assert.equal(p.source, "OpenStreetMap (ODbL)");
  const h = H.facilityPopupModel({ kind: "hospital", name_en: "Hosp", specialities: ["trauma"], speciality_source: "inferred_from_name", emergency: true, helipad: true, beds: 100, website: "https://nem.cz/a", phone: "+420 123 456 789" });
  assert.equal(h.title, "Hosp");
  assert.equal(h.speciality.inferred, true);
  assert.equal(h.website.text, "nem.cz");
  assert.equal(h.phone.href, "tel:+420123456789");
  assert.equal(h.beds, 100);
  assert.equal(H.facilityTitle({ kind: "fire_station" }), "Unnamed fire station");
});

test("mergeFacilityItems dedupes and drops invalid points", () => {
  const out = H.mergeFacilityItems([
    { id: "a", point: [1, 2] }, { id: "a", point: [3, 4] }, { id: "b" }, { id: "c", point: [NaN, 1] }, { id: "d", point: [5, 6] }, null,
  ]);
  assert.deepEqual(out.map((x) => x.id), ["a", "d"]);
  assert.deepEqual(H.mergeFacilityItems("x"), []);
});

test("countByKind", () => {
  assert.deepEqual(H.countByKind([{ kind: "hospital" }, { kind: "hospital" }, { kind: "police" }, { kind: "x" }]), { hospital: 2, police: 1, fire_station: 0 });
});

test("sortResponders emergency first then distance", () => {
  const input = [
    { id: "near", kind: "hospital", emergency: false, distance_km: 1 },
    { id: "none", kind: "hospital", emergency: true },
    { id: "far", kind: "hospital", emergency: true, distance_km: 20 },
    { id: "mid", kind: "hospital", emergency: false, distance_km: 5 },
  ];
  const copy = JSON.stringify(input);
  assert.deepEqual(H.sortResponders(input).map((x) => x.id), ["far", "none", "near", "mid"]);
  assert.equal(JSON.stringify(input), copy);
});

test("respondersEmpty", () => {
  assert.equal(H.respondersEmpty(null), true);
  assert.equal(H.respondersEmpty({}), true);
  assert.equal(H.respondersEmpty({ responders: { hospital: [], police: [], fire_station: [] } }), true);
  assert.equal(H.respondersEmpty({ responders: { hospital: [{ id: 1 }] } }), false);
});

test("helpers never throw on garbage input", () => {
  const names = ["facilityKindMeta", "facilityClampBounds", "facilityBboxParam", "facilityZoomOk", "formatDistance", "specialityLabel",
    "formatAddress", "telHref", "safeUrl", "facilityTitle", "facilityPopupModel", "mergeFacilityItems", "countByKind", "sortResponders", "respondersEmpty"];
  for (const n of names) for (const g of [undefined, null, "str", 42, [], {}, [1, 2], NaN, true]) assert.doesNotThrow(() => H[n](g), n);
  for (const g of [undefined, "s", 3, null]) {
    assert.doesNotThrow(() => H.facilityQuery(g, g, g));
    assert.doesNotThrow(() => H.facilityRequestGate(g, g, g));
  }
});
