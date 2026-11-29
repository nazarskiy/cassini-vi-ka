"""T36b: A2A find_hazards skill and the explain_event hazards section."""

import sys
from pathlib import Path

import pytest
from a2a.helpers.proto_helpers import new_data_part, new_text_part
from a2a.types.a2a_pb2 import TaskState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from hazards_fixture import (  # noqa: E402
    H_BURNT_LPFR, H_FIRE_LPFR, H_FLOOD_EKCH, H_FLOOD_PT, H_INSIDE_EKCH, build_store, empty_store, write_meta,
)
from seclayer.a2a_agent.card import build_agent_card  # noqa: E402
from seclayer.testing import make_event  # noqa: E402
from test_a2a_oneshot import (  # noqa: E402
    EVENT_ID, GOLDEN_EXPLAIN, _msg, artifact_dicts, final_task, golden_event, run_a2a, status_text,
)


@pytest.fixture
def happ(build_a2a_app, settings, tmp_path):
    return build_a2a_app(settings, hazard_store=build_store(tmp_path))


def one(app, text=None, data=None):
    part = new_data_part(data) if data is not None else new_text_part(text)
    [resp] = run_a2a(app, _msg(part))
    return final_task(resp)


def test_card_lists_find_hazards_skill(settings):
    for watch in (True, False):
        card = build_agent_card(settings, watch_enabled=watch)
        ids = [s.id for s in card.skills]
        assert ids.index("find_facilities") < ids.index("find_hazards") < ids.index("status")
        sk = next(s for s in card.skills if s.id == "find_hazards")
        assert list(sk.tags) == ["hazards", "fire", "flood", "air", "maritime"] and list(sk.examples)


def test_fires_near_airfield_text(happ):
    task = one(happ, "fires near LPFR")
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    name, parts = artifact_dicts(task)
    assert name == "hazards"
    assert parts[0]["text"].startswith("2 hazards within 50 km of LPFR, nearest first:")
    data = parts[1]["data"]
    rows = data["hazards"]
    assert [r["id"] for r in rows] == [H_BURNT_LPFR, H_FIRE_LPFR]
    assert all(r["kind"] in ("wildfire", "burnt_area") for r in rows)
    d = [r["distance_km"] for r in rows]
    assert d == sorted(d) and data["truncated"] is False and data["count"] == 2 and data["event_id"] is None
    assert data["radius_km"] == 50.0 and len(data["center"]) == 2
    assert "- Burnt area (recent, medium) Loule burnt area," in parts[0]["text"]
    assert "- Wildfire (active, high) Monchique," in parts[0]["text"]


def test_floods_near_port_text(happ):
    task = one(happ, "floods near PTLEI within 100 km")
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    name, parts = artifact_dicts(task)
    assert [r["id"] for r in parts[1]["data"]["hazards"]] == [H_FLOOD_PT]
    assert " of PTLEI, nearest first:" in parts[0]["text"]


def test_active_filter_and_inside_zone(happ):
    task = one(happ, "active hazards near EKCH")
    _, parts = artifact_dicts(task)
    assert [r["id"] for r in parts[1]["data"]["hazards"]] == [H_INSIDE_EKCH]
    assert "Amager fire, inside the zone, observed " in parts[0]["text"]
    assert parts[0]["text"].rstrip().endswith("Z")


def test_find_by_data_part_near(happ):
    task = one(happ, data={"skill": "find_hazards", "near": [12.656, 55.618], "kind": "flood", "radius_km": 100, "limit": 5})
    _, parts = artifact_dicts(task)
    data = parts[1]["data"]
    assert [r["id"] for r in data["hazards"]] == [H_FLOOD_EKCH]
    assert data["radius_km"] == 100.0 and parts[0]["text"].startswith("1 hazards within 100 km of 12.656,55.618")


def test_limit_truncates(happ):
    task = one(happ, "hazards near EKCH limit 1")
    _, parts = artifact_dicts(task)
    assert parts[1]["data"]["count"] == 1 and parts[1]["data"]["truncated"] is True


def test_hazards_for_event(happ):
    ev = make_event()
    happ.state.event_store.append([ev])
    task = one(happ, f"hazards for {ev.id}")
    _, parts = artifact_dicts(task)
    assert parts[1]["data"]["event_id"] == ev.id
    assert [r["id"] for r in parts[1]["data"]["hazards"]] == [H_INSIDE_EKCH, H_FLOOD_EKCH]
    assert f"of {ev.id}, nearest first:" in parts[0]["text"]


def test_find_unknown_airfield_fails(happ):
    task = one(happ, "hazards near ZZZZ")
    assert task.status.state == TaskState.TASK_STATE_FAILED and "airfield_not_found" in status_text(task)


def test_find_unknown_event_fails(happ):
    task = one(happ, "hazards for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC")
    assert task.status.state == TaskState.TASK_STATE_FAILED and "event_not_found" in status_text(task)


def test_find_empty_store_completes(build_a2a_app, settings, tmp_path):
    app = build_a2a_app(settings, hazard_store=empty_store(tmp_path))
    task = one(app, "hazards near LPFR")
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    _, parts = artifact_dicts(task)
    assert parts[0]["text"] == "no hazards within 50 km"
    assert parts[1]["data"]["hazards"] == [] and parts[1]["data"]["count"] == 0


def test_unparsable_hazard_phrase_input_required(happ):
    task = one(happ, "hazards near XY")
    assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED and "Examples" in status_text(task)


def test_explain_event_over_a2a_has_hazards_section(happ):
    happ.state.event_store.append([golden_event()])
    task = one(happ, f"explain {EVENT_ID}")
    _, parts = artifact_dicts(task)
    lines = parts[0]["text"].split("\n")
    assert lines[-1].startswith("Event evidence supports")
    i = next(k for k, l in enumerate(lines) if l.startswith("Nearby hazards"))
    assert i == len(lines) - 4
    assert lines[i + 1].startswith("- Wildfire (active, medium): Amager fire, inside the zone, observed ")
    assert lines[i + 2].startswith("- Flood (recent, medium): Koge Bugt flood, ")


def test_explain_event_over_a2a_golden_unchanged_without_hazard_file(build_a2a_app, settings, tmp_path):
    app = build_a2a_app(settings, hazard_store=empty_store(tmp_path))
    app.state.event_store.append([golden_event()])
    task = one(app, f"explain {EVENT_ID}")
    _, parts = artifact_dicts(task)
    assert parts[0]["text"] == GOLDEN_EXPLAIN


def test_explain_ok_but_empty_snapshot_prints_none(build_a2a_app, settings, tmp_path):
    write_meta(tmp_path, ok=True)
    app = build_a2a_app(settings, hazard_store=empty_store(tmp_path))
    app.state.event_store.append([golden_event()])
    _, parts = artifact_dicts(one(app, f"explain {EVENT_ID}"))
    assert "- none within 50 km" in parts[0]["text"] and "snapshot 2026-11-29T09:30Z" in parts[0]["text"]
