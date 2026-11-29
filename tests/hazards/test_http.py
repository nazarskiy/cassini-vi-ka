import pytest

from seclayer.hazards.http import HttpClient, HttpError


def client(responses, sleeps, **kw):
    it = iter(responses)

    def transport(url, params, timeout_s):
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r

    return HttpClient(transport=transport, sleep=sleeps.append, **kw)


def test_retries_on_503_then_ok():
    sleeps = []
    c = client([(503, b"x"), (429, b"x"), (200, b'{"a": 1}')], sleeps)
    assert c.get_json("http://x") == {"a": 1}
    assert sleeps == [2.0, 6.0]


def test_retries_transport_exception():
    sleeps = []
    c = client([ConnectionError("boom"), (200, b"[1]")], sleeps)
    assert c.get_json("http://x") == [1]
    assert sleeps == [2.0]


def test_non_json_200_is_retried_then_http_error():
    sleeps = []
    c = client([(200, b"<xml/>")] * 3, sleeps)
    with pytest.raises(HttpError, match="http://x.*non-JSON"):
        c.get_json("http://x")
    assert sleeps == [2.0, 6.0]


def test_4xx_raises_immediately():
    sleeps = []
    c = client([(404, b"nope"), (200, b"{}")], sleeps)
    with pytest.raises(HttpError, match="404"):
        c.get_json("http://x")
    assert sleeps == []


def test_no_sleep_after_last_attempt():
    sleeps = []
    c = client([(500, b"")] * 2, sleeps, max_attempts=2)
    with pytest.raises(HttpError, match="500"):
        c.get_json("http://x")
    assert sleeps == [2.0]


def test_params_passed_to_transport():
    seen = []

    def transport(url, params, timeout_s):
        seen.append((url, params, timeout_s))
        return 200, b"{}"

    HttpClient(transport=transport, timeout_s=12).get_json("http://x", {"a": "1"}, timeout_s=90)
    assert seen == [("http://x", {"a": "1"}, 90)]
