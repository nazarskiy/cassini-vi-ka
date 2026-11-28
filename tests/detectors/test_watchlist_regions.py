import pytest

from seclayer.regions import in_region, region_mask


@pytest.mark.parametrize(
    "lon,lat,expected",
    [
        (25.2858, 54.6341, True),  # Vilnius
        (12.65, 55.62, True),  # Copenhagen
        (11.79, 48.35, True),  # Munich
        (37.62, 55.75, False),  # Moscow
        (20.6, 54.9, False),  # Kaliningrad
        (28.8, 41.26, False),  # Istanbul
    ],
)
def test_in_region_six_points(lon, lat, expected):
    assert in_region(lon, lat) is expected


def test_region_mask_matches_in_region():
    pts = [(-12 + 1.1 * i, 33 + 0.9 * i) for i in range(50)]
    lons, lats = [p[0] for p in pts], [p[1] for p in pts]
    assert region_mask(lons, lats) == [in_region(lo, la) for lo, la in pts]
    assert region_mask([], []) == []
