# T02 Historical ADS-B ingest: adsb.lol heatmap slots to state-vector Parquet
Status: done
Brief: A CLI and library that downloads only the needed half-hour heatmap slots from the adsb.lol `globe_history_*` release tars with HTTP Range requests (resumable, cached), keeps positions within ~100 km of the monitored airfields, and writes T03-schema state vectors to Parquet. Feeds the backtest (T06) and the airport_disruption detector (T04/T05).

Facts marked **[verified]** were checked by the spec writer or the reviewer on 27-28 Nov 2026 against the real files or APIs (sample file: 2025-09-22 `heatmap/03.bin.ttf`, 13.0 MB, left by T00). **[readsb]** = read from readsb source (`globe_index.c`, `readsb.h`). **[unverified]** = assumption.

## Split (each half fits in about 2 h)
- **T02a (offline):** ground-truth CSV and event presets, plan, heatmap decoder, Parquet store and read API (`scan_history`, `missing_slots`, `data_intervals`), `plan` CLI, synthetic heatmap builder. No network. T04/T05/T06 can start on T02a alone: the read API and the on-disk layout are final in T02a.
- **T02b (network):** release resolution, signed URL handling, tar header walk, resumable Range download, sequential `HistoryFetcher`, `fetch` CLI, `plan --exact`. Depends on T02a.
- Both depend on T01 (`seclayer.config`, `seclayer.models`, `seclayer.airfields`) and on T03 (`seclayer/ingest/__init__.py`, `seclayer/ingest/schema.py`, `seclayer/ingest/writer.py:states_dir`). T02 never creates or edits `ingest/__init__.py` or `schema.py`, and never edits `pyproject.toml`, `uv.lock` or `.gitignore` (dependencies `httpx`, `polars`, `pydantic-settings` are already declared by T01; no `numpy`).

## Goal
`python -m seclayer.ingest.history plan` lists which UTC half-hour slots the backtest needs (event window plus baseline weeks) with estimated MB, and always prints the totals for the `core` and `all` event presets. `python -m seclayer.ingest.history fetch --events core` downloads exactly those slots (about 10-25 MB each instead of 3.4 GB per day), reduces each to the aircraft within `radius_km` of every monitored airfield, and stores small Parquet files. Re-running is cheap: finished slots are skipped without any network access, interrupted downloads resume from the byte where they stopped, and the tar layout of a day is cached. Slots run sequentially (core is about 2.3 GB, a few minutes on a good link).

Honest limits (state them on the metrics slide): the heatmap is a 10 s decimated sample from volunteer feeders, with no track, vertical rate, NIC/NACp, registration or type. Coverage near an airport depends on feeders nearby. The derived Parquet is an ODbL derived database (attribution to adsb.lol, share-alike).

## Files
T02a:
- create: `src/seclayer/ingest/history/__init__.py` (re-exports the public names listed under Interfaces)
- create: `src/seclayer/ingest/history/__main__.py` (`from .cli import main; raise SystemExit(main())`)
- create: `src/seclayer/ingest/history/config.py` (`HistorySettings`)
- create: `src/seclayer/ingest/history/groundtruth.py`
- create: `src/seclayer/ingest/history/plan.py`
- create: `src/seclayer/ingest/history/heatmap.py`
- create: `src/seclayer/ingest/history/store.py`
- create: `src/seclayer/ingest/history/cli.py` (`main`; T02a implements `plan` only, `fetch` exits 2 with "needs T02b")
- create: `src/seclayer/ingest/history/testing.py` (synthetic heatmap builder; T02b extends it)
- create: `backtest/ground_truth.csv` (seed, 9 rows, see Data examples; tracked at the repo root, `backtest/` is not ignored; T06 owns the final content)
- create: `tests/fixtures/history/ground_truth_seed.csv` (byte-identical copy of the seed, used by tests so T06 can change `backtest/ground_truth.csv` freely)
- create: `tests/ingest/test_history_groundtruth.py`, `test_history_plan.py`, `test_history_heatmap.py`, `test_history_store.py`, `test_history_cli.py`

T02b:
- create: `src/seclayer/ingest/history/tar.py`, `github.py`, `fetch.py`
- modify: `src/seclayer/ingest/history/cli.py` (add `fetch`, `plan --exact`)
- modify: `src/seclayer/ingest/history/testing.py` (add `build_tar`, `build_day_tar`, `FakeGitHub`)
- modify: `.env.example` (append `# GITHUB_TOKEN=   optional, raises the GitHub API limit from 60 to 5000 requests per hour`)
- create: `tests/ingest/test_history_tar.py`, `test_history_github.py`, `test_history_download.py`, `test_history_fetch.py`; extend `test_history_cli.py`

## Interfaces

### config.py
```python
class HistorySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SECLAYER_HISTORY_", env_file=".env", env_file_encoding="utf-8",
                                      extra="ignore", env_ignore_empty=True)   # same options as seclayer.config.Settings
    data_dir: Path = Field(default_factory=lambda: get_settings().data_dir)   # resolved
    github_token: SecretStr | None = Field(None, validation_alias="GITHUB_TOKEN")   # plain name, like CDSE_*; only sent to api.github.com
    radius_km: float = 100.0            # 1 <= r <= 300
    pad_hours: float = 1.0              # >= 0; pad before and after the closure window
    baseline_weeks: int = 2             # 0..8; 0 = event slots only
    keep_raw: bool = False              # keep the downloaded .bin.ttf after decoding (off: saves ~6 GB for "all")
    timeout_s: float = 30.0             # httpx read timeout; connect timeout fixed at 10 s
    max_retries: int = 5                # consecutive attempts without progress, per download call
    user_agent: str = "seclayer-history/0.1"   # generic, no personal data
    signed_url_ttl_s: float = 1800.0    # max trusted lifetime of a signed URL (see Behaviour 5)
    signed_url_margin_s: float = 180.0  # re-resolve a signed URL that expires within this many seconds
    # property cache_dir -> data_dir / "cache" / "history"   (releases/, tarindex/, raw/)
```

### groundtruth.py
```python
DEFAULT_GROUND_TRUTH: Path = Path(__file__).resolve().parents[4] / "backtest" / "ground_truth.csv"   # repo root (editable install)
PRESET_CORE: tuple[str, ...] = ("ekch-2025-09-22", "eddm-2025-10-02", "ebbr-2025-11-04")

@dataclass(frozen=True)
class GroundTruthEvent:
    event_id: str                 # unique, ^[a-z0-9][a-z0-9_-]{2,63}$
    airfield: str                 # must be a key of seclayer.airfields.MONITORED
    start: datetime               # UTC aware
    end: datetime                 # UTC aware, > start
    kind: str | None              # "drone" | "balloon" | "other" | None (free text, not validated)
    time_confidence: str | None   # "high" | "medium" | "low" | None
    pad_before_h: float | None    # per-event override of the pad, hours >= 0; None = default
    pad_after_h: float | None

class GroundTruthError(ValueError): ...

def load_ground_truth(path: Path) -> list[GroundTruthEvent]: ...      # file order preserved
def select_events(events: Sequence[GroundTruthEvent], spec: str) -> list[GroundTruthEvent]:
    """spec: 'all' (every event, file order), 'core' (the PRESET_CORE ids, in that order; a missing id raises
    GroundTruthError), or a comma-separated list of event ids (order as given; an unknown id raises GroundTruthError)."""
```
`backtest/ground_truth.csv` columns (UTF-8, header row required, RFC 4180 quoting; blank lines and lines whose first non-blank character is `#` are ignored):

| column | required | meaning |
|---|---|---|
| `event_id` | yes | unique slug, e.g. `ekch-2025-09-22` |
| `airfield` | yes | ICAO code in `MONITORED` (case-insensitive on input, stored uppercase) |
| `start_utc`, `end_utc` | yes | ISO 8601 with `Z` or an explicit offset (`+02:00`), converted to UTC; a naive time is rejected |
| `kind` | no | `drone`, `balloon`, `other` |
| `time_confidence` | no | `high`, `medium`, `low` (news-based times are `medium` or `low`) |
| `pad_before_h`, `pad_after_h` | no | per-event pad in hours, blank = default |
| `source_url`, `notes` | no | read and ignored by T02; T06 uses them |

Unknown extra columns are ignored.

### plan.py
```python
Role = Literal["event", "baseline", "adhoc"]
Status = Literal["todo", "done", "out_of_coverage"]

@dataclass(frozen=True, order=True)
class SlotKey:
    day: date                      # UTC date
    slot: int                      # 0..47; slot NN starts at NN*30 min UTC (slot 38 = 19:00-19:30)
    @property
    def start(self) -> datetime: ...              # UTC aware
    @property
    def end(self) -> datetime: ...                # start + 30 min
    @classmethod
    def from_datetime(cls, t: datetime) -> "SlotKey": ...   # slot containing t (UTC)
    def shifted(self, days: int) -> "SlotKey": ...          # same slot number, day + days

def repo_for(day: date) -> str | None:
    """'adsblol/globe_history_2025' for 2024-12-29..2025-12-30; 'adsblol/globe_history_2026' for 2025-12-31..2026-12-31
    [unverified that the 2026 repo uses the same tag pattern; it exists, with releases up to 2026-11-26]; None outside."""

def estimate_bytes(slot: int) -> int:
    """Rough compressed size of one slot (MB = 10**6): slots 0-11: 13 MB, 12-15: 18, 16-43: 22, 44-47: 17.
    Only three points are measured (13.0 MB at 01:30; 22-24 MB at 19:00 and 20:00); `plan --exact` replaces it by tar sizes."""

def event_slots(ev: GroundTruthEvent, pad_before_h: float, pad_after_h: float) -> list[SlotKey]:
    """Slots overlapping the half-open window [start - pad_before, end + pad_after): slot s is included iff
    s.start < window_end and s.end > window_start. Ascending, no duplicates. The event's own pad columns override the arguments."""

def baseline_keys(key: SlotKey, weeks: int) -> list[SlotKey]:
    """[key.shifted(-7 * k) for k in 1..weeks]: the same UTC slot on the previous same weekdays."""

@dataclass(frozen=True)
class PlanItem:
    key: SlotKey
    roles: frozenset[Role]
    event_ids: tuple[str, ...]            # sorted; events for which this slot is an event or baseline slot
    priority: int                         # 0 = event slot (or adhoc); k >= 1 = nearest baseline week using it
    est_bytes: int
    exact: bool                           # True once est_bytes comes from the tar header
    status: Status

@dataclass(frozen=True)
class PlanTotals:
    n_slots: int; n_todo: int; n_done: int; n_out_of_coverage: int
    n_dates: int; est_bytes_todo: int     # n_dates: distinct UTC dates of all items

@dataclass(frozen=True)
class Plan:
    items: tuple[PlanItem, ...]           # sorted by (priority, day, slot)
    events: tuple[GroundTruthEvent, ...]
    label: str                            # the --events value, or "adhoc"
    pad_hours: float; baseline_weeks: int; radius_km: float
    airfields: tuple[str, ...]            # airfields decoded per slot (default: tuple(MONITORED))
    def totals(self) -> PlanTotals: ...
    def with_exact_sizes(self, sizes: Mapping[SlotKey, int]) -> "Plan": ...   # sets est_bytes, exact=True

def build_plan(events: Sequence[GroundTruthEvent], *, data_dir: Path, label: str = "all", pad_hours: float = 1.0,
               baseline_weeks: int = 2, radius_km: float = 100.0, airfields: Sequence[str] | None = None) -> Plan: ...
def build_adhoc_plan(days: Sequence[date], slots: Sequence[int], *, data_dir: Path, radius_km: float = 100.0,
                     airfields: Sequence[str] | None = None) -> Plan: ...
def parse_slot_spec(spec: str) -> list[int]: ...   # "31-47", "0,1,5", "all"; ValueError outside 0..47
def format_plan(plan: Plan, *, core: Plan | None = None, all_: Plan | None = None) -> str: ...
```

### heatmap.py
```python
MARKER_HEX: int = 0x0E7F7C9D
INDEX_RECORDS: int = 180               # 30 min / 10 s
SOURCE: str = "adsb.lol-history"

class HeatmapFormatError(ValueError): ...

@dataclass(frozen=True)
class DecodeStats:
    records_total: int                  # decompressed bytes / 16
    markers: int                        # 180 on a valid file
    info_records: int
    positions_total: int                # position records before any filtering
    dropped_non_icao: int               # position records with the non-ICAO flag
    dropped_bad_position: int           # lat/lon out of range or exactly (0, 0)
    rows_per_airfield: Mapping[str, int]   # zeros included

def slot_start(day: date, slot: int) -> datetime: ...      # UTC aware; ValueError unless 0 <= slot <= 47
def haversine_km(lat1: float, lon1: float, lat2: "pl.Expr", lon2: "pl.Expr") -> "pl.Expr": ...
    # great-circle distance, R = 6371.0088 km, degrees in; a Polars expression so 770k rows filter vectorised

def decode_heatmap(gz_bytes: bytes, *, day: date, slot: int, airfields: Mapping[str, Airfield],
                   radius_km: float) -> tuple[dict[str, pl.DataFrame], DecodeStats]:
    """gz_bytes: the raw bytes of one heatmap/NN.bin.ttf member. One frame per key of `airfields` (schema == STATE_SCHEMA
    via seclayer.ingest.schema.conform, sorted by (icao24, t), possibly empty). Raises HeatmapFormatError."""
```

### store.py
```python
FORMAT_VERSION: int = 1

def hist_dir(data_dir: Path) -> Path: ...     # states_dir(data_dir) / "hist"   (states_dir from seclayer.ingest.writer)
def slot_dir(data_dir: Path, key: SlotKey) -> Path: ...        # hist/dt=YYYY-MM-DD/slot=NN
def airfield_path(data_dir: Path, key: SlotKey, icao: str) -> Path: ...   # slot_dir/airfield=EKCH.parquet
def meta_path(data_dir: Path, key: SlotKey) -> Path: ...       # slot_dir/_meta.json

class SlotMeta(_Base):                        # seclayer.models._Base (frozen, extra="forbid"); JSON on disk
    format_version: int = FORMAT_VERSION
    day: date
    slot: int
    covered_start: UtcDatetime                # = slot start: time of the first marker (see "Covered range" below)
    covered_end: UtcDatetime                  # = slot start + 30 min: time of the last marker + 10 s
    repo: str                                 # "adsblol/globe_history_2025"
    release_tag: str                          # "v2025.09.22-planes-readsb-prod-0"
    asset_name: str                           # first tar part, e.g. "<tag>.tar.aa"
    radius_km: float
    airfields: dict[str, int]                 # ICAO -> rows written (0 allowed: "processed, nothing near it")
    raw_bytes: int                            # size of the downloaded .bin.ttf
    raw_sha256: str                           # of the downloaded bytes; stays populated even with keep_raw off
    records_total: int
    positions_total: int
    decoded_at: UtcDatetime                   # use as provenance.sources[].retrieved_at

def read_meta(data_dir: Path, key: SlotKey) -> SlotMeta | None:
    """None if missing, unparsable, or format_version != FORMAT_VERSION."""
def is_slot_done(data_dir: Path, key: SlotKey, airfields: Collection[str], radius_km: float) -> bool:
    """meta exists, meta.radius_km == radius_km, set(airfields) <= set(meta.airfields), and for every airfield with
    rows > 0 its parquet file exists."""
def write_slot(data_dir: Path, key: SlotKey, frames: Mapping[str, pl.DataFrame], meta: SlotMeta) -> list[Path]: ...
def scan_history(data_dir: Path, airfield: str, start: datetime, end: datetime) -> pl.LazyFrame:
    """Rows of one airfield with start <= t < end, STATE_SCHEMA columns, sorted by (icao24, t). Reads only
    airfield=<ICAO>.parquet in the slot directories overlapping [start, end) (never .tmp). No files: empty LazyFrame
    with STATE_SCHEMA. Slots that were never fetched are silently absent: use missing_slots / data_intervals."""
def missing_slots(data_dir: Path, airfield: str, start: datetime, end: datetime) -> list[SlotKey]:
    """Slots overlapping [start, end) for which no valid meta lists `airfield`. A processed slot with 0 rows is NOT missing."""
def data_intervals(data_dir: Path, airfield: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """UTC intervals inside [start, end) that are covered by processed slots listing `airfield`. See "Covered range"."""
```
`scan_history` is the history read API for T04/T05/T06, like `scan_states` for live data. Its schema equals T03's `STATE_SCHEMA`, so one detector reads both.

**Covered range (what T04 uses for `data_intervals`).** Each processed slot's `_meta.json` records `covered_start` and `covered_end`, always `slot_start(day, slot)` and `slot_start(day, slot) + 30 min` (the first marker's time and the last marker's time plus 10 s; the decoder verified both against the file). `data_intervals(data_dir, airfield, start, end)`:
1. List the slots overlapping `[start, end)`; keep those where `read_meta` is valid and lists `airfield` (a slot with zero rows for that airfield counts as covered).
2. Take `(meta.covered_start, meta.covered_end)` of each, sorted, merge intervals that touch or overlap, clip to `[start, end)`.
3. Return a list of `(start, end)` UTC datetimes. T04 passes it directly as `data_intervals=`; T06 passes the result of this call for the closure window.
Unfetched slots, slots absent from the archive (`missing_in_archive`) and slots that failed are gaps. Honest limit: "covered" means "the file was processed", not "the feeders near the airfield were up"; T04's `n_samples_ground` and `n_samples_enroute` controls cover that.

### github.py (T02b)
```python
class AssetNotFound(RuntimeError): ...            # no usable release for the day
class GitHubRateLimited(RuntimeError):
    reset_at: datetime | None
class RangeNotSupported(RuntimeError): ...
class DownloadError(RuntimeError): ...            # retries exhausted; the .part file is kept

def tag_for(day: date) -> str:
    """f'v{day:%Y.%m.%d}-planes-readsb-prod-0'  (only the prod release is used; all dates the backtest needs have a complete one)"""

@dataclass(frozen=True)
class ReleaseAsset:
    repo: str; tag: str; day: date
    asset_name: str                  # first tar part: '<tag>.tar.aa', or '<tag>.tar' for days under 2 GB
    first_part_size: int | None      # bytes; None when resolved by probing (API rate limited)
    download_url: str                # https://github.com/{repo}/releases/download/{tag}/{asset_name} (unsigned, stable)

@dataclass(frozen=True)
class SignedUrl:
    url: str
    expires_at: datetime             # UTC

class GitHubClient:
    def __init__(self, settings: HistorySettings, client: httpx.Client, *,
                 clock: Callable[[], datetime] = utcnow, sleep: Callable[[float], None] = time.sleep) -> None: ...
    def resolve_release(self, day: date) -> ReleaseAsset: ...      # disk cache, then API, then probe
    def signed_url(self, asset: ReleaseAsset, *, force: bool = False, avoid: str | None = None) -> SignedUrl: ...

class RangeReader:
    def __init__(self, gh: GitHubClient, asset: ReleaseAsset, settings: HistorySettings, *,
                 sleep: Callable[[float], None] = time.sleep) -> None: ...
    def read(self, start: int, length: int) -> bytes:
        """Range bytes=start..start+length-1; exactly `length` bytes or raises. Same retry rules as download_to."""
    def download_to(self, start: int, length: int, dest: Path, *,
                    on_bytes: Callable[[int], None] | None = None) -> int:
        """Resumable download of one member to dest. Returns the number of bytes fetched in THIS call. See Behaviour 7."""
```

### tar.py (T02b)
```python
BLOCK: int = 512
MAX_HEADERS: int = 400
HEATMAP_RE = re.compile(r"^(?:\./)?heatmap/(\d{2})\.bin\.ttf$")

class TarFormatError(ValueError): ...

@dataclass(frozen=True)
class TarMember:
    name: str; typeflag: str; size: int; header_offset: int
    @property
    def data_offset(self) -> int: ...        # header_offset + 512
    @property
    def next_offset(self) -> int: ...        # data_offset + ceil(size / 512) * 512

def parse_header(block: bytes, header_offset: int) -> TarMember | None:
    """None for an all-zero block (end of archive). TarFormatError on a checksum mismatch."""

@dataclass(frozen=True)
class HeatmapIndex:
    slots: Mapping[int, tuple[int, int]]     # slot -> (data_offset, size) inside the first tar part
    headers_read: int

def walk_heatmap_index(read: Callable[[int, int], bytes]) -> HeatmapIndex: ...
```

### fetch.py (T02b)
```python
SlotStatus = Literal["fetched", "skipped_done", "missing_in_archive", "out_of_coverage", "failed"]

@dataclass(frozen=True)
class SlotResult:
    key: SlotKey
    status: SlotStatus
    bytes_downloaded: int
    rows: Mapping[str, int]                  # per airfield, empty unless fetched
    error: str | None
    elapsed_s: float

@dataclass(frozen=True)
class FetchSummary:
    results: tuple[SlotResult, ...]
    bytes_downloaded: int
    elapsed_s: float
    @property
    def ok(self) -> bool: ...                # no "failed" result

class HistoryFetcher:
    def __init__(self, settings: HistorySettings, *, client: httpx.Client | None = None,
                 airfields: Mapping[str, Airfield] | None = None,        # default MONITORED
                 clock: Callable[[], datetime] = utcnow, sleep: Callable[[float], None] = time.sleep) -> None: ...
    def exact_sizes(self, plan: Plan) -> dict[SlotKey, int]: ...          # day context per distinct day of todo items; slots absent from the archive omitted
    def fetch_slot(self, key: SlotKey) -> SlotResult: ...
    def fetch_plan(self, plan: Plan, *, progress: Callable[[SlotResult, int, int], None] | None = None) -> FetchSummary: ...
    def close(self) -> None: ...             # closes the client only if the fetcher created it
```

### cli.py
```
python -m seclayer.ingest.history plan  [selection] [--exact]
python -m seclayer.ingest.history fetch [selection] [--keep-raw] [--dry-run]

selection (both subcommands):
  --ground-truth PATH     default DEFAULT_GROUND_TRUTH (<repo root>/backtest/ground_truth.csv); a "file not found" error prints the resolved path
  --events SPEC           core | all | id[,id...]  (plan default: all; fetch: required unless --date)
  --pad-hours F           default settings.pad_hours (1.0)
  --baseline-weeks N      default settings.baseline_weeks (2)
  --date YYYY-MM-DD       repeatable; ad-hoc mode, ground truth is not read; needs --slots
  --slots SPEC            "31-47", "0,1,5", "all" (inclusive, 0..47)
  --radius-km F  --data-dir PATH  --log-level LEVEL
```
`def main(argv: Sequence[str] | None = None) -> int`. Exit codes: 0 success; 1 at least one slot `failed`; 2 bad arguments, unreadable or invalid ground truth, unknown event id, a core id missing from the file, `fetch` without `--events` and without `--date` (message: `pass --events core|all (core is about 2.3 GB)`); 3 GitHub unusable (rate limited with no fallback, or no network for the first request); 130 interrupted (`KeyboardInterrupt` is caught in `main` only to print "interrupted, rerun to resume"; partial `.part` files are kept). `fetch --dry-run` prints the plan and exits 0 without any network access. `plan --exact` is the only `plan` mode that uses the network (about 15 lines in the CLI: `plan.with_exact_sizes(fetcher.exact_sizes(plan))`).

## Behaviour

### 1. The heatmap file format (decoding contract)
Source: `heatmap/NN.bin.ttf` inside the daily tar, NN = 00..47 (slot NN covers `NN*30 min` to `+30 min` UTC). Derived from readsb `globe_index.c` and checked on the real sample **[verified]**.

1. The member is a **gzip** stream (magic `1f 8b`) despite the `.ttf` name. Decompressed it is an array of 16-byte little-endian records `<Iiihh`: byte offset 0 `hex` u32, 4 `lat` i32, 8 `lon` i32, 12 `alt` i16, 14 `gs` i16. The decompressed size is a multiple of 16 (sample: 14,693,488 bytes = 918,343 records).
2. **Records 0..179 are an index.** `index[i].hex` is the record number of the i-th marker (sample: 180, 7353, 13532, ...); other fields are zero. **[verified: equal to the real marker positions for all 180 entries]**
3. From record 180 the file is 180 **slices**. Each slice starts with a **marker** record `hex == 0x0E7F7C9D`. Its start time in ms since the epoch is `(int64(lat) << 32) | uint32(lon)`; its `alt` is the interval, 10000. The first marker (record 180) equals the slot start (sample: 1758504600000 = 2025-09-22T01:30:00Z for slot 03), and consecutive markers differ by exactly 10000 ms. **[verified]** A real position cannot collide with the marker value: valid addresses use bits 0-24 and the address type bits 27-31.
4. Between two markers there are **info records** and **position records**, in the order readsb wrote them.
   - **Info record** iff `lat >= 2**30` as a signed int32 (`lat == (1 << 30) | squawk_decimal`). **Do not test "bit 30 of lat" with a mask on the signed value**: every negative latitude has bit 30 set in two's complement; on the sample that mistake classifies 218,572 records as info instead of the correct 144,414 **[verified]**. Info fields: squawk decimal = `lat - 2**30`, whose four decimal digits are the octal squawk digits (`562` means `0562`, max 7777); callsign = bytes 8..15 of the record (the raw bytes of `lon`, `alt`, `gs`), ASCII padded with spaces or NUL (**[verified]** `b'N999HE  '`, `b'ENY4188 '`); address = `hex & 0xFFFFFF`; the info record's `hex` carries no address-type bits (**[verified]**, 0 of 144,414) but can carry the non-ICAO flag (281 in the sample).
   - **Position record** otherwise. `hex`: bits 0-23 ICAO24, bit 24 non-ICAO flag (`MODES_NON_ICAO_ADDRESS`, **[readsb]**), bits 27-31 address type. `lat`, `lon` in 1e-6 degrees. `alt` in 25 ft units; `-123` = on ground, `-124` = unknown (**[readsb]**). `gs` in 0.1 kt; `-1` = invalid.
   - Polars `Expr` has no `>>`: compute the address type as `(hex // 2**27) % 32` and the non-ICAO flag as `(hex // 2**24) % 2 == 1` (or derive both in the `array` stage).
   - Address type to `pos_type` string (names and numbers from readsb `readsb.h` **[verified]**): 0 `adsb_icao`, 1 `adsb_icao_nt`, 2 `adsr_icao`, 3 `tisb_icao`, 4 `jaero`, 5 `mlat`, 6 `other`, 7 `mode_s`, 8 `adsb_other`, 9 `adsr_other`, 10 `tisb_trackfile`, 11 `tisb_other`, 12 `mode_a`, 13 and anything else `unknown`. The sample contains types 0, 1, 2, 3, 5, 8, 9, 10, 11.
5. Each aircraft has at most one position per slice (**[verified]**: 0 duplicates), so no de-duplication is needed.
6. **Time resolution.** A position's `t` is its slice start (10 s grid). The true observation time lies roughly 0-10 s after `t` (from the writer logic, not measured).
7. readsb leaves out non-ICAO addresses that are on the ground. Not stored at all: track, vertical rate, NIC/NACp, registration, type, geometric altitude.

### 2. `decode_heatmap` step by step
1. Decompress with `gzip.decompress`; `gzip.BadGzipFile`, `EOFError`, `zlib.error` become `HeatmapFormatError("not a valid gzip stream: ...")` (a truncated download fails here: gzip checks CRC and length).
2. Check: length multiple of 16, at least 180 records. On a big-endian host call `byteswap()` on the arrays.
3. Read the fields without numpy: `u = array.array("I")`, `i = array.array("i")`, `h = array.array("h")`, each `frombytes(raw)` (assert itemsize 4, 4, 2). `hex = u[0::4]`, `lat = i[1::4]`, `lon = i[2::4]`, `alt = h[6::8]`, `gs = h[7::8]`; build Polars columns with `pl.Series(name, arr.tolist(), dtype=...)` (UInt32, Int32, Int32, Int16, Int16). **[verified: this layout decodes the sample in about 0.4 s]**
4. Markers: rows `>= 180` with `hex == MARKER_HEX`. Exactly 180, the first at record 180, and `hex[:180]` equals the marker record numbers. `marker_ms[0] == slot_start(day, slot)` in ms and all differences are 10000, else `HeatmapFormatError`; the message contains the word `slot` when the first time is wrong (this catches a wrong tar member).
5. `slice_idx = cumsum(is_marker) - 1` over records from 180 on; `t = marker_ms[slice_idx]` as `Datetime("ms", "UTC")`.
6. Info records: `lat >= 2**30` and not a marker. Position records: all other non-marker rows from 180 on. Count both in the stats.
7. Drop positions with the non-ICAO flag (non-ICAO addresses, including TIS-B pseudo addresses; T03 drops the same; sample: 1,478), counted in `dropped_non_icao`. Drop positions with `lat` outside ±90e6, `lon` outside ±180e6, or `lat == 0 and lon == 0`, counted in `dropped_bad_position` (0 in the sample).
8. Convert: `icao24 = format(hex & 0xFFFFFF, "06x")`; `lat/lon = raw / 1e6` (Float64); `pos_type` from the address type; `source = "adsb.lol-history"`.
   - **Sentinel mapping (confirmed against the real sample and readsb `globe_index.c`):** raw `alt == -123` (on ground; 75,697 records) gives `on_ground = True` and `alt_baro_ft = null`. Raw `alt == -124` (altitude unknown; 414 records) gives `alt_baro_ft = null` and `on_ground = False`; `False` means "not reported on the ground", not "known airborne". Raw `gs == -1` (invalid; 13,437 records) gives `gs_kt = null`; any negative `gs` gives null. `on_ground` is never null.
   - `alt_baro_ft = alt * 25` unless `alt` is -123 or -124, or the result is outside -2000..60000 (then null; the sample has junk up to 99,000 ft, and 2,059 legitimate negative altitudes down to -1000 ft are kept). `alt_geom_ft = null`. The heatmap `alt` is barometric when valid and geometric otherwise, and the file does not say which: the column means "baro, or geometric fallback".
   - `gs_kt = gs / 10` (Float32); null when `gs < 0` or the value exceeds 1500 kt (the sample has 1445 kt junk).
   - `track_deg`, `baro_rate_fpm`, `registration`, `type_code`, `nic`, `nacp`: null. Nothing is derived.
9. Join callsign and squawk from info records. **First drop info records with the non-ICAO flag** (`(hex // 2**24) % 2 == 1`; a non-ICAO info record whose low 24 bits equal a real ICAO24 must not hand its callsign or squawk to that aircraft). Then keep only info records of ICAO24s that have a retained position. Clean each: `squawk` = `format(decimal, "04d")` if all four digits are 0-7 and the value is not 0, else null (0 means "no squawk known"; a real 0000 cannot be told apart and is treated as unknown); `callsign` = `rstrip` NUL and space, kept only if it matches `^[\x21-\x7e]{1,8}$` and is not all `0`, else null. Per icao24, a position takes the **latest info record that precedes it in file order** (`join_asof` on the record number, `by=icao24`, strategy `backward`); a position before the aircraft's first info record takes that first record (`forward` fallback, coalesced).
10. For each airfield: keep positions with `haversine_km(airfield.lat, airfield.lon, lat, lon) <= radius_km` (no bounding-box prefilter; 774k rows times 7 airfields is cheap). A position within range of two airfields (EBBR and EBLG are about 70 km apart) appears in both frames. `conform()` each frame, sort by `(icao24, t)`.
11. Return `(frames, DecodeStats)`.

### 3. Store (`store.py`)
Layout under `Settings.data_dir` (T03 live data uses `states/dt=…/hour=…`; `scan_states` builds explicit `dt=/hour=` paths, so the two never collide):
```
<data_dir>/states/hist/dt=2025-09-22/slot=38/
    airfield=EKCH.parquet      # STATE_SCHEMA, zstd, only airfields with rows > 0
    _meta.json                 # SlotMeta; written LAST, its presence means "this slot is processed"
<data_dir>/cache/history/
  releases/<tag>.json          # ReleaseAsset (cached forever: releases are immutable)
  tarindex/<tag>.json          # {"asset_name", "first_part_size", "slots": {"00": [data_offset, size], ...}}
  raw/dt=2025-09-22/38.bin.ttf # downloaded slot, deleted after decoding unless keep_raw; 38.bin.ttf.part while downloading
```
`write_slot(data_dir, key, frames, meta)`:
1. Create `slot_dir`. If `read_meta` returns a meta with the same `radius_km`, the written meta's `airfields` is `existing.airfields | meta.airfields` (new values win), so decoding a subset never forgets other airfields; if the radius differs, delete all `airfield=*.parquet` of the slot first and keep only the new set.
2. For each airfield in `frames`: rows > 0 gives `airfield=X.parquet`, written to a hidden `.airfield=X.parquet.tmp` with `with open(tmp, "wb") as f: df.write_parquet(f, compression="zstd"); f.flush(); os.fsync(f.fileno())`, then `os.replace` (same recipe as T03's writer). Rows == 0 writes no file and removes a stale file of that airfield.
3. Write `_meta.json` the same way, last. A crash before this leaves orphan parquet files and no meta: the slot counts as not done and is redone.
4. Return the parquet paths. Readers never read `.tmp` files.

### 4. Ground truth and plan
1. `load_ground_truth`: parse with `csv.DictReader` after dropping blank and `#` lines; validate each row per the table; `GroundTruthError("<file>:<line>: <reason>")` on the first problem (missing required column, unknown airfield, naive or unparsable time, `end <= start`, duplicate `event_id`, bad pad).
2. `build_plan`:
   - For each event: pads = event override else `pad_hours`; `event_slots` gives the event slots (priority 0, role `event`). For each event slot and `k` in `1..baseline_weeks`, `key.shifted(-7*k)` is a baseline slot (role `baseline`, priority `k`). Baselines are aligned in UTC (see Notes for T05).
   - Merge by `SlotKey`: `roles` union, `event_ids` sorted union, `priority` the minimum (an event slot of one event that is a baseline slot of another has priority 0 and both roles).
   - Status: `out_of_coverage` if `repo_for(day)` is None; else `done` if `is_slot_done(data_dir, key, airfields, radius_km)`; else `todo`. `airfields` defaults to `tuple(MONITORED)`: every fetched slot is decoded for all seven airfields, so a later event at another monitored airfield never needs a second download of the same slot.
   - `est_bytes = estimate_bytes(slot)`, `exact=False`. Sort by `(priority, day, slot)`: event slots first, then baseline week 1, week 2.
3. `build_adhoc_plan`: one item per `(day, slot)`, role `adhoc`, priority 0, no event ids, same status rules, `label="adhoc"`.
4. `format_plan(plan, core=..., all_=...)` prints a header line, one line per run of consecutive slots with the same `(label, day, status)` (`label` is `event`, `baseline1`..`baselineN` from `priority`, or `adhoc`), and then **three total lines**: `TOTAL <plan.label>: ...`, `TOTAL core: ...`, `TOTAL all: ...`, each `N slots on D dates; T todo, X done; ~M MB (estimate)` (decimal MB, integer; `(exact)` instead of `(estimate)` when every item has `exact=True`; items with `exact=False` print `~` before their MB). The CLI builds the `core` and `all` plans from the same ground-truth file with the current pad, weeks and radius, for both `plan` and `fetch` (before downloading). If the selection is `adhoc`, the ground truth is still read for the core/all lines when the file exists, otherwise those lines are omitted.

### 5. Release resolution (`github.py`, T02b)
`resolve_release(day)`:
1. `repo = repo_for(day)`; None raises `AssetNotFound("outside the covered range")` with no request.
2. Cache `cache_dir/releases/<tag>.json`: a hit returns at once with no request. Only successful resolutions are cached.
3. API: `GET https://api.github.com/repos/{repo}/releases/tags/{tag_for(day)}` with `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, and `Authorization: Bearer <token>` only if `github_token` is set. 404 raises `AssetNotFound`. 200: the first part is the asset named `<tag>.tar.aa`, or `<tag>.tar` when that is the only part (**[verified]** 2025-09-22: `.tar.aa` = 2,000,000,000 bytes, `.tar.ab` = 1,457,669,120 bytes; a plain `.tar` name returns 404 for that day); `first_part_size` is its `size`.
4. Rate limit: HTTP 403 or 429 with `x-ratelimit-remaining: 0` (unauthenticated limit: 60 per hour). Fallback is a probe: `HEAD https://github.com/{repo}/releases/download/{tag}/{tag}.tar.aa` with `follow_redirects=False`; a 302 resolves the asset with `first_part_size=None` (log WARNING "GitHub API rate limited; probing asset, size unchecked"); a 404 tries `.tar`; still 404 raises `AssetNotFound`. A rate-limited probe raises `GitHubRateLimited(reset_at)` from `x-ratelimit-reset`.
5. Cache and return.

`signed_url(asset, force=False, avoid=None)`:
1. In-memory cache keyed by `asset.download_url`. Return it while `expires_at - clock() > signed_url_margin_s` and `force` is false.
2. Otherwise `HEAD asset.download_url`, `follow_redirects=False`. **[verified]** github.com answers `302` and `Location` is a `release-assets.githubusercontent.com/...` URL. 404 raises `AssetNotFound`; a 200 (no redirect) uses `download_url` itself.
3. **GitHub reuses the same signed URL until it nears expiry** (**[verified by the reviewer]**: two HEADs 10 minutes apart returned the identical URL, `se` about 60 minutes after `skt`), and T00 measured only about 35 minutes of validity, less than `se`. Therefore `expires_at = min(se, first_seen_at + signed_url_ttl_s)` where `se` is the query parameter `se=2026-11-28T00:05:56Z` of `Location` (else AWS-style `X-Amz-Date` plus `X-Amz-Expires`, else no `se` bound) and `first_seen_at` is the clock time at which this exact URL string was first returned by a HEAD in this process (kept in a dict `url -> first_seen_at`; a new string gets `first_seen_at = now`).
4. `force=True` with `avoid=<failed url>`: HEAD again; if the returned URL equals `avoid`, `sleep(30)` and HEAD again, up to `max_retries` times, then raise `DownloadError("signed URL not renewed")`. A different URL is returned at once.

### 6. Tar walk (`tar.py`, T02b)
Header block (512 bytes) fields used: name `[0:100]` (NUL-terminated, utf-8), size `[124:136]` (octal ASCII), checksum `[148:156]`, typeflag `[156]`. The ustar `prefix` field is never used. **[verified]** The archive is GNU format (`ustar  \0`); the first member is the directory `./` (typeflag `5`, size 0), then `./LICENSE-ODbL.txt`.
1. `parse_header(block, off)`: an all-zero block gives `None`. Checksum: sum of all 512 bytes with bytes 148..155 counted as spaces, compared with the octal value in 148..155 (accept the signed-byte sum too); mismatch raises `TarFormatError("bad checksum at offset ...")`, which catches a misaligned walk.
2. `walk_heatmap_index(read)`: `off = 0`; loop at most `MAX_HEADERS` times (more raises `TarFormatError`):
   - `block = read(off, 512)`; fewer than 512 bytes raises `TarFormatError("truncated")`; `m = parse_header(...)`; `None` ends the walk.
   - If `HEATMAP_RE` matches `m.name` and typeflag is `0` or NUL: record `slots[int(NN)] = (m.data_offset, m.size)`. Every other member (directories, pax `x`/`g`, GNU `L`/`K`, files) is just skipped via `next_offset`.
   - Stop when the name (leading `./` stripped) starts with `traces/`, or 48 slots are known.
   - `off = m.next_offset`.
3. Each step reads only 512 bytes; **file data is never read during the walk**, so the cost is about 57 tiny requests per day (**[verified]**). The walk follows header to header because the heatmap members are in shuffled order and the tar has no central index. The heatmaps lie in the first 0.8 GB of the 2 GB first part, so members never cross the part boundary (**[verified]**).
4. Fewer than 48 slots when `traces/` is reached is allowed; the fetcher reports the missing ones as `missing_in_archive`.
5. Cache `cache/history/tarindex/<tag>.json`; valid when its stored `first_part_size` equals the resolved one (or either is None).

### 7. Download (`RangeReader`, T02b)
1. Every request is `GET <signed url>` with `Range: bytes=a-b` and `Accept-Encoding: identity`, streamed with `response.iter_raw(256 KiB)` so a transparent decode can never change the byte count. The response must be `206`; `Content-Range: bytes a'-b'/total` must have `a' == a`; `total` must equal `asset.first_part_size` when that is known; the body must be exactly `b - a + 1` bytes. A `200` raises `RangeNotSupported` (never retried: a full-file body would be 2 GB).
2. `download_to(start, length, dest)`: the working file is `dest.with_name(dest.name + ".part")`. Size `n` of an existing `.part`: `n > length` means delete it and start at 0; `n == length` skips the request and goes to the rename; `n < length` resumes at `start + n`. Chunks are appended; `on_bytes(len)` per chunk; `fsync` before `os.replace(part, dest)`; the rename happens only when the size equals `length`.
3. Retry loop with a counter `attempt` that **resets to 0 whenever a chunk arrives** (only consecutive attempts without progress count; at most `max_retries`, then `DownloadError`, `.part` kept). Delay `min(30, 2**attempt)` s via the injected `sleep`. Retried: `httpx.TransportError`, `httpx.TimeoutException`, 5xx, a short body (resume from the bytes on disk). `429` waits for `Retry-After` (integer seconds, capped at 60). `400`, `401`, `403` from the signed host mean "URL expired or revoked": `signed_url(asset, force=True, avoid=<failed url>)` and retry; a renewed URL that again answers 403 counts as a failed attempt. A URL that expires mid-stream is harmless (the host checks it per request): the next resume re-resolves.
4. Timeouts: connect 10 s, read `timeout_s`; no overall timeout.
5. `read(start, length)` is the same request without a file (used for 512-byte headers).

### 8. `HistoryFetcher` (T02b)
A per-day context `DayContext(asset, reader, index)` is created once per day: `gh.resolve_release(day)`, a `RangeReader`, and the tar index (cache or `walk_heatmap_index(reader.read)`, then cached).

`fetch_slot(key)`:
1. If `is_slot_done(data_dir, key, airfields, radius_km)`: return `skipped_done`. **No network access happens before this check.**
2. `repo_for(key.day)` is None: `out_of_coverage`.
3. `ctx = day_context(key.day)`; `AssetNotFound` becomes a `failed` result with the message (the run continues with other days).
4. `key.slot` not in `ctx.index.slots`: `missing_in_archive` (WARNING, not stored, not an error).
5. Raw file `cache/history/raw/dt=…/NN.bin.ttf`. If it exists with exactly `size` bytes (a previous run died before decoding): reuse it. Else `reader.download_to(data_offset, size, raw_path)`.
6. `decode_heatmap(raw_path.read_bytes(), ...)`. On `HeatmapFormatError`: delete the raw file and its `.part`, download once more from scratch, decode again; a second failure gives a `failed` result (other slots continue).
7. Build `SlotMeta` (`covered_start = key.start`, `covered_end = key.end`, `raw_sha256` of the downloaded bytes, `decoded_at = clock()`, release info from the asset) and call `write_slot`. Delete the raw file unless `keep_raw`.
8. Return `fetched` with bytes downloaded, per-airfield rows and elapsed time.

`fetch_plan(plan, progress)`: run `fetch_slot` for every item with status `todo`, sequentially, in plan order; call `progress(result, n_finished, n_total)` after each. `exact_sizes(plan)`: for each distinct day of `todo` items, build the day context and return `{key: size}` for plan slots present in the index.

### 9. CLI
`plan`: select events (`select_events` of the loaded file, default `all`), `build_plan`; build the `core` and `all` plans the same way; with `--exact` replace sizes by `exact_sizes`; print `format_plan`; exit 0.
`fetch`: same selection (`--events` or `--date` required, else exit 2); print `format_plan` first; `--dry-run` stops here. Otherwise `fetch_plan`; progress line per slot on stderr: `[ 12/123] 2025-09-22 slot 38 19:00Z  fetched   22.3 MB   4.1 s  EKCH=1296 EDDM=0 ...`; final summary (counts per status, MB, elapsed, failed slots with errors); exit 1 if any failed. A second invocation with the same arguments prints `skipped_done` for finished slots and downloads only the rest.

### Notes for T05
- **Baselines are aligned in UTC.** Airline schedules follow local time, so across the 26 Oct 2025 clock change a baseline slot is one local hour off. This hits EBBR 4 Nov (baseline 21 Oct is CEST, 28 Oct is CET) and EYVI 30 Oct. The orchestrator accepted this; compare hour-of-day carefully and state it as a limit.
- **Overlapping airfields.** A point within range of two airfields is stored in both. On 4 Nov both EBBR and EBLG were closed and in one slot the 100 km frames hold 765 and 808 rows that overlap heavily. Filter to a tighter radius (about 30-40 km) or assign each point to the nearest airfield before counting; the stored `lat`/`lon` allow this without a re-download. The 100 km storage radius does not change.
- **Coverage.** Use `data_intervals` (or `missing_slots`) to tell "no data" from "closed"; a slot with zero rows is covered.
- **Time grid.** History is a 10 s grid with about one step of jitter; live data (T03) is about 15 s.

## Data examples

**Ground truth seed** (`backtest/ground_truth.csv`, from `docs/research/data-sources.md` §2; times are news-based, plus or minus 30 min or more, hence `medium` or `low`):
```csv
event_id,airfield,start_utc,end_utc,kind,time_confidence,source_url,notes
ekch-2025-09-22,EKCH,2025-09-22T18:30:00Z,2025-09-22T22:30:00Z,drone,medium,https://www.aljazeera.com/news/2025/9/22/copenhagen-airport-shut-after-sighting-of-unidentified-drones,ops suspended about 20:26 CEST
engm-2025-09-22,ENGM,2025-09-22T22:00:00Z,2025-09-23T01:20:00Z,drone,medium,https://www.aljazeera.com/news/2025/9/22/copenhagen-airport-shut-after-sighting-of-unidentified-drones,sources differ on the start
eddm-2025-10-02,EDDM,2025-10-02T20:18:00Z,2025-10-03T03:00:00Z,drone,high,https://www.munich-airport.de/press-drone-sighting-at-munich-airport-35709068,minute-level airport timeline
eddm-2025-10-03,EDDM,2025-10-03T19:30:00Z,2025-10-04T05:00:00Z,drone,low,https://www.aljazeera.com/news/2025/10/4/munich-airport-resumes-operations-after-more-drone-sightings-halted-flights,end time +/- 2 h
ebbr-2025-11-04,EBBR,2025-11-04T19:00:00Z,2025-11-04T22:15:00Z,drone,medium,https://www.brusselstimes.com/belgium/1825792/brussels-airport-shut-down-after-drone-sighting,two suspensions
eblg-2025-11-04,EBLG,2025-11-04T19:00:00Z,2025-11-05T02:00:00Z,drone,low,https://www.brusselstimes.com/belgium/1825792/brussels-airport-shut-down-after-drone-sighting,03:00 CET reopening from one report
eyvi-2025-10-04,EYVI,2025-10-04T19:16:00Z,2025-10-05T01:50:00Z,balloon,low,https://global.espreso.tv/military-news-vilnius-airport-shuts-down-after-25-balloons-from-belarus-breach-airspace,airport site gives a conflicting end
eyvi-2025-10-25,EYVI,2025-10-25T18:30:00Z,2025-10-26T00:30:00Z,balloon,medium,https://www.lrt.lt/en/news-in-english/19/2727069/lithuanian-airports-shut-three-times-over-weekend-due-to-smugglers-balloons,about 6 h
eyvi-2025-10-30,EYVI,2025-10-30T18:00:00Z,2025-10-30T20:45:00Z,balloon,medium,https://www.lrt.lt/en/news-in-english/19/2730510/vilnius-airport-temporarily-closes-again-over-threat-from-smuggler-balloons,restrictions extended to 23:05 UTC
```
`PRESET_CORE` = the EKCH 22 Sep, EDDM 2 Oct and EBBR 4 Nov events (rows 1, 3, 5).

**Plan totals** for this seed with the defaults (pad 1 h, 2 baseline weeks, per-slot estimates), computed with the rules above:

| selection | event slots | baseline slots | total slots | UTC dates | estimate |
|---|---|---|---|---|---|
| `core` (3 events) | 41 | 82 | **123** | **12** | about 2,340 MB (2.3 GB) |
| `all` (9 events) | 121 | 242 | **363** | **33** | about 6,546 MB (6.5 GB) |
| one event `ekch-2025-09-22` | 12 | 24 | 36 | 3 | 747 MB |
| old defaults (pad 3 h, 4 weeks), `all` | 177 | 648 | 825 | 50 | about 14,856 MB (a flat 20 MB per slot would give 16.5 GB) |

Per core event: EKCH 12 event slots (22 Sep slots 35-46), EDDM 18 (2 Oct slots 38-47 plus 3 Oct slots 0-7), EBBR 11 (4 Nov slots 36-46). The core baselines do not overlap each other. Shared slots are counted once in `all` (ENGM and EKCH share a day, EBBR and EBLG share a day, the two Munich events overlap).

**`plan --events ekch-2025-09-22`** (nothing fetched yet):
```
Plan: 1 event (ekch-2025-09-22), pad +/-1.0 h, baseline 2 weeks, radius 100 km, decode EKCH ENGM EDDM EBBR EBLG EYVI LKPR
label      date        slots  (UTC)         n  est MB  status
event      2025-09-22  35-46  17:30-23:30  12    ~249  todo
baseline1  2025-09-15  35-46  17:30-23:30  12    ~249  todo
baseline2  2025-09-08  35-46  17:30-23:30  12    ~249  todo
TOTAL ekch-2025-09-22: 36 slots on 3 dates; 36 todo, 0 done; ~747 MB (estimate)
TOTAL core: 123 slots on 12 dates; 123 todo, 0 done; ~2340 MB (estimate)
TOTAL all: 363 slots on 33 dates; 363 todo, 0 done; ~6546 MB (estimate)
```
The event window 18:30-22:30 with pad 1 h is 17:30-23:30, which overlaps slots 35..46 (slot 47, starting 23:30, is excluded: the window is half-open). Per week: slots 35-43 at 22 MB plus 44-46 at 17 MB = 249 MB. Baseline week 1 of `2025-09-22 slot 38` is `2025-09-15 slot 38`.

**Decode of the real sample** (`2025-09-22 slot 03`, 13,026,973 bytes, 918,343 records, EKCH, 100 km), verified: `DecodeStats(records_total=918343, markers=180, info_records=144414, positions_total=773569, dropped_non_icao=1478, dropped_bad_position=0, rows_per_airfield={"EKCH": 392, ...})`; the 392 EKCH rows belong to 6 aircraft (`452101`, `45fe49`, `45fe4a`, `45fe4b`, `4aca83`, `89618c`). Example rows:

| icao24 | t (UTC) | lat | lon | alt_baro_ft | gs_kt | callsign | squawk | on_ground | pos_type |
|---|---|---|---|---|---|---|---|---|---|
| 4aca83 | 2025-09-22T01:30:00.000Z | 55.63298 | 12.679388 | 225 | 145.9 | NSZ2913 | 6015 | false | adsb_icao |
| 4aca83 | 2025-09-22T01:30:10.000Z | 55.62616 | 12.668818 | 50 | 148.8 | NSZ2913 | 6015 | false | adsb_icao |
| 45fe4b | 2025-09-22T01:30:00.000Z | 55.611832 | 12.65754 | null (raw -123) | null (raw -1) | null | null | true | adsb_icao_nt |

`4aca83` has raw `alt = 9`, `gs = 1459`, address type 0; `45fe4b` is a ground vehicle (`alt = -123`, `gs = -1`, address type 1, info record present but empty, squawk 0). Other columns (`track_deg`, `baro_rate_fpm`, `registration`, `type_code`, `alt_geom_ft`, `nic`, `nacp`) are null; `source = "adsb.lol-history"`.

**Release and signed URL** (2025-09-22): tag `v2025.09.22-planes-readsb-prod-0`, assets `...tar.aa` (2,000,000,000 bytes) and `...tar.ab`; `HEAD https://github.com/adsblol/globe_history_2025/releases/download/v2025.09.22-planes-readsb-prod-0/v2025.09.22-planes-readsb-prod-0.tar.aa` gives `302`, `Location: https://release-assets.githubusercontent.com/github-production-release-asset/...?...&se=2026-11-28T00%3A05%3A56Z&...`.

**On-disk result of one slot:**
```
data/states/hist/dt=2025-09-22/slot=38/airfield=EKCH.parquet
data/states/hist/dt=2025-09-22/slot=38/_meta.json
{"format_version":1,"day":"2025-09-22","slot":38,
 "covered_start":"2025-09-22T19:00:00Z","covered_end":"2025-09-22T19:30:00Z",
 "repo":"adsblol/globe_history_2025","release_tag":"v2025.09.22-planes-readsb-prod-0",
 "asset_name":"v2025.09.22-planes-readsb-prod-0.tar.aa","radius_km":100.0,
 "airfields":{"EKCH":1296,"ENGM":0,"EDDM":0,"EBBR":0,"EBLG":0,"EYVI":0,"LKPR":0},
 "raw_bytes":22400000,"raw_sha256":"…","records_total":1500000,"positions_total":1200000,
 "decoded_at":"2026-11-28T09:12:03Z"}
```
(The row figures are illustrative magnitudes.)

**Read API:**
```python
lf = scan_history(data_dir, "EKCH", datetime(2025,9,22,18,0,tzinfo=UTC), datetime(2025,9,22,23,0,tzinfo=UTC))
gaps = missing_slots(data_dir, "EKCH", start, end)       # [] once slots 36..45 are processed
data_intervals(data_dir, "EKCH", start, end)             # [(2025-09-22T18:00Z, 2025-09-22T23:00Z)] when 36..45 are processed
# with slot 40 missing: [(18:00Z, 20:00Z), (20:30Z, 23:00Z)]
```

## Errors and edge cases
- **Format errors (`HeatmapFormatError`):** not gzip or truncated gzip; size not a multiple of 16; fewer than 180 records; marker count != 180 or first marker not at record 180; index differs from marker positions; marker spacing != 10000 ms; first marker time != slot start (message contains `slot`). `slot_start` raises `ValueError` for a slot outside 0..47.
- **Empty slot:** a valid file with no position near an airfield writes no parquet for it and records `rows = 0` in the meta; `scan_history` returns an empty LazyFrame with `STATE_SCHEMA`; the slot counts as covered.
- **Two airfields in range:** stored in both files; consumers summing over airfields must not double count.
- **Done check is exact:** a different `radius_km`, or an airfield not in `meta.airfields`, makes the slot `todo` again (with `keep_raw` the raw file is reused).
- **Corrupt or partial raw file:** wrong size means resume; correct size but bad gzip means one clean re-download.
- **Signed URL expiry:** margin before use, `min(se, first_seen + ttl)`, `force`/`avoid` renewal after 400/401/403; the cache is in memory only, so a new run always resolves again.
- **GitHub API limit (60 per hour unauthenticated):** release resolutions are cached on disk forever; `all` needs at most 33 calls, `core` 12. After exhaustion the asset is probed directly (size unchecked).
- **Network drop mid-slot or Ctrl-C:** the `.part` file stays; rerun resumes at the exact byte.
- **Disk:** raw files are deleted after decoding (peak about 25 MB). Output is a few KB to a few hundred KB per slot and airfield.
- **Slot absent in the archive:** `missing_in_archive`, no meta; every run reports it again (cheap, the index is cached); `missing_slots` and `data_intervals` show it as a gap.
- **Concurrency:** one `fetch` process per `data_dir` is assumed; readers see only complete files (atomic replace, meta last).

**Open questions (defaults used above; the orchestrator or user decides):**
1. Volume at the venue: fetch `core` first (about 2.3 GB), then `all` (6.5 GB). `fetch` refuses to run without `--events`.
2. UTC-aligned baselines are one local hour off across 26 Oct 2025 (accepted; see Notes for T05). A local-time alignment needs a time zone per airfield, which `Airfield` lacks.
3. `keep_raw` is off. If on, adding a monitored airfield costs no download, at about 6.5 GB of disk for `all`.
4. The `globe_history_2026` tag pattern is assumed to equal the 2025 one **[unverified]**.
5. `scan_history` takes one airfield per call; a multi-airfield variant can be added later without a layout change.

## Tests
No network in any test. HTTP goes through `httpx.MockTransport` (`FakeGitHub`), time through injected `clock`/`sleep`, files through `tmp_path`. Fixtures are synthesized by `seclayer/ingest/history/testing.py`:
```python
@dataclass(frozen=True)
class HmPos:  slice: int; icao24: int; lat: float; lon: float; alt: int = 100; gs: int = 1500; addrtype: int = 0; non_icao: bool = False   # raw units: alt in 25 ft, gs in 0.1 kt
@dataclass(frozen=True)
class HmInfo: slice: int; icao24: int; squawk: int = 1000; callsign: bytes = b"TEST1   "; non_icao: bool = False
def build_heatmap(day: date, slot: int, positions: Sequence[HmPos] = (), infos: Sequence[HmInfo] = (), *,
                  n_slices: int = 180, gzipped: bool = True, first_marker_offset_ms: int = 0) -> bytes: ...
    # index (180 records = record numbers of the markers), then per slice: marker, infos, positions; <Iiihh little-endian;
    # marker lat/lon = high/low 32 bits of the ms time, alt = 10000; info lat = 2**30 | squawk, lon/alt/gs = the 8 callsign bytes
# T02b:
def build_tar(members: Sequence[tuple[str, bytes]]) -> bytes: ...   # ustar via tarfile, names as given (e.g. "./heatmap/03.bin.ttf"), two zero blocks at the end
def build_day_tar(day: date, heatmaps: Mapping[int, bytes], order: Sequence[int] | None = None) -> bytes: ...
    # ./ dir, ./LICENSE-ODbL.txt, ./README.txt, ./acas/acas.csv.gz, ./heatmap/NN.bin.ttf in the given order, ./traces/ab/trace_full_xxxxab.json
class FakeGitHub:   # callable handler for httpx.MockTransport; `requests: list[RecordedRequest]` (method, url, Range header, status)
    # API tags endpoint (JSON, 404 otherwise, rate-limit switch), HEAD download URL -> 302 with a signed URL (a settable sequence of
    # URLs and `se` values), GET with Range -> 206 + Content-Range, one-shot options: drop_after_bytes, flip_byte_at (absolute tar offset),
    # forbid_url (403 for that URL)
```

### T02a (15 tests, plus one optional)
`tests/ingest/test_history_groundtruth.py` (3)
- `test_load_valid_seed`: the fixture seed gives 9 events in file order; `ekch-2025-09-22` has `start == 2025-09-22T18:30Z`, `airfield == "EKCH"`, `kind == "drone"`; an extra CSV with `2025-09-22T20:30:00+02:00` and `ekch` gives `18:30Z` and `EKCH`; extra columns, comments and blank lines are ignored.
- `test_invalid_rows_rejected` (parametrized): naive time, `end <= start`, unknown airfield (`EGLL`), duplicate `event_id`, missing required column, negative pad: `GroundTruthError` whose text contains the line number.
- `test_select_events_presets`: `core` returns the three `PRESET_CORE` ids in order; `all` returns 9; `"eddm-2025-10-03,ekch-2025-09-22"` returns those two in that order; an unknown id raises; `core` against a file lacking one of the ids raises `GroundTruthError`.

`tests/ingest/test_history_plan.py` (4)
- `test_slot_and_event_slots`: `SlotKey(date(2025,9,22), 38).start == 2025-09-22T19:00Z`, `.end == 19:30Z`, `from_datetime(18:59:59Z)` is slot 37; EKCH seed event with pad 1 h gives 12 slots from `(2025-09-22, 35)` to `(2025-09-22, 46)`; `pad_hours=3` gives 20 slots (first 31, last `(2025-09-23, 2)`); the window end exactly on a slot boundary excludes the slot starting there; per-event pad columns override the default.
- `test_baseline_keys`: `(2025-09-22, 38)` with 4 weeks gives `09-15, 09-08, 09-01, 08-25` all slot 38; `(2025-09-23, 0)` week 1 is `(2025-09-16, 0)`.
- `test_plan_merge_priority_sort_status`: two events sharing slots give one item with both `event_ids`; an event slot that is another event's baseline keeps priority 0 and both roles; order is event slots, then baseline1, then baseline2, each by day and slot; after `write_slot` with a meta covering all `MONITORED` at radius 100 those items are `done`, with `radius_km=80` or a meta missing an airfield they are `todo`; a 2023 event gives `out_of_coverage` items excluded from `est_bytes_todo`.
- `test_seed_plan_totals_and_format`: the fixture seed with defaults: `core` 41 event + 82 baseline = 123 slots on 12 dates, 2,340,000,000 bytes; `all` 121 + 242 = 363 slots on 33 dates, 6,546,000,000 bytes; old defaults (`pad_hours=3, baseline_weeks=4`, `all`) 177 + 648 = 825 slots on 50 dates; one event `ekch-2025-09-22`: 36 slots on 3 dates, 747 MB; `estimate_bytes(3) == 13e6`, `estimate_bytes(38) == 22e6`, `estimate_bytes(47) == 17e6`; `format_plan` for the EKCH event prints the grouped lines and the three `TOTAL` lines of the Data example.

`tests/ingest/test_history_heatmap.py` (5, plus one optional)
- `test_basic_row_and_sentinels`: one aircraft near EKCH (`alt=9, gs=1459`, slice 0, slot 3) gives `alt_baro_ft == 225`, `gs_kt == 145.9` (Float32 tolerance), `lat`/`lon` within 1e-6, `t == 2025-09-22T01:30:00Z` (slice 17 gives `+170 s`), `on_ground False`, `source == "adsb.lol-history"`, `pos_type == "adsb_icao"`, and `track_deg`, `registration`, `type_code`, `nic`, `nacp`, `alt_geom_ft`, `baro_rate_fpm` null; raw `alt=-123` gives `on_ground True` and null altitude; `-124` gives null altitude and `on_ground False`; `100` gives 2500; `-4` gives -100; `3960` (99,000 ft) gives null; `gs=-1` null, `gs=14453` null, `gs=4563` gives 456.3; address types 1, 5, 10 give `adsb_icao_nt`, `mlat`, `tisb_trackfile`, 31 gives `unknown`; output schema equals `STATE_SCHEMA`, sorted by `(icao24, t)`.
- `test_negative_latitude_is_not_info`: a position at lat -33.9 near a custom `Airfield("YSSY", ..., -33.9461, 151.1772, ...)` is kept as a position, and `stats.info_records` does not count it (the signed-bit regression); a crafted record with `lat == 2**30` counts as info.
- `test_info_join_and_cleaning`: info in slice 2 (`AB1`, squawk 1234): positions in slices 0, 2, 5 all get `AB1`/`"1234"` (slice 0 by backfill, 5 by forward fill); a second info in slice 4 (`CD2`) changes slice 5 and later only; squawk decimal 562 gives `"0562"`, 7777 gives `"7777"`, 1289 gives null, 0 gives null; callsign `b"RYR12AB "` gives `"RYR12AB"`, 8 NUL bytes, `b"00000000"`, `b"AB CD   "`, non-ASCII bytes give null.
- `test_drops_and_format_errors`: a position with the non-ICAO flag is dropped (`stats.dropped_non_icao == 1`); **a non-ICAO info record whose low 24 bits equal a real aircraft's ICAO24 (callsign `EVIL1`, squawk 7700) does not change that aircraft's callsign or squawk**; lat 91.0, lon 181.0 and exactly (0, 0) are dropped (`dropped_bad_position == 3`); `HeatmapFormatError` for: not gzip, gzip of 15 bytes, gzip of 100 records, `n_slices=179`, a broken index, `first_marker_offset_ms=10000` (message contains `slot`), a gzip with the last 10 bytes removed.
- `test_radius_and_two_airfields`: points 99.9 km and 100.2 km due north of EKCH: the first is kept and the second dropped at `radius_km=100`, both kept at 101 (`haversine_km` of 0.9 degrees of latitude is 100.08 km +/- 0.05); a point at (50.77, 4.96) appears in both the EBBR and EBLG frames; an airfield with nothing near it gives an empty frame with `schema == STATE_SCHEMA` and `rows_per_airfield[icao] == 0`; stats counts (records, 180 markers, info and position counts) match the synthetic input.
- `test_real_sample_optional`: skipped unless env `SECLAYER_T00_HEATMAP_SAMPLE` points to the T00 file (`.../t00/peek/03.bin.ttf`); for `2025-09-22` slot 3: `records_total == 918343`, `markers == 180`, `info_records == 144414`, `positions_total == 773569`, `dropped_non_icao == 1478`, `dropped_bad_position == 0`, the EKCH frame has 392 rows and 6 distinct `icao24`.

`tests/ingest/test_history_store.py` (2)
- `test_write_scan_missing_and_data_intervals`: `write_slot` for slots 36, 37 and 39 (EKCH rows in 36 and 37, none in 39, so 39 has only a meta): files under `states/hist/dt=2025-09-22/slot=NN/`, `airfield=EKCH.parquet` reads back equal with `STATE_SCHEMA`, no `.tmp` left, meta parses with `covered_start`/`covered_end` equal to the slot boundaries; `scan_history` over 18:00-20:00 returns the rows of 36 and 37 only, sorted, cut at the range edges; a range crossing midnight reads slots `(day, 47)` and `(day+1, 0)`; no data returns an empty LazyFrame with `collect_schema() == STATE_SCHEMA`; `missing_slots` over 18:00-20:30 is `[38, 40]` (39 is covered with zero rows); `data_intervals` over 18:00-20:30 is `[(18:00Z, 19:00Z), (19:30Z, 20:00Z)]`, i.e. 36-37 merged, 38 gap, 39 covered, 40 gap, and clipped to the range; a monkeypatched `os.replace` failing on `_meta.json` leaves the slot not done and listed as missing.
- `test_is_slot_done_conditions`: true when radius equal and airfields covered; false for a different radius, an extra airfield, a deleted parquet file with rows > 0, a corrupt meta, `format_version` 99; writing EKCH then EDDM merges both airfields into one meta; writing with another radius drops stale parquet files; rewriting the same slot is idempotent.

`tests/ingest/test_history_cli.py` (1 in T02a)
- `test_plan_smoke`: `main(["plan", "--ground-truth", seed, "--events", "ekch-2025-09-22", "--data-dir", tmp])` returns 0 and prints `TOTAL ekch-2025-09-22: 36 slots on 3 dates`, `TOTAL core: 123 slots on 12 dates` and `TOTAL all: 363 slots on 33 dates`; `--events nonsense` returns 2; `fetch` without `--events` returns 2 with the hint.

### T02b (14 tests)
`tests/ingest/test_history_tar.py` (3)
- `test_parse_header_fields`: a header built by `build_tar` for `./heatmap/03.bin.ttf` gives name, size and offsets; an all-zero block gives `None`; flipping one byte raises `TarFormatError`.
- `test_walk_finds_48_shuffled_and_stops_at_traces`: a day tar with 48 tiny heatmap members in shuffled order, preceded by the `./` directory, LICENSE, README and acas: `slots[s]` data offsets slice the exact bytes of each member from the tar; every `read` call has length 512 and strictly increasing offsets, and the call count equals the number of members before `traces/`; a tar with 40 heatmaps then `traces/` returns 40 slots.
- `test_walk_truncated_and_runaway`: a read returning fewer than 512 bytes raises `TarFormatError`; more than `MAX_HEADERS` members without `traces/` raises.

`tests/ingest/test_history_github.py` (5)
- `test_resolve_and_cache`: the API lists `.tar.aa` and `.tar.ab`: `asset_name` is the `.aa`, `first_part_size == 2000000000`; headers `Accept` and `X-GitHub-Api-Version` are sent, `Authorization` only with a token and never to the signed host; the cache file exists and a second call makes zero requests; a 404 raises `AssetNotFound`; a 2023 date raises with no request.
- `test_rate_limited_api_falls_back_to_probe`: 403 with `x-ratelimit-remaining: 0` leads to a HEAD probe, `first_part_size is None`, a WARNING is logged; a rate-limited probe raises `GitHubRateLimited` with `reset_at`.
- `test_signed_url_expiry`: `se=2026-11-28T00%3A05%3A56Z` and a fake clock: `expires_at = min(se, first_seen + 1800 s)` (a URL first seen 40 minutes before `se` expires at `first_seen + 30 min`); a call inside the margin returns the cached URL with no HEAD, a call past `expires_at - margin` issues one HEAD.
- `test_403_reresolve_requires_new_url`: the signed host answers 403 for URL A; the fake returns A again on the first forced HEAD, then B; `signed_url(force=True, avoid=A)` sleeps 30 s once (recorded by the injected `sleep`) and returns B; the read then succeeds; if the fake keeps returning A for `max_retries` HEADs, `DownloadError` is raised.
- `test_range_validation`: `read(100, 512)` sends `Range: bytes=100-611` and `Accept-Encoding: identity` and returns the 512 bytes; a `200` response raises `RangeNotSupported`; a `Content-Range` starting elsewhere, or with a total different from `first_part_size`, raises `DownloadError`.

`tests/ingest/test_history_download.py` (2)
- `test_resume_from_part_file`: a `.part` with the first 1000 bytes: the request is `Range: bytes=<start+1000>-<end>`, the final file equals the source bytes and `.part` is gone; a `.part` longer than `length` is deleted and the download restarts at `start`; a `.part` of exactly `length` bytes is renamed with no request.
- `test_retry_after_dropped_connection`: the server cuts after 4000 bytes once, then serves the rest: the retry resumes at `start+4000`, the recorded sleep is `1` s (counter reset after progress), the final bytes equal the source; constant 503 raises `DownloadError` after `max_retries` and keeps the `.part`.

`tests/ingest/test_history_fetch.py` (4)
- `test_fetch_end_to_end_exact_bytes`: a `FakeGitHub` day with slots 36..39 (EKCH positions in 37 and 38) and an ad-hoc plan: parquet and meta exist, rows match the synthetic input, `meta.raw_sha256` equals the sha256 of the served member bytes, raw files are deleted, summary `ok`; the sum of `Range` lengths in the request log equals the 512-byte header reads plus the sizes of the fetched members (no byte of other slots or of `traces/`); `exact_sizes` returns the member sizes.
- `test_second_run_makes_zero_requests`: rerunning the same plan gives `skipped_done` for all slots and `len(fake.requests) == 0`; a new slot of the same day in a third run does not call the API or re-walk headers (no 512-byte reads).
- `test_corrupt_gzip_redownloaded_once`: `flip_byte_at` corrupts slot 37 on the first serve: the raw file is deleted and fetched again, success on the second; if corrupt both times the result is `failed` and the other slots are still `fetched`; a raw file of full size left by a crash is reused without a data request.
- `test_missing_slot_and_missing_release`: a day tar without slot 39: `missing_in_archive` and the other slots fetched; a second day with a 404 release: its slots `failed`, the first day unaffected; summary `ok` is false only for the `failed` one.

`tests/ingest/test_history_cli.py` (1 added in T02b)
- `test_fetch_dry_run_makes_no_request`: the transport raises on any request; `fetch --events core --dry-run` returns 0 and prints the plan; `fetch --events core` with all slots processed returns 0 and prints `skipped_done` lines.

Done when `uv run pytest tests/ingest/test_history_*.py` passes (T02a: the offline files; T02b: all files). One manual smoke test is required of the T02b implementer, at most once, about 25 MB: `python -m seclayer.ingest.history fetch --date 2025-09-22 --slots 38 --data-dir /tmp/t02smoke`, then `scan_history` for EKCH over 19:00-19:30 returns rows from several aircraft; rerunning the same command downloads nothing.

## Out of scope
- Trace JSON files (`traces/`), NIC/NACp, registration and type (a full-day download would be needed; deferred with `gnss_interference`); `acas/acas.csv.gz`.
- Baseline computation, holding or diversion detection (T04/T05); the final content of `backtest/ground_truth.csv` (T06).
- Local-time (DST-aware) baseline alignment, resampling history to the live 15 s rate, compaction of the per-slot Parquet files.
- The `staging` release variant and stub detection, parallel downloads, a download budget or stop event, `plan --json`, an `--airfield` filter, base-256 tar sizes, a part-boundary check.
- Live data (T03), airplanes.live or any other provider, OpenSky history.
- Cross-process locking for `fetch`, a GUI, bandwidth throttling, checksum verification against GitHub (`raw_sha256` is recorded for provenance only).
- Editing `pyproject.toml`, `uv.lock`, `.gitignore`, `ingest/__init__.py` or `ingest/schema.py`.

## Review
Verdict: CHANGES

Reviewer: fresh agent, 28 Nov 2026. Everything below was checked by running code or requests, not by reading the spec alone.

**What I verified and found correct (no change needed)**
- Decoder against the real sample (`t00/peek/03.bin.ttf`, scratch decoder in `scratchpad/t02-review/dec.py`): 918,343 records, 180 markers, first marker 1758504600000, spacing exactly 10000 ms. Info records with `lat >= 2**30`: 144,414. Positions: 773,569. Non-ICAO positions: 1,478. Sentinels: `alt == -123` is 75,697 records, `alt == -124` is 414, `gs == -1` is 13,437, no `gs < -1`. EKCH within 100 km is 392 rows. All match the spec. EBBR 765 and EBLG 808 rows in the same slot. 2,059 positions have a negative `alt` that is not a sentinel (down to -1000 ft), and the -2000 ft floor keeps them correctly.
- readsb `globe_index.c` confirms: info record `hex` is the bare address with no type bits (0 of 144,414 have bits 25-31 set), the slot number is `NN*30 min` UTC, the marker's `alt` is the interval, and the `index[i].hex` rule.
- Tar layout (one HEAD plus one 2 KB Range read): GNU format (`ustar  \0`), first member is the directory `./` (typeflag `5`, size 0), then `./LICENSE-ODbL.txt`. So `HEATMAP_RE` with the optional `./` and the `traces/` stop after stripping `./` are right. The walk stops about 0.8 GB into the 2 GB first part, so split parts and members spanning the 2 GB boundary cannot occur for heatmaps. Pax and `L`/`K` skipping is harmless extra safety.
- Interfaces match the committed code: `states_dir`, `STATE_SCHEMA`, `conform`, `models._Base`, `UtcDatetime`, `utcnow`, `Airfield`, `MONITORED`, `get_settings().data_dir`. `states/hist/dt=*/slot=*` cannot collide with T03: `scan_states` builds explicit `dt=/hour=` paths and nothing else globs `states/`.
- Resume is idempotent: meta is written last, `write_slot` merges airfields, stale files are removed. One gap is in issue 6.

**Issues, by severity**

1. **BLOCKER: the orchestrator decisions are not in the spec.** The spec still carries the old defaults and location. Apply all of these consistently (Files, Interfaces, CLI, Behaviour, Data examples, Tests, Open questions):
   - Ground truth lives at `backtest/ground_truth.csv`, tracked at the repo root. Replace every `data/ground_truth.csv` (Files, CLI default `--ground-truth`, Data examples, Out of scope). Delete the `.gitignore` modify line and open question 1. `.gitignore` is not touched, and `backtest/` is not ignored. Keep the fixture copy `tests/fixtures/history/ground_truth_seed.csv`.
   - `pad_hours` default is 1.0 (settings, `build_plan`, CLI, `plan` example). `baseline_weeks` default is 2. `keep_raw` stays off (already so). Rewrite the "Plan totals" paragraph and open question 2.
   - Replace `--event ID` with `--events` taking `core`, `all` or a comma-separated list of ids (unknown id exits 2). Define the constant `PRESET_CORE = ("ekch-2025-09-22", "eddm-2025-10-02", "ebbr-2025-11-04")` in `groundtruth.py`. If the file lacks one of those ids, exit 2.
   - `plan` (and `fetch` before downloading) always prints two total lines, `TOTAL core: ...` and `TOTAL all: ...`, in addition to the line for the current selection. Both are computed from the ground-truth file with the current pad, weeks and radius.
   - `fetch` with no `--events` and no `--date` must exit 2 with a hint ("pass --events core|all"), so nobody starts a 6.5 GB run by accident. `plan` defaults to `all`.
   - **Required numbers (I computed them with the spec's own `estimate_bytes` and rules; use them in the example and tests):**
     - core, pad 1 h, 2 baseline weeks: 41 event slots + 82 baseline = **123 slots, 12 UTC dates, about 2,340 MB = 2.3 GB**. Per event: EKCH 12 slots (22 Sep slots 35-46), EDDM 18 slots (2 Oct slots 38-47 plus 3 Oct slots 0-7), EBBR 11 slots (4 Nov slots 36-46). There is no overlap between the baselines.
     - all 9 seed events, same defaults: 121 event slots, **363 slots, 33 dates, about 6,550 MB**.
     - old defaults (pad 3, 4 weeks) still give 177 / 825 / 50 dates (about 14.9 GB at the per-slot estimates, 16.5 GB at a flat 20 MB). Keep one test that pins this.
   - Update the tests that hard-code the old numbers:
     - `test_event_slots_ekch_default` becomes 12 slots, first (2025-09-22, 35), last (2025-09-22, 46). Add an explicit `pad_hours=3` variant that gives the old 20.
     - `test_seed_plan_totals` uses the numbers above.
     - The CLI and format tests for one EKCH event: 12 event + 24 baseline = **36 slots on 3 dates, about 747 MB**. Drop the old "100 slots on 10 dates" and "3.3 min" figures.
   - Put the DST note in a "Notes for T05" block (not only in open question 3): baselines are aligned in UTC, so across 26 Oct 2025 they are one local hour off. This hits EBBR 4 Nov (baseline 21 Oct is CEST, 28 Oct is CET) and EYVI 30 Oct.

2. **HIGH: scope is about twice what fits in 2 h each.** The Tests section lists roughly 60 tests for T02a and 55 for T02b, against the brief's 12-15 each. `FakeGitHub` with truncation, corruption, expiry and rate-limit modes is a project by itself. Cut as follows, and state the final list in the spec:
   - **T02a (about 14 tests):** groundtruth 3 (valid seed, offset/naive/end<=start rejected parametrized, preset ids); plan 4 (slot and event-slot windows, baseline keys, merge and sort, totals core/all); heatmap 5 (basic row with sentinels, negative latitude is not info, info join and squawk/callsign cleaning, non-ICAO/bad-position drops, radius and two-airfield); store 2 (write/scan/missing_slots with meta last, `is_slot_done` conditions). The CLI test is one `plan` smoke. Keep the optional real-sample test. Drop the rest (module entry point, JSON shape, parse-slot-spec details, adhoc split, `test_live_scan_unaffected`).
   - **T02b (about 14 tests):** tar 3 (header fields, walk finds 48 shuffled and stops at `traces/`, truncated/runaway); github 5 (resolve and cache, rate-limit probe, `se=` parse, 403 re-resolve, Range 200 raises); download 2 (resume from `.part`, retry after a dropped connection); fetch 4 (end to end with exact-bytes check, second run makes zero requests, corrupt gzip re-downloaded once, missing slot); CLI 1 (`--dry-run` makes no request).
   - **Drop features, not just tests:** the `staging` variant and the stub check (all needed dates have a complete prod release; this removes the `variant` field and 4 tests); base-256 size parsing; the part-boundary check; `jobs` parallelism, `stop` event, `max_bytes` budget and the thread-safety tests (core is 2.3 GB, which is about 2-4 min on a good link, so run slots sequentially; `--events core|all` and `--baseline-weeks` already bound the volume); `plan --json` and `plan_to_json`; the `--airfield` filter; `plan --exact` may stay if it is under 30 lines (it is what gives the "estimated GB" a real number), otherwise cut it. `exit 130` handling is just letting `KeyboardInterrupt` propagate with the `.part` files kept.

3. **HIGH: signed-URL refresh can loop on the same URL (observed).** I issued two HEADs 10 minutes apart: both returned the identical signed URL (`skt=05:24:37Z`, `se=06:25:17Z`, `se` about 60 min after `skt`). GitHub reuses the URL until it nears expiry. T00 measured only about 35 minutes of validity, less than `se`. So `signed_url(force=True)` after a 403 may return the same dead URL, and the rule "a second consecutive 403 raises `DownloadError`" would abort a good run. Fix in §5 and §7:
   - Compute `expires_at = min(se, first_seen_at + signed_url_ttl_s)` (ttl 1800 s), not `se` alone.
   - After a 403, `force=True` must return a URL different from the failed one. If the HEAD returns the same string, `sleep` 30 s and HEAD again, up to `max_retries`, and only then raise `DownloadError`.
   - Add a unit test: the fake returns the same URL twice, then a new one.
   - In `download_to`, a URL that expires mid-stream is not a problem (Azure checks it per request). The next resume simply re-resolves.

4. **MEDIUM: non-ICAO info records leak into the join (§2 step 9).** The sample has 281 info records with bit 24 set (non-ICAO addresses). Step 9 joins on `hex & 0xFFFFFF`, so a non-ICAO info record whose low 24 bits equal a real ICAO24 would hand its callsign and squawk to that aircraft. There are 0 collisions in this sample, but the rule is not safe. Fix: drop info records with `hex & 0x1000000` before the join, and make `test_non_icao_dropped` craft exactly that collision.

5. **MEDIUM: download robustness details (§7).**
   - Send `Accept-Encoding: identity` and stream with `iter_raw()`, so a transparent decode can never change the byte count.
   - Verify the total in `Content-Range` (`/2000000000`) against `first_part_size` when known.
   - A `.part` longer than `length` must be deleted and restarted. The spec only covers `n < length` and `n == length`.
   - Reset the retry counter whenever a chunk arrives, otherwise 5 attempts total on a flaky link kills a long resume.

6. **LOW: Polars has no `>>` on `Expr` (polars 2.2.0 here).** The text says "address type bits 27-31". Tell the implementer to use `// 2**27` and `% 32`, or derive `addrtype` and the non-ICAO flag in the `array` stage. Use `(hex // 2**27) % 32` for the type name.

7. **LOW: airfield overlap and the 100 km radius.** The decoder behaviour (a point within range of two airfields is stored in both) is correct. But on 4 Nov both EBBR and EBLG were closed, and in one slot the 100 km frames hold 765 and 808 rows that overlap heavily. Add a "Notes for T05" line: filter to a tighter radius (about 30-40 km) or assign each point to the nearest airfield before counting. The stored `lat`/`lon` allow that without a re-download. Do not change the 100 km storage radius.

8. **LOW:** the `--ground-truth` default is relative to the current directory. Resolve it against the repo root (`Path(__file__).resolve().parents[4] / "backtest" / "ground_truth.csv"`) or print the resolved path in the "file not found" error. In the data example, `_meta.json` `asset_name` is fine. State once that `SlotMeta.raw_sha256` stays populated even with `keep_raw` off.

Re-review is not needed if items 1-3 are applied literally. Items 4-8 can be folded in by the writer without another round.

## Deviations
T02a (implementer, 28 Nov 2026):
- **Speed cap.** The spec says `gs_kt` is null above 1500 kt but also says the sample's 1445 kt junk is dropped and its test expects `gs=14453` to give null. These disagree (1445.3 < 1500). Implemented the cap as 1400 kt (`_GS_MAX_KT` in `heatmap.py`) so the test and the stated intent hold. The real sample has raw gs values from 6000 to 11453 (600-1145 kt), which are still kept; revisit if T05 wants a stricter cap.
- **Order of radius filter and info join.** Decode filters positions per airfield first, then joins callsign and squawk on the survivors only (same result as the spec's join-then-filter, less work). Info records are chosen by "has an info record before it in file order; else the first one after it" using the info record itself, not by value, so an earlier info record with an invalid callsign is not overridden by a later valid one.
- **Extra public names.** `plan.slots_overlapping(start, end)` (shared by `event_slots`, `scan_history`, `missing_slots`, `data_intervals`). `SlotKey` validates `0 <= slot <= 47` in `__post_init__`. `plan` also accepts `--exact`, which exits 2 with "plan --exact needs T02b".
- **TOTAL lines.** When the selected plan's label is already `core` or `all`, `format_plan` prints that total once instead of repeating it, so `plan --events core` shows two TOTAL lines. If the ground truth lacks a `core` id, the extra `TOTAL core` line is omitted with a stderr warning (the selected plan still errors with exit 2 when it needs `core`).
- **`fetch` in T02a.** It validates the selection (exit 2 with the `--events core|all` hint), prints the plan, and exits 2 with "fetch needs T02b" (including `--dry-run`).
- `plan` default log level is WARNING (`--log-level`).

T02b (implementer, 28 Nov 2026):
- **`fetch_plan` runs every plan item**, not only `todo` ones: finished slots come back as `skipped_done` (no network), `out_of_coverage` ones are reported as such. This is what makes "a second invocation prints skipped_done" true; `progress` totals count all items.
- **Extra exception `GitHubUnavailable`** (no network or an unexpected HTTP answer from GitHub). Like `GitHubRateLimited` it propagates out of `fetch_plan`/`exact_sizes` and the CLI exits 3; `AssetNotFound`, `DownloadError`, `RangeNotSupported` and `TarFormatError` become `failed` slot results.
- **`plan --exact`** replaces sizes of the selected plan only; the `core` and `all` TOTAL lines stay estimates (exact sizes for 33 days would cost about 1,900 header reads).
- **`GitHubClient.client`** is a public attribute (the `RangeReader` streams through it). A day whose release cannot be resolved is remembered in memory for the rest of the run so its other slots do not repeat the API call.
- **Forced signed-URL refresh** sleeps between HEADs only while attempts remain (`max_retries` HEADs in total, `max_retries - 1` sleeps). A forced URL that answers 403 again counts as one failed attempt, as specified.
- **`testing.py`** also has `make_settings`, `synthetic_heatmaps` and `RecordedRequest`; fake bodies are streamed (`SyncByteStream`) because a mock response built from `content=` cannot be read with `iter_raw`. The fake tars are ustar, the real ones are GNU.
- **Smoke fetch** (real network, once): `fetch --date 2025-09-22 --slots 35` downloaded 23.0 MB in 8.6 s and wrote 3,079 EKCH rows (59 aircraft); the rerun made 0 network calls.
