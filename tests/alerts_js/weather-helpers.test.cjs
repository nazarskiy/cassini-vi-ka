const test = require("node:test");
const assert = require("node:assert/strict");
const H = require("../../src/alertsapp/static/board-helpers.js");

const NOW = Date.parse("2026-11-29T11:20:00Z");
const W = { assessment: "marginal", flight_category: "MVFR", wind_kt: 19, visibility_m: 10000, observed_at: "2026-11-29T10:50:00Z" };

test("weatherChipModel: fresh marginal", () => {
  const m = H.weatherChipModel(W, NOW);
  assert.equal(m.text, "▲ MVFR · 19 kt · 10 km+");
  assert.equal(m.tone, "marginal");
  assert.match(m.title, /^Marginal weather, observed 10:50Z\. .*not an aviation briefing\.$/);
});

test("weatherChipModel: stale after 3 h, unparsable time", () => {
  const old = H.weatherChipModel(W, Date.parse("2026-11-29T15:00:00Z"));
  assert.equal(old.tone, "stale");
  assert.equal(old.text, "▲ MVFR · 19 kt · 10 km+ (old)");
  assert.equal(H.weatherChipModel({ ...W, observed_at: "nope" }, NOW).tone, "stale");
});

test("weatherChipModel: null, malformed, all-unknown, severe glyph", () => {
  for (const bad of [null, undefined, "x", [], 5]) assert.equal(H.weatherChipModel(bad, NOW), null);
  const bare = H.weatherChipModel({ assessment: "benign", observed_at: W.observed_at }, NOW);
  assert.equal(bare.text, "● benign");
  const sev = H.weatherChipModel({ ...W, assessment: "severe" }, NOW);
  assert.equal(sev.tone, "severe"); assert.ok(sev.text.startsWith("■ "));
});

test("weatherEventModel: benign METAR with verdict", () => {
  const m = H.weatherEventModel({
    site: "EKCH", kind: "observation", observed_at: "2026-11-29T19:00:00Z", wind_dir_deg: 150, wind_kt: 19, gust_kt: 28,
    visibility_m: 4500, ceiling_ft: 1400, flight_category: "MVFR", assessment: "benign", assessment_reasons: [],
    source: { name: "NOAA AWC METAR" } }, Date.parse("2026-11-29T18:50:00Z"));
  assert.equal(m.headline, "METAR EKCH, 19:00Z, 10 min after event start");
  assert.equal(m.detail, "wind 150° 19 kt gusting 28 · visibility 4.5 km · ceiling 1400 ft · MVFR");
  assert.equal(m.verdict, "benign: weather unlikely to explain the disruption");
  assert.equal(m.caveat, null); assert.equal(m.attribution, "NOAA AWC METAR, public domain");
});

test("weatherEventModel: severe with reasons", () => {
  const m = H.weatherEventModel({ site: "EKCH", observed_at: "2026-11-29T18:00:00Z", assessment: "severe",
    assessment_reasons: ["visibility 800 m", "thunderstorm"], source: { name: "Open-Meteo" } }, Date.parse("2026-11-29T19:00:00Z"));
  assert.deepEqual(m.reasons, ["visibility 800 m", "thunderstorm"]);
  assert.match(m.headline, /60 min before event start$/);
  assert.equal(m.verdict, "severe: weather may explain it");
  assert.equal(m.attribution, "Weather data by Open-Meteo.com, CC BY 4.0");
});

test("weatherEventModel: reanalysis adds caveat", () => {
  const m = H.weatherEventModel({ site: "EKCH", kind: "reanalysis", observed_at: "2026-11-29T19:00:00Z", assessment: "benign",
    source: { name: "Open-Meteo ERA5" } }, Date.parse("2026-11-29T19:00:00Z"));
  assert.equal(m.headline, "ERA5 reanalysis EKCH, 19:00Z, 0 min after event start");
  assert.match(m.caveat, /fog cannot be ruled out/);
  assert.equal(m.attribution, "ERA5 via Open-Meteo, Copernicus C3S, CC BY 4.0");
});

test("weatherEventModel: malformed input returns null", () => {
  for (const bad of [null, undefined, "x", [], 5, {}, { assessment: "weird" }]) assert.equal(H.weatherEventModel(bad, NOW), null);
});

test("formatVisibility", () => {
  assert.equal(H.formatVisibility(10000), "10 km+");
  assert.equal(H.formatVisibility(800), "800 m");
  assert.equal(H.formatVisibility(4500), "4.5 km");
  assert.equal(H.formatVisibility(null), null);
});
