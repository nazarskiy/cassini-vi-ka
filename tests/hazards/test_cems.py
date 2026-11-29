import copy
from datetime import UTC, datetime

import pytest

from seclayer.hazards.cems import fetch_cems
from seclayer.hazards.gdacs import GeomCache

from .fakes import CEMS_DETAIL, CEMS_LIST, NOW, FakeTransport, jbytes, load_bytes, load_json, make_http


def by_id(records):
    return {r.hazard.id: r for r in records}


def transport(list_payload=None, detail=None):
    t = FakeTransport()
    t.add(CEMS_LIST, jbytes(list_payload) if list_payload is not None else load_bytes("cems_list.json"))
    if detail is None:
        detail = lambda url, params: load_bytes("cems_detail_EMSR935.json") if params.get("code") == "EMSR935" else (404, b"{}")  # noqa: E731
    t.add(CEMS_DETAIL, detail)
    return t


def fetch(t, now=NOW, **kw):
    return by_id(fetch_cems(make_http(t), now=now, geom_cache=GeomCache(None), **kw))


def test_list_filters_bbox_and_age():
    recs = fetch(transport())
    assert set(recs) == {"cems-EMSR937", "cems-EMSR935", "cems-EMSR932", "cems-EMSR931"}  # Ecuador dropped
    assert set(fetch(transport(), max_age_days=60)) == {"cems-EMSR937", "cems-EMSR935"}  # 75 and 80 d old dropped


def test_kind_mapping_and_country_names():
    recs = fetch(transport())
    kc = {k: (r.hazard.kind, r.hazard.country) for k, r in recs.items()}
    assert kc == {"cems-EMSR937": ("other", "PT"), "cems-EMSR935": ("flood", "ES"),
                  "cems-EMSR932": ("wildfire", "ES"), "cems-EMSR931": ("wildfire", "HR")}
    h = recs["cems-EMSR935"].hazard
    assert h.severity is None and h.area_ha is None and h.source.name == "CEMS-RM"
    assert h.source.url.endswith("EMSR935") and h.observed_at.isoformat().startswith("2026-10-19")


def test_detail_extent_becomes_polygon():
    recs = fetch(transport())
    g = recs["cems-EMSR935"].hazard.geometry
    assert g["type"] == "Polygon"
    assert recs["cems-EMSR935"].hazard.bbox == pytest.approx((-0.256352, 38.653055, 0.23529, 39.024265), abs=1e-4)
    assert recs["cems-EMSR937"].hazard.geometry["type"] == "Point"  # detail 404: Point only


def test_detail_failure_keeps_point():
    recs = fetch(transport(detail=(500, b"boom")))
    assert len(recs) == 4 and all(r.hazard.geometry["type"] == "Point" for r in recs.values())


def test_max_details_cap():
    t = transport()
    fetch(t, max_details=1)
    assert len(t.calls_to(CEMS_DETAIL)) == 1


def test_closed_flag_sets_is_current_false():
    payload = load_json("cems_list.json")
    open_ = copy.deepcopy(payload)
    for r in open_["results"]:
        if r["code"] == "EMSR937":
            r["closed"] = False
    day_after = datetime(2026, 11, 19, 10, 0, tzinfo=UTC)  # EMSR937 event time is 18 Nov: one day old
    recs = fetch(transport(open_), now=day_after)
    assert recs["cems-EMSR937"].is_current is True and recs["cems-EMSR937"].hazard.status == "active"
    closed = fetch(transport(payload), now=day_after)
    assert closed["cems-EMSR937"].is_current is False and closed["cems-EMSR937"].hazard.status == "recent"


def test_list_endpoint_without_code_param():
    t = transport()
    fetch(t)
    (url, params), = t.calls_to(CEMS_LIST)[:1]
    assert url.endswith("public-activations-info/")
    assert "code" not in params
    assert params == {"limit": "100", "offset": "0", "ordering": "-eventTime"}
