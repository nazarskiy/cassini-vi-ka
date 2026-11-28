import math
from datetime import UTC, datetime, timedelta

from seclayer.facilities import normalise as nm
from seclayer.facilities.testing import make_facility

LAT, LON = 50.08, 14.42
T = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def at_north(m):
    return (LON, LAT + m / 111195.0)


def F(typ="way", num=1, name="Nemocnice A", m=0.0, kind="hospital", retrieved=T, **kw):
    return make_facility(id=f"osm-{typ}-{num}", kind=kind, name=name, point=at_north(m),
                         source={"osm_id": f"{typ}/{num}", "retrieved_at": retrieved}, **kw)


def test_node_inside_way_same_name_prefers_way():
    out = nm.dedupe([F("node", 1, m=40), F("way", 2)])
    assert [f.id for f in out] == ["osm-way-2"]


def test_relation_beats_way_beats_node():
    out = nm.dedupe([F("node", 1), F("way", 2, m=10), F("relation", 3, m=20)])
    assert [f.id for f in out] == ["osm-relation-3"]
    out = nm.dedupe([F("node", 1), F("way", 2, m=10)])
    assert [f.id for f in out] == ["osm-way-2"]


def test_more_non_null_fields_wins_then_type():
    rich = F("node", 1, phone="+420 1")
    out = nm.dedupe([rich, F("way", 2, m=5)])
    assert [f.id for f in out] == ["osm-node-1"]


def test_same_name_149m_merged_151m_kept():
    assert len(nm.dedupe([F("way", 1), F("way", 2, m=149)])) == 1
    assert len(nm.dedupe([F("way", 1), F("way", 2, m=151)])) == 2


def test_different_names_same_spot_kept():
    out = nm.dedupe([F("way", 1, name="Nemocnice A"), F("way", 2, name="Nemocnice B")])
    assert len(out) == 2


def test_unnamed_never_merged_except_same_id():
    a, b = F("node", 1, name="Hospital (unnamed)"), F("node", 2, name="Hospital (unnamed)", m=5)
    assert len(nm.dedupe([a, b])) == 2
    assert len(nm.dedupe([a, a.model_copy()])) == 1


def test_exact_id_duplicates_across_regions_keep_newest_retrieved_at():
    old = F("way", 1, retrieved=T)
    new = F("way", 1, retrieved=T + timedelta(hours=1), phone="NEW")
    out = nm.dedupe([old, new])
    assert len(out) == 1 and out[0].source.retrieved_at == T + timedelta(hours=1) and out[0].phone == "NEW"
    assert nm.dedupe([new, old])[0].phone == "NEW"


def test_kinds_do_not_cross_merge():
    out = nm.dedupe([F("way", 1, name="Same"), F("way", 2, name="Same", kind="police", subtype="state")])
    assert len(out) == 2


def test_accent_and_case_insensitive_name_match():
    out = nm.dedupe([F("way", 1, name="Fakultní nemocnice Motol"), F("node", 2, name="FAKULTNI NEMOCNICE, MOTOL", m=30)])
    assert len(out) == 1


def test_groups_report_all_members():
    groups = nm.dedupe_groups([F("node", 1), F("way", 2, m=10), F("way", 3, name="Other", m=500)])
    sizes = sorted(len(m) for _, m in groups)
    assert sizes == [1, 2]


def test_output_sorted_by_id():
    out = nm.dedupe([F("way", 9, name="Z", m=1000), F("way", 2, name="A", m=3000)])
    assert [f.id for f in out] == sorted(f.id for f in out)


def test_three_way_chain_merges_transitively():
    out = nm.dedupe([F("node", 1), F("node", 2, m=100), F("node", 3, m=200)])
    assert len(out) == 1 and not math.isnan(out[0].point[0])
