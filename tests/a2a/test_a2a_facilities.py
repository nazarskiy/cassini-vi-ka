"""T29: A2A find_facilities skill and explain_event responders section."""

import sys
from pathlib import Path

import pytest
from a2a.helpers.proto_helpers import new_data_part, new_text_part
from a2a.types.a2a_pb2 import TaskState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from facilities_fixture import FIRE_FI, HOSP_CZ, build_store, empty_store  # noqa: E402
from seclayer.a2a_agent.card import build_agent_card  # noqa: E402
from seclayer.testing import make_event  # noqa: E402
from test_a2a_oneshot import (  # noqa: E402
    EVENT_ID, GOLDEN_EXPLAIN, _msg, artifact_dicts, final_task, golden_event, run_a2a, status_text,
)


@pytest.fixture
def fapp(build_a2a_app, settings, tmp_path):
    return build_a2a_app(settings, facility_store=build_store(tmp_path))


def one(app, text=None, data=None):
    part = new_data_part(data) if data is not None else new_text_part(text)
    [resp] = run_a2a(app, _msg(part))
    return final_task(resp)


def test_card_lists_find_facilities_skill(settings):
    for watch in (True, False):
        card = build_agent_card(settings, watch_enabled=watch)
        sk = next(s for s in card.skills if s.id == "find_facilities")
        assert list(sk.tags) == ["facilities", "responders", "air", "maritime"] and list(sk.examples)


def test_hospitals_near_airfield_text(fapp):
    task = one(fapp, "hospitals near EKCH")
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    name, parts = artifact_dicts(task)
    assert name == "facilities"
    assert parts[0]["text"].startswith("3 facilities within 25 km of EKCH, nearest first:")
    fac = parts[1]["data"]["facilities"]
    assert fac[0]["kind"] == "hospital"
    d = [f["distance_km"] for f in fac]
    assert d == sorted(d) and parts[1]["data"]["truncated"] is False and parts[1]["data"]["count"] == 3


def test_fire_stations_near_port_text(fapp):
    task = one(fapp, "fire stations near FIHEL within 10km")
    _, parts = artifact_dicts(task)
    assert [f["id"] for f in parts[1]["data"]["facilities"]] == [FIRE_FI]


def test_find_by_data_part_near(fapp):
    task = one(fapp, data={"skill": "find_facilities", "near": [14.26, 50.1], "kind": "hospital", "limit": 5})
    _, parts = artifact_dicts(task)
    assert [f["id"] for f in parts[1]["data"]["facilities"]] == [HOSP_CZ]


def test_responders_for_event_grouped(fapp):
    ev = make_event()
    fapp.state.event_store.append([ev])
    task = one(fapp, f"responders for {ev.id}")
    _, parts = artifact_dicts(task)
    data = parts[1]["data"]
    assert data["event_id"] == ev.id and set(data["responders"]) == {"hospital", "police", "fire_station"}
    assert all(len(v) <= 3 for v in data["responders"].values())
    assert parts[0]["text"].startswith("Nearby responders (OpenStreetMap, within 25 km")
    assert "- Fire station: Station Amager, 1.0 km (professional)" in parts[0]["text"]


def test_find_unknown_airfield_and_event_fail(fapp):
    for text, code in (("hospitals near ZZZZ", "airfield_not_found"),
                       ("responders for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC", "event_not_found")):
        task = one(fapp, text)
        assert task.status.state == TaskState.TASK_STATE_FAILED and code in status_text(task)


def test_responders_grouped_ignores_limit(fapp):
    task = one(fapp, "responders near FIHEL limit 3")
    _, parts = artifact_dicts(task)
    assert {k: len(v) for k, v in parts[1]["data"]["responders"].items()} == {"hospital": 0, "police": 1, "fire_station": 1}


def test_find_empty_store_completes(build_a2a_app, settings, tmp_path):
    app = build_a2a_app(settings, facility_store=empty_store(tmp_path))
    task = one(app, "hospitals near LKPR")
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    _, parts = artifact_dicts(task)
    assert parts[0]["text"] == "no facilities within 25 km"


def test_explain_event_over_a2a_has_responders_section(fapp):
    fapp.state.event_store.append([golden_event()])
    task = one(fapp, f"explain {EVENT_ID}")
    _, parts = artifact_dicts(task)
    lines = parts[0]["text"].split("\n")
    assert lines[-1].startswith("Event evidence supports")
    assert any(l.startswith("Nearby responders") for l in lines)


def test_explain_event_over_a2a_golden_unchanged_without_dataset(build_a2a_app, settings, tmp_path):
    app = build_a2a_app(settings, facility_store=empty_store(tmp_path))
    app.state.event_store.append([golden_event()])
    task = one(app, f"explain {EVENT_ID}")
    _, parts = artifact_dicts(task)
    assert parts[0]["text"] == GOLDEN_EXPLAIN


def test_unparsable_facility_phrase_input_required(fapp):
    task = one(fapp, "hospitals near XY")
    assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert "Examples" in status_text(task)
