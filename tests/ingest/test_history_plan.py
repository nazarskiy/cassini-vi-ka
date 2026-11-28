from datetime import UTC, date, datetime
from pathlib import Path

from seclayer.airfields import MONITORED
from seclayer.ingest.history import (
    GroundTruthEvent,
    SlotKey,
    SlotMeta,
    baseline_keys,
    build_plan,
    estimate_bytes,
    event_slots,
    format_plan,
    load_ground_truth,
    select_events,
    write_slot,
)

SEED = Path(__file__).parent.parent / "fixtures" / "history" / "ground_truth_seed.csv"


def ev(event_id, start, end, airfield="EKCH", pad_before=None, pad_after=None):
    return GroundTruthEvent(event_id, airfield, start, end, "drone", "medium", pad_before, pad_after)


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def make_meta(key, radius=100.0, airfields=None):
    af = airfields if airfields is not None else {a: 0 for a in MONITORED}
    return SlotMeta(
        day=key.day, slot=key.slot, covered_start=key.start, covered_end=key.end,
        repo="adsblol/globe_history_2025", release_tag="t", asset_name="t.tar.aa", radius_km=radius,
        airfields=af, raw_bytes=1, raw_sha256="x", records_total=1, positions_total=1, decoded_at=utc(2026, 11, 28),
    )


def test_slot_and_event_slots():
    k = SlotKey(date(2025, 9, 22), 38)
    assert k.start == utc(2025, 9, 22, 19, 0) and k.end == utc(2025, 9, 22, 19, 30)
    assert SlotKey.from_datetime(utc(2025, 9, 22, 18, 59, 59)).slot == 37

    ekch = load_ground_truth(SEED)[0]
    slots = event_slots(ekch, 1, 1)
    assert len(slots) == 12 and slots[0] == SlotKey(date(2025, 9, 22), 35) and slots[-1] == SlotKey(date(2025, 9, 22), 46)
    slots3 = event_slots(ekch, 3, 3)
    assert len(slots3) == 20 and slots3[0].slot == 31 and slots3[-1] == SlotKey(date(2025, 9, 23), 2)

    # window end exactly on a slot boundary excludes the slot starting there
    e = ev("edge", utc(2025, 9, 22, 18, 30), utc(2025, 9, 22, 19, 0))
    assert [s.slot for s in event_slots(e, 0, 0)] == [37]
    # per-event pad columns override the arguments
    e = ev("pad", utc(2025, 9, 22, 18, 30), utc(2025, 9, 22, 19, 0), pad_before=0.5, pad_after=0)
    assert [s.slot for s in event_slots(e, 3, 3)] == [36, 37]


def test_baseline_keys():
    keys = baseline_keys(SlotKey(date(2025, 9, 22), 38), 4)
    assert [k.day for k in keys] == [date(2025, 9, 15), date(2025, 9, 8), date(2025, 9, 1), date(2025, 8, 25)]
    assert {k.slot for k in keys} == {38}
    assert baseline_keys(SlotKey(date(2025, 9, 23), 0), 1) == [SlotKey(date(2025, 9, 16), 0)]


def test_plan_merge_priority_sort_status(tmp_path):
    a = ev("evt-a", utc(2025, 9, 22, 19, 0), utc(2025, 9, 22, 20, 0))
    # b's window overlaps a's slots, and one of b's event slots is a's week-1 baseline (2025-09-15 slot 38)
    b = ev("evt-b", utc(2025, 9, 22, 19, 30), utc(2025, 9, 22, 20, 30), "EDDM")
    c = ev("evt-c", utc(2025, 9, 29, 19, 0), utc(2025, 9, 29, 19, 30), "EDDM")  # baseline1 = 09-22 (a's event slots)
    old = ev("evt-old", utc(2023, 5, 1, 10, 0), utc(2023, 5, 1, 11, 0))
    plan = build_plan([a, b, c, old], data_dir=tmp_path, pad_hours=0, baseline_weeks=2)
    by = {i.key: i for i in plan.items}

    shared = by[SlotKey(date(2025, 9, 22), 39)]  # in both a and b
    assert shared.event_ids == ("evt-a", "evt-b") and shared.priority == 0
    both = by[SlotKey(date(2025, 9, 22), 38)]  # a's event slot and c's baseline
    assert both.roles == {"event", "baseline"} and both.priority == 0 and both.event_ids == ("evt-a", "evt-c")

    order = [(i.priority, i.key.day, i.key.slot) for i in plan.items]
    assert order == sorted(order)
    assert [i.priority for i in plan.items][0] == 0 and {i.priority for i in plan.items} == {0, 1, 2}

    old_items = [i for i in plan.items if i.key.day.year == 2023]
    assert old_items and all(i.status == "out_of_coverage" for i in old_items)
    t = plan.totals()
    assert t.n_out_of_coverage == len(old_items)
    assert t.est_bytes_todo == sum(i.est_bytes for i in plan.items if i.status == "todo")
    assert t.est_bytes_todo == sum(estimate_bytes(i.key.slot) for i in plan.items if i.status == "todo")

    key = SlotKey(date(2025, 9, 22), 39)
    write_slot(tmp_path, key, {}, make_meta(key))
    status = lambda **kw: {i.key: i.status for i in build_plan([a, b, c], data_dir=tmp_path, pad_hours=0, **kw).items}[key]  # noqa: E731
    assert status() == "done"
    assert status(radius_km=80.0) == "todo"
    key2 = SlotKey(date(2025, 9, 22), 38)
    write_slot(tmp_path, key2, {}, make_meta(key2, airfields={"EKCH": 0}))
    assert {i.key: i.status for i in build_plan([a], data_dir=tmp_path, pad_hours=0).items}[key2] == "todo"


def test_seed_plan_totals_and_format(tmp_path):
    events = load_ground_truth(SEED)

    def totals(spec, **kw):
        return build_plan(select_events(events, spec), data_dir=tmp_path, label=spec, **kw).totals()

    core = totals("core")
    assert (core.n_slots, core.n_dates, core.est_bytes_todo) == (123, 12, 2_340_000_000)
    allt = totals("all")
    assert (allt.n_slots, allt.n_dates, allt.est_bytes_todo) == (363, 33, 6_546_000_000)
    old = totals("all", pad_hours=3, baseline_weeks=4)
    assert (old.n_slots, old.n_dates) == (825, 50)
    one = totals("ekch-2025-09-22")
    assert (one.n_slots, one.n_dates, one.est_bytes_todo) == (36, 3, 747_000_000)
    assert estimate_bytes(3) == 13e6 and estimate_bytes(38) == 22e6 and estimate_bytes(47) == 17e6

    sel = build_plan(select_events(events, "ekch-2025-09-22"), data_dir=tmp_path, label="ekch-2025-09-22")
    core_p = build_plan(select_events(events, "core"), data_dir=tmp_path, label="core")
    all_p = build_plan(events, data_dir=tmp_path, label="all")
    out = format_plan(sel, core=core_p, all_=all_p).splitlines()
    assert out[0].startswith("Plan: 1 event (ekch-2025-09-22), pad +/-1.0 h, baseline 2 weeks, radius 100 km, decode EKCH ENGM")
    assert any(l.startswith("event") and "2025-09-22" in l and "35-46" in l and "17:30-23:30" in l and "~249" in l for l in out)
    assert any(l.startswith("baseline1") and "2025-09-15" in l for l in out)
    assert any(l.startswith("baseline2") and "2025-09-08" in l for l in out)
    assert out[-3:] == [
        "TOTAL ekch-2025-09-22: 36 slots on 3 dates; 36 todo, 0 done; ~747 MB (estimate)",
        "TOTAL core: 123 slots on 12 dates; 123 todo, 0 done; ~2340 MB (estimate)",
        "TOTAL all: 363 slots on 33 dates; 363 todo, 0 done; ~6546 MB (estimate)",
    ]
