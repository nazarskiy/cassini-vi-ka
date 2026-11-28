"""Historical ADS-B ingest (adsb.lol heatmap slots) -> state-vector Parquet. T02a is the offline half."""

from .config import HistorySettings
from .groundtruth import (
    DEFAULT_GROUND_TRUTH,
    PRESET_CORE,
    GroundTruthError,
    GroundTruthEvent,
    load_ground_truth,
    select_events,
)
from .heatmap import DecodeStats, HeatmapFormatError, decode_heatmap, haversine_km, slot_start
from .plan import (
    Plan,
    PlanItem,
    PlanTotals,
    SlotKey,
    baseline_keys,
    build_adhoc_plan,
    build_plan,
    estimate_bytes,
    event_slots,
    format_plan,
    parse_slot_spec,
    repo_for,
)
from .store import (
    SlotMeta,
    data_intervals,
    is_slot_done,
    missing_slots,
    read_meta,
    scan_history,
    write_slot,
)

__all__ = [
    "DEFAULT_GROUND_TRUTH", "PRESET_CORE", "DecodeStats", "GroundTruthError", "GroundTruthEvent",
    "HeatmapFormatError", "HistorySettings", "Plan", "PlanItem", "PlanTotals", "SlotKey", "SlotMeta",
    "baseline_keys", "build_adhoc_plan", "build_plan", "data_intervals", "decode_heatmap", "estimate_bytes",
    "event_slots", "format_plan", "haversine_km", "is_slot_done", "load_ground_truth", "missing_slots",
    "parse_slot_spec", "read_meta", "repo_for", "scan_history", "select_events", "slot_start", "write_slot",
]
