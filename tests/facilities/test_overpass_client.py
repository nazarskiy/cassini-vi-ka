import json
import random

import pytest

from seclayer.facilities import overpass as op

M = ("https://m0/api", "https://m1/api", "https://m2/api")
OK = json.dumps({"version": 0.6, "elements": [{"type": "node", "id": 1, "lat": 50.0, "lon": 14.0, "tags": {"a": "b"}}]}).encode()


class Fake:
    """Scripted transport: each entry is (status, body[, headers]) or an Exception; the last repeats."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url, ql, timeout_s):
        self.calls.append((url, ql))
        item = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


class Sleeps:
    def __init__(self):
        self.delays: list[float] = []

    def __call__(self, s):
        self.delays.append(s)


def mk(transport, sleeps=None, **kw):
    kw.setdefault("mirrors", M)
    kw.setdefault("jitter", 0.0)
    return op.OverpassClient(transport=transport, sleep=sleeps or Sleeps(), **kw), sleeps


def test_success_first_mirror_no_sleep():
    t, s = Fake((200, OK)), Sleeps()
    c, _ = mk(t, s)
    assert c.run("Q")["elements"][0]["id"] == 1
    assert [u for u, _ in t.calls] == [M[0]]
    assert s.delays == []


def test_502_rotates_to_next_mirror_without_sleep():
    t, s = Fake((502, b""), (502, b""), (200, OK)), Sleeps()
    c, _ = mk(t, s)
    c.run("Q")
    assert [u for u, _ in t.calls] == [M[0], M[1], M[2]]
    assert s.delays == []


def test_full_cycle_failure_then_backoff_sleep_schedule():
    t, s = Fake((503, b""), (503, b""), (503, b""), (200, OK)), Sleeps()
    c, _ = mk(t, s, jitter=0.2, rng=random.Random(7))
    c.run("Q")
    assert [u for u, _ in t.calls] == [M[0], M[1], M[2], M[0]]
    assert len(s.delays) == 1
    assert 5 * 0.8 <= s.delays[0] <= 5 * 1.2
    assert s.delays[0] == pytest.approx(5 * (1 + random.Random(7).uniform(-0.2, 0.2)))


def test_backoff_indexed_by_sleeps_taken():
    t, s = Fake((503, b"")), Sleeps()
    c, _ = mk(t, s, max_attempts=7)
    with pytest.raises(op.OverpassError):
        c.run("Q")
    assert s.delays == [5, 15]  # after attempts 3 and 6; none after the final failure


def test_429_sleeps_and_honours_retry_after():
    t, s = Fake((429, b"", {"Retry-After": "30"}), (200, OK)), Sleeps()
    c, _ = mk(t, s)
    c.run("Q")
    assert s.delays == [30.0]
    assert [u for u, _ in t.calls] == [M[0], M[1]]


def test_429_retry_after_capped_and_http_date_ignored():
    t, s = Fake((429, b"", {"Retry-After": "9999"}), (429, b"", {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}), (200, OK)), Sleeps()
    c, _ = mk(t, s)
    c.run("Q")
    assert s.delays == [120.0, 15.0]  # date ignored -> backoff[1] (second sleep)


def test_400_raises_immediately_no_retry():
    t, s = Fake((400, b"bad query: " + b"x" * 500)), Sleeps()
    c, _ = mk(t, s)
    with pytest.raises(op.OverpassError) as e:
        c.run("Q")
    assert len(t.calls) == 1 and s.delays == []
    assert "400" in str(e.value) and len(str(e.value)) < 500


def test_non_json_200_is_retried():
    tr = Fake((200, b"<html>busy</html>"), (200, OK))
    c, _ = mk(tr)
    assert c.run("Q")["elements"]
    assert len(tr.calls) == 2


def test_runtime_error_remark_with_empty_elements_is_retried():
    bad = json.dumps({"remark": "runtime error: Query timed out", "elements": []}).encode()
    tr = Fake((200, bad), (200, OK))
    c, _ = mk(tr)
    assert c.run("Q")["elements"]
    assert len(tr.calls) == 2


def test_runtime_error_remark_with_elements_is_accepted():
    part = json.dumps({"remark": "runtime error: out of memory", "elements": [{"type": "node", "id": 5}]}).encode()
    tr = Fake((200, part))
    c, _ = mk(tr, max_attempts=3)
    with pytest.raises(op.PartialResponse) as e:
        c.run("Q")
    assert e.value.data["elements"][0]["id"] == 5
    assert isinstance(e.value, op.OverpassError)
    assert len(tr.calls) == 3  # retried first, accepted only when attempts are exhausted


def test_all_attempts_fail_raises_overpass_error_with_last_status():
    tr = Fake((502, b""), (504, b""))
    c, _ = mk(tr, max_attempts=4)
    with pytest.raises(op.OverpassError) as e:
        c.run("Q", cache_key="k")
    assert "all mirrors failed for k" in str(e.value) and "504" in str(e.value) or "502" in str(e.value)
    assert not isinstance(e.value, op.PartialResponse)


def test_user_agent_header_generic():
    ua = op.USER_AGENT
    assert "seclayer-facilities" in ua and "@" not in ua


def test_timeout_exception_counts_as_failure():
    tr = Fake(TimeoutError("read timed out"), (200, OK))
    c, _ = mk(tr)
    assert c.run("Q")["elements"]
    assert [u for u, _ in tr.calls] == [M[0], M[1]]


def test_sticky_mirror_after_success():
    tr = Fake((502, b""), (200, OK))
    c, _ = mk(tr)
    c.run("Q")
    tr.calls.clear()
    tr.script = [(200, OK)]
    c.run("Q2")
    assert [u for u, _ in tr.calls] == [M[1]]


def test_maxsize_header_added_to_sent_query():
    tr = Fake((200, OK))
    c, _ = mk(tr)
    c.run(op.kind_query_area("CZ", "hospital"))
    assert tr.calls[0][1].startswith("[out:json][timeout:180][maxsize:1073741824];")


def test_mirror_cooldown_skips_504_mirror():
    now = [0.0]
    tr = Fake((504, b""), (200, OK), (200, OK), (200, OK))
    c, _ = mk(tr, monotonic=lambda: now[0])
    c.run("Q")  # m0 504 -> cooling, m1 ok (sticky m1)
    c._start = 0  # force a start on the cooling mirror
    tr.calls.clear()
    c.run("Q2")
    assert tr.calls[0][0] == M[1]  # m0 skipped while cooling
    now[0] = 61.0
    tr.calls.clear()
    c._start = 0
    c.run("Q3")
    assert tr.calls[0][0] == M[0]
