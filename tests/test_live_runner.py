from datetime import UTC, datetime

import pytest

from seclayer.config import Settings
from seclayer.ingest.settings import IngestSettings
from seclayer.ingest.poller import LivePoller
from seclayer.ingest.providers import Point, ReadsbProvider
from seclayer.live_runner import LiveRunner, LiveRunnerConfig, _DispatchStore
from seclayer.models import new_event_id
from seclayer.store import EventStore
from seclayer.testing import make_event


def test_default_airfields_cover_each_monitored_point_once():
    from seclayer.airfields import MONITORED
    from seclayer.ingest.live import build_points

    points = build_points(LiveRunnerConfig().airfields, (), 40)
    assert [p.name for p in points] == list(MONITORED)


def test_invalid_airfields_fail_fast(tmp_path):
    with pytest.raises(ValueError, match="MONITORED"):
        LiveRunner(Settings(data_dir=tmp_path), IngestSettings(), LiveRunnerConfig(("BOGUS",)))


def test_append_new_returns_only_events_committed_under_lock(tmp_path):
    store = EventStore(tmp_path / "events")
    when = datetime(2026, 11, 28, 12, tzinfo=UTC)
    event = make_event(id=new_event_id(when), detected_at=when)

    assert store.append_new([event]) == [event]
    assert store.append_new([event]) == []
    assert store.append([event]) == 0
    assert isinstance(store.append([]), int)


def test_dispatch_adapter_captures_exact_committed_events(tmp_path):
    store = EventStore(tmp_path / "events")
    adapter = _DispatchStore(store)
    when = datetime(2026, 11, 28, 12, tzinfo=UTC)
    event = make_event(id=new_event_id(when), detected_at=when)
    assert adapter.append([event]) == 1
    assert adapter.new == [event]
    adapter.new.clear()
    assert adapter.append([event]) == 0
    assert adapter.new == []


def test_flush_status_distinguishes_noop_write_failure_and_status_failure(tmp_path, monkeypatch):
    import seclayer.ingest.poller as poller_module

    poller = LivePoller([Point("TEST", 0, 0, 40)], [ReadsbProvider("test", "https://invalid/{lat}/{lon}/{radius}", "test")],
                        IngestSettings(), tmp_path)
    monkeypatch.setattr(poller_module, "write_status", lambda *_: (_ for _ in ()).throw(OSError("status")))
    poller.flush()
    assert poller.last_flush_ok is True and poller.pending_rows == 0
    poller._buffer = [__import__("polars").DataFrame({"x": [1]})]
    poller._buffer_rows = 1
    monkeypatch.setattr(poller_module, "write_states_atomic", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("state")))
    poller.flush()
    assert poller.last_flush_ok is False and poller.pending_rows == 1
    monkeypatch.setattr(poller_module, "write_states_atomic", lambda *_args, **_kwargs: [])
    poller.flush()
    assert poller.last_flush_ok is True and poller.pending_rows == 0
    poller.client.close()
