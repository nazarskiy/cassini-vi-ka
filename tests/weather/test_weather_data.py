"""T39 weather data tests (offline: injected transports, no network)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from seclayer.hazards.http import HttpClient
from seclayer.weather.fetch import run_backfill, run_fetch
from seclayer.weather.metar import parse_metar
from seclayer.weather.model import assess
from seclayer.weather.openmeteo import parse_archive, parse_current
from seclayer.weather.store import WeatherStore, read_records, write_records
from seclayer.weather.testing import FIXED_NOW, make_weather, write_weather_parquet

NOW = datetime(2026, 11, 29, 11, 2, 10, tzinfo=UTC)
EKCH = (12.656, 55.618)

EKCH_METAR = {
    "icaoId": "EKCH", "obsTime": int(datetime(2026, 11, 29, 10, 50, tzinfo=UTC).timestamp()), "temp": 1,
    "wdir": 150, "wspd": 19, "wgst": None, "visib": "6+", "wxString": None, "fltCat": "MVFR",
    "clouds": [{"cover": "BKN", "base": 1400}],
    "rawOb": "METAR EKCH 291050Z 15019KT 9999 BKN014 01/M03 Q1028 BECMG SCT013",
}


@pytest.mark.parametrize("kwargs,tier", [
    ({"visibility_m": 1400}, "severe"), ({"ceiling_ft": 400}, "severe"), ({"wind_kt": 30}, "severe"),
    ({"gust_kt": 40}, "severe"), ({"wx": "TSRA"}, "severe"), ({"wx": "-FZRA"}, "severe"),
    ({"weather_code": 95}, "severe"),
    ({"visibility_m": 4000}, "marginal"), ({"ceiling_ft": 1400}, "marginal"), ({"wind_kt": 20}, "marginal"),
    ({"gust_kt": 30}, "marginal"), ({"wx": "SN"}, "marginal"), ({"weather_code": 45}, "marginal"),
    ({"visibility_m": 10000, "ceiling_ft": 3000, "wind_kt": 8, "gust_kt": 12, "wx": "BR"}, "benign"),
    ({}, "benign"),
])
def test_assess_tiers(kwargs, tier):
    assert assess(**kwargs)[0] == tier


def test_assess_reasons_only_of_final_tier():
    tier, reasons = assess(visibility_m=4000, wind_kt=31, ceiling_ft=None)
    assert tier == "severe" and reasons == ["wind 31 kt"]
    assert assess(visibility_m=4000, ceiling_ft=1400) == ("marginal", ["visibility 4000 m", "ceiling 1400 ft"])
    assert assess(visibility_m=9000) == ("benign", [])


def test_parse_metar_ekch():
    rec = parse_metar(EKCH_METAR, "EKCH", EKCH, NOW)
    assert rec.id == "metar-EKCH-20261129T1050Z" and rec.kind == "observation" and rec.site_kind == "airfield"
    assert (rec.temp_c, rec.wind_dir_deg, rec.wind_kt, rec.gust_kt) == (1, 150, 19, None)
    assert (rec.visibility_m, rec.ceiling_ft, rec.cloud_cover_pct) == (10000, 1400, 75)
    assert (rec.flight_category, rec.assessment, rec.assessment_reasons) == ("MVFR", "marginal", ["ceiling 1400 ft"])
    assert rec.source.name == "NOAA AWC METAR" and rec.raw.startswith("METAR EKCH")
    assert rec.model_dump(mode="json")["observed_at"] == "2026-11-29T10:50:00Z"
    vrb = parse_metar({**EKCH_METAR, "wdir": "VRB", "visib": 3}, "EKCH", EKCH, NOW)
    assert vrb.wind_dir_deg is None and vrb.visibility_m == 4828
    two = parse_metar({**EKCH_METAR, "clouds": [{"cover": "FEW", "base": 1000}, {"cover": "OVC", "base": 3000}]},
                      "EKCH", EKCH, NOW)
    assert two.ceiling_ft == 3000
    assert parse_metar({"icaoId": "EKCH"}, "EKCH", EKCH, NOW) is None


def test_open_meteo_current_and_archive():
    cur = {"current": {"time": "2026-11-29T11:15", "temperature_2m": 1.1, "wind_speed_10m": 12.4,
                       "wind_gusts_10m": 21.0, "wind_direction_10m": 140, "visibility": 42020.0,
                       "cloud_cover": 100, "precipitation": 0.0, "weather_code": 3}}
    rec = parse_current(cur, "FIHEL", "port", (24.95, 60.16), NOW)
    assert rec.id == "om-FIHEL-20261129T1115Z" and rec.site_kind == "port" and rec.wind_kt == 12.4
    assert rec.visibility_m == 42020 and rec.assessment == "benign" and rec.assessment_reasons == []
    assert parse_current({"error": True, "reason": "x"}, "FIHEL", "port", (0, 0), NOW) is None

    arch = {"hourly": {"time": ["2025-09-22T18:00", "2025-09-22T19:00", "2025-09-22T20:00"],
                       "temperature_2m": [10, None, 9], "wind_speed_10m": [5, None, 6],
                       "wind_direction_10m": [200, None, 210], "wind_gusts_10m": [9, None, 11],
                       "cloud_cover": [20, None, 30], "precipitation": [0, None, 0], "weather_code": [1, None, 2]}}
    recs = parse_archive(arch, "EKCH", "airfield", EKCH, NOW)
    assert [r.id for r in recs] == ["era5-EKCH-20250922T1800Z", "era5-EKCH-20250922T2000Z"]
    assert all(r.kind == "reanalysis" and r.visibility_m is None and r.ceiling_ft is None for r in recs)


def test_weather_store(tmp_path):
    path = tmp_path / "weather.parquet"
    write_weather_parquet(path, [
        make_weather(observed_at=FIXED_NOW - timedelta(hours=2)),
        make_weather(observed_at=FIXED_NOW - timedelta(hours=1), wind_kt=12.0),
        make_weather(kind="reanalysis", observed_at=FIXED_NOW, source={"name": "Open-Meteo ERA5"}),
        make_weather(site="EKRK", point=(12.12, 55.58), observed_at=FIXED_NOW - timedelta(hours=1)),
    ])
    store = WeatherStore(path, now=lambda: FIXED_NOW)
    assert [(r.site, r.wind_kt) for r in store.latest()] == [("EKCH", 12.0), ("EKRK", 9.0)]
    assert store.latest("ekch")[0].kind == "observation"
    assert store.at("EKCH", FIXED_NOW - timedelta(minutes=50)).observed_at == FIXED_NOW - timedelta(hours=1)
    assert store.at("EKCH", FIXED_NOW + timedelta(hours=4)) is None
    assert store.at("EKCH", FIXED_NOW).kind == "reanalysis"  # exact match, any kind
    assert store.nearest_site((12.656, 55.618 + 24 / 111.19))[0] == "EKCH"  # ~24 km
    assert store.nearest_site((12.656, 55.618 + 30 / 111.19), 25) is None  # ~30 km: outside
    write_weather_parquet(path, [make_weather(site="ESSA", point=(17.9, 59.65))])
    store.reload_if_changed()
    assert store.sites() == ["EKCH", "EKRK", "ESSA"]
    path.write_bytes(b"not parquet")
    store.reload_if_changed()
    assert len(store) == 0 and store.latest() == []


def _transport(calls, *, metar=None, om_fail=False, metar_status=200):
    def t(url, params, timeout):
        calls.append((url, dict(params)))
        if "aviationweather" in url:
            return metar_status, json.dumps(metar if metar is not None else []).encode()
        if "archive-api" in url:
            hours = [f"2025-09-22T{h:02d}:00" for h in range(24)]
            z = [1.0] * 24
            return 200, json.dumps({"hourly": {"time": hours, "temperature_2m": z, "wind_speed_10m": z,
                                               "wind_direction_10m": z, "wind_gusts_10m": z, "cloud_cover": z,
                                               "precipitation": z, "weather_code": z}}).encode()
        if om_fail:
            return 500, b""
        n = len(params["latitude"].split(","))
        one = {"current": {"time": "2026-11-29T11:15", "wind_speed_10m": 5.0, "visibility": 20000.0,
                           "weather_code": 1}}
        return 200, json.dumps(one if n == 1 else [one] * n).encode()
    return t


def _http(transport):
    return HttpClient(transport=transport, sleep=lambda s: None)


def _sites():
    af = [SimpleNamespace(icao="EKCH", lat=55.618, lon=12.656), SimpleNamespace(icao="EKRK", lat=55.58, lon=12.12)]
    ports = [SimpleNamespace(locode="FIHEL", lat=60.16, lon=24.95)]
    return lambda: (af, ports)


def test_run_fetch_fallback_failure_dedupe_prune(tmp_path):
    calls: list = []
    http = _http(_transport(calls, metar=[EKCH_METAR]))
    res = run_fetch(tmp_path, _sites(), http=http, now=lambda: NOW)
    assert res.sources["metar"].status == "ok" and len(res.sources["metar"].records) == 1
    om = res.sources["openmeteo"].records  # EKRK has no METAR: falls back, plus port FIHEL
    assert {r.site for r in om} == {"EKRK", "FIHEL"}
    om_call = [c for c in calls if "api.open-meteo" in c[0]]
    assert len(om_call) == 1 and om_call[0][1]["latitude"].count(",") == 1
    meta = json.loads((tmp_path / "weather_meta.json").read_text())
    assert meta["sources"]["metar"]["status"] == "ok" and meta["records_total"] == 3

    n = len(read_records(tmp_path / "weather.parquet"))
    run_fetch(tmp_path, _sites(), http=http, now=lambda: NOW)
    assert len(read_records(tmp_path / "weather.parquet")) == n  # deduped

    # METAR failing (500) still writes ports and marks metar failed; last_ok_at is carried over
    bad = _http(_transport([], metar_status=500))
    res2 = run_fetch(tmp_path, _sites(), http=bad, now=lambda: NOW + timedelta(minutes=10))
    assert res2.sources["metar"].status == "failed" and res2.sources["openmeteo"].status == "ok"
    meta2 = json.loads((tmp_path / "weather_meta.json").read_text())
    assert meta2["sources"]["metar"]["status"] == "failed"
    assert meta2["sources"]["metar"]["last_ok_at"] == meta["sources"]["metar"]["last_ok_at"]

    # 14-day pruning drops old observations but keeps reanalysis rows
    path = tmp_path / "weather.parquet"
    old = NOW - timedelta(days=20)
    write_records(path, [make_weather(observed_at=old, site="ESSA", point=(17.9, 59.65)),
                         make_weather(observed_at=old, kind="reanalysis", source={"name": "Open-Meteo ERA5"})],
                  now=lambda: NOW)
    kinds = {(r.site, r.kind) for r in read_records(path)}
    assert ("EKCH", "reanalysis") in kinds and ("ESSA", "observation") not in kinds


def _event(start):
    return SimpleNamespace(subject=SimpleNamespace(airfield="EKCH", port=None),
                           time=SimpleNamespace(start=start, end=start))


def test_run_backfill_window_filter_and_rerun(tmp_path):
    ev_a, ev_b = _event(datetime(2025, 9, 22, 19, tzinfo=UTC)), _event(datetime(2025, 9, 22, 8, tzinfo=UTC))
    events = SimpleNamespace(query=lambda flt, limit, cursor: SimpleNamespace(items=[ev_a, ev_b], next_cursor=None))
    calls: list = []
    http = _http(_transport(calls))
    res = run_backfill(tmp_path, _sites(), http=http, now=lambda: NOW, events=events)
    assert len([c for c in calls if "archive-api" in c[0]]) == 1
    hours = sorted(r.observed_at.hour for r in read_records(tmp_path / "weather.parquet"))
    assert hours == [5, 6, 7, 8, 9, 10, 11, 16, 17, 18, 19, 20, 21, 22]  # 08Z and 19Z events, +-3 h
    assert res.sources["era5"].status == "ok"
    run_backfill(tmp_path, _sites(), http=http, now=lambda: NOW, events=events)
    assert len(read_records(tmp_path / "weather.parquet")) == 14
