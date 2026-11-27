# T09 Evidence store
Status: done
Brief: `seclayer.evidence`: a content-addressed file store for event evidence (track GeoJSON, watchlist-hit JSON, PNG image chips, coverage JSON). It produces `Evidence` objects exactly as in CLAUDE.md §4.2 and reads them back for REST `GET /v1/events/{id}/evidence/{ev_id}` (T11) and MCP `get_evidence` (T12).

## Goal
- Store evidence bytes under `Settings.evidence_dir` at a path derived from their SHA-256, so the same bytes are stored once, writes are atomic, and tampering is detectable.
- Return a validated `seclayer.models.Evidence` (`id, kind, uri, sha256, source, captured_at`) from every `put_*` call.
- Define the `uri` scheme (the Contract keeps `uri` opaque; this spec picks the format).
- Build deterministic track GeoJSON from a state-vector DataFrame (T03 schema), downsampled to at most 500 points per track, so its hash is stable.
- Read evidence back with integrity checking: `open(evidence) -> (bytes, media_type)` and `verify(evidence) -> bool`.

Implementation target: well under 2 h. No network, no FastAPI, no MCP, no Pillow. The Contract is unchanged (no change to the `Evidence` fields).

## Files
- create: `src/seclayer/evidence/__init__.py` (re-exports the public API below)
- create: `src/seclayer/evidence/canonical.py` (`canonical_json_bytes`, `iso_ms`)
- create: `src/seclayer/evidence/track.py` (`build_track_geojson`, `EmptyTrackError`)
- create: `src/seclayer/evidence/store.py` (`EvidenceStore`, URI helpers, errors, `number_evidence`, `find_evidence`)
- create: `tests/evidence/test_evidence_store.py`, `tests/evidence/test_evidence_track.py` (unique basenames: T01 already has `tests/test_store.py` and there is no `tests/__init__.py`, so a same-named file would break pytest collection; do not add `__init__.py` files)
- modify: none. `pyproject.toml` and `uv.lock` are not touched. T01 pre-declares polars and pydantic. If a dependency is missing, record it under Deviations instead of editing. `Settings.evidence_dir` (= `data_dir / "evidence"`) already exists in T01. T10 later adds image chips to this same package and calls `put_png`; it does not change this spec.

Dependencies: T01 only (`seclayer.models.Evidence`, `EvidenceKind`, `seclayer.config`). T09 does NOT import `seclayer.ingest` (T03); it checks DataFrame column names itself, so the two tasks can be built in parallel.

## Interfaces

### `canonical.py`
```python
def iso_ms(dt: datetime) -> str:
    """Aware datetime -> 'YYYY-MM-DDTHH:MM:SS.mmmZ' in UTC. Always exactly 3 fractional digits (truncated, not rounded).
    Naive datetime -> ValueError."""

def canonical_json_bytes(obj: Any) -> bytes:
    """json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=_default).encode("utf-8").
    No trailing newline. _default: aware datetime -> iso_ms(dt); anything else -> TypeError.
    NaN/inf -> ValueError (allow_nan=False). No float rounding here (callers that need fixed precision round before)."""
```

### `track.py`
```python
MAX_POINTS_PER_TRACK: int = 500
MAX_TRACKS: int = 50
COORD_DIGITS: int = 5             # ~1 m

class EmptyTrackError(ValueError): ...   # no usable point after cleaning

def build_track_geojson(
    states: pl.DataFrame,
    *,
    max_points: int = MAX_POINTS_PER_TRACK,
    max_tracks: int = MAX_TRACKS,
) -> dict[str, Any]:
    """Pure function. Returns a GeoJSON FeatureCollection dict (see Behaviour 5). No I/O."""
```
Input columns (names as in T03 `STATE_SCHEMA`): required `icao24` (String), `t` (Datetime, tz-aware), `lat`, `lon` (Float); optional `alt_baro_ft`, `gs_kt`, `callsign`, `registration` (a missing optional column is treated as all-null). Extra columns are ignored. A naive `t` column raises `ValueError`.

### `store.py`
```python
URI_PREFIX = "evidence:sha256/"
EXT_MEDIA_TYPES: dict[str, str] = {"geojson": "application/geo+json", "json": "application/json", "png": "image/png"}
ALLOWED_EXT_BY_KIND: dict[EvidenceKind, frozenset[str]] = {
    EvidenceKind.track:         frozenset({"geojson"}),
    EvidenceKind.image_chip:    frozenset({"png"}),
    EvidenceKind.watchlist_hit: frozenset({"json", "geojson"}),
    EvidenceKind.gnss_quality:  frozenset({"json", "geojson"}),
    EvidenceKind.coverage:      frozenset({"json", "geojson"}),
}
MAX_EVIDENCE_BYTES: int = 20 * 1024 * 1024

class EvidenceError(Exception): ...
class InvalidEvidenceUri(EvidenceError, ValueError): ...    # not our scheme / malformed / bad extension
class EvidenceNotFound(EvidenceError, LookupError): ...     # valid uri, no file on disk
class EvidenceIntegrityError(EvidenceError): ...            # file hash != sha256 recorded in Evidence, or uri hash != sha256

def make_uri(sha256: str, ext: str) -> str: ...             # "evidence:sha256/<hex>.<ext>"; validates both, InvalidEvidenceUri otherwise
def parse_uri(uri: str) -> tuple[str, str]: ...             # -> (sha256_hex, ext); InvalidEvidenceUri otherwise
def media_type_for_uri(uri: str) -> str: ...                # EXT_MEDIA_TYPES[ext]; InvalidEvidenceUri otherwise

class EvidenceStore:
    root: Path                                   # public attribute
    def __init__(self, root: Path) -> None:
        """Creates root (parents=True, exist_ok=True). Reads nothing."""
    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "EvidenceStore":   # EvidenceStore(settings.evidence_dir)

    def resolve(self, uri: str) -> Path:
        """<root>/<hex[:2]>/<hex>.<ext>. Pure path arithmetic: does not check existence. InvalidEvidenceUri on bad uri."""

    def put_bytes(self, data: bytes, *, kind: EvidenceKind, ext: str, source: str,
                  captured_at: datetime, evidence_id: str = "ev1") -> Evidence: ...
    def put_json(self, obj: Any, *, kind: EvidenceKind, source: str, captured_at: datetime,
                 evidence_id: str = "ev1", ext: str = "json") -> Evidence:
        """canonical_json_bytes(obj), then put_bytes. Use ext="geojson" for other GeoJSON."""
    def put_track_geojson(self, states: pl.DataFrame, *, source: str, captured_at: datetime,
                          evidence_id: str = "ev1", max_points: int = MAX_POINTS_PER_TRACK,
                          max_tracks: int = MAX_TRACKS) -> Evidence:
        """build_track_geojson + canonical_json_bytes + put_bytes with kind=track, ext="geojson"."""
    def put_png(self, data: bytes, *, source: str, captured_at: datetime,
                evidence_id: str = "ev1") -> Evidence:
        """put_bytes with kind=EvidenceKind.image_chip, ext="png" (png is allowed for image_chip only)."""

    def open(self, evidence: Evidence) -> tuple[bytes, str]:
        """(file bytes, media type). Verifies integrity (see Behaviour 4); raises on any failure."""
    def verify(self, evidence: Evidence) -> bool:
        """True iff the file exists and its sha256 equals evidence.sha256 and the uri hash equals it too. Never raises."""

# module-level helpers
def number_evidence(items: Sequence[Evidence], start: int = 1) -> list[Evidence]:
    """Returns new objects with ids ev{start}, ev{start+1}, ... in list order, built with
    Evidence.model_validate({**e.model_dump(), "id": f"ev{i}"}). Files are untouched; input not mutated."""
    ...
def find_evidence(event: Event, evidence_id: str) -> Evidence | None:
    """The item of event.evidence with that id, else None. Used by T11 and T12."""
    ...
```
`put_*` keyword-only arguments after the data argument are deliberate (avoids mixing `source` and `kind`). `put_json` fixes `ext` to a keyword with default; the brief's `ext` argument of `put_bytes` is required there.

## Behaviour

### 1. Layout, URI, media type
1. File path: `<evidence_dir>/<sha256[:2]>/<sha256>.<ext>` (256 shard directories at most). Example: `data/evidence/3f/3f59bae0…32d2.geojson`.
2. URI: `evidence:sha256/<64 lowercase hex>.<ext>`, `ext` in `{geojson, json, png}`. Strict regex `evidence:sha256/([0-9a-f]{64})\.(geojson|json|png)` applied with `re.fullmatch` (no `^`/`$` anchors, because `$` would accept a trailing newline). Anything else, including `..`, uppercase hex, other schemes, a trailing newline and extra suffixes, raises `InvalidEvidenceUri`. The regex is the only path-traversal defence and is enough, because the path is built from the captured groups only.
3. The URI contains no event id: the file is shared by every event that references identical bytes. Event-scoped access is done by the caller: REST and MCP look up `(event_id, evidence_id)` in the event (`find_evidence`), then call `open(evidence)`.
4. Media type comes from the extension (`EXT_MEDIA_TYPES`). The extension is part of the file name, so the same bytes stored as `.json` and `.geojson` are two files; that is intended.
5. Decided: the T01 data example `uri` (`evidence/evt_…/ev1.geojson`) is illustrative only; the scheme in this spec is authoritative. T01's `Evidence.uri` validator ("opaque, non-empty") accepts both.

### 2. `put_bytes`
1. Validate: `ext in ALLOWED_EXT_BY_KIND[kind]` else `ValueError`; `0 < len(data) <= MAX_EVIDENCE_BYTES` else `ValueError`.
2. Validate content by extension (cheap sanity, not a schema check): `png` must start with the 8 bytes `\x89PNG\r\n\x1a\n`; `json` and `geojson` must be valid UTF-8 and parse with `json.loads`. Failure raises `ValueError` before anything is written.
3. `sha = hashlib.sha256(data).hexdigest()`; `path = resolve(make_uri(sha, ext))`.
   3b. Build `ev = Evidence(id=evidence_id, kind=kind, uri=make_uri(sha, ext), sha256=sha, source=source, captured_at=captured_at)` now, before any write. Model validation errors (bad id, naive `captured_at`, empty source) propagate as `pydantic.ValidationError`, so a rejected call leaves no file behind.
4. If `path` exists and its bytes equal `data`: skip the write (idempotent). If it exists with different bytes (corrupt or tampered), overwrite it (self-healing) by the write below.
5. Otherwise: `path.parent.mkdir(parents=True, exist_ok=True)`; write to `path.parent / f".{sha}.{uuid4().hex[:8]}.tmp"`, `flush`, `os.fsync`, `os.replace(tmp, path)`, called as `os.replace` through the `os` module (`import os`) so tests can monkeypatch it. The directory is not fsynced after the replace, on purpose (hackathon scale). In `finally`, unlink the tmp file if it still exists. No lock is needed: concurrent writers of the same hash write identical bytes and `os.replace` is atomic, so this is safe across threads and processes (a backtest CLI plus the API).
6. Return the `Evidence` built in step 3b.
7. Calling `put_bytes` twice with the same bytes and different `evidence_id`, `source` or `captured_at` returns two different `Evidence` objects with the same `uri` and `sha256`, and one file. Metadata lives in the event, not in the file.

### 3. `put_json`, `put_track_geojson`, `put_png`
- `put_json(obj, ...)`: `put_bytes(canonical_json_bytes(obj), kind=kind, ext=ext, ...)`. `kind` must allow `ext`, so `kind=EvidenceKind.track` with `ext="json"` raises.
- `put_track_geojson(states, ...)`: `put_bytes(canonical_json_bytes(build_track_geojson(states, ...)), kind=EvidenceKind.track, ext="geojson", ...)`.
- `put_png(data, ...)`: `put_bytes(data, kind=EvidenceKind.image_chip, ext="png", ...)`. T10 passes the rendered Sentinel chip.

### 4. `open` and `verify`
`open(evidence)`:
1. `sha, ext = parse_uri(evidence.uri)`. If `sha != evidence.sha256`, raise `EvidenceIntegrityError` (the event record contradicts itself).
2. `path = resolve(evidence.uri)`. If the file is missing, raise `EvidenceNotFound`.
3. Read all bytes; if `sha256(bytes).hexdigest() != evidence.sha256`, raise `EvidenceIntegrityError`. (Files are at most a few MB, so hashing on every read is cheap and means no unverified bytes ever leave the store.)
4. Return `(bytes, EXT_MEDIA_TYPES[ext])`.

`verify(evidence)`: runs the same steps and returns `False` instead of raising for any of `InvalidEvidenceUri`, `EvidenceNotFound`, `EvidenceIntegrityError`, `OSError`; otherwise `True`.

Suggested mapping for callers (T11/T12 decide): `EvidenceNotFound` is 404; `EvidenceIntegrityError` and `InvalidEvidenceUri` are 500 with an ERROR log (stored data is inconsistent, never serve it). T11 sets header `X-Sha256: evidence.sha256` and `Content-Type` from the returned media type. T12 `get_evidence`: JSON and GeoJSON are decoded as UTF-8 text; `image/png` is returned as an image content block. Worst-case track GeoJSON is about 50 tracks x 500 points x ~58 bytes, roughly 1.4 MB, far too large for an LLM tool result. T12 must cap inline text (for example above about 100 KB return metadata plus a `truncated` flag and the REST URL, or a point-thinned view). `open` stays unchanged.

### 5. Track GeoJSON (`build_track_geojson`)
Cleaning, in this order:
1. Select the needed columns; add missing optional columns as null. Cast `t` to `Datetime("ms", "UTC")`.
2. Drop rows with null `icao24`, `t`, `lat` or `lon`, or non-finite or out-of-range lat/lon.
3. Sort by the full tuple `(icao24, t, lat, lon, alt_baro_ft, gs_kt, callsign, registration)` ascending with nulls last, then `unique(subset=["icao24", "t"], keep="first", maintain_order=True)`. The full-tuple sort makes the choice among rows with equal `(icao24, t)` independent of input row order, so the output bytes are too. Then group by `icao24`.
4. Drop empty groups. If nothing is left, raise `EmptyTrackError`.

Selection of tracks: sort tracks by `(-n_points, icao24)`, keep the first `max_tracks`, then order the kept tracks by `icao24` ascending. This is deterministic for equal inputs.

Downsampling per track with `n` cleaned points and limit `m = max_points` (`m >= 2` else `ValueError`):
- `n <= m`: keep all.
- `n > m`: keep indices `k_i = (i * (n - 1) + (m - 1) // 2) // (m - 1)` for `i = 0 … m-1` (integer arithmetic only, no float rounding). This always includes the first and last point, is strictly increasing, and yields exactly `m` points. It is uniform in index, not time; honest limit: a very short loop could be undersampled at high ratios, which does not occur for the 15 s T03 live data or typical T02 data below 500 points per aircraft.

Output (all keys sorted on serialization):
```
{"type": "FeatureCollection",
 "features": [ {"type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [[lon, lat], ...]},     // GeoJSON order lon, lat; round(x, 5); -0.0 -> 0.0
                "properties": {"icao24": "471db0", "callsign": "WMT7U" | null, "registration": "HA-LGI" | null,
                               "points_in": n, "points_out": kept,
                               "times": ["2026-11-28T13:10:00.000Z", ...],               // iso_ms, parallel to coordinates
                               "alt_baro_ft": [3200, null, ...],                         // int or null, parallel
                               "gs_kt": [180.0, null, ...]}} ],                          // round(x, 1) or null, parallel
 "seclayer": {"version": 1, "downsampled": true|false, "tracks_in": N, "tracks_out": kept_tracks}}
```
- A LineString cannot carry per-vertex properties, so time, altitude and speed are parallel arrays in `properties` (same length and order as `coordinates`). `callsign` and `registration` are the first non-null value in the group by `t`. `downsampled` is true if any track was downsampled or tracks were truncated. `seclayer` is a GeoJSON foreign member, valid per RFC 7946.
- A track with one point is valid: `LineString` with a single position is NOT valid GeoJSON, so a one-point track is emitted as `{"type": "Point", "coordinates": [lon, lat]}` instead (properties arrays have length 1).
- Number handling: after cleaning, convert every column to Python scalars first (`to_list` / `iter_rows`), then round and format in Python, never with Polars `round` (a Float32 `gs_kt` of 172.3 would print as `172.3000030517578`). Recipe: `x = round(float(v), n); x = 0.0 if x == 0 else x` (removes `-0.0`); times via `iso_ms`; altitude via `int(v)`. Fixed precision: `lon`/`lat` use `round(x, 5)`, `gs_kt` `round(x, 1)`, altitudes are integers, times are fixed-format strings. Python's `json` prints the shortest repr of a float, so equal inputs give equal bytes. Acceptance for determinism: the same input (in any row order) gives identical bytes within a process and across fresh processes, and the golden vector below matches.

### 6. Evidence ids
- Within an event, ids are `ev1`, `ev2`, … (the T01 pattern `^[A-Za-z0-9_-]{1,32}$` allows any; this is the convention).
- Who assigns: the detector or the code that assembles the event (T05, T08, T10, T07). `put_*` takes `evidence_id` (default `"ev1"`) so a single call is valid on its own. After collecting all `Evidence` items for one event, call `number_evidence(items)` once, then pass the result to `Event(evidence=...)`. The helper is the single place that defines the numbering.
- Renumbering is safe because the URI is derived from the hash, not from the id.
- Order convention (not enforced): `ev1` is the primary track, then `watchlist_hit`, `coverage`, and `image_chip` last.
- Decided: events are immutable in the store (T01 `append` never overwrites). All evidence, Copernicus chips included, is gathered before `EventStore.append`; ids are final at that point and T09 has no update path.

## Data examples
Input (`states`, T03 columns, 3 rows for one aircraft; `callsign`, `registration` constant):

| icao24 | t | lat | lon | alt_baro_ft | gs_kt | callsign | registration |
|---|---|---|---|---|---|---|---|
| 471db0 | 2026-11-28T13:10:00Z | 50.0521 | 14.1033 | 3200 | 180.0 | WMT7U | HA-LGI |
| 471db0 | 2026-11-28T13:10:15Z | 50.0630 | 14.0912 | 3100 | 176.5 | WMT7U | HA-LGI |
| 471db0 | 2026-11-28T13:10:30Z | 50.0702 | 14.0987 | 3000 | 172.0 | WMT7U | HA-LGI |

Call:
```python
store = EvidenceStore.from_settings()
ev = store.put_track_geojson(states, source="adsb.lol", captured_at=datetime(2026, 11, 28, 14, 4, 50, tzinfo=UTC))
```
Stored bytes (491 bytes, canonical, no whitespace; this exact string was hashed to produce the sha256 below, so it is a valid test vector):
```
{"features":[{"geometry":{"coordinates":[[14.1033,50.0521],[14.0912,50.063],[14.0987,50.0702]],"type":"LineString"},"properties":{"alt_baro_ft":[3200,3100,3000],"callsign":"WMT7U","gs_kt":[180.0,176.5,172.0],"icao24":"471db0","points_in":3,"points_out":3,"registration":"HA-LGI","times":["2026-11-28T13:10:00.000Z","2026-11-28T13:10:15.000Z","2026-11-28T13:10:30.000Z"]},"type":"Feature"}],"seclayer":{"downsampled":false,"tracks_in":1,"tracks_out":1,"version":1},"type":"FeatureCollection"}
```
File: `<data_dir>/evidence/3f/3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2.geojson`

Returned `Evidence` (`ev.model_dump(mode="json")`):
```json
{"id": "ev1", "kind": "track",
 "uri": "evidence:sha256/3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2.geojson",
 "sha256": "3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2",
 "source": "adsb.lol", "captured_at": "2026-11-28T14:04:50Z"}
```
Read back: `store.open(ev)` returns `(<the 491 bytes>, "application/geo+json")`; `store.verify(ev)` is `True`. After appending one byte to the file, `verify(ev)` is `False` and `open(ev)` raises `EvidenceIntegrityError`.

## Errors and edge cases
- Empty `data` or `> MAX_EVIDENCE_BYTES`: `ValueError`. Invalid PNG magic or invalid JSON for `json`/`geojson`: `ValueError`.
- `ext` not allowed for the `kind` (for example `track` + `png`): `ValueError`. Unknown `ext`: `ValueError`.
- `resolve` / `parse_uri` / `media_type_for_uri` on a non-matching string (other scheme, `..`, uppercase hex, 63-char hash, unknown extension, empty string): `InvalidEvidenceUri`.
- `open` of a valid URI with no file: `EvidenceNotFound`. A hash mismatch between `evidence.uri` and `evidence.sha256`: `EvidenceIntegrityError`.
- Crash mid-write: only `.<sha>.<id>.tmp` files remain (never read, never listed). Cleanup is out of scope; they are small and harmless.
- Disk full or permission error: the `OSError` propagates; the tmp file is removed in `finally`.
- Track input with NaN lat/lon, null `icao24`, or duplicate `t` rows: cleaned silently per Behaviour 5. All rows invalid: `EmptyTrackError`. `max_points < 2` or `max_tracks < 1`: `ValueError`.
- `captured_at` naive: `pydantic.ValidationError` (from `Evidence`). The time of capture is the retrieval time of the source data, not the event time.
- The store has no delete or garbage-collection API (files referenced by no event stay forever); fine for the hackathon scale.

## Decisions (orchestrator, 28 Nov)
1. Track downsampling is uniform in index (not Douglas-Peucker). Honest limit: a very short loop could be undersampled at high ratios; this does not occur at the expected point counts.
2. The `evidence:sha256/<hex>.<ext>` scheme is authoritative; the T01 example uri is illustrative.
3. Events are immutable: all evidence (including Copernicus chips) is gathered before `EventStore.append`; no update path.
4. `open` hashes the file on every read.
5. T09 does not touch `pyproject.toml` or `uv.lock`; T01 declares every dependency.
6. Test files live in `tests/evidence/` with unique basenames to avoid pytest collection collisions.

## Tests
All tests use `tmp_path`. `states` frames are built with `pl.DataFrame` in the test (T03 column names; `t` as `Datetime("ms","UTC")`). About 19 tests; parametrize where noted.

`tests/evidence/test_evidence_store.py` (11)
- `test_roundtrip_put_paths`: parametrized over `put_bytes` (json), `put_json` (`ext="geojson"`) and `put_png` (minimal PNG: 8-byte signature plus bytes). Checks `sha256 == hashlib.sha256(data).hexdigest()`, `uri == f"evidence:sha256/{sha}.{ext}"`, file at `<root>/<sha[:2]>/<sha>.<ext>`, `open(ev) == (data, media_type)` (`application/json`, `application/geo+json`, `image/png`), `verify(ev)` True, and `ev.model_dump(mode="json")` has exactly the keys `id, kind, uri, sha256, source, captured_at` with `captured_at` ending in `Z`.
- `test_canonical_json`: `put_json({"b":1,"a":2})` and `put_json({"a":2,"b":1})` give the same sha and stored bytes `b'{"a":2,"b":1}'`; an aware datetime becomes `"…Z"` with 3 fractional digits; a naive datetime and NaN raise `ValueError`.
- `test_idempotent_put`: same bytes twice gives one file and unchanged `st_mtime_ns`; different `evidence_id`/`source` give two different `Evidence` objects with the same `uri` and `sha256`; the same JSON bytes as `ext="json"` and `ext="geojson"` give two files.
- `test_rejects_before_writing`: bad PNG magic, invalid JSON, empty data, oversize (monkeypatch `MAX_EVIDENCE_BYTES=10`), kind/ext mismatch (`track`+`png`, `image_chip`+`json`, `coverage`+`txt`), naive `captured_at` (`ValidationError`): each raises and the root stays empty.
- `test_integrity_failures`: parametrized over tamper (append a byte), same-length replacement, missing file, and uri/sha mismatch (`model_copy(update={"sha256": "0"*64})`): `verify` is False and `open` raises the specific error (`EvidenceIntegrityError` for tamper, replacement and mismatch; `EvidenceNotFound` for missing).
- `test_put_heals_corrupt_file`: corrupt the file, `put_bytes` the original data again: content restored, `verify` True.
- `test_malformed_uris`: parametrized over `""`, `"http://x/a.png"`, `"evidence:sha256/../../etc/passwd"`, uppercase hex, 63-char hex, `.exe`, `".json/x"`, and `"evidence:sha256/" + "a"*64 + ".json\n"`: `resolve`, `parse_uri`, `media_type_for_uri` raise `InvalidEvidenceUri`; `verify` returns False without raising. Also `make_uri` rejects bad hash/ext, and `resolve(valid_uri)` equals `root/sha[:2]/f"{sha}.json"` for a non-existent file and creates nothing.
- `test_atomic_write_failure`: monkeypatch `os.replace` to raise `OSError`: no final file and no `.tmp` remains; the exception propagates.
- `test_concurrent_writers`: 8 threads put the same bytes and 8 put distinct bytes: no exception, 9 files, all verify.
- `test_number_and_find_evidence`: three items with id `ev1` become `ev1, ev2, ev3`; `start=3` gives `ev3..ev5`; uris and sha unchanged; input not mutated; the result is accepted by T01 `make_event(evidence=...)`; `find_evidence` returns the item or `None`.
- `test_from_settings`: `EvidenceStore.from_settings(Settings(data_dir=tmp_path)).root == tmp_path / "evidence"` and the directory exists.

`tests/evidence/test_evidence_track.py` (8)
- `test_golden_vector`: the 3-row example gives exactly the bytes and sha256 in "Data examples".
- `test_determinism`: same input twice gives equal sha256 and one file; shuffled rows give identical bytes; two rows with equal `(icao24, t)` and different `lat`, in both input orders, give identical bytes.
- `test_downsampling`: parametrized over `n` in {500, 501, 1200} with `m=500`: `points_in == n`, `points_out == min(n, 500)`, all four parallel arrays have that length, first and last points preserved, times strictly increasing, `seclayer.downsampled` is `n > 500`; for `n=1200` the selected indices equal `[(i*1199 + 249)//499 for i in range(500)]` (identify rows via distinctive `t`).
- `test_multi_aircraft_truncation`: 60 aircraft with different point counts and `max_tracks=50`: 50 features ordered by `icao24`, the 10 smallest tracks (ties by `icao24`) dropped, `tracks_in == 60`, `tracks_out == 50`, `downsampled` True.
- `test_cleaning_and_errors`: rows with NaN lat, null lon, null icao24, lat 95 and a duplicate `t` are dropped (`points_in` counts cleaned rows); naive `t`, `max_points=1` raise `ValueError`; empty and all-invalid frames raise `EmptyTrackError`.
- `test_optional_columns_and_nulls`: a frame with only `icao24, t, lat, lon` yields null arrays and null `callsign`/`registration`; a null `alt_baro_ft` row gives `null` at the right index.
- `test_geometry_and_number_format`: one row gives geometry `Point`; coordinates are `[lon, lat]`; `14.123456789` becomes `14.12346`; `-1e-6` lat becomes `0.0`; Float32 `gs_kt` 172.3 serializes as `172.3`; Int32 altitude as an integer.
- `test_time_format`: times have exactly 3 fractional digits and end in `Z`; sub-millisecond input is truncated to ms.

Test command: `uv run pytest tests/evidence`.

## Out of scope
- Event creation, `Event` assembly, who calls these functions (T05, T07, T08).
- Sentinel chip download and rendering (T10); only `put_png` is provided here.
- HTTP serving, auth, headers (T11), MCP tool wrapping (T12). T09 only returns bytes and a media type.
- Pillow-level PNG validation, GeoJSON schema validation, size limits per kind.
- Garbage collection, deletion, retention, `.tmp` sweep, encryption, signing, remote storage (S3), HTTP range reads.
- A shape-preserving simplification of tracks (Douglas-Peucker) and any resampling by time.
- Adding or replacing evidence on stored events (events are immutable; see Decisions).
- Capping inline content size for MCP: T12's job (see "Suggested mapping"); `open` returns the full file.

## Review
Verdict: CHANGES

Reviewer: fresh spec reviewer, 28 Nov. Checked against the brief, CLAUDE.md §4, T01 (Evidence model, Settings) and T03 (`STATE_SCHEMA`). The design is sound and small. Issues 1-4 must be fixed before approval; the rest should be applied in the same revision.

**Verified OK (no action):**
- The golden vector reproduces. The 491-byte string hashes to `3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2`. Building the same object with `json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False, allow_nan=False)` gives byte-identical output. Check script: `/private/tmp/claude-501/-Users-nazarskiy-Workspace-souteze-cassini-vi-ka/f53be8fb-721c-4994-a162-7345680a7582/scratchpad/t09-review/g.py`.
- The downsample formula `k_i = (i*(n-1) + (m-1)//2)//(m-1)` gives exactly `m` strictly increasing indices that include 0 and n-1 for (n,m) = (501,500), (1200,500), (1000,500), (10,3), (5,2), (3,2).
- Column names `icao24, t, lat, lon, alt_baro_ft, gs_kt, callsign, registration` match T03 `STATE_SCHEMA`. `t` is `Datetime("ms","UTC")`.
- Atomic write recipe (tmp in the same directory, fsync, `os.replace`), same-hash concurrent writers, and path building from regex groups only are correct. `Evidence` fields and the `captured_at` `...Z` output match T01. Settings usage (`evidence_dir`, `Settings(data_dir=...)`) matches T01.
- Decisions 1 (T09 uri scheme authoritative) and 5 (no new deps; the spec says `modify: none`) are reflected, apart from the leftovers in issue 3.

### Issues (ranked)

1. **(High, correctness) "Same input in any row order gives identical bytes" is false when duplicate `t` rows differ.** Behaviour 5 step 3 sorts by `t` only and keeps the first row of a repeated `t`. Which row is "first" depends on input order whenever two rows share `icao24, t` (after the ms cast) but differ in lat/lon/alt/gs. This breaks `test_shuffled_rows_same_result` and the stable-hash promise. T03 dedupes only against the previous `t` per aircraft, and ms truncation can create new collisions.
   Fix: sort by the full tuple `(icao24, t, lat, lon, alt_baro_ft, gs_kt, callsign, registration)` with nulls last before `unique(subset=["icao24","t"], keep="first", maintain_order=True)`. Add a test: two rows with equal `t` and different `lat`, in both orders, give identical bytes.

2. **(High, will break `uv run pytest`) Test file basenames collide with T01.** T01 creates `tests/test_store.py`. T09 creates `tests/evidence/test_store.py`. T01 has no `tests/__init__.py` and sets no `importmode`, so pytest's default prepend mode fails collection with "import file mismatch" (same basename, no packages).
   Fix: rename to `tests/evidence/test_evidence_store.py` and `tests/evidence/test_evidence_track.py` (unique basenames). Do not add `__init__.py` files (that would touch T01's layout). Update the Files list, the Tests headings and the test command.

3. **(Medium, decisions not reflected) Open questions and leftovers contradict decisions already made.** Remove the "Open questions" block and replace it with the decisions:
   - Q1 (uniform vs Douglas-Peucker): decided, uniform. Keep the honest-limit sentence.
   - Q2 (uri scheme): decided, authoritative. Delete the "say if you want the event id in the uri" offer. Behaviour 1.5 may stay.
   - Q3 (hash on every read): decided, yes.
   - Q4 (evidence after emission, "delay `append` or add an update path"): decided, events are immutable, all evidence including Copernicus chips is gathered before `EventStore.append`, and T09 has no update path. Q4 as written contradicts Behaviour 6 and decision 3.
   - Out of scope last bullet: drop "(see open question 4)".
   - Files: state explicitly "`pyproject.toml` and `uv.lock` are not touched. T01 pre-declares polars and pydantic. If a dependency is missing, record it under Deviations instead of editing."

4. **(Medium, correctness) The URI regex is written with `^...$`.** In Python `$` also matches before a trailing `\n`. With `re.match` or `re.search` the string `"evidence:sha256/<hex>.json\n"` would be accepted. This is not a traversal risk (the path is built from groups), but `parse_uri` would accept a uri that differs from `make_uri` output, so `Evidence.uri` stays non-canonical.
   Fix: say "implemented with `re.fullmatch` (no anchors) or `\Z`" and add `"evidence:sha256/" + "a"*64 + ".json\n"` to `test_unknown_and_malformed_uri`.

5. **(Medium, scope) About 37 tests is too many for this task. Reduce to about 19.** Merge into parametrized tests and drop the redundant ones:
   - `tests/evidence/test_evidence_store.py` (about 11):
     1. roundtrip over three put paths (`put_bytes` json, `put_json` geojson, `put_png`): sha, uri, file path layout, media type, `open`, `verify`, `Evidence.model_dump` keys and `Z` suffix;
     2. canonical JSON (key order independence, datetime to 3-digit `Z`, naive datetime and NaN raise `ValueError`);
     3. idempotency (one file, `st_mtime_ns` unchanged, different `evidence_id`/`source` give two `Evidence` objects with the same uri; same bytes with `json` vs `geojson` give two files);
     4. rejects before writing (bad PNG magic, invalid JSON, empty, oversize via monkeypatch, kind/ext mismatch; root stays empty);
     5. tamper, missing file and uri/sha mismatch, parametrized: `verify` is False and `open` raises the specific error;
     6. `put_bytes` heals a corrupt file;
     7. malformed uris, parametrized, for `resolve`, `parse_uri` and `verify`, plus `make_uri` validation and `resolve` being pure (creates nothing);
     8. atomic failure with `os.replace` monkeypatched to raise: no final file, no `.tmp`;
     9. concurrency (8 same-bytes plus 8 distinct writers, 9 files, all verify);
     10. `number_evidence` and `find_evidence` (use T01 `make_event`);
     11. `from_settings`.
   - `tests/evidence/test_evidence_track.py` (about 8):
     1. golden vector;
     2. determinism (same input twice, shuffled rows, duplicate-`t` tie-break from issue 1);
     3. downsampling, parametrized over n in {500, 501, 1200} with m=500 (counts, first and last kept, `downsampled` flag, index formula for 1200);
     4. multi-aircraft truncation order (60 aircraft, `max_tracks=50`);
     5. cleaning and errors (NaN lat, null lon, null icao24, lat 95, duplicate `t`, naive `t`, empty input, `max_points=1`);
     6. missing optional columns and null array entries;
     7. single point gives `Point`; `[lon, lat]` order, `14.123456789` gives `14.12346`, `-0.0` gives `0.0`, Float32 `gs_kt` 172.3 gives `172.3`;
     8. time format (3 digits, `Z`, sub-ms truncated).
   - Drop the standalone `test_valid_geojson_shape`, `test_downsample_deterministic`, `test_evidence_validates_against_event_model` and `test_make_uri_validation` (covered above).

6. **(Medium, underspecified) Number handling for T03 dtypes.** T03 `gs_kt` is `Float32` and `alt_baro_ft` is `Int32`. If the implementer rounds with Polars `Expr.round` on Float32, `to_list()` yields `172.3000030517578` instead of `172.3`, and the golden vector (which only uses exactly representable floats) would not catch it. Also, `round(-1e-6, 5)` is `-0.0` in Python, so "`-0.0` becomes `0.0`" needs a recipe, and Polars `strftime` for ms is version-sensitive.
   Fix: state "convert all columns to Python scalars (`to_list`/`iter_rows`) first, then round and format in Python: `x = round(float(v), n); x = 0.0 if x == 0 else x`; times via `iso_ms`; altitude via `int(v)`". Note that the test in item 5.7 above covers Float32.

7. **(Medium-low, interface consumer) Worst-case size is large for MCP inline content.** 50 tracks x 500 points x about 58 bytes is about 1.4 MB of GeoJSON, which is far beyond what an LLM tool result should carry (hundreds of thousands of tokens). The brief wants MCP `get_evidence` to return "metadata plus inline content".
   Fix: add to "Suggested mapping" a worst-case size estimate and the requirement that T12 caps inline text (for example above about 100 KB return metadata plus a truncation flag, or a point-thinned view). T09's `open` stays unchanged.

8. **(Low) Interface and detail gaps.**
   - `EvidenceStore.root: Path` is used by `test_from_settings` but is not declared. Add it.
   - `make_uri`, `parse_uri`, `media_type_for_uri` and `number_evidence`/`find_evidence` signatures end in `:` with no body marker; add `...` so the block is valid Python.
   - `put_png(..., kind=...)` is pointless: `ALLOWED_EXT_BY_KIND` allows `png` only for `image_chip`. Remove the `kind` parameter.
   - Build the `Evidence` (validating `evidence_id`, `source`, `captured_at`) after computing the sha but before the write, so a rejected call leaves no orphan file. This removes the "orphan file is harmless" paragraph.
   - State that `put_bytes` calls `os.replace` through the `os` module (`import os; os.replace(...)`), because `test_atomic_write_failure_leaves_no_file` monkeypatches it.
   - `number_evidence`: `model_copy(update=...)` does not validate. Say "build via `Evidence.model_validate({**e.model_dump(), "id": f"ev{i}"})`" or accept the unvalidated copy (the id pattern always holds).
   - Optionally mention that directory fsync after `os.replace` is skipped on purpose (hackathon scale).
   - `find_evidence`, `number_evidence` and tracks truncation (`max_tracks`) go slightly beyond the brief but are small and used by T11/T12; keep.

### Round 2

Verdict: APPROVE

Re-reviewed the revised spec (Status: draft (revised)). All eight issues are resolved and the revision broke nothing:
1. Duplicate-`t` determinism: Behaviour 5 step 3 now sorts by the full tuple (nulls last) before `unique(keep="first", maintain_order=True)`, and `test_determinism` covers both input orders.
2. Test basenames: `test_evidence_store.py` and `test_evidence_track.py`, no `__init__.py`, test command updated.
3. Open questions replaced by a Decisions section (uniform downsampling, uri scheme authoritative, immutable events, hash on read, no `pyproject.toml`/`uv.lock` changes). The dangling "open question 4" reference is gone.
4. URI match uses `re.fullmatch` without anchors; the trailing-newline case is in `test_malformed_uris`.
5. Tests cut to 19 (11 store, 8 track).
6. Number handling is specified: Python scalars first, then `round`/`int`, `-0.0` removed, Float32 case tested.
7. Worst-case size (about 1.4 MB) is documented, T12 is required to cap inline text, and it is listed under Out of scope.
8. `root` declared, `...` bodies added, `put_png` has no `kind`, `Evidence` is built before the write (step 3b), `os.replace` is called via `os`, `number_evidence` uses `model_validate`.

Serialization is unchanged, so the golden vector stands: the 491 bytes hash to `3f59bae0...32d2` (checked in round 1 with `g.py`; the string in the spec is the same).

Implementer notes (minor, mechanical, not blocking):
- Sort with `nulls_last=True` on every sort key in step 3; do this on the cast-to-ms frame so ms collisions are caught.
- Errors section still says the leftover tmp name is `.<sha>.<id>.tmp`; the real name is `.{sha}.{uuid8}.tmp`. Cosmetic.
- `test_rejects_before_writing` expects `ValidationError` for naive `captured_at` and `ValueError` for the rest; assert per case (pydantic v2 `ValidationError` subclasses `ValueError`, so `pytest.raises(ValueError)` works for all).
- `open` is read-only, so the idempotent-skip read in `put_bytes` is the only extra full read; accepted.

## Deviations
- Golden vector matched exactly (491 bytes, sha256 `3f59bae0...32d2`); no deviation there.
- Missing optional columns are added as null with fixed dtypes (`Float64` for `alt_baro_ft`/`gs_kt`, `String` for names) so the full-tuple sort works. Non-finite `gs_kt` or altitude values are emitted as `null` (JSON has no NaN); the spec did not say.
- `build_track_geojson` validates `max_points`/`max_tracks` before `EmptyTrackError`, and a missing required column raises `ValueError` (so a column-less empty frame is `ValueError`, an empty frame with the schema is `EmptyTrackError`).
- `EvidenceStore.__init__` wraps `root` in `Path(...)`. `from_settings` uses `get_settings()` when `settings` is None.
- Tests: 110 total in the suite; T09 adds 19 test functions (some parametrized). The duplicate-`t` assertion in `test_determinism` also checks the kept row (lowest lat wins).
- Leftover tmp name is `.{sha}.{uuid8}.tmp` (spec Errors section still shows the stale `.<sha>.<id>.tmp`).
