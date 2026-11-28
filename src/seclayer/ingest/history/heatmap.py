"""Decoder for adsb.lol / readsb `heatmap/NN.bin.ttf` slot files (see specs/T02-history-ingest.md section 1)."""

from __future__ import annotations

import array
import gzip
import math
import re
import sys
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import polars as pl

from seclayer.airfields import Airfield
from seclayer.ingest.schema import conform, empty_states

MARKER_HEX: int = 0x0E7F7C9D
INDEX_RECORDS: int = 180  # 30 min / 10 s
SOURCE: str = "adsb.lol-history"

_EARTH_R_KM = 6371.0088
_RECORD = 16
_INFO_LAT = 2**30
_INTERVAL_MS = 10_000
_ALT_GROUND, _ALT_UNKNOWN = -123, -124
_GS_MAX_KT = 1400.0  # see the spec deviation: junk such as 1445 kt must be dropped
_POS_TYPES = {
    0: "adsb_icao", 1: "adsb_icao_nt", 2: "adsr_icao", 3: "tisb_icao", 4: "jaero", 5: "mlat", 6: "other",
    7: "mode_s", 8: "adsb_other", 9: "adsr_other", 10: "tisb_trackfile", 11: "tisb_other", 12: "mode_a",
}
_CALLSIGN_RE = re.compile(rb"^[\x21-\x7e]{1,8}$")


class HeatmapFormatError(ValueError):
    pass


@dataclass(frozen=True)
class DecodeStats:
    records_total: int  # decompressed bytes / 16
    markers: int  # 180 on a valid file
    info_records: int
    positions_total: int  # position records before any filtering
    dropped_non_icao: int
    dropped_bad_position: int
    rows_per_airfield: Mapping[str, int]  # zeros included


def slot_start(day: date, slot: int) -> datetime:
    if not 0 <= slot <= 47:
        raise ValueError(f"slot must be 0..47, got {slot}")
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(minutes=30 * slot)


def haversine_km(lat1: float, lon1: float, lat2: pl.Expr, lon2: pl.Expr) -> pl.Expr:
    """Great-circle distance in km (R = 6371.0088) from a fixed point to expression coordinates, degrees in."""
    p1 = math.radians(lat1)
    dlat = (lat2 - lat1).radians() / 2
    dlon = (lon2 - lon1).radians() / 2
    a = dlat.sin().pow(2) + math.cos(p1) * lat2.radians().cos() * dlon.sin().pow(2)
    return 2 * _EARTH_R_KM * a.clip(upper_bound=1.0).sqrt().arcsin()


def _read_arrays(raw: bytes) -> tuple[array.array, array.array, array.array]:
    u, i, h = array.array("I"), array.array("i"), array.array("h")
    if (u.itemsize, i.itemsize, h.itemsize) != (4, 4, 2):  # pragma: no cover
        raise HeatmapFormatError("unsupported platform integer sizes")
    for a in (u, i, h):
        a.frombytes(raw)
        if sys.byteorder == "big":  # pragma: no cover
            a.byteswap()
    return u, i, h


def _clean_squawk(decimal: int) -> str | None:
    if decimal <= 0 or decimal > 7777:
        return None
    s = f"{decimal:04d}"
    return s if all(c in "01234567" for c in s) else None


def _clean_callsign(b: bytes) -> str | None:
    b = b.rstrip(b"\x00 ")
    if not _CALLSIGN_RE.match(b) or set(b) == {ord("0")}:
        return None
    return b.decode("ascii")


def decode_heatmap(
    gz_bytes: bytes, *, day: date, slot: int, airfields: Mapping[str, Airfield], radius_km: float
) -> tuple[dict[str, pl.DataFrame], DecodeStats]:
    """One frame per airfield (STATE_SCHEMA, sorted by (icao24, t), possibly empty). Raises HeatmapFormatError."""
    t0 = slot_start(day, slot)
    try:
        raw = gzip.decompress(gz_bytes)
    except (OSError, EOFError, zlib.error) as e:  # BadGzipFile is an OSError
        raise HeatmapFormatError(f"not a valid gzip stream: {e}") from None
    if len(raw) % _RECORD:
        raise HeatmapFormatError(f"size {len(raw)} is not a multiple of 16")
    n = len(raw) // _RECORD
    if n < INDEX_RECORDS:
        raise HeatmapFormatError(f"only {n} records, need at least {INDEX_RECORDS}")

    u, i, h = _read_arrays(raw)
    hex_s = pl.Series("hex", u[0::4].tolist(), dtype=pl.UInt32)
    lat_s = pl.Series("lat", i[1::4].tolist(), dtype=pl.Int32)
    lon_s = pl.Series("lon", i[2::4].tolist(), dtype=pl.Int32)
    alt_s = pl.Series("alt", h[6::8].tolist(), dtype=pl.Int16)
    gs_s = pl.Series("gs", h[7::8].tolist(), dtype=pl.Int16)

    body = pl.DataFrame({"rec": pl.int_range(INDEX_RECORDS, n, eager=True, dtype=pl.Int64)}).with_columns(
        hex_s[INDEX_RECORDS:].alias("hex"),
        lat_s[INDEX_RECORDS:].alias("lat"),
        lon_s[INDEX_RECORDS:].alias("lon"),
        alt_s[INDEX_RECORDS:].alias("alt"),
        gs_s[INDEX_RECORDS:].alias("gs"),
    )

    is_marker = pl.col("hex") == MARKER_HEX
    marker_rows = body.filter(is_marker)
    n_markers = marker_rows.height
    if n_markers != INDEX_RECORDS:
        raise HeatmapFormatError(f"expected {INDEX_RECORDS} markers, found {n_markers}")
    marker_recs = marker_rows["rec"].to_list()
    if marker_recs[0] != INDEX_RECORDS:
        raise HeatmapFormatError(f"first marker at record {marker_recs[0]}, expected {INDEX_RECORDS}")
    if hex_s[:INDEX_RECORDS].to_list() != marker_recs:
        raise HeatmapFormatError("index records do not match the marker positions")
    marker_ms = [
        (la << 32) | (lo & 0xFFFFFFFF) for la, lo in zip(marker_rows["lat"].to_list(), marker_rows["lon"].to_list())
    ]
    expected_ms = int(t0.timestamp() * 1000)
    if marker_ms[0] != expected_ms:
        got = datetime.fromtimestamp(marker_ms[0] / 1000, UTC).isoformat() if 0 <= marker_ms[0] < 2**42 else marker_ms[0]
        raise HeatmapFormatError(f"first marker time {got} does not match slot start {t0.isoformat()}")
    if any(b - a != _INTERVAL_MS for a, b in zip(marker_ms, marker_ms[1:])):
        raise HeatmapFormatError(f"marker spacing is not {_INTERVAL_MS} ms")

    t_ms = pl.Series("ms", marker_ms, dtype=pl.Int64)
    body = body.with_columns((is_marker.cum_sum() - 1).alias("slice"))
    body = body.with_columns(
        t_ms.gather(body["slice"]).cast(pl.Datetime("ms")).dt.replace_time_zone("UTC").alias("t")
    ).filter(~is_marker)

    is_info = pl.col("lat") >= _INFO_LAT  # signed compare: negative latitudes are not info records
    info = body.filter(is_info)
    pos = body.filter(~is_info)
    non_icao = ((pl.col("hex").cast(pl.Int64) // 2**24) % 2) == 1
    addr = pl.col("hex").cast(pl.Int64) % 2**24

    positions_total = pos.height
    pos_icao = pos.filter(~non_icao)
    dropped_non_icao = positions_total - pos_icao.height
    good = (
        pl.col("lat").is_between(-90_000_000, 90_000_000)
        & pl.col("lon").is_between(-180_000_000, 180_000_000)
        & ~((pl.col("lat") == 0) & (pl.col("lon") == 0))
    )
    pos_ok = pos_icao.filter(good)
    dropped_bad = pos_icao.height - pos_ok.height

    alt = pl.col("alt").cast(pl.Int32)
    alt_ft = alt * 25
    pos_ok = pos_ok.select(
        "rec",
        "t",
        addr.alias("addr"),
        (pl.col("lat") / 1e6).alias("lat"),
        (pl.col("lon") / 1e6).alias("lon"),
        pl.when(alt.is_in([_ALT_GROUND, _ALT_UNKNOWN]) | ~alt_ft.is_between(-2000, 60000))
        .then(None)
        .otherwise(alt_ft)
        .alias("alt_baro_ft"),
        pl.when((pl.col("gs") < 0) | (pl.col("gs") / 10 > _GS_MAX_KT))
        .then(None)
        .otherwise(pl.col("gs").cast(pl.Float32) / 10)
        .alias("gs_kt"),
        (alt == _ALT_GROUND).alias("on_ground"),
        ((pl.col("hex").cast(pl.Int64) // 2**27) % 32)
        .replace_strict(_POS_TYPES, default="unknown", return_dtype=pl.String)
        .alias("pos_type"),
    )

    # per airfield: radius filter first (cheap), then the info join on the survivors only
    near: dict[str, pl.DataFrame] = {
        icao: pos_ok.filter(haversine_km(af.lat, af.lon, pl.col("lat"), pl.col("lon")) <= radius_km)
        for icao, af in airfields.items()
    }
    kept_addr = pl.concat([f.select("addr") for f in near.values()]).unique() if near else pl.DataFrame({"addr": []})

    info_ok = info.filter(~non_icao).select("rec", addr.alias("addr"), "lat").filter(
        pl.col("addr").is_in(kept_addr["addr"].implode())
    )
    cs: list[str | None] = []
    sq: list[str | None] = []
    for rec, la in zip(info_ok["rec"].to_list(), info_ok["lat"].to_list()):
        off = rec * _RECORD + 8
        cs.append(_clean_callsign(raw[off : off + 8]))
        sq.append(_clean_squawk(la - _INFO_LAT))
    info_clean = info_ok.select("rec", "addr").with_columns(
        pl.Series("callsign", cs, dtype=pl.String),
        pl.Series("squawk", sq, dtype=pl.String),
        pl.col("rec").alias("irec"),
    )
    back = info_clean.rename({"callsign": "cs_b", "squawk": "sq_b", "irec": "irec_b"})
    fwd = info_clean.rename({"callsign": "cs_f", "squawk": "sq_f", "irec": "irec_f"})

    icao_names = {a: format(a, "06x") for a in kept_addr["addr"].to_list()}
    frames: dict[str, pl.DataFrame] = {}
    for icao, f in near.items():
        if f.is_empty():
            frames[icao] = empty_states()
            continue
        j = f.join_asof(back, on="rec", by="addr", strategy="backward", check_sortedness=False).join_asof(
            fwd, on="rec", by="addr", strategy="forward", check_sortedness=False
        )
        has_back = pl.col("irec_b").is_not_null()
        j = j.with_columns(
            pl.when(has_back).then(pl.col("cs_b")).otherwise(pl.col("cs_f")).alias("callsign"),
            pl.when(has_back).then(pl.col("sq_b")).otherwise(pl.col("sq_f")).alias("squawk"),
            pl.col("addr").replace_strict(icao_names, return_dtype=pl.String).alias("icao24"),
            pl.lit(SOURCE).alias("source"),
        )
        frames[icao] = conform(j).sort("icao24", "t")

    stats = DecodeStats(
        records_total=n,
        markers=n_markers,
        info_records=info.height,
        positions_total=positions_total,
        dropped_non_icao=dropped_non_icao,
        dropped_bad_position=dropped_bad,
        rows_per_airfield={icao: f.height for icao, f in frames.items()},
    )
    return frames, stats
