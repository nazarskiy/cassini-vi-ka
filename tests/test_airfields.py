import dataclasses
import re

import h3
import pytest

from seclayer.airfields import MONITORED


def test_monitored_airfields():
    assert list(MONITORED) == ["EKCH", "ENGM", "EDDM", "EBBR", "EBLG", "EYVI", "LKPR"]
    for key, a in MONITORED.items():
        assert a.icao == key and re.match(r"^[A-Z]{4}$", key)
        assert a.h3 == h3.latlng_to_cell(a.lat, a.lon, 7)
        assert h3.get_resolution(a.h3) == 7
        assert 34 <= a.lat <= 72 and -25 <= a.lon <= 45
        assert isinstance(a.elev_ft, int) and a.elev_ft >= 0
    ekch = MONITORED["EKCH"]
    assert (ekch.lat, ekch.lon, ekch.elev_ft, ekch.h3) == (55.6179, 12.656, 17, "871f05818ffffff")
    with pytest.raises(dataclasses.FrozenInstanceError):
        ekch.lat = 0.0
