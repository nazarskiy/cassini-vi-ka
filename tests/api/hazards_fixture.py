"""Small offline HazardStore for the T36 tests: seven hazards around LPFR, EKCH, Porto, Madrid and Prague.

Statuses come from `ref_at` relative to FIXED_NOW (active -6 h, recent -10 d, past -45 d), so they never
depend on the real date. Build the store with `now=lambda: FIXED_NOW`.
"""

import json
from datetime import timedelta
from pathlib import Path

from seclayer.hazards import HazardStore
from seclayer.hazards.testing import FIXED_NOW, make_hazard, square_polygon, write_hazards_parquet

LPFR = (-7.9709, 37.0159)  # lon, lat (OurAirports)
EKCH = (12.656, 55.6179)
PORTO = (-8.61, 41.15)
MADRID = (-3.70, 40.40)
PRAGUE = (14.40, 50.08)

H_FIRE_LPFR = "effis-ba-1"
H_BURNT_LPFR = "effis-ba-2"
H_FLOOD_PT = "gdacs-fl-3"
H_FLOOD_EKCH = "gdacs-fl-4"
H_INSIDE_EKCH = "gdacs-wf-5"
H_FIRE_ES = "gdacs-wf-6"
H_OTHER = "cems-rm-7"
ALL_IDS = {H_FIRE_LPFR, H_BURNT_LPFR, H_FLOOD_PT, H_FLOOD_EKCH, H_INSIDE_EKCH, H_FIRE_ES, H_OTHER}

ACTIVE = FIXED_NOW - timedelta(hours=6)
RECENT = FIXED_NOW - timedelta(days=10)
PAST = FIXED_NOW - timedelta(days=45)


def _poly(lon, lat, dlon=0.0, dlat=0.0, half=0.02):
    return square_polygon(lon + dlon, lat + dlat, half)


def hazards():
    return [
        # ~45 km north of LPFR (edge at about 43 km)
        make_hazard(id=H_FIRE_LPFR, kind="wildfire", name="Monchique", severity="high", country="PT",
                    source={"name": "EFFIS"}, geometry=_poly(*LPFR, dlat=0.41), ref_at=ACTIVE, is_current=True),
        # ~30 km south of LPFR; observed_at is recent on purpose: `since` must use ref_at, not observed_at
        make_hazard(id=H_BURNT_LPFR, kind="burnt_area", name="Loule burnt area", severity="medium", country="PT",
                    source={"name": "EFFIS"}, geometry=_poly(*LPFR, dlat=-0.27), ref_at=RECENT, is_current=False,
                    observed_at=FIXED_NOW - timedelta(hours=1)),
        make_hazard(id=H_FLOOD_PT, kind="flood", name="Douro flood", severity="low", country="PT",
                    geometry=_poly(*PORTO), ref_at=PAST, is_current=False),
        # ~20 km east of EKCH
        make_hazard(id=H_FLOOD_EKCH, kind="flood", name="Koge Bugt flood", severity="medium", country="DK",
                    geometry=_poly(*EKCH, dlon=0.32), ref_at=RECENT, is_current=False),
        make_hazard(id=H_INSIDE_EKCH, kind="wildfire", name="Amager fire", severity="medium", country="DK",
                    geometry=_poly(*EKCH, half=0.05), ref_at=ACTIVE, is_current=True),
        make_hazard(id=H_FIRE_ES, kind="wildfire", name="Madrid fire", severity="low", country="ES",
                    geometry=_poly(*MADRID), ref_at=ACTIVE, is_current=True),
        make_hazard(id=H_OTHER, kind="other", name="Prague area of interest", severity=None, country="CZ",
                    source={"name": "CEMS-RM"}, geometry={"type": "Point", "coordinates": list(PRAGUE)},
                    ref_at=RECENT, is_current=False),
    ]


def build_store(tmp_path: Path, records=None, name: str = "hazards.parquet") -> HazardStore:
    path = tmp_path / name
    write_hazards_parquet(path, hazards() if records is None else records)
    return HazardStore(path, now=lambda: FIXED_NOW)


def empty_store(tmp_path: Path) -> HazardStore:
    return HazardStore(tmp_path / "missing_hazards.parquet", now=lambda: FIXED_NOW)


def write_meta(tmp_path: Path, ok: bool) -> None:
    """hazards_meta.json by hand: one source that succeeded at 09:30Z (ok) or only a failed one."""
    src = ({"status": "ok", "fetched_at": "2026-11-29T09:30:00Z", "last_ok_at": "2026-11-29T09:30:00Z",
            "count": 0, "error": None} if ok else
           {"status": "failed", "fetched_at": "2026-11-29T09:30:00Z", "last_ok_at": None, "count": 0,
            "error": "boom"})
    (tmp_path / "hazards_meta.json").write_text(json.dumps({"sources": {"effis": src}}), encoding="utf-8")
