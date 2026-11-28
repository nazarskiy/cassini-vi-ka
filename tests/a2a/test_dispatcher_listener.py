"""WebhookDispatcher.add_listener: fan-out hook used by A2A watches."""

import threading

from seclayer.filters import EventFilter
from seclayer.testing import make_event
from seclayer.webhooks import SubscriptionStore, WebhookDispatcher


def _dispatcher(tmp_path):
    subs = SubscriptionStore(tmp_path / "subs.json")
    return subs, WebhookDispatcher(subs, tmp_path / "deliveries")


def test_listener_called_with_same_events_and_not_for_empty(tmp_path):
    _, d = _dispatcher(tmp_path)
    calls = []
    d.add_listener(calls.append)
    ev = make_event()
    d.dispatch([ev])
    d.dispatch([])
    assert calls == [[ev]]
    d.close(0.1)


def test_raising_listener_does_not_break_others_or_webhooks(tmp_path, caplog):
    subs, d = _dispatcher(tmp_path)
    subs.create("http://127.0.0.1:9/hook", EventFilter(), "secret-0123456789")
    seen = []

    def boom(events):
        raise RuntimeError("listener bug")

    d.add_listener(boom)
    d.add_listener(seen.append)
    ev = make_event()
    assert d.dispatch([ev]) == 1  # the webhook delivery was still scheduled
    assert seen == [[ev]]
    assert "event listener failed" in caplog.text
    d.close(0.1)


def test_listener_called_from_other_thread(tmp_path):
    _, d = _dispatcher(tmp_path)
    got = []
    d.add_listener(lambda evs: got.append((threading.current_thread().name, evs[0].id)))
    ev = make_event()
    t = threading.Thread(target=d.dispatch, args=([ev],), name="runner")
    t.start()
    t.join()
    assert got == [("runner", ev.id)]
    d.close(0.1)
