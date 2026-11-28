# T22 Vessel watchlist from the OpenSanctions maritime dataset
Status: done
Brief: `python -m seclayer.watchlist.vessels` builds `data/vessel_watchlist.parquet` (+ `vessel_watchlist.meta.json`) from the OpenSanctions `maritime` CSV (sanctioned and shadow-fleet vessels), with a loader, a pure MMSI/IMO matcher and a labelled synthetic row. Mirrors `src/seclayer/watchlist/build.py` (aircraft). No detector, no live wiring.

Facts marked **[verified]** were checked on 28 Nov 2026 by downloading the real CSV into a scratch dir and parsing it with Python's `csv` module.

## Goal
1. Build a vessel watchlist table usable for the later `watchlist_vessel` detector (CLAUDE.md §4.5): one row per (entity, IMO, MMSI) combination, keeping only vessels tagged `sanction` or `mare.shadow`.
2. Provide `load_vessel_watchlist`, `load_vessel_watchlist_meta`, `match_vessel` (pure) and `synthetic_vessel_watchlist`.

### Source facts [verified]
- Index `GET https://data.opensanctions.org/datasets/latest/maritime/index.json` redirects (follow redirects). `version` was `20261127150306-kon`. `resources[0]` has `name == "maritime.csv"`, `size` 5,189,257 and `url` `https://data.opensanctions.org/artifacts/maritime/20261127150306-kon/maritime.csv`. Select the resource by `name == "maritime.csv"`, not by position. The index `license` is not reliable: use the constant `CC-BY-NC-4.0`.
- CSV: UTF-8, comma-separated, RFC 4180 quoting, header `type,caption,imo,risk,countries,flag,mmsi,id,url,datasets,aliases`. Read with `csv.DictReader(open(path, encoding="utf-8", newline=""))` (aliases can be non-ASCII, e.g. Arabic). 23,947 rows. `type` is `VESSEL` (21,090) or `ORGANIZATION`. Ignore every non-VESSEL row.
- **Multi-value separator is `;` (semicolon, no space)** in `risk`, `countries`, `flag`, `mmsi`, `datasets`, `aliases`. `imo` never has several values (0 of 6,364 kept rows) but the code must still split it on `;` to be safe.
- Values: `imo` is `IMO` + 7 digits (`IMO7937317`); `mmsi` plain digits; `countries` and `flag` lowercase ISO alpha-2 (`kp`); `caption` is the display name (never empty in kept rows); `id` is unique (`un-1718-04603a76…`, `be-fod-…`, `ae-lt-…`); `url` is the opensanctions.org entity page.
- Risk tag counts among all vessels: `mare.detained` 7,642, `sanction` 5,468, `poi` 1,488, `mare.shadow` 896, `reg.warn` 776. Tag sets like `mare.shadow;poi` occur.
- **After the filter (`sanction` or `mare.shadow`): 6,364 vessels** (5,468 `sanction`, 896 shadow-fleet only; every shadow vessel also carries `poi`, none carries `sanction`).
  - 5,761 have an IMO (all 5,761 pass the check digit); 1,482 have an MMSI; 1,471 have both; 603 have no IMO; 4,882 have no MMSI; 592 have neither.
  - Multi-valued: `mmsi` in 16 rows (e.g. `445114000;445117000`, Chong Chon Gang), `flag` in 1 row (`kh;ki;kp`), `countries` in 969, `datasets` in 1,570, `aliases` in 849.
  - Bad MMSIs (not 9 digits): 2 values, `3708590000` (10 digits) and `6987100` (7 digits).
  - IMO values repeated on more than one entity: 997 (the same ship listed by several sanctions lists); MMSI repeated: 32. So one IMO can match several rows: `match_vessel` returns a list.
- **Expected build output (28 Nov data): 5,795 rows, 5,772 entities** (6,364 minus 592 with no usable identifier), 5,784 rows with an IMO, 1,503 rows with an MMSI, 1,492 with both. The test must not hard-code these (fixture is small); they go in this spec as a plausibility check for the orchestrator's real run, and `MIN_ENTITIES` is set from them.
- Licence: **CC-BY-NC-4.0** (non-commercial, attribution). Record it in the meta and mention it in the module docstring.

## Files
- create: `src/seclayer/watchlist/vessels.py` (schema, fetch, parse, build, write/load, match, synthetic row, CLI `main`; one file on purpose). It is runnable with `python -m seclayer.watchlist.vessels` through an `if __name__ == "__main__": sys.exit(main())` block. No `vessels_main` module.
- create: `tests/detectors/test_vessel_watchlist.py` (this is where the aircraft watchlist tests live, `tests/detectors/test_watchlist_build.py`; no `__init__.py`)
- create: `tests/fixtures/vessel_watchlist/maritime_sample.csv` (~30 rows, see Tests)
- modify: none. Do not touch `src/seclayer/watchlist/__init__.py`, `__main__.py` (so `python -m seclayer.watchlist build` keeps working), `build.py`, `pyproject.toml` or `uv.lock`. `httpx` and `polars` are already dependencies. Reuse by import from `seclayer.watchlist.build`: `WatchlistError`, `WatchlistSanityError`, `OPENSANCTIONS_LICENSE`, `USER_AGENT` (importing `build` is import-safe; it has no side effects).

## Interfaces
```python
# src/seclayer/watchlist/vessels.py
from __future__ import annotations
import csv, json, os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
import httpx
import polars as pl
from seclayer.config import get_settings
from seclayer.models import utcnow
from seclayer.watchlist.build import OPENSANCTIONS_LICENSE, USER_AGENT, WatchlistError, WatchlistSanityError

MARITIME_INDEX_URL = "https://data.opensanctions.org/datasets/latest/maritime/index.json"
MIN_VESSELS = 1000            # fewer kept vessels means the upstream format changed (real: 6,364)
KEEP_TAGS = ("sanction", "mare.shadow")
SYNTHETIC_ENTITY_ID = "xx-syn-vessel-01"
SYNTHETIC_MMSI = "999000001"
SYNTHETIC_IMO = "9999993"

_DT = pl.Datetime("us", "UTC")
VESSEL_WATCHLIST_SCHEMA: dict[str, pl.DataType | type] = {
    "entity_id": pl.String,         # OpenSanctions id, never null
    "name": pl.String,              # caption, as written (not upper-cased)
    "aliases": pl.List(pl.String),  # sorted, deduplicated, may be empty
    "imo": pl.String,               # 7 digits, valid check digit, or null
    "mmsi": pl.String,              # 9 digits or null
    "flag": pl.String,              # ISO alpha-2 uppercase, or null
    "countries": pl.List(pl.String),  # uppercase alpha-2, sorted
    "risk_tags": pl.List(pl.String),  # all tags of the row, sorted (e.g. ["mare.shadow","poi"])
    "risk_class": pl.String,        # "sanction" | "shadow_fleet"
    "datasets": pl.List(pl.String), # sorted
    "source_url": pl.String,        # the `url` column (opensanctions.org entity page)
    "retrieved_at": _DT,
    "synthetic": pl.Boolean,
}

class VesselMatch(NamedTuple):      # hashable; one per entity_id
    entity_id: str
    name: str
    imo: str | None                 # the matched row's own IMO
    mmsi: str | None                # the matched row's own MMSI
    flag: str | None
    risk_class: str
    risk_tags: tuple[str, ...]
    match_kind: str                 # "mmsi+imo" | "imo" | "mmsi"
    synthetic: bool

def imo_check_digit_ok(imo: str) -> bool: ...
def normalize_imo(value: str | None) -> str | None: ...      # "IMO9427366" -> "9427366", else None
def normalize_mmsi(value: str | None) -> str | None: ...     # 9 digits or None
def fetch_maritime_csv(client: httpx.Client, cache_dir: Path) -> tuple[Path, str, datetime]: ...
def parse_maritime_csv(path: Path) -> tuple[list[dict[str, str]], int, int]: ...   # (kept VESSEL rows, n_vessels_total, n_skipped_no_id)
def build_vessel_watchlist(rows: Sequence[Mapping[str, str]], *, retrieved_at: datetime,
                           min_vessels: int = MIN_VESSELS) -> tuple[pl.DataFrame, dict[str, int]]: ...  # (df, build stats; no vessels_total)
def vessel_watchlist_path(data_dir: Path) -> Path: ...        # data_dir / "vessel_watchlist.parquet"
def write_vessel_watchlist(df: pl.DataFrame, meta: dict[str, Any], data_dir: Path) -> Path: ...
def load_vessel_watchlist(data_dir: Path | None = None) -> pl.DataFrame: ...
def load_vessel_watchlist_meta(data_dir: Path | None = None) -> dict[str, Any] | None: ...
def build_vessel_index(df: pl.DataFrame) -> VesselIndex: ...  # cached lookup dicts
def match_vessel(watchlist: pl.DataFrame | VesselIndex, mmsi: str | None, imo: str | None) -> list[VesselMatch]: ...
def synthetic_vessel_watchlist(now: datetime) -> pl.DataFrame: ...
def main(argv: Sequence[str] | None = None) -> int: ...
```
`VesselIndex` is a small `@dataclass(frozen=True)` holding `by_imo: dict[str, list[int]]`, `by_mmsi: dict[str, list[int]]` (row positions) and the row dicts (`rows: list[dict]`). `match_vessel` accepts either a DataFrame (it builds an index on the fly: fine for tests and one-off calls) or a prebuilt `VesselIndex` (for per-poll use, called thousands of times).

## Behaviour
**A. Fetch (`fetch_maritime_csv`)** mirrors `fetch_inputs` in `build.py`:
1. `cache_dir.mkdir(parents=True, exist_ok=True)`; files `maritime.csv` and `maritime.version`. If both exist, reuse them with no HTTP request.
2. Otherwise `GET MARITIME_INDEX_URL` (client has `follow_redirects=True`); non-200 -> `WatchlistError(f"GET {url} -> HTTP {status}")`. Find the resource with `name == "maritime.csv"` and a `url`; missing -> `WatchlistError("OpenSanctions index has no maritime.csv resource")`.
3. Stream the CSV to `maritime.csv.tmp`, `os.replace` to `maritime.csv`, always unlink the tmp in `finally`. Non-200 -> `WatchlistError`. Write `maritime.version` with `str(index.get("version") or "unknown")`. Any `httpx.HTTPError` -> `WatchlistError(f"download failed: {e}")`; `resp.json()` raising `ValueError` (bad index body) -> `WatchlistError("OpenSanctions index is not valid JSON")`.
4. Return `(csv_path, version, datetime.fromtimestamp(csv_path.stat().st_mtime, UTC))`.

**B. Parse (`parse_maritime_csv`)**
1. Read with `csv.DictReader`, `encoding="utf-8"`, `newline=""`. `fieldnames is None` (zero-byte file) or any of the 11 header columns missing -> `WatchlistError("maritime.csv: missing column <c>")` / `"maritime.csv: empty or malformed"`: **one behaviour, exit 3 for a zero-byte or headerless file**. `OSError`, `UnicodeDecodeError` and `csv.Error` while reading -> `WatchlistError`. A header-only file (valid header, zero rows) is valid input with zero kept vessels and ends in the sanity check (exit 4).
2. `n_vessels_total` = rows with `type == "VESSEL"`. Keep rows where `type == "VESSEL"` and `set(risk.split(";")) & set(KEEP_TAGS)` is non-empty (split on `;`, strip, ignore empties). Kept rows with an empty `id` are skipped and counted (third return value); rows with `type != "VESSEL"` and rows that are only `mare.detained`, `reg.warn`, `poi` are dropped.

**C. Build (`build_vessel_watchlist`)**
1. If `len(rows) < min_vessels` -> `WatchlistSanityError(f"only {n} sanctioned/shadow vessels parsed, expected at least {min_vessels}")`.
2. Split helper `_split(v)`: `[p.strip() for p in v.split(";") if p.strip()]`.
3. Per input row: `tags = sorted(set(_split(risk)))`; `risk_class = "sanction" if "sanction" in tags else "shadow_fleet"`. `name = caption.strip()` (fall back to the first alias, then `id`, if empty). `aliases` = sorted unique `_split(aliases)` minus the name. `countries` = sorted unique uppercased `_split(countries)` values that match `^[a-z]{2}$` before uppercasing (junk is dropped). `datasets` = sorted unique `_split(datasets)`. `flag`: exactly one distinct valid `^[a-z]{2}$` value -> uppercased; zero or more than one (the `kh;ki;kp` case) -> null (the values stay in `countries`).
4. IMOs: for each `_split(imo)` value apply `normalize_imo`; a value that is non-empty but not `IMO` + 7 digits, or that fails `imo_check_digit_ok`, increments `stats["invalid_imo"]` and is dropped. MMSIs: for each `_split(mmsi)` value apply `normalize_mmsi`; non-empty and not exactly 9 digits increments `stats["invalid_mmsi"]` and is dropped. Deduplicate both lists, keep source order. Empty list -> `[None]`.
5. Emit one row per `(imo, mmsi)` in the cross product. If both are null the row is dropped and `stats["no_identifier"]` counts the entity (once). `synthetic = False`; `retrieved_at` as passed; `source_url = url.strip() or None`.
6. `df = pl.DataFrame(rows, schema=VESSEL_WATCHLIST_SCHEMA)`, `.unique(subset=["entity_id","imo","mmsi"], keep="first", maintain_order=True).sort(["entity_id","imo","mmsi"], nulls_last=True)`.
7. `stats` keys returned by `build_vessel_watchlist`: `vessels_kept` (= `len(rows)`), `entities` (distinct entity_id in df), `rows`, `rows_with_imo`, `rows_with_mmsi`, `rows_with_both`, `invalid_imo`, `invalid_mmsi`, `no_identifier`, `multi_mmsi_entities` (entities with more than one distinct MMSI in the output), `sanction_entities`, `shadow_fleet_entities`. **`main` then sets `stats["vessels_total"]` (second value of `parse_maritime_csv`) and `stats["skipped_no_id"]` (third value) before writing**; the meta is exactly the fixed keys below plus every key of this final `stats` dict.

**D. IMO check digit (`imo_check_digit_ok`)**: input is exactly 7 ASCII digits d1..d7. `sum(d_i * (8 - i) for i in 1..6) % 10 == d7` (weights 7,6,5,4,3,2). Example: `9427366`: 9*7+4*6+2*5+7*4+3*3+6*2 = 63+24+10+28+9+12 = 146 -> 6 == last digit 6, valid. Anything else returns False (no exceptions). `normalize_imo`: `None`/empty -> None; strip, uppercase; must match `^IMO(\d{7})$` (a bare 7-digit string is also accepted); return the digits only if the check digit passes, else None. `normalize_mmsi`: accepts `str` or `int` (`str(int)` is used; `bool` and `float` are rejected -> None); strip; must match `^\d{9}$` and not be all zeros, else None. `normalize_imo` likewise accepts `int` via `str()`. (The `invalid_*` counters are done in the build step by comparing "non-empty input" with a None result.)

**E. Write/load/meta** mirror `write_watchlist`/`load_watchlist`/`load_watchlist_meta` in `build.py`:
- `write_vessel_watchlist`: `data_dir.mkdir`, write parquet (`compression="zstd"`) to `vessel_watchlist.parquet.tmp` then `os.replace`; meta to `vessel_watchlist.meta.json.tmp` then `os.replace`; `json.dumps(meta, indent=2, sort_keys=True)`. Returns the parquet path.
- `load_vessel_watchlist(data_dir=None)`: default `get_settings().data_dir`; missing file -> `FileNotFoundError(f"{path} not found; run: python -m seclayer.watchlist.vessels")`; returns `pl.read_parquet(path).cast(VESSEL_WATCHLIST_SCHEMA)`.
- `load_vessel_watchlist_meta`: dict, or None if missing or unreadable (never raises).
- Meta keys: `built_at` (ISO `...Z`), `source_url` (= `MARITIME_INDEX_URL`), `csv_url` (the `url` in the index; `"local-file"` with `--csv-file`), `dataset_version` (index `version`, or `"local-file"`), `license` (`"CC-BY-NC-4.0"`), `retrieved_at` (ISO Z), `csv_sha256`, plus every key of the final `stats` dict (including `vessels_total`, `skipped_no_id`).

**F. Matching (`match_vessel`)**
1. Normalise inputs with `normalize_mmsi(mmsi)` and `normalize_imo(imo)` (AIS static data may carry IMO as `9427366` or as `IMO9427366`; `0`/empty/invalid -> None). If both are None return `[]`.
2. Collect candidate row positions: union of `by_imo[imo]` and `by_mmsi[mmsi]`.
3. For each candidate row `r`, `match_kind`: `"mmsi+imo"` if the row's mmsi equals the given mmsi **and** the row's imo equals the given imo (both given, both match); else `"imo"` if the imo equals the given imo; else `"mmsi"`. A row whose imo is set and **differs** from a given IMO while the MMSI matches is still returned as `"mmsi"` (MMSIs get reused; the later detector gives it lower confidence), not dropped.
4. **Collapse per entity.** Group candidate rows by `entity_id`; for each entity keep the single row with the best kind (`mmsi+imo` > `imo` > `mmsi`); ties between rows of the same kind are broken by the lowest `(mmsi, imo)` tuple with nulls last (compare as strings). The returned `VesselMatch.mmsi` / `.imo` are that row's own values. So one entity yields at most one match, and one ship listed by several entities yields one match each.
5. Result order: by kind rank (`mmsi+imo`, `imo`, `mmsi`), then `entity_id`. Return `[]` when nothing matches. Pure: no I/O, no clock.
6. `VesselIndex` building: one pass over `df.iter_rows(named=True)`, dicts keyed by non-null `imo` / `mmsi`.

**G. Synthetic row (`synthetic_vessel_watchlist(now)`)**: a one-row DataFrame in `VESSEL_WATCHLIST_SCHEMA` with `entity_id = SYNTHETIC_ENTITY_ID`, `name = "SYNTHETIC SEC-DEMO"`, `aliases = []`, `mmsi = "999000001"`, `imo = "9999993"`, `flag = None`, `countries = []`, `risk_tags = ["sanction", "synthetic"]`, `risk_class = "sanction"`, `datasets = ["synthetic"]`, `source_url = None`, `retrieved_at = now` (UTC), `synthetic = True`.
- Choice rationale: MMSI `999000001` starts with MID `999`, which is not an allocated Maritime Identification Digit. IMO `9999993` passes the check digit (9*(7+6+5+4+3+2) = 243, 243 % 10 = 3) and is obviously artificial. A test asserts `imo_check_digit_ok("9999993")` and that neither value occurs in the fixture.
- It is never written by `build`; it is only returned in memory for later demo replays. `match_vessel` handles it like any row (its `VesselMatch.synthetic` is True).

**H. CLI (`main`)**: `python -m seclayer.watchlist.vessels [--data-dir PATH] [--csv-file PATH] [--min-vessels N] [--log-level LEVEL]` (`--help` notes: delete `data/cache/vessels/` to force a fresh download; no subcommand, no `build` word; a single action).
1. `data_dir = (args.data_dir or get_settings().data_dir).expanduser().resolve()`. Logger name `seclayer.watchlist`.
2. `--csv-file` given: use it, `dataset_version = "local-file"`, `retrieved_at` = file mtime (error reading it -> `WatchlistError`). Otherwise `httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True)` and `fetch_maritime_csv(client, data_dir / "cache" / "vessels")`.
3. parse -> build -> set `stats["vessels_total"]`, `stats["skipped_no_id"]` -> write -> print one line to stdout: `vessel watchlist: {vessels_kept} vessels, {rows} rows, {rows_with_imo} with IMO, {rows_with_mmsi} with MMSI -> {path}`.
4. Exit codes as in `build.main`: `WatchlistSanityError` -> stderr `vessel watchlist: <msg>`, return 4; other `WatchlistError` -> stderr, return 3; success 0. On a sanity failure nothing is written to `data_dir` except the already downloaded CSV in the cache (like the aircraft build).

## Data examples
Input row (real, abbreviated):
```
VESSEL,Chong Chon Gang,IMO7937317,sanction,kp,kp,445114000;445117000,un-1718-04603a76…,https://www.opensanctions.org/entities/un-1718-04603a76…,un_1718_vessels,Tong Hung San
```
Output (2 rows, same `entity_id`):
```
entity_id=un-1718-04603a76…  name="Chong Chon Gang"  aliases=["Tong Hung San"]  imo="7937317"  mmsi="445114000"  flag="KP"  countries=["KP"]  risk_tags=["sanction"]  risk_class="sanction"  datasets=["un_1718_vessels"]  synthetic=False
entity_id=un-1718-04603a76…  …                                                  imo="7937317"  mmsi="445117000"  …
```
Shadow fleet row: `VESSEL,LADY JASMINE,IMO1031537,mare.shadow;poi,…,tz,…,677099900,…` -> `risk_class="shadow_fleet"`, `risk_tags=["mare.shadow","poi"]`, `flag="TZ"`.
Drops: `Unica` (no IMO, no MMSI) is counted in `no_identifier`; a `…;kh;ki;kp` flag gives `flag=None`, `countries=["KH","KI","KP"]`; `3708590000` is counted in `invalid_mmsi` and removed (IMO kept).
Match: `match_vessel(df, mmsi="445114000", imo="7937317")` -> one `VesselMatch(match_kind="mmsi+imo", name="Chong Chon Gang", …)`; `match_vessel(df, "445117000", None)` -> `match_kind="mmsi"`; `match_vessel(df, None, "IMO7937317")` -> ONE match (Chong Chon Gang collapses its two MMSI rows), `match_kind="imo"`, `mmsi="445114000"` (lowest MMSI). `match_vessel(df, "445117000", "7937317")` -> one `"mmsi+imo"` with `mmsi="445117000"`, not the sibling row.

## Errors and edge cases
- Index non-200, missing `maritime.csv` resource, download failure, missing CSV column, unreadable file: `WatchlistError`, exit 3. Fewer than `min_vessels` kept vessels: `WatchlistSanityError`, exit 4.
- Zero-byte or headerless CSV: exit 3 (malformed input). Header-only CSV: zero kept vessels -> exit 4 (sanity). Index body that is not JSON, undecodable bytes, `csv.Error`: exit 3. Never a traceback.
- A short row (csv gives `None` for missing fields): treat `None` as `""`.
- `imo` like `IMO0000000` or with a failing check digit: dropped and counted; the row survives if the MMSI is valid.
- Same ship on several entities (997 repeated IMOs): all rows are kept (distinct `entity_id`); `match_vessel` returns all of them.
- `match_vessel` with `imo="0"`, `""`, `None`, `0`, floats, bools: no exception, treated as absent. AIS sometimes sends IMO/MMSI as an int: accepted via `str()`.
- Parquet written with `synthetic=False` always; `load_*` casts to the schema so old files with missing columns fail loudly with a polars error (no migration in this task).
- Names are not normalised (no upper-casing), the later detector may match names loosely if it wants; this task matches by identifier only.

## Tests
`tests/detectors/test_vessel_watchlist.py`. No network: HTTP via `httpx.Client(transport=httpx.MockTransport(handler))` with `follow_redirects=True` where the mock index URL answers 307 to a second index URL (tests the redirect), then the CSV URL serves `maritime_sample.csv` bytes. Fixture `tests/fixtures/vessel_watchlist/maritime_sample.csv`: the real header plus about 30 rows copied from the real file, covering: Chong Chon Gang (two MMSIs), Mi Rim, Petrel 1, LIGHT MOON (sanction, no ids, Arabic alias), Unica (no ids), LADY JASMINE and OCEAN FORTUNE 18 (shadow with MMSI), the `kh;ki;kp` flag row (find it with `flag` containing `;`), the two bad-MMSI rows (`3708590000`, `6987100`), two entities sharing one IMO, a vessel row tagged only `mare.detained`, one only `reg.warn`, one `poi` only, two `ORGANIZATION` rows, and one hand-written row with a failing IMO check digit (`IMO1234567`, comment it in the test, not in the CSV). The fixture is for tests and must use real rows with real ids; the invalid-IMO row is the only invented one. Lower `min_vessels` in tests (e.g. 5). Fixture guarantees the tests rely on (the implementer must check them when copying rows): the two bad-MMSI rows, LIGHT MOON and Unica all carry a `sanction` or `mare.shadow` tag; Mi Rim and Petrel 1 have an IMO, so `no_identifier == 2` (LIGHT MOON, Unica) and `invalid_mmsi == 2` (the two bad values). Tests must not rely on shadow vessels also carrying `poi` (use whatever tags the copied row has). If there is no network, take rows from a CSV already in `data/cache/vessels/`, or hand-write rows in the same format and say so in Deviations.

Named tests:
1. `test_imo_check_digit_ok_valid`: `9427366`, `7937317`, `9999993` -> True.
2. `test_imo_check_digit_ok_invalid`: `9427367`, `1234567`, `123456`, `abcdefg`, `""` -> False.
3. `test_normalize_imo_strips_prefix_and_validates`: `"IMO9427366"` -> `"9427366"`; `"9427366"` -> same; `"IMO1234567"` -> None; `None`, `""`, `"IMO12"` -> None.
4. `test_normalize_mmsi`: `"445114000"` ok; `"3708590000"`, `"6987100"`, `""`, None -> None.
5. `test_parse_keeps_only_vessels_with_sanction_or_shadow`: fixture rows: ORGANIZATION, detained-only, reg.warn-only, poi-only rows are dropped; kept count equals the number of fixture vessel rows tagged sanction or mare.shadow.
6. `test_parse_missing_column_raises`: CSV without `mmsi` column -> `WatchlistError`.
7. `test_build_risk_class`: `sanction` present -> `"sanction"`; `mare.shadow;poi` -> `"shadow_fleet"`; `risk_tags` sorted.
8. `test_build_explodes_multi_mmsi`: Chong Chon Gang -> 2 rows, same entity_id and imo, MMSIs `445114000`, `445117000`.
9. `test_build_flag_multi_is_null`: `kh;ki;kp` row -> `flag is None`, `countries == ["KH","KI","KP"]`; single `kp` -> `"KP"`.
10. `test_build_invalid_mmsi_dropped_and_counted`: `3708590000` row has `mmsi is None`, imo kept, `stats["invalid_mmsi"] == 2` (both bad values).
11. `test_build_invalid_imo_dropped_and_counted`: hand-made row dict with `IMO1234567` and a valid MMSI -> `imo is None`, `stats["invalid_imo"] == 1`, row kept.
12. `test_build_no_identifier_row_dropped`: LIGHT MOON and Unica absent from the df, `stats["no_identifier"] == 2`.
13. `test_build_aliases_exclude_name_and_sorted`: Chong Chon Gang rows have `aliases == ["Tong Hung San"]`; for every row of the df, `name not in aliases`.
14. `test_build_shared_imo_keeps_both_entities`: two fixture entities with one IMO -> both in df.
15. `test_build_schema_and_dtypes`: `df.schema == VESSEL_WATCHLIST_SCHEMA`; no duplicate `(entity_id, imo, mmsi)`; `synthetic` all False.
16. `test_build_below_minimum_raises_sanity`: `min_vessels` above the kept count -> `WatchlistSanityError`.
17. `test_match_kinds`: with the fixture df: (mmsi, imo) both right -> one `mmsi+imo`; mmsi only -> `mmsi`; imo only -> exactly one `imo` match per entity (Chong Chon Gang: `mmsi == "445114000"`); right MMSI with a wrong IMO -> `mmsi`; right IMO with a wrong MMSI -> `imo`; unknown ids -> `[]`; `(None, None)` -> `[]`.
18. `test_match_accepts_imo_prefix_and_ints`: `imo="IMO7937317"` and `imo=7937317`, `mmsi=445114000` work.
19. `test_match_shared_imo_returns_all_entities`: the shared IMO yields exactly two matches with distinct `entity_id`, ordered by `entity_id`.
19b. `test_match_collapses_entity_rows`: Chong Chon Gang given `(445117000, 7937317)` -> one match, `mmsi+imo`, `mmsi == "445117000"`; given `(None, 7937317)` -> one match, `imo`, lowest MMSI; result items are hashable.
20. `test_match_with_prebuilt_index_equals_dataframe`: `match_vessel(build_vessel_index(df), ...) == match_vessel(df, ...)`.
21. `test_synthetic_row`: schema equals `VESSEL_WATCHLIST_SCHEMA`, one row, `synthetic is True`, name `"SYNTHETIC SEC-DEMO"`, `imo_check_digit_ok(imo)`, `match_vessel(synthetic_df, "999000001", "9999993")` -> `mmsi+imo` with `synthetic=True`; constants absent from the real fixture df.
22. `test_write_and_load_roundtrip`: write to `tmp_path`, `load_vessel_watchlist(tmp_path)` equals the df; meta JSON has `license == "CC-BY-NC-4.0"`, `dataset_version`, `retrieved_at`, `csv_sha256`; no `.tmp` files left.
23. `test_load_missing_raises_file_not_found` and `test_load_meta_missing_returns_none`.
24. `test_fetch_follows_redirect_and_reads_resource_by_name`: index lists another resource first, `maritime.csv` second; file and `maritime.version` written to `cache_dir`.
25. `test_fetch_reuses_cache`: second call makes zero requests (MockTransport counts calls).
26. `test_fetch_http_error_raises`: index 500 -> `WatchlistError`; CSV 404 -> `WatchlistError` and no `maritime.csv` left behind (tmp cleaned).
27. `test_cli_exit_codes`: `main(["--data-dir", tmp, "--csv-file", fixture, "--min-vessels", "5"])` -> 0, parquet + meta exist and meta has `vessels_total`, `skipped_no_id`, `vessels_kept`; `--min-vessels 100000` -> 4; `--csv-file` missing -> 3; zero-byte CSV -> 3; header-only CSV -> 4; non-UTF-8 bytes CSV -> 3.
27b. `test_fetch_bad_index_json_raises`: index body `not json` -> `WatchlistError`. Network cases use `monkeypatch` on `httpx.Client` is not needed: only `--csv-file` paths are run through `main`, the fetch path is covered by tests 24-26.

Test command: `uv run pytest tests/detectors/test_vessel_watchlist.py -q`, then the full suite `uv run pytest -q` (the aircraft watchlist tests must still pass).

## Out of scope
- The `watchlist_vessel` detector, AIS ingest (Digitraffic), port zones, events, evidence, schema v1 changes, EventFilter fields, REST/MCP/A2A, alerts app, `--demo-replay-vessel` wiring.
- Name-based or fuzzy matching, `mare.detained` and `reg.warn` vessels, ORGANIZATION rows (owners/operators), ownership graph.
- Refresh scheduling and a re-download flag (to refresh, delete `data/cache/vessels/`).
- Changing `python -m seclayer.watchlist` or re-exporting from `seclayer.watchlist/__init__.py` (the later wiring task may add that).

## Review
CHANGES

Checked and fine: the IMO check digit (weights 7..2 on d1..d6, compare d7) gives valid for 9427366 (146 -> 6), 9467146 (156 -> 6), 7937317 (157 -> 7) and 9999993 (243 -> 3). No import cycle (vessels imports build; build does not import vessels). Atomic write, cache reuse and the parquet/meta layout mirror build.py. The allowed-files list is respected.

1. `match_vessel` is not deterministic enough and returns duplicate entities (F.3-F.4, "Match" example). One entity is exploded into several rows (multi-MMSI), so `match_vessel(df, None, "IMO7937317")` returns two matches for the same `entity_id`. With (mmsi A, imo) it returns "mmsi+imo" for row A and "imo" for row B of the same ship. Ties are broken "by entity_id" only, so two rows of one entity have undefined order. T23 would emit duplicate events for one vessel. Fix: after computing kinds, collapse per `entity_id` and keep the best kind (mmsi+imo > imo > mmsi). Among equal rows pick the lowest `(mmsi, imo)` with nulls last. Then sort by (kind rank, entity_id). Change the "Match" example and tests 17 and 19 to expect one match per entity. Add a test with an entity matched by two rows. State that the returned `mmsi` is the row's own MMSI.
2. Error mapping is incomplete (A.2, B.1, "Errors"). `resp.json()` on a bad index body (ValueError), `UnicodeDecodeError` and `csv.Error` while reading are not `OSError`. They would crash with a traceback instead of exit 3. A zero-byte file makes `DictReader.fieldnames` None and gives "missing column", exit 3, which contradicts "header-only CSV or empty file ... exit 4". Fix: catch `ValueError` and `csv.Error` around the index parse and CSV read and raise `WatchlistError`. Decide for the empty file: either exit 3 (change the text) or treat `fieldnames is None` as zero vessels. Add the case to test 27 or 6.
3. Test 10 and 12 depend on fixture facts that are not guaranteed. Both bad-MMSI rows (`3708590000`, `6987100`) and Unica/LIGHT MOON must carry a `sanction` or `mare.shadow` tag, otherwise `invalid_mmsi == 2` and `no_identifier == 2` fail. State this in the Fixture paragraph. Also say `no_identifier` counts only kept vessels. The spec's own fixture list also contains other no-id rows possibly (Mi Rim, Petrel 1): confirm they have ids, or the count will not be 2.
4. Test 13 is hedged ("if it had an id ... or assert on Chong Chon Gang"). Pick one assertion, for example Chong Chon Gang aliases == ["Tong Hung San"] and a check that no row has its name in its own aliases.
5. `stats["vessels_total"]` is "added by the caller" while `build_vessel_watchlist` does not receive it. Make the contract explicit: `main` sets `stats["vessels_total"]` from `parse_maritime_csv`, and meta includes it. Otherwise meta keys ("plus every key of stats") are ambiguous.

Nits (non-blocking)
- `NamedTuple`, `Sequence`, `Mapping`, `Path`, `datetime`, `Any` are not imported in the interface block; `VesselMatch.risk_tags: list` makes the match unhashable (use a tuple).
- Validate `flag` and `countries` as `^[a-z]{2}$` before uppercasing, so junk never lands in the table.
- An empty `id` is possible only on a malformed row; say such rows are skipped and counted.
- `normalize_mmsi` on ints: say `str(int)` is used and that floats/bools are rejected. MMSI 0 or `000000000` should be None.
- The cache never refreshes; mention in the CLI help that deleting `data/cache/vessels/` forces a fresh download.
- Fixture rows are "copied from the real file": give the implementer a fallback if there is no network (the abbreviated rows in this spec are not enough).
- The risk_class comment "every shadow vessel also carries poi" is incidental; do not rely on it in tests.

### Round 2
APPROVE. Issues 1-5 are resolved: per-entity collapse with a deterministic tie-break and test 19b; ValueError/csv.Error/UnicodeDecodeError mapping and one empty-file behaviour (exit 3) with tests; fixture guarantees stated; test 13 fixed; `vessels_total`/`skipped_no_id` set by `main` and in meta. Nits only:
- Test 27b has a garbled trailing sentence ("Network cases use `monkeypatch` ... is not needed"); tidy it.
- `VesselMatch.risk_tags` is a tuple while the index rows hold lists: say the conversion happens in `match_vessel`.
- Line 165 "returns all of them" should read "one match per entity".
- Say whether kept rows with an empty `id` count toward `min_vessels` (they should not; `vessels_kept` = rows passed to build).

## Deviations
- Spec examples `1234567` (test 2, 3, 11) is a VALID IMO (1*7+2*6+3*5+4*4+5*3+6*2=77, last digit 7). Tests use `1234568` / `IMO1234568` as the invalid value instead; code unchanged.
- `fetch_maritime_csv` also writes `maritime.url` (the CSV url) in the cache dir so `main` can record `csv_url` in the meta (the 3-tuple return stays as specified).
- Fixture is 22 real rows (incl. GEFEST, Blue Nouvelle for the `kh;ki;kp` flag); MMSI 445114000 is listed on both Chong Chon Gang and Blue Nouvelle, so an MMSI query returns two entities (tests 17/18 assert this).
- Test 5 asserts counts computed from the fixture rather than a hard-coded number.
- Round-2 nits applied: `risk_tags` converted to a tuple in `match_vessel`; one match per entity everywhere; rows with an empty id are skipped before the build and do not count toward `min_vessels` (`vessels_kept` = rows passed to build); test 27b is only the bad-index-JSON test.
