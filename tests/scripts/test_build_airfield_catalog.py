import csv
import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "build_airfield_catalog", Path(__file__).resolve().parents[2] / "scripts" / "build_airfield_catalog.py")
bac = importlib.util.module_from_spec(_spec)
sys.modules["build_airfield_catalog"] = bac
_spec.loader.exec_module(bac)

HEADER = ["id", "ident", "type", "name", "latitude_deg", "longitude_deg", "elevation_ft", "iso_country", "icao_code"]
ROWS = [
    ["1", "EKCH", "large_airport", "Copenhagen Kastrup Airport", "55.617917", "12.655972", "17", "DK", "EKCH"],
    ["2", "EDDM", "medium_airport", "Munich Airport", "48.353783", "11.786086", "1487", "DE", "EDDM"],
    ["3", "ESXX", "large_airport", "No ICAO code", "59.0", "18.0", "10", "SE", ""],
    ["4", "EKXX", "small_airport", "Small strip", "55.0", "12.0", "10", "DK", "EKXX"],
    ["5", "KJFK", "large_airport", "New York", "40.6", "-73.8", "13", "US", "KJFK"],
    ["6", "LSZH", "large_airport", "Zurich", "47.458056", "8.548056", "1416", "CH", "LSZH"],
    ["7", "EGLL", "large_airport", "London Heathrow", "51.4706", "-0.461941", "83.4", "GB", "EGLL"],
    ["8", "LFXX", "medium_airport", "No elevation", "45.00004", "2.00006", "", "FR", "LFXX"],
    ["9", "EFHK", "large_airport", "Helsinki, Vantaa", "60.3172", "24.9633", "179", "FI", "EFHK"],
    ["10", "LIXX", "medium_airport", "Numeric code", "45.0", "9.0", "5", "IT", "LI12"],
]


def _src(tmp_path):
    p = tmp_path / "airports.csv"
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        w.writerows(ROWS)
    return p


def test_build_from_fixture(tmp_path):
    src, out = _src(tmp_path), tmp_path / "out" / "cat.csv"
    assert bac.main(["--src", str(src), "--out", str(out)]) == 0
    first = out.read_bytes()
    rows = list(csv.DictReader(first.decode().splitlines()))
    assert [r["icao"] for r in rows] == ["EDDM", "EFHK", "EGLL", "EKCH", "LFXX", "LSZH"]
    assert list(rows[0]) == ["icao", "name", "country", "lat", "lon", "elev_ft", "type"]
    by = {r["icao"]: r for r in rows}
    assert by["EKCH"]["lat"] == "55.6179" and by["EKCH"]["lon"] == "12.6560"
    assert by["LFXX"]["elev_ft"] == "0" and by["EGLL"]["elev_ft"] == "83"
    assert by["EFHK"]["name"] == "Helsinki, Vantaa" and '"Helsinki, Vantaa"' in first.decode()
    assert b"\r" not in first
    bac.main(["--src", str(src), "--out", str(out)])
    assert out.read_bytes() == first
