"""MCP find_hazards, get_event_context hazards and the explain_event hazards section (T36a)."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from facilities_fixture import build_store as build_facilities, empty_store as empty_facilities
from hazards_fixture import (
    ACTIVE, EKCH, FIXED_NOW, H_BURNT_LPFR, H_FIRE_LPFR, H_FLOOD_EKCH, H_FLOOD_PT, H_INSIDE_EKCH, LPFR,
    build_store, empty_store, hazards, write_meta,
)
from seclayer.hazards.testing import make_hazard, square_polygon
from seclayer.testing import make_event, make_vessel_event
from test_api_facilities_mcp import KEY, call, calls, mcp_run  # noqa: F401

COMPACT_KEYS = {"id", "kind", "status", "name", "severity", "area_ha", "country", "distance_km", "observed_at", "source"}


@pytest.fixture
def happ(build_app, tmp_path):
    return build_app(hazard_store=build_store(tmp_path), facility_store=build_facilities(tmp_path))


def rows(result):
    assert not result.isError, result.content
    return [json.loads(b.text) for b in result.content]


def _compact_sorted(rs):
    assert rs and all(set(r) == COMPACT_KEYS and r["distance_km"] is not None and isinstance(r["source"], str)
                      for r in rs)
    d = [r["distance_km"] for r in rs]
    assert d == sorted(d)


def test_mcp_lists_find_hazards(happ):
    async def fn(s):
        return {t.name for t in (await s.list_tools()).tools}
    assert mcp_run(happ, fn) == {"query_events", "get_event", "explain_event", "compare_to_baseline",
                                 "get_evidence", "get_status", "find_facilities", "get_event_context",
                                 "find_hazards", "get_weather"}


def test_find_hazards_by_airfield(happ):
    rs = rows(call(happ, "find_hazards", {"airfield": "LPFR"}))
    _compact_sorted(rs)
    assert [r["id"] for r in rs] == [H_BURNT_LPFR, H_FIRE_LPFR]
    assert rs[1]["kind"] == "wildfire" and rs[1]["source"] == "EFFIS" and rs[1]["observed_at"].endswith("Z")


def test_find_hazards_by_port(happ):
    r1, r2 = calls(happ, ("find_hazards", {"port": "PTLEI"}), ("find_hazards", {"port": "ptfao", "radius_km": 100}))
    a, b = rows(r1), rows(r2)
    _compact_sorted(a), _compact_sorted(b)
    assert [r["id"] for r in a] == [H_FLOOD_PT] and {r["id"] for r in b} == {H_FIRE_LPFR, H_BURNT_LPFR}


def test_find_hazards_by_near_string_and_list(happ):
    ra, rb = calls(happ, ("find_hazards", {"near": f"{EKCH[0]}, {EKCH[1]}"}),
                   ("find_hazards", {"near": [EKCH[0], EKCH[1]]}))
    a, b = rows(ra), rows(rb)
    _compact_sorted(a)
    assert a == b and [r["id"] for r in a] == [H_INSIDE_EKCH, H_FLOOD_EKCH] and a[0]["distance_km"] == 0.0


def test_find_hazards_by_event_id(happ):
    ev = make_event()
    happ.state.event_store.append([ev])
    rs = rows(call(happ, "find_hazards", {"event_id": ev.id}))
    _compact_sorted(rs)
    assert rs[0]["id"] == H_INSIDE_EKCH


def test_find_hazards_filters(happ):
    r1, r2, r3, r4 = calls(
        happ, ("find_hazards", {"airfield": "LPFR", "kind": ["burnt_area", "flood"]}),
        ("find_hazards", {"airfield": "LPFR", "status": "active"}),
        ("find_hazards", {"airfield": "LPFR", "limit": 1}),
        ("find_hazards", {"airfield": "LPFR", "kind": "wildfire,flood", "status": ["active", "recent"]}))
    assert [r["id"] for r in rows(r1)] == [H_BURNT_LPFR]
    assert [r["id"] for r in rows(r2)] == [H_FIRE_LPFR]
    assert [r["id"] for r in rows(r3)] == [H_BURNT_LPFR]
    assert [r["id"] for r in rows(r4)] == [H_FIRE_LPFR]


@pytest.mark.parametrize("args,code", [
    ({}, "invalid_location"),
    ({"airfield": "LPFR", "port": "PTFAO"}, "invalid_location"),
    ({"airfield": "LPFR", "limit": 51}, "invalid_limit"),
    ({"airfield": "LPFR", "radius_km": 0}, "invalid_radius"),
    ({"airfield": "LPFR", "radius_km": 501}, "invalid_radius"),
    ({"airfield": "LPFR", "kind": "bogus"}, "invalid_kind"),
    ({"airfield": "LPFR", "status": "old"}, "invalid_status"),
    ({"near": "abc"}, "invalid_near"),
    ({"airfield": "ZZZZ"}, "airfield_not_found"),
    ({"port": "ZZZZZ"}, "port_not_found"),
    ({"event_id": "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"}, "event_not_found"),
])
def test_find_hazards_errors(happ, args, code):
    res = call(happ, "find_hazards", args)
    assert res.isError and f": {code}" in res.content[0].text.split("\n")[0]


def test_find_hazards_empty(happ):
    res = call(happ, "find_hazards", {"near": [-40.0, 0.0]})
    assert not res.isError and [b.text for b in res.content] == ["no hazards match"]
    assert res.structuredContent == {"result": []}


def test_get_event_context_equals_rest(happ):
    ev = make_event()
    happ.state.event_store.append([ev])
    with TestClient(happ, headers={"X-API-Key": KEY}) as c:
        rest = c.get(f"/v1/events/{ev.id}/context").json()
    res, bad = calls(happ, ("get_event_context", {"id": ev.id}),
                     ("get_event_context", {"id": "evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC"}))
    assert not res.isError and json.loads(res.content[0].text) == rest
    assert [h["id"] for h in rest["hazards"]] == [H_INSIDE_EKCH, H_FLOOD_EKCH]
    assert bad.isError and "event_not_found" in bad.content[0].text


def _explain(app, ev):
    res = call(app, "explain_event", {"id": ev.id})
    assert not res.isError
    return res.content[0].text


GOLDEN_HAZARDS = (
    "Nearby hazards (EFFIS/GDACS, Copernicus-derived, snapshot 2026-11-29T09:30Z, within 50 km of the event point; not an official warning):\n"
    "- Wildfire (active, medium): Amager fire, inside the zone, observed 2026-11-27T10:00Z, GDACS\n"
    "- Flood (recent, medium): Koge Bugt flood, 18.8 km, observed 2026-11-27T10:00Z, GDACS"
)


def test_explain_event_with_hazards_section(build_app, tmp_path):
    write_meta(tmp_path, ok=True)
    app = build_app(hazard_store=build_store(tmp_path), facility_store=build_facilities(tmp_path))
    ev = make_event()
    app.state.event_store.append([ev])
    lines = _explain(app, ev).split("\n")
    assert lines[-1].startswith("Event evidence supports")
    resp = next(i for i, l in enumerate(lines) if l.startswith("Nearby responders"))
    haz = next(i for i, l in enumerate(lines) if l.startswith("Nearby hazards"))
    assert resp < haz == resp + 6
    assert "\n".join(lines[haz:-1]) == GOLDEN_HAZARDS


def test_explain_event_inside_zone_and_more_line(build_app, tmp_path):
    recs = [make_hazard(id=f"gdacs-fl-{i}", kind="flood", name=f"Flood {i}", severity=None, source={"name": "GDACS"},
                        geometry=square_polygon(EKCH[0] + 0.05 * i, EKCH[1]), ref_at=FIXED_NOW - timedelta(days=2 + i),
                        is_current=False) for i in range(1, 7)]
    recs.append(make_hazard(id="gdacs-wf-in", kind="wildfire", name="", geometry=square_polygon(*EKCH),
                            ref_at=ACTIVE, is_current=True, severity="high"))
    app = build_app(hazard_store=build_store(tmp_path, recs), facility_store=empty_facilities(tmp_path))
    ev = make_event()
    app.state.event_store.append([ev])
    lines = _explain(app, ev).split("\n")
    i = next(i for i, l in enumerate(lines) if l.startswith("Nearby hazards"))
    assert "snapshot" not in lines[i]  # no meta file: retrieved_at is null
    assert lines[i + 1].startswith("- Wildfire (active, high): unnamed, inside the zone, observed ")
    assert len(lines[i + 1:-1]) == 6 and lines[i + 5].startswith("- Flood (recent): Flood 4")
    assert lines[i + 6] == "- … and 2 more within 50 km"
    assert lines[-1].startswith("Event evidence supports")


def test_explain_event_ok_but_empty_snapshot_prints_none(build_app, tmp_path):
    write_meta(tmp_path, ok=True)
    app = build_app(hazard_store=empty_store(tmp_path), facility_store=empty_facilities(tmp_path))
    ev = make_event()
    app.state.event_store.append([ev])
    lines = _explain(app, ev).split("\n")
    i = next(i for i, l in enumerate(lines) if l.startswith("Nearby hazards"))
    assert "snapshot 2026-11-29T09:30Z" in lines[i] and lines[i + 1] == "- none within 50 km"
    assert lines[i + 2].startswith("Event evidence supports")


def test_explain_all_sources_failed_is_not_loaded(build_app, tmp_path):
    write_meta(tmp_path, ok=False)
    app = build_app(hazard_store=empty_store(tmp_path), facility_store=empty_facilities(tmp_path))
    ev = make_event()
    app.state.event_store.append([ev])
    assert "Nearby hazards" not in _explain(app, ev)


def test_explain_event_no_snapshot_unchanged(build_app, tmp_path):
    from test_api_mcp_golden import GOLDEN_EXPLAIN, golden_event
    app = build_app()  # default stores read tmp_path: no hazards.parquet, no facilities file
    assert not (tmp_path / "hazards.parquet").exists()
    app.state.event_store.append([golden_event()])
    assert _explain(app, golden_event()) == GOLDEN_EXPLAIN


def test_explain_vessel_event_section_order(build_app, tmp_path):
    ev = make_vessel_event(lon=24.96, lat=60.17, port="FIHEL")
    recs = [make_hazard(id="gdacs-wf-hel", kind="wildfire", name="Helsinki fire", geometry=square_polygon(24.96, 60.2),
                        ref_at=ACTIVE, is_current=True)]
    app = build_app(hazard_store=build_store(tmp_path, recs), facility_store=build_facilities(tmp_path))
    app.state.event_store.append([ev])
    lines = _explain(app, ev).split("\n")
    assert lines[-1].startswith("Event evidence supports") and lines[-2].startswith("AIS identity")
    i = next(i for i, l in enumerate(lines) if l.startswith("Nearby hazards"))
    assert i < len(lines) - 2 and "Helsinki fire" in lines[i + 1]
