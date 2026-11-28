"""A2A `status` skill through the SDK client (T24b)."""

import sys
from pathlib import Path

from a2a.helpers.proto_helpers import new_data_part, new_text_part
from a2a.types.a2a_pb2 import TaskState

sys.path.insert(0, str(Path(__file__).parent))
from test_a2a_oneshot import _msg, artifact_dicts, final_task, run_a2a, status_text  # noqa: E402

KEYS = {"generated_at", "feeds", "airfields", "ports"}


def test_status_by_text(app):
    [resp] = run_a2a(app, _msg(new_text_part("status")))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    name, parts = artifact_dicts(task)
    assert name == "status"
    assert parts[0]["text"].startswith("Status at ")
    assert "Feeds: adsb error: no status yet" in parts[0]["text"]
    assert set(parts[1]["data"]) == KEYS and len(parts[1]["data"]["airfields"]) == 7


def test_status_by_data(app):
    [resp] = run_a2a(app, _msg(new_data_part({"skill": "status"})))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    _, parts = artifact_dicts(task)
    assert set(parts[1]["data"]) == KEYS


def test_status_extra_is_input_required(app):
    [resp] = run_a2a(app, _msg(new_text_part("status extra")))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert "status takes no arguments" in status_text(task)


def test_card_lists_status_skill(app):
    from fastapi.testclient import TestClient
    card = TestClient(app).get("/.well-known/agent-card.json").json()
    skills = {s["id"]: s for s in card["skills"]}
    assert {"query_events", "explain_event", "watch", "status"} <= set(skills)
    assert skills["status"]["name"] == "Live status" and skills["status"]["tags"] == ["status", "air", "maritime"]
    assert skills["query_events"]["tags"] == ["events", "air"]
