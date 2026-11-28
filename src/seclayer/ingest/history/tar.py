"""Walk the headers of a daily adsb.lol tar with tiny range reads to find the heatmap members."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

BLOCK: int = 512
MAX_HEADERS: int = 400
HEATMAP_RE = re.compile(r"^(?:\./)?heatmap/(\d{2})\.bin\.ttf$")


class TarFormatError(ValueError):
    pass


@dataclass(frozen=True)
class TarMember:
    name: str
    typeflag: str
    size: int
    header_offset: int

    @property
    def data_offset(self) -> int:
        return self.header_offset + BLOCK

    @property
    def next_offset(self) -> int:
        return self.data_offset + -(-self.size // BLOCK) * BLOCK


def parse_header(block: bytes, header_offset: int) -> TarMember | None:
    """None for an all-zero block (end of archive); TarFormatError on a checksum mismatch."""
    if len(block) != BLOCK:
        raise TarFormatError(f"truncated header at offset {header_offset}")
    if not any(block):
        return None
    raw = block[148:156].split(b"\0")[0].strip()
    try:
        stored = int(raw, 8)
    except ValueError:
        raise TarFormatError(f"bad checksum at offset {header_offset}") from None
    masked = block[:148] + b" " * 8 + block[156:]
    if stored not in (sum(masked), sum(b - 256 if b > 127 else b for b in masked)):
        raise TarFormatError(f"bad checksum at offset {header_offset}")
    size_field = block[124:136]
    if size_field[0] & 0x80:
        raise TarFormatError(f"base-256 size at offset {header_offset} is not supported")
    try:
        size = int(size_field.split(b"\0")[0].strip() or b"0", 8)
    except ValueError:
        raise TarFormatError(f"bad size at offset {header_offset}") from None
    name = block[:100].split(b"\0")[0].decode("utf-8", errors="replace")
    typeflag = block[156:157].decode("latin-1")
    return TarMember(name=name, typeflag=typeflag, size=size, header_offset=header_offset)


@dataclass(frozen=True)
class HeatmapIndex:
    slots: Mapping[int, tuple[int, int]]  # slot -> (data_offset, size) inside the first tar part
    headers_read: int


def walk_heatmap_index(read: Callable[[int, int], bytes]) -> HeatmapIndex:
    """Follow header to header (512-byte reads only; file data is never read)."""
    slots: dict[int, tuple[int, int]] = {}
    off = 0
    reads = 0
    for _ in range(MAX_HEADERS):
        block = read(off, BLOCK)
        reads += 1
        if len(block) < BLOCK:
            raise TarFormatError(f"truncated at offset {off}")
        m = parse_header(block, off)
        if m is None:
            return HeatmapIndex(slots, reads)
        name = m.name[2:] if m.name.startswith("./") else m.name
        if name.startswith("traces/"):
            return HeatmapIndex(slots, reads)
        hm = HEATMAP_RE.match(m.name)
        if hm and m.typeflag in ("0", "\0"):
            slots[int(hm.group(1))] = (m.data_offset, m.size)
            if len(slots) >= 48:
                return HeatmapIndex(slots, reads)
        off = m.next_offset
    raise TarFormatError(f"no traces/ member within {MAX_HEADERS} headers")
