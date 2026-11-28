import random
from datetime import date

import pytest

from seclayer.ingest.history.tar import BLOCK, MAX_HEADERS, TarFormatError, parse_header, walk_heatmap_index
from seclayer.ingest.history.testing import build_day_tar, build_tar

DAY = date(2025, 9, 22)


def test_parse_header_fields():
    tar = build_tar([("./", b""), ("./heatmap/03.bin.ttf", b"x" * 700)])
    d = parse_header(tar[:BLOCK], 0)
    assert d.name == "./" and d.typeflag == "5" and d.size == 0
    m = parse_header(tar[d.next_offset : d.next_offset + BLOCK], d.next_offset)
    assert m.name == "./heatmap/03.bin.ttf" and m.typeflag == "0" and m.size == 700
    assert tar[m.data_offset : m.data_offset + m.size] == b"x" * 700
    assert m.next_offset == m.data_offset + 1024
    assert parse_header(bytes(BLOCK), 0) is None
    bad = bytearray(tar[d.next_offset : d.next_offset + BLOCK])
    bad[10] ^= 0x01
    with pytest.raises(TarFormatError):
        parse_header(bytes(bad), 0)


def test_walk_finds_48_shuffled_and_stops_at_traces():
    maps = {s: f"slot-{s}".encode() * (s + 1) for s in range(48)}
    order = list(range(48))
    random.Random(1).shuffle(order)
    tar = build_day_tar(DAY, maps, order)
    calls = []

    def read(off, n):
        calls.append((off, n))
        return tar[off : off + n]

    idx = walk_heatmap_index(read)
    assert len(idx.slots) == 48
    for s, (off, size) in idx.slots.items():
        assert tar[off : off + size] == maps[s]
    assert all(n == 512 for _, n in calls)
    assert [o for o, _ in calls] == sorted({o for o, _ in calls})
    assert len(calls) == idx.headers_read == 4 + 48  # ./, LICENSE, README, acas, then the heatmaps

    tar40 = build_day_tar(DAY, {s: maps[s] for s in range(40)})
    calls.clear()
    idx40 = walk_heatmap_index(lambda off, n: (calls.append(off), tar40[off : off + n])[1])
    assert len(idx40.slots) == 40 and len(calls) == 4 + 40 + 1  # the traces header ends the walk


def test_walk_truncated_and_runaway():
    tar = build_day_tar(DAY, {0: b"abc"})
    with pytest.raises(TarFormatError):
        walk_heatmap_index(lambda off, n: tar[off : off + n][: n - 1])
    many = build_tar([(f"./file{i}.txt", b"") for i in range(MAX_HEADERS + 5)])
    with pytest.raises(TarFormatError):
        walk_heatmap_index(lambda off, n: many[off : off + n])
