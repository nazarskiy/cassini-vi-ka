import json
from datetime import UTC, datetime, timedelta

import pytest

from seclayer.ingest.ais import aisstream as A
from seclayer.ingest.ais.aisstream import (
    Confirmation, ErrorFrame, Ignored, Position, Static, parse_message, subscription_boxes, build_subscription)
from seclayer.sites import SiteRegistry

RX = datetime(2026, 11, 28, 14, 5, 0, tzinfo=UTC)


def frame(mt="PositionReport", body=None, meta=None, **top):
    body = {"UserID": 273272850, "Sog": 0.1, "Cog": 87.4, "TrueHeading": 511, "NavigationalStatus": 5,
            "Latitude": 38.6931, "Longitude": -9.1712} if body is None else body
    meta = {"MMSI": 273272850, "ShipName": "GEFEST    ", "latitude": 38.6931, "longitude": -9.1712,
            "time_utc": "2026-11-28 14:03:22.318353123 +0000 UTC"} if meta is None else meta
    return json.dumps({"MessageType": mt, "MetaData": meta, "Message": {mt: body}, **top})


def test_parse_position_report():
    p = parse_message(frame(), RX)
    assert isinstance(p, Position)
    r = p.row
    assert r["mmsi"] == "273272850" and r["t"] == datetime(2026, 11, 28, 14, 3, 22, 318353, tzinfo=UTC)
    assert (r["lat"], r["lon"], r["sog"], r["cog"], r["heading"], r["nav_status"]) == (38.6931, -9.1712, 0.1, 87.4, None, 5)
    assert r["source"] == "aisstream" and r["retrieved_at"] == RX


def test_parse_class_b_position():
    body = {"UserID": 232000001, "Sog": 3.0, "Cog": 10.0, "TrueHeading": 20, "Latitude": 37.0, "Longitude": -8.0}
    p = parse_message(frame("StandardClassBPositionReport", body), RX)
    assert isinstance(p, Position) and p.row["nav_status"] is None and p.row["heading"] == 20.0


def test_parse_ship_static_data():
    body = {"ImoNumber": 9300001, "CallSign": "UBAB  @@", "Name": "GEFEST@@", "Type": 80, "Destination": "LISBON",
            "MaximumStaticDraught": 11.2}
    p = parse_message(frame("ShipStaticData", body, {"MMSI": 273272850, "time_utc": "2026-11-28 14:04:00.1 +0000 UTC"}), RX)
    assert isinstance(p, Static)
    r = p.row
    assert (r["imo"], r["name"], r["callsign"], r["ship_type"], r["destination"], r["draught_m"]) == (
        "9300001", "GEFEST", "UBAB", 80, "LISBON", 11.2)


def test_parse_static_data_report_halves():
    a = parse_message(frame("StaticDataReport", {"ReportA": {"Name": "ALFA"}, "ReportB": {}}, {"MMSI": 232000001}), RX)
    b = parse_message(frame("StaticDataReport", {"ReportA": {}, "ReportB": {"CallSign": "XYZ", "ShipType": 70}},
                            {"MMSI": 232000001}), RX)
    assert a.row["name"] == "ALFA" and a.row["callsign"] is None
    assert b.row["callsign"] == "XYZ" and b.row["ship_type"] == 70 and b.row["name"] is None


def test_parse_unavailable_values():
    body = {"UserID": 273272850, "Sog": 102.3, "Cog": 360, "TrueHeading": 511, "NavigationalStatus": 15,
            "Latitude": 38.0, "Longitude": -9.0}
    r = parse_message(frame(body=body), RX).row
    assert (r["sog"], r["cog"], r["heading"], r["nav_status"]) == (None, None, None, None)
    for la, lo in ((91, -9.0), (38.0, 181), (0, 0)):
        b = {**body, "Latitude": la, "Longitude": lo}
        m = {"MMSI": 273272850, "latitude": la, "longitude": lo}
        assert isinstance(parse_message(frame(body=b, meta=m), RX), Ignored)
    s = parse_message(frame("ShipStaticData", {"ImoNumber": 0, "Name": "X"}, {"MMSI": 273272850}), RX)
    assert s.row["imo"] is None


def test_parse_metadata_key_case_variants():
    body = {"Sog": 1.0}  # no UserID, no coordinates -> MetaData fallback
    p = parse_message(frame(body=body, meta={"mmsi": 273272850, "Latitude": 38.5, "Longitude": -9.5}), RX)
    assert p.row["mmsi"] == "273272850" and (p.row["lat"], p.row["lon"]) == (38.5, -9.5)
    p = parse_message(frame(body={"UserID": 273272850, "Latitude": 38.0, "Longitude": -9.0},
                            meta={"MMSI": 273272850, "latitude": 1.0, "longitude": 2.0}), RX)
    assert (p.row["lat"], p.row["lon"]) == (38.0, -9.0)


def test_parse_time_formats():
    def t(s):
        p = parse_message(frame(meta={"MMSI": 273272850, "time_utc": s}), RX)
        return p.row["t"] if isinstance(p, Position) else None

    assert t("2026-11-28 14:03:22.318353123 +0000 UTC m=+12.5") == datetime(2026, 11, 28, 14, 3, 22, 318353, tzinfo=UTC)
    assert t("2026-11-28T14:03:22Z") == datetime(2026, 11, 28, 14, 3, 22, tzinfo=UTC)
    assert t("2026-11-28T15:03:22+01:00") == datetime(2026, 11, 28, 14, 3, 22, tzinfo=UTC)
    assert t("garbage") == RX
    assert t((RX + timedelta(minutes=11)).strftime("%Y-%m-%d %H:%M:%S +0000 UTC")) is None
    assert t((RX - timedelta(hours=25)).strftime("%Y-%m-%d %H:%M:%S +0000 UTC")) is None


def test_parse_ignores_valid_dimension_eta_timestamp():
    body = {"UserID": 273272850, "Latitude": 38.0, "Longitude": -9.0, "Valid": False, "Timestamp": 99,
            "Dimension": {"A": 1}, "Eta": {"Month": 1}}
    assert isinstance(parse_message(frame(body=body), RX), Position)


def test_parse_malformed_never_raises():
    for raw in ("", "nope", "[]", "123", b"\xff\xfe", '{"MessageType": 5}', '{"MessageType":"PositionReport"}',
                '{"MessageType":"PositionReport","Message":{"PositionReport":[]}}',
                frame(body={"UserID": "abc", "Latitude": "x"}, meta={"MMSI": "zz"}), json.dumps({"MessageType": "Foo"})):
        assert isinstance(parse_message(raw, RX), Ignored)


def test_binary_frames_decoded():
    assert isinstance(parse_message(frame().encode(), RX), Position)
    assert isinstance(parse_message(b"\xff\xfe\x00", RX), Ignored)
    assert isinstance(parse_message(b'{"MessageType":"SubscriptionConfirmation","Message":{}}', RX), Confirmation)
    assert isinstance(parse_message('{"error": "bad"}', RX), ErrorFrame)


# -- boxes -------------------------------------------------------------------------------------------------------
def reg(tmp_path):
    return SiteRegistry(tmp_path / "sites.json")


def test_subscription_message_shape():
    msg = build_subscription("K", [[[1.0, 2.0], [3.0, 4.0]]])
    assert set(msg) == {"APIKey", "BoundingBoxes", "FilterMessageTypes"} and len(msg["FilterMessageTypes"]) == 4


def test_boxes_per_port_outside_digitraffic(tmp_path):
    r = reg(tmp_path)
    r.add_port("PTLIS")
    r.add_port("PTSIN")
    boxes = subscription_boxes(r.list_ports())  # seeded FI/EE/SE ports are skipped
    assert len(boxes) == 2
    (lat_lo, lon_lo), (lat_hi, lon_hi) = boxes[0]
    assert lat_lo < 38.7 < lat_hi and lon_lo < -9.105 < lon_hi and lat_hi - lat_lo > 2 * 12 / 60
    for b in boxes:
        assert -90 <= b[0][0] < b[1][0] <= 90 and -180 <= b[0][1] < b[1][1] <= 180


def test_boxes_merge_overlapping(tmp_path):
    r = reg(tmp_path)
    r.add_port("PTLIS")
    r.add_port("PTSET")  # ~12 nm from Lisbon: boxes overlap
    (b,) = subscription_boxes(r.list_ports())
    assert b[0][0] < 38.51 and b[1][0] > 38.7


def test_boxes_cap_max_20_with_warning(tmp_path, caplog):
    r = SiteRegistry(tmp_path / "s.json", max_ports=60)
    for i in range(25):
        r.add_port(f"XX{i:03d}", name=f"p{i}", point=(-60 + i * 2.0, 10.0 + i * 3.0), radius_nm=5)
    got = []
    boxes = subscription_boxes(r.list_ports(), lambda n, c: got.append((n, c)))
    assert len(boxes) == 20 and got == [(25, 20)]
    ing = A.AisStreamIngest(r, tmp_path, api_key="k")
    ing._boxes()
    ing._boxes()
    assert [rec for rec in caplog.records if "keeping the first" in rec.message].__len__() == 1


def test_custom_baltic_port_outside_bbox_is_subscribed(tmp_path):
    r = reg(tmp_path)
    r.add_port("PLGDN", name="Gdansk", point=(18.66, 54.4), radius_nm=12)
    assert len(subscription_boxes(r.list_ports())) == 1


def test_port_catalog_has_portuguese_ports():
    from seclayer.sites import load_port_catalog
    cat = load_port_catalog()
    for code, rad in (("PTLIS", 12), ("PTLEI", 12), ("PTSIN", 15), ("PTSET", 12), ("PTFAO", 8)):
        c = cat[code]
        assert c.country == "PT" and 36 <= c.lat <= 42 and -10 <= c.lon <= -6 and c.radius_nm == rad
    assert {"FIHEL", "EETLL", "SESTO"} <= set(cat)


def test_resolve_api_key_env_first_then_env_file(tmp_path, monkeypatch):
    assert A.resolve_api_key() is None and A.ENV_FILE is None  # the real repo .env is never read in the suite
    f = tmp_path / ".env"
    f.write_text("AISSTREAM_API_KEY=from-file\n")
    assert A.resolve_api_key(f) == "from-file"
    monkeypatch.setenv("AISSTREAM_API_KEY", "from-env")
    assert A.resolve_api_key(f) == "from-env"
    monkeypatch.setenv("AISSTREAM_API_KEY", "")
    assert A.resolve_api_key(f) == "from-file"
    f.write_text("AISSTREAM_API_KEY=\n")
    monkeypatch.delenv("AISSTREAM_API_KEY")
    assert A.resolve_api_key(f) is None and not A.aisstream_enabled()
    from seclayer.ingest.ais.settings import AisSettings
    f.write_text("AISSTREAM_API_KEY=sekret\n")
    assert "sekret" not in repr(AisSettings(_env_file=f))
