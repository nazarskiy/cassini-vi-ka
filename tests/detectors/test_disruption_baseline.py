from datetime import UTC, datetime

import polars as pl

from disruption_synth import baseline_pair
from seclayer.detectors.baselines import (
    BASELINE_SCHEMA, BaselineConfig, BaselineSeriesStore, HourlyFeatureStore,
    build_baseline_series, poisson_cdf, poisson_sf, read_baseline_series,
)


def test_poisson_tails_are_stable_and_direct():
    assert poisson_cdf(0, 3.0) > 0
    assert poisson_cdf(0, 3.0) < 0.1
    assert poisson_sf(100, 1.0) < 1e-100
    assert poisson_sf(1, 0.0) == 0.0


def test_build_baseline_emits_schema_and_controlled_baseline():
    target, history = baseline_pair()
    series = build_baseline_series(target, history, computed_at=datetime(2025, 9, 22, 20, tzinfo=UTC))
    assert series.schema == BASELINE_SCHEMA
    movement = series.filter(pl.col("metric") == "movements_per_hour").row(0, named=True)
    assert movement["eligible"] is True
    assert movement["control_basis"] == "enroute"
    assert movement["expected"] == 30.0
    assert movement["n_baseline"] == 2
    assert movement["window_days"] == 14


def test_incomplete_target_is_diagnostic_not_a_zero_observation():
    target, history = baseline_pair()
    target = target.with_columns(pl.lit(False).alias("complete"))
    series = build_baseline_series(target, history)
    assert series["eligible"].to_list() == [False] * 4
    assert series["reason"].to_list() == ["incomplete"] * 4
    assert series["observed"].null_count() == 4


def test_parquet_stores_upsert_and_reader_filters_ineligible(tmp_path):
    target, history = baseline_pair()
    ts = datetime(2025, 9, 22, 19, tzinfo=UTC)
    hourly_store = HourlyFeatureStore.from_data_dir(tmp_path)
    assert hourly_store.upsert(target, source="live") == 1
    assert hourly_store.read("EKCH", ts, ts.replace(hour=20)).height == 1
    series = build_baseline_series(target, history)
    store = BaselineSeriesStore.from_data_dir(tmp_path)
    assert store.upsert(series) == 4
    assert store.read("EKCH", "movements_per_hour", ts, ts.replace(hour=20)).height == 1
    assert read_baseline_series("EKCH", "movements_per_hour", ts, ts.replace(hour=20), data_dir=tmp_path).height == 1
    assert read_baseline_series("BAD", "movements_per_hour", ts, ts.replace(hour=20), data_dir=tmp_path).is_empty()


def test_even_sample_median_and_source_provenance_are_preserved():
    target, history = baseline_pair()
    history = history.with_columns(
        pl.when(pl.col("hour").dt.day() == 15).then(pl.lit(20)).otherwise(pl.lit(40)).alias("movements"),
        pl.when(pl.col("hour").dt.day() == 15).then(pl.lit("live")).otherwise(pl.lit("history")).alias("source"),
    )
    series = build_baseline_series(target, history)
    movement = series.filter(pl.col("metric") == "movements_per_hour").row(0, named=True)
    assert movement["expected"] == 30.0
    assert {item["source"] for item in movement["baseline_samples"]} == {"live", "history"}


def test_partial_evaluation_is_limited_to_last_target_hour():
    from datetime import timedelta

    from disruption_synth import hourly_frame, hourly_row

    first = datetime(2025, 9, 22, 19, tzinfo=UTC)
    targets = hourly_frame([
        hourly_row("EKCH", first, complete=False, covered_frac=0.75),
        hourly_row("EKCH", first + timedelta(hours=1), complete=False, covered_frac=0.75),
    ])
    history = hourly_frame([
        hourly_row("EKCH", hour - timedelta(days=7 * week), movements=30)
        for hour in (first, first + timedelta(hours=1)) for week in (1, 2)
    ])
    series = build_baseline_series(targets, history, allow_partial_tail=True)
    movement = series.filter(pl.col("metric") == "movements_per_hour").sort("t")
    assert movement["eligible"].to_list() == [False, True]
    assert movement["observed"].to_list() == [None, 30.0]


def test_empty_history_is_no_baseline_for_complete_target():
    from disruption_synth import hourly_frame

    target, _ = baseline_pair()
    series = build_baseline_series(target, hourly_frame([]))
    assert series["eligible"].to_list() == [False] * 4
    assert series["reason"].to_list() == ["no_baseline"] * 4


def test_dst_mismatch_uses_valid_samples_local_offsets():
    from datetime import timedelta

    from disruption_synth import hourly_frame, hourly_row

    target_time = datetime(2025, 11, 4, 19, tzinfo=UTC)
    target = hourly_frame([hourly_row("EBBR", target_time)])
    history = hourly_frame([
        hourly_row("EBBR", target_time - timedelta(days=7 * week))
        for week in (1, 2)
    ])
    series = build_baseline_series(target, history)
    assert series["dst_mismatch"].to_list() == [True] * 4
