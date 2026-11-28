from datetime import UTC, datetime, timedelta

import h3
import polars as pl
import pytest

from disruption_synth import hourly_frame, hourly_row
from seclayer.airfields import Airfield
from seclayer.detectors.airport_disruption import (
    build_event,
    link_related,
    other_monitored,
    run_window,
)
from seclayer.detectors.disruption import detect_disruptions
from seclayer.evidence import EvidenceStore
from seclayer.evidence.copernicus import ChipConfig, fetch_chips
from seclayer.airfields import MONITORED
from seclayer.sites import lookup_airfield
from seclayer.store import EventStore

NOW = datetime(2026, 11, 28, 12, 30, tzinfo=UTC)


def _states(af: Airfield) -> pl.DataFrame:
    t = NOW - timedelta(minutes=30)
    return pl.DataFrame({
        "icao24": ["abc123"] * 3,
        "t": pl.Series([t + timedelta(seconds=10 * i) for i in range(3)], dtype=pl.Datetime("ms", "UTC")),
        "lat": [af.lat + 0.05] * 3, "lon": [af.lon] * 3,
        "alt_baro_ft": [3000] * 3, "gs_kt": [150.0] * 3, "on_ground": [False] * 3,
        "callsign": ["TST1"] * 3, "source": ["test"] * 3,
    })


def test_run_window_catalog_airfield_without_baseline_is_skipped(tmp_path):
    efhk = lookup_airfield("EFHK")
    store = EventStore(tmp_path / "events")
    report = run_window(_states(efhk), NOW, store=store, data_dir=tmp_path, airfields=["EFHK"], persist=True)
    assert report.skipped == {"EFHK": "no_baseline"}
    assert report.events == []
    assert (tmp_path / "features" / "hourly" / "airfield=EFHK.parquet").exists()


def test_run_window_custom_airfield_via_airfield_objects(tmp_path):
    xxxx = Airfield("XXXX", "Custom", 60.0, 25.0, 0, h3.latlng_to_cell(60.0, 25.0, 7))
    store = EventStore(tmp_path / "events")
    report = run_window(_states(xxxx), NOW, store=store, data_dir=tmp_path, airfields=["XXXX"],
                        airfield_objects={"XXXX": xxxx}, persist=False)
    assert report.skipped == {"XXXX": "no_baseline"}
    with pytest.raises(KeyError):
        run_window(_states(xxxx), NOW, store=store, data_dir=tmp_path, airfields=["XXXX"], persist=False)


def test_run_window_empty_airfields_means_none(tmp_path):
    store = EventStore(tmp_path / "events")
    report = run_window(pl.DataFrame(), NOW, store=store, data_dir=tmp_path, airfields=[], persist=False)
    assert report.airfields == [] and report.events == [] and report.skipped == {}
    report = run_window(_states(MONITORED["EKCH"]), NOW, store=store, data_dir=tmp_path, airfields=None, persist=False)
    assert report.airfields == list(MONITORED)


def test_other_monitored_uses_given_set():
    ekch, efhk = MONITORED["EKCH"], lookup_airfield("EFHK")
    assert {a.icao for a in other_monitored(ekch)} == set(MONITORED) - {"EKCH"}
    assert [a.icao for a in other_monitored(ekch, {"EKCH": ekch, "EFHK": efhk})] == ["EFHK"]


def _candidate(icao: str):
    t = datetime(2026, 11, 22, 19, tzinfo=UTC)
    target = hourly_frame([hourly_row(icao, t, movements=0)])
    history = hourly_frame([hourly_row(icao, t - timedelta(days=7 * w), movements=30) for w in (1, 2)])
    return detect_disruptions(target, history)[0]


def test_build_event_and_link_related_resolve_catalog_airfield():
    efhk, eetn = _candidate("EFHK"), _candidate("EETN")
    event = build_event(efhk, run_id="t", detected_at=NOW)
    assert event.location.h3 == lookup_airfield("EFHK").h3
    other = build_event(eetn, run_id="t", detected_at=NOW)
    linked = link_related([event, other])
    assert len(linked) == 2
    assert all(isinstance(e.related, list) for e in linked)


def test_fetch_chips_resolves_catalog_airfield(tmp_path):
    class NoScene:
        config = ChipConfig()

        def search_scenes(self, *a, **k):
            return []

    store = EvidenceStore(tmp_path / "evidence")
    when = datetime(2026, 11, 20, 12, tzinfo=UTC)
    assert fetch_chips(store, when=when, airfield="EFHK", client=NoScene()) == []
    with pytest.raises(ValueError, match="unknown airfield"):
        fetch_chips(store, when=when, airfield="ZZZZ", client=NoScene())
