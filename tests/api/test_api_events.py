from datetime import UTC, datetime, timedelta

import h3
import pytest

from seclayer.airfields import MONITORED
from seclayer.filters import EventFilter
from seclayer.models import EventType, new_event_id
from seclayer.testing import make_event

BASE = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
EVENT_KEYS = {"id", "type", "domain", "time", "location", "subject", "score", "confidence",
              "baseline", "summary", "evidence", "provenance", "related"}


def _simple_events(n: int, *, step=timedelta(minutes=1)):
    out = []
    for i in range(n):
        when = BASE + i * step
        out.append(make_event(id=new_event_id(when), start=when, detected_at=when + timedelta(minutes=5)))
    return out


def test_events_newest_first_exact_json_and_nulls(client, app, seed):
    events = _simple_events(4)
    when = BASE + timedelta(minutes=10)
    events.append(
        make_event(id=new_event_id(when), type=EventType.watchlist_flight, icao24="abc123",
                   airfield=None, start=when)
    )
    seed(app, events)
    body = client.get("/v1/events").json()
    assert set(body) == {"items", "next_cursor"}
    assert body["next_cursor"] is None
    ids = [i["id"] for i in body["items"]]
    assert ids == sorted((e.id for e in events), reverse=True)
    by_id = {e.id: e for e in events}
    for item in body["items"]:
        assert item == by_id[item["id"]].model_dump(mode="json")
        assert set(item) == EVENT_KEYS
    watch = body["items"][0]
    assert watch["type"] == "watchlist_flight"
    assert "baseline" in watch and watch["baseline"] is None
    assert "geometry" in watch["location"] and watch["location"]["geometry"] is None


def test_events_pagination_walk(client, app, seed):
    events = _simple_events(25)
    seed(app, events)
    full = sorted((e.id for e in events), reverse=True)
    got, cursor, sizes, cursors = [], None, [], []
    while True:
        params = {"limit": 10, **({"cursor": cursor} if cursor else {})}
        body = client.get("/v1/events", params=params).json()
        sizes.append(len(body["items"]))
        cursors.append(body["next_cursor"])
        got += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert sizes == [10, 10, 5]
    assert cursors[0] and cursors[1] and cursors[2] is None
    assert got == full
    # exactly `limit` events left: no further cursor
    assert client.get("/v1/events", params={"limit": 25}).json()["next_cursor"] is None


def _mixed_events():
    airfields = ["EKCH", "EDDM", "EBBR", "EYVI"]
    events = []
    for i in range(40):
        watch = i % 5 == 0
        icao24 = f"{0xABC000 + i:06x}" if (watch or i % 3 == 0) else None
        af = None if watch else airfields[i % 4]
        a = MONITORED[airfields[i % 4]]
        start = BASE + timedelta(minutes=30 * i)
        events.append(
            make_event(
                type=EventType.watchlist_flight if watch else EventType.airport_disruption,
                start=start, end=start + timedelta(minutes=20),
                detected_at=start + timedelta(minutes=25),
                lon=a.lon, lat=a.lat, airfield=af, icao24=icao24,
                score=(i % 10) / 10 + 0.05, confidence=((i * 3) % 10) / 10 + 0.05,
            )
        )
    b = BASE + timedelta(days=7, hours=1)  # 13:00-15:00, a week after the others
    events.append(make_event(start=b, end=b + timedelta(hours=2), detected_at=b + timedelta(hours=2, minutes=5)))
    return events


_EKCH = MONITORED["EKCH"].h3
PARITY = [
    ("type_comma", [("type", "airport_disruption,watchlist_flight")], {"type": "airport_disruption,watchlist_flight"}, None),
    ("type_repeat", [("type", "watchlist_flight"), ("type", "airport_disruption")], {"type": ["watchlist_flight", "airport_disruption"]}, None),
    ("type_one", [("type", "watchlist_flight")], {"type": "watchlist_flight"}, None),
    ("airfield_comma", [("airfield", "EKCH,EDDM")], {"airfield": "EKCH,EDDM"}, None),
    ("airfield_repeat", [("airfield", "ekch"), ("airfield", "EDDM")], {"airfield": ["ekch", "EDDM"]}, None),
    ("icao24", [("icao24", "abc003,abc006")], {"icao24": "abc003,abc006"}, None),
    ("h3_res7", [("h3", _EKCH)], {"h3": _EKCH}, None),
    ("h3_res4_upper", [("h3", h3.cell_to_parent(_EKCH, 4).upper())], {"h3": h3.cell_to_parent(_EKCH, 4).upper()}, None),
    ("bbox", [("bbox", "10,48,13,56")], {"bbox": "10,48,13,56"}, None),
    ("since", [("since", "2026-11-29T00:00:00Z")], {"since": "2026-11-29T00:00:00Z"}, None),
    ("until", [("until", "2026-11-28T18:00:00Z")], {"until": "2026-11-28T18:00:00Z"}, None),
    ("min_score", [("min_score", "0.8")], {"min_score": 0.8}, None),
    ("min_confidence", [("min_confidence", "0.5")], {"min_confidence": 0.5}, None),
    ("combination", [("type", "airport_disruption"), ("airfield", "EKCH,EBBR"), ("min_score", "0.3"),
                     ("until", "2026-11-29T06:00:00Z")],
     {"type": "airport_disruption", "airfield": "EKCH,EBBR", "min_score": 0.3, "until": "2026-11-29T06:00:00Z"}, None),
    ("since_eq_end", [("since", "2026-12-05T15:00:00Z"), ("until", "2026-12-06T00:00:00Z")],
     {"since": "2026-12-05T15:00:00Z", "until": "2026-12-06T00:00:00Z"}, True),
    ("until_eq_start", [("since", "2026-12-05T00:00:00Z"), ("until", "2026-12-05T13:00:00Z")],
     {"since": "2026-12-05T00:00:00Z", "until": "2026-12-05T13:00:00Z"}, True),
    ("since_after_end", [("since", "2026-12-05T15:00:01Z"), ("until", "2026-12-06T00:00:00Z")],
     {"since": "2026-12-05T15:00:01Z", "until": "2026-12-06T00:00:00Z"}, False),
    ("until_before_start", [("since", "2026-12-05T00:00:00Z"), ("until", "2026-12-05T12:59:59Z")],
     {"since": "2026-12-05T00:00:00Z", "until": "2026-12-05T12:59:59Z"}, False),
]


@pytest.mark.parametrize("params,kwargs,boundary", [p[1:] for p in PARITY], ids=[p[0] for p in PARITY])
def test_events_filter_parity_with_matches(client, app, seed, params, kwargs, boundary):
    events = _mixed_events()
    seed(app, events)
    flt = EventFilter(**kwargs)
    expected = sorted((e.id for e in events if flt.matches(e)), reverse=True)
    body = client.get("/v1/events", params=params + [("limit", "100")]).json()
    assert [i["id"] for i in body["items"]] == expected
    if boundary is None:
        assert expected  # the case is not vacuous
    else:
        assert (events[-1].id in expected) is boundary


_RES8 = h3.latlng_to_cell(55.6179, 12.656, 8)


@pytest.mark.parametrize(
    "query,status,code",
    [
        ("cursor=nope", 400, "invalid_cursor"),
        ("cursor=evt_01m8h7jte0xesk79kpsfvy8q4v", 400, "invalid_cursor"),
        ("cursor=evt_80000000000000000000000000", 400, "invalid_cursor"),
        ("bbox=13,55,12,56", 422, "invalid_filter"),
        (f"h3={_RES8}", 422, "invalid_filter"),
        ("since=2026-11-28T12:00:00", 422, "invalid_filter"),
        ("since=2026-11-29T00:00:00Z&until=2026-11-28T00:00:00Z", 422, "invalid_filter"),
        ("type=nonsense", 422, "invalid_filter"),
        ("min_score=1.5", 422, "invalid_filter"),
        ("limit=0", 422, None),
        ("limit=101", 422, None),
        ("limit=abc", 422, None),
        ("airfeild=EKCH", 422, "unknown_parameter"),
    ],
)
def test_events_bad_input(client, app, seed, query, status, code):
    seed(app, _simple_events(3))
    r = client.get(f"/v1/events?{query}")
    assert r.status_code == status
    detail = r.json()["detail"]
    if code is None:
        assert isinstance(detail, list)
    else:
        assert detail["code"] == code and detail["message"]
        assert "input" not in detail


def test_event_by_id_and_empty_store(client, app, seed):
    assert client.get("/v1/events").json() == {"items": [], "next_cursor": None}
    events = _simple_events(2)
    seed(app, events)
    r = client.get(f"/v1/events/{events[0].id}")
    assert r.status_code == 200 and r.json() == events[0].model_dump(mode="json")
    for bad in (new_event_id(BASE + timedelta(days=1)), "garbage", events[0].id.lower()):
        r = client.get(f"/v1/events/{bad}")
        assert r.status_code == 404 and r.json()["detail"]["code"] == "event_not_found"
