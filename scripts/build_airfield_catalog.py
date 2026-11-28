"""Build the bundled airfield catalog from OurAirports (public domain).

python scripts/build_airfield_catalog.py [--src PATH_OR_URL] [--out PATH]
"""

import argparse
import csv
import io
import re
import sys
from pathlib import Path

DEFAULT_SRC = "https://davidmegginson.github.io/ourairports-data/airports.csv"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "src" / "seclayer" / "catalogs" / "airfields_catalog.csv"
COUNTRIES = frozenset(
    "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO GB CH".split()
)
TYPES = frozenset({"large_airport", "medium_airport"})
COLUMNS = ["icao", "name", "country", "lat", "lon", "elev_ft", "type"]
_ICAO = re.compile(r"^[A-Z]{4}$")


def _read_source(src: str) -> str:
    if src.startswith(("http://", "https://")):
        import httpx

        r = httpx.get(src, timeout=60.0, follow_redirects=True)
        r.raise_for_status()
        return r.content.decode("utf-8-sig")
    return Path(src).read_text(encoding="utf-8-sig")


def build_rows(text: str) -> list[dict[str, object]]:
    rows: dict[str, dict[str, object]] = {}
    for rec in csv.DictReader(io.StringIO(text)):
        icao = (rec.get("icao_code") or "").strip()
        if rec.get("iso_country") not in COUNTRIES or rec.get("type") not in TYPES or not _ICAO.match(icao):
            continue
        elev = (rec.get("elevation_ft") or "").strip()
        rows[icao] = {
            "icao": icao,
            "name": rec["name"],
            "country": rec["iso_country"],
            "lat": f"{float(rec['latitude_deg']):.4f}",
            "lon": f"{float(rec['longitude_deg']):.4f}",
            "elev_ft": int(float(elev)) if elev else 0,
            "type": rec["type"],
        }
    return [rows[k] for k in sorted(rows)]


def write_catalog(rows: list[dict[str, object]], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--src", default=DEFAULT_SRC)
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = p.parse_args(argv)
    rows = build_rows(_read_source(args.src))
    write_catalog(rows, args.out)
    print(f"{len(rows)} rows -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
