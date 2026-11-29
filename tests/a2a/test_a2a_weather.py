"""T40: A2A get_weather skill, parser phrases, card entry and the explain weather section (offline)."""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from a2a.helpers.proto_helpers import new_text_part
from a2a.types.a2a_pb2 import TaskState

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from seclayer.a2a_agent.card import build_agent_card  # noqa: E402
from seclayer.a2a_agent.parser import EXAMPLES, NeedInput, parse_message  # noqa: E402
from seclayer.testing import make_event  # noqa: E402
from seclayer.weather.testing import make_weather, write_weather_parquet  # noqa: E402
from test_a2a_oneshot import GOLDEN_EXPLAIN, EVENT_ID, _msg, artifact_dicts, final_task, golden_event, run_a2a  # noqa: E402

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
EID = "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"


def p(text):
    return parse_message(text, None, NOW)


def test_parser_phrases():
    r = p("weather at EKCH")
    assert (r.skill, r.airfield, r.port, r.event_id) == ("get_weather", "EKCH", None, None)
    r = p("Weather at port FIHEL")
    assert (r.skill, r.port, r.airfield) == ("get_weather", "FIHEL", None)
    r = p(f"weather for {EID}")
    assert (r.skill, r.event_id) == ("get_weather", EID)
    r = parse_message("", {"skill": "get_weather", "airfield": "ekch", "at": "2026-11-29T10:00:00Z"}, NOW)
    assert (r.airfield, r.at) == ("EKCH", "2026-11-29T10:00:00Z")
    for bad in ("weather", "weather at", "weather for evt_x", "weather at EKCH please"):
        with pytest.raises(NeedInput):
            p(bad)
    for ex in ("weather at EKCH", "weather at port FIHEL", f"weather for {EID}"):
        assert ex in EXAMPLES and p(ex).skill == "get_weather"


def test_card_lists_get_weather(settings):
    for watch in (True, False):
        sk = next(s for s in build_agent_card(settings, watch_enabled=watch).skills if s.id == "get_weather")
        assert list(sk.tags) == ["weather", "air", "maritime"] and list(sk.examples)


def test_executor_round_trip_and_explain(app, settings):
    write_weather_parquet(settings.data_dir / "weather.parquet", [make_weather(
        observed_at=datetime(2026, 11, 28, 13, 50, tzinfo=UTC), wind_kt=24.0, visibility_m=3000.0,
        assessment="marginal", assessment_reasons=["visibility 3000 m", "wind 24 kt"])])
    ev = golden_event()
    app.state.event_store.append([ev])
    [resp] = run_a2a(app, _msg(new_text_part("weather at EKCH")))
    task = final_task(resp)
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    name, parts = artifact_dicts(task)
    assert name == "weather" and parts[1]["data"]["count"] == 1
    assert parts[1]["data"]["weather"][0]["site"] == "EKCH" and parts[1]["data"]["weather"][0]["assessment"] == "marginal"
    assert parts[0]["text"].startswith("1 weather record(s):\n- EKCH 2026-11-28T13:50Z observation: marginal")
    [resp] = run_a2a(app, _msg(new_text_part(f"explain {EVENT_ID}")))
    text = artifact_dicts(final_task(resp))[1][0]["text"]
    assert "Weather at event time (METAR EKCH, observed 13:50Z 10 min before event start): wind 240° 24 kt" in text
    assert "marginal: weather may have contributed, not conclusive" in text


def test_explain_unchanged_without_weather(app):
    app.state.event_store.append([golden_event()])
    [resp] = run_a2a(app, _msg(new_text_part(f"explain {EVENT_ID}")))
    assert artifact_dicts(final_task(resp))[1][0]["text"] == GOLDEN_EXPLAIN
