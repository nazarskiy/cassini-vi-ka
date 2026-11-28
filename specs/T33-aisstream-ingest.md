# T33 AISStream.io ingest for Portugal
Status: approved
Brief: A second live AIS source (AISStream websocket) for monitored ports outside the Digitraffic area, writing into the same vessel Parquet; Portuguese ports added to the catalog (Contract §4.7).

## Goal
Make `watchlist_vessel`, `/v1/status` and (T31) `/v1/live/vessels` work for Portuguese ports. A thread in the layer process subscribes to AISStream bounding boxes around monitored ports and writes positions and static data in the existing `data/vessels/` layout. Off unless `AISSTREAM_API_KEY` is set in the process environment. Nothing else changes for users.

## Revision 1 (review mapping)
The body below was rewritten to be self-consistent (Revision 0 is folded in and no longer a separate section). Review issue -> resolution:
1. Leftover contradictions -> removed; Behaviour steps 3, 4, 5, 6, 10 and Errors state one rule set (rejected key = close without confirmation or data; error frame only a tolerant extra).
2. No-network guarantee -> `LiveRunner(..., aisstream_factory=None)` injectable; `tests/conftest.py` (new file, none exists) gets an autouse fixture deleting `AISSTREAM_API_KEY`.
3. Stale churn -> websockets ping keepalive 20 s/20 s; stale watchdog 900 s, armed only after the first frame.
4. Status/feed -> defined once in step 11 (entry iff the runner has an `AisStreamIngest`; idle heartbeat every 60 s).
5. `missing_columns` handling and old-file test dropped; only the digitraffic-source regression test stays.
6. Provenance -> one-line edit to `SOURCE_LICENSES` in `src/seclayer/detectors/watchlist_vessel.py`, with an assertion test.
7. Resubscribe timing -> step 4 (immediate first send; later only on box change and >= 2 s since last send); test added.
8. Missing tests -> added (binary frames, confirmation, rejected-key close, nanosecond time, MetaData case, box cap, single connection).
9-15 nits: function renamed `subscription_boxes` with lat/lon clamping; Baltic custom-port note; flush via `asyncio.to_thread`; key from `os.environ` only (export it in the shell; `.env` is not read), runbook text given in step 16; static batch semantics clarified; catalog tests must not pin counts; existing count-pinning tests listed as "may need update".

## Files
- create: `src/seclayer/ingest/ais/aisstream.py`
- create: `tests/ingest/ais/test_aisstream.py` (+ `test_aisstream_runtime.py` if it grows)
- create: `tests/conftest.py` (only an autouse fixture `monkeypatch.delenv("AISSTREAM_API_KEY", raising=False)`; no such file exists today)
- modify: `src/seclayer/ingest/ais/writer.py` (`STATIC_LOCK` + `update_static`)
- modify: `src/seclayer/ingest/ais/poller.py` (`poll_static` goes through `update_static`; `_static` stays a cache for `vessels_known` only)
- modify: `src/seclayer/ingest/ais/normalize.py` (only to make helpers `normalize_mmsi`, `clean_text`, `_imo`, `_angle`, `_heading`, `_sog` public or importable; no behaviour change)
- modify: `src/seclayer/live_runner.py` (start/stop the AISStream thread next to `MaritimeLoop`; `aisstream_factory` constructor argument)
- modify: `src/seclayer/api/status.py` (feed entry `aisstream`)
- modify: `src/seclayer/detectors/watchlist_vessel.py` (one line: `SOURCE_LICENSES["aisstream"]`)
- modify: `src/seclayer/catalogs/ports_catalog.csv` (5 rows)
- modify: `pyproject.toml` (only `websockets>=13` in [project].dependencies, if not already a direct dependency)
- may need a count update: `tests/test_sites.py`, `tests/api/test_api_sites.py` and any other test that pins the port catalog size (the full suite run finds them).
- Must not touch: `src/seclayer/api/routes_live.py`, `live_positions.py` (T31), `src/alertsapp`, `src/seclayer/facilities`, `src/seclayer/live_maritime.py`.

## Interfaces
```python
# aisstream.py
URL = "wss://stream.aisstream.io/v0/stream"
ENV_KEY = "AISSTREAM_API_KEY"
MAX_BOXES = 20          # self-imposed cap (AISStream documents no box limit)
DIGITRAFFIC_BBOX = (58.5, 17.0, 70.5, 32.5)   # lat_lo, lon_lo, lat_hi, lon_hi

class AisStreamSettings(BaseSettings):      # env prefix SECLAYER_AISSTREAM_
    url: str = URL
    flush_interval_s: float = 45.0
    static_flush_interval_s: float = 120.0
    backoff_initial_s: float = 2.0
    backoff_max_s: float = 120.0
    rejected_backoff_s: float = 60.0        # minimum backoff after a rejected subscription / invalid key
    resubscribe_debounce_s: float = 2.0
    registry_poll_s: float = 5.0
    idle_heartbeat_s: float = 60.0
    ping_interval_s: float = 20.0           # websockets keepalive
    ping_timeout_s: float = 20.0
    stale_after_s: float = 900.0            # no frame for this long on a connection that already delivered one -> reconnect
    max_buffer_rows: int = 200_000          # hard cap; oldest dropped
    # NOT a field: the API key is read from os.environ[ENV_KEY] only.

def subscription_boxes(ports: Iterable[PortSite]) -> list[list[list[float]]]:
    """[[[lat1, lon1], [lat2, lon2]], ...]: one box per port outside DIGITRAFFIC_BBOX, merged, capped, clamped."""

def build_subscription(api_key: str, boxes) -> dict:
    """{"APIKey": key, "BoundingBoxes": boxes, "FilterMessageTypes": [4 types]}"""

def parse_message(raw: str | bytes, received_at: datetime) -> ParsedMessage
    # Position(row) | Static(row) | Confirmation | Ignored; never raises

class AisStreamIngest:
    def __init__(self, registry: SiteRegistry, data_dir: Path, settings: AisStreamSettings | None = None, *,
                 api_key: str, connect=None, clock=None, stop: threading.Event | None = None) -> None
        # connect: async callable (url, **kw) -> async-context websocket; default websockets.asyncio.client.connect
    def start(self) -> None          # non-daemon thread "seclayer-aisstream", own asyncio loop
    def join(self, timeout: float) -> bool
    def status(self) -> AisStreamStatus

def aisstream_enabled() -> bool       # bool(os.environ.get(ENV_KEY, "").strip())

# data/status/aisstream_ingest.json (never contains the key)
class AisStreamStatus(_Base):
    updated_at: UtcDatetime
    state: Literal["connected", "connecting", "idle", "backoff"]
    last_ok_at: UtcDatetime | None
    last_error: str | None
    last_error_at: UtcDatetime | None
    boxes: int
    rows_new_total: int
    reconnects: int
```
```python
# writer.py
STATIC_LOCK: threading.Lock
def update_static(data_dir: Path, new: pl.DataFrame) -> pl.DataFrame:
    """Under STATIC_LOCK: read_static, merge_static(old, new), write_static_atomic; returns the merged table.
    An empty `new` writes nothing."""
```
```python
# live_runner.py: LiveRunner(..., aisstream_factory: Callable[..., AisStreamIngest] | None = None)
# tests pass a factory returning a fake ingest, or one with an injected `connect`.
```

## Behaviour
1. **Gate.** `live_runner` creates and starts an `AisStreamIngest` only when `config.ais` is true (not `--no-ais`) AND `aisstream_enabled()`. Otherwise no thread, no status file written by this run, and no `aisstream` feed. The key is read once from `os.environ` (export it in the shell that starts the layer; a `.env` file is NOT read) and is never stored in settings, logs, status, exceptions or `repr`. Connection log lines carry the URL only; any exception text that could contain the subscription is logged as type name plus a message with the key replaced by `***`.
2. **Boxes.** `subscription_boxes` builds one box per monitored port (from `registry.list_ports()`) whose point lies outside `DIGITRAFFIC_BBOX` (Finland, Gulf of Finland, Åland, Estonia, Stockholm approaches; Digitraffic covers those). A custom port elsewhere in the Baltic outside that box is intentionally subscribed on AISStream. Box: `lat ± r/60`, `lon ± r/(60 cos lat)`, `r = radius_nm * 1.05 + 0.5` nm, clamped to lat [-90, 90] and lon [-180, 180]. Overlapping boxes are merged into their union (repeat until stable). More than `MAX_BOXES` boxes: keep the first by port `added_at` and log a warning once per registry revision. No eligible port: idle (see step 11), no connection.
3. **Connection and first subscription.** One connection only (AISStream allows 3 per account and 3 per IP; the code never opens a second one, also not while resubscribing). Connect to `settings.url` with websockets defaults (permessage-deflate on) and `ping_interval=20`, `ping_timeout=20`. Immediately after open, send exactly one subscription, well inside AISStream's 3 s window: keys `APIKey`, `BoundingBoxes` (corners `[lat, lon]`, e.g. `[[[25.835,-80.208],[25.603,-79.879]]]` in the docs), `FilterMessageTypes` = `["PositionReport", "StandardClassBPositionReport", "ShipStaticData", "StaticDataReport"]`. No `FiltersShipMMSI`.
4. **Resubscribe.** An update replaces the previous subscription, and AISStream allows at most one update per second. Track `registry.revision`, checked every `registry_poll_s` (5 s). A new subscription frame is sent on the same connection only when (the box list differs from the last one sent) and (at least `resubscribe_debounce_s` = 2 s since the last send); at most one pending. Box list empty: close the socket and go idle. A send on a closed socket falls into the normal reconnect, which subscribes with the current boxes. Revision changes while disconnected are used at the next connect.
5. **Receive loop and connection health.** Frames are binary websocket frames of UTF-8 JSON (text frames are accepted too); decode bytes. "Confirmation seen" means a `SubscriptionConfirmation` frame OR any parsed data frame arrived on this connection. The first `SubscriptionConfirmation` (`{"MessageType":"SubscriptionConfirmation","Message":{"CompressionEnabled":true}}`, no MetaData) sets state `connected` and `last_ok_at`; every later frame (confirmation or data) updates `last_ok_at`. Dead sockets are detected by the websockets ping/pong keepalive. `stale_after_s` (900 s) applies only to a connection that already delivered a frame, since a quiet box can legitimately be silent for minutes.
   - **Rejected subscription or invalid key** (no documented error frame): the socket is closed by the server before any confirmation or data frame, within about 10 s of connecting. Then `last_error = "subscription rejected or invalid key"` and the next attempt waits at least `rejected_backoff_s` (60 s, further doubling up to `backoff_max_s`). A tolerant extra: a frame with an `"error"` key gets the same handling, with the text stored after replacing the key with `***`.
   - A close AFTER confirmation or data (also a mid-stream close after a resubscribe) is an ordinary disconnect: normal backoff (rule 10), not the 60 s rule; the reconnect uses the current boxes.
6. **Parsing** (tolerant; never raises; unknown fields ignored). Envelope: `MessageType`, `MetaData`, `Message{<MessageType>: {...}}`. Top-level and body keys are matched as documented; `MetaData` keys are matched case-insensitively (docs show `MMSI`, `ShipName`, `Latitude`, `Longitude`; real streams use lowercase `latitude`, `longitude`, and `time_utc`).
   - Position (`PositionReport`, `StandardClassBPositionReport`): MMSI from body `UserID`, else MetaData MMSI (via `normalize_mmsi`). Lat/lon: the body's `Latitude`/`Longitude` are preferred, MetaData is the fallback. `Sog` (kn), `Cog`, `TrueHeading`, `NavigationalStatus` (Class B has none). ITU sentinels become null: heading 511, cog 360, sog 102.3 (or out of range), nav status outside 0..14; lat 91 / lon 181 or (0, 0) drop the row. `Timestamp`, `Valid`, `Dimension`, `Eta` are ignored (`Valid: false` does NOT drop a row). Row = `POSITION_SCHEMA` with `source="aisstream"`, `retrieved_at=received_at`.
   - Time: MetaData `time_utc` (e.g. `2026-11-28 17:40:01.123456789 +0000 UTC`; the fraction is truncated to microseconds, the trailing ` UTC` and any `m=+…` suffix removed; ISO 8601 also accepted). Missing or unparseable: `received_at`. More than 10 min in the future or older than 24 h: row dropped.
   - Static `ShipStaticData`: `ImoNumber` (7-digit rule; 0 -> null), `CallSign`, `Name` (fallback MetaData `ShipName`), `Type` (1..99 else null), `Destination`, `MaximumStaticDraught` (m, > 0). `StaticDataReport`: `ReportA.Name`, `ReportB.CallSign`, `ReportB.ShipType` (sub-fields undocumented, parsed tolerantly; each half arrives separately and `merge_static` null-fills). Row = `STATIC_SCHEMA`, `updated_at` = message time.
   - Text is cleaned as in Digitraffic normalisation (`@` padding, repeated spaces).
7. **Flush.** The receive loop only appends to memory. Every `flush_interval_s` (45 s) with a non-empty buffer, build a frame with `POSITION_SCHEMA`, de-duplicate by `(mmsi, t)` and call `write_positions_atomic(df, data_dir, flush_at=now)` via `asyncio.to_thread` (the loop is not blocked). Same hourly partitioning and file names as Digitraffic. The buffer is cleared only after a successful write; on failure rows are kept (capped at `max_buffer_rows`, oldest dropped), `last_error` is set and cleared by the next successful flush. Static rows (latest per mmsi since the last static flush) are written every `static_flush_interval_s` through `update_static` in `to_thread`; an empty batch writes nothing. A final flush at shutdown is run in `to_thread` with `wait_for(5 s)`; on timeout it is abandoned with a warning.
8. **Static race with Digitraffic.** `update_static` holds `STATIC_LOCK` around read + merge + write. `AisPoller.poll_static` becomes `self._static = update_static(self.data_dir, new)`; `_static` is then only a cache for `vessels_known` and is never the merge base. `merge_static` semantics are unchanged.
9. **`source` column.** `POSITION_SCHEMA` already has `source` and `_conform` always writes it, so no file lacks it and no old-file handling is added (T31 uses `fill_null("digitraffic")` on its own). Nothing in `writer.py` changes beyond `STATIC_LOCK`/`update_static`.
10. **Reconnect.** Any connect failure, close or keepalive timeout: wait `min(backoff_max_s, backoff_initial_s * 2**(n-1))` plus up to 20 % jitter (injectable), then connect and subscribe with the current boxes. `n` resets to 0 once the connection saw a confirmation or data frame. The rejected-key rule (step 5) raises the wait to at least 60 s. Waits are interruptible by `stop`.
11. **Status (defined once).** File `data/status/aisstream_ingest.json`, rewritten atomically after each connect, disconnect, error, flush and at most once per second. `last_ok_at` = time of the last frame received (confirmation or data); while idle (no qualifying ports, no connection) a heartbeat rewrites the file every 60 s with `state: "idle"`, `boxes: 0`, `last_error: null`, and `last_ok_at` = the heartbeat time. `last_error` is set on any failure (connect error, rejected key, flush failure) and cleared by the next success (confirmation/data frame, successful flush, or idle heartbeat). Never contains key material. `/v1/status` `feeds` gets `{name: "aisstream", domain: "maritime", last_ok_at, last_error}` iff the runner has an `AisStreamIngest` (key set and not `--no-ais`), read via the runner like `_ais_feed` does; without a runner (standalone API process) iff the status file exists. With `--no-ais`, or without the key, there is no entry and the thread writes nothing. If the file's `updated_at` is older than 5 min while the runner has an ingest, `last_error = "aisstream not running"`.
12. **Shutdown.** The layer's shared `stop` event ends the loop: close the websocket (2 s timeout), final flush, exit. `live_runner.close()` joins with a 10 s timeout and logs an error on timeout. Interruptible within about 1 s.
13. **Catalog.** Append to `ports_catalog.csv` (header `locode,name,country,lat,lon,radius_nm`):
    ```
    PTLIS,Lisbon,PT,38.7000,-9.1050,12
    PTLEI,Leixões (Porto),PT,41.1850,-8.7000,12
    PTSIN,Sines,PT,37.9450,-8.8650,15
    PTSET,Setúbal,PT,38.5100,-8.8900,12
    PTFAO,Faro,PT,37.0050,-7.9200,8
    ```
    Port-basin points; the implementer may correct a value by at most 0.02 degree from OpenStreetMap and notes it under Deviations. Catalog only (not seeded); the user adds them through `POST /v1/ports {locode}`.
14. **Digitraffic poller and detector.** The poller keeps polling its whole coverage with no port filter. `watchlist_vessel`, its candidate scan and port status read `data/vessels/` by time and position only, never by `source`, so aisstream rows work unchanged. De-duplication is by `(mmsi, t)`; the sources cover disjoint areas.
15. **Provenance licence.** Add `"aisstream": "AISStream.io terms of use (free API key)"` to `SOURCE_LICENSES` in `src/seclayer/detectors/watchlist_vessel.py` (verify the wording on aisstream.io; do not claim an open licence). No other detector change. If the orchestrator rejects this edit, record a deviation (events then carry `license="unstated"`).
16. **Runbook text for the orchestrator** (RUNBOOK.md is outside the allowed files): "Portugal ships: `export AISSTREAM_API_KEY=…` in the shell that starts the layer (a `.env` file is not read), then add PTLIS/PTLEI/PTSIN/PTSET/PTFAO from the catalog (board or `POST /v1/ports`). Ships appear only after the port is added; coverage is community receivers, so offshore gaps are normal."

## Data examples
Subscription sent:
```json
{"APIKey": "<key>", "BoundingBoxes": [[[38.2, -9.6], [39.2, -8.7]]], "FilterMessageTypes": ["PositionReport","StandardClassBPositionReport","ShipStaticData","StaticDataReport"]}
```
Incoming (binary frame, UTF-8 JSON):
```json
{"MessageType": "PositionReport",
 "MetaData": {"MMSI": 273272850, "ShipName": "GEFEST    ", "latitude": 38.6931, "longitude": -9.1712,
              "time_utc": "2026-11-28 14:03:22.318353123 +0000 UTC"},
 "Message": {"PositionReport": {"UserID": 273272850, "Sog": 0.1, "Cog": 87.4, "TrueHeading": 511,
                                 "NavigationalStatus": 5, "Latitude": 38.6931, "Longitude": -9.1712}}}
```
-> `{mmsi:"273272850", t:2026-11-28T14:03:22.318353Z, lat:38.6931, lon:-9.1712, sog:0.1, cog:87.4, heading:null, nav_status:5, source:"aisstream", retrieved_at:<now>}`.
```json
{"MessageType": "ShipStaticData", "MetaData": {"MMSI": 273272850, "ShipName": "GEFEST", "time_utc": "2026-11-28 14:05:00.1 +0000 UTC"},
 "Message": {"ShipStaticData": {"ImoNumber": 9300001, "CallSign": "UBAB", "Name": "GEFEST", "Type": 80,
                                 "Destination": "LISBON", "MaximumStaticDraught": 11.2}}}
```
-> `{mmsi, imo:"9300001", name:"GEFEST", callsign:"UBAB", ship_type:80, destination:"LISBON", draught_m:11.2, updated_at:...}`.
First frame: `{"MessageType":"SubscriptionConfirmation","Message":{"CompressionEnabled":true}}` -> state connected, no row.

## Errors and edge cases
- Unknown `MessageType`, non-JSON, non-dict body, undecodable bytes, bad MMSI, missing coordinates: ignored (debug counter), never raise.
- AISStream is community-receiver based: offshore gaps and ports with no nearby receiver show 0 vessels. This is a documented limit, not an error.
- A busy box can deliver tens of messages per second; the loop only appends, and `recv` uses a timeout equal to the time to the next flush or registry check.
- Key absent or blank: `aisstream_enabled()` false, nothing started, nothing logged about the variable.
- Injected clock and `connect` are required so reconnect, debounce and flush tests run without sleeping or network.

## Tests
`tests/ingest/ais/test_aisstream*.py`, fully offline (a fake `connect` returning a scripted async websocket that records sent frames). `tests/conftest.py` autouse fixture deletes `AISSTREAM_API_KEY` so existing live-runner tests never open a socket; tests that need a key set it explicitly and inject `aisstream_factory` or `connect`.
- `test_subscription_message_shape`: keys exactly `APIKey`, `BoundingBoxes`, `FilterMessageTypes`; 4 types; corners `[lat, lon]`; first frame sent right after open.
- `test_boxes_per_port_outside_digitraffic`: PTLIS, PTSIN, FIHEL -> two boxes (PT only); padded; clamped to valid lat/lon.
- `test_boxes_merge_overlapping`: two overlapping ports -> one union box.
- `test_boxes_cap_max_20_with_warning`: 25 distant ports -> 20 boxes, one warning per registry revision.
- `test_custom_baltic_port_outside_bbox_is_subscribed`.
- `test_registry_change_resubscribes_debounced`: injected clock; two registry changes within 2 s -> exactly one extra frame carrying the final boxes; no extra frame if boxes are unchanged.
- `test_empty_boxes_close_and_idle_then_reconnect`: remove all PT ports -> socket closed, idle; add one -> reconnect and subscribe.
- `test_single_connection_only`: the fake `connect` is called once while the first socket is open, including across resubscribes.
- `test_no_eligible_ports_does_not_connect`.
- `test_binary_frames_decoded`: bytes frame parses like text; undecodable bytes ignored.
- `test_subscription_confirmation_marks_connected`: sets state `connected` and `last_ok_at`, writes no row.
- `test_rejected_key_close_without_confirmation`: server closes within 10 s, no confirmation -> `last_error == "subscription rejected or invalid key"`, next wait >= 60 s, key absent from logs and status.
- `test_close_after_data_uses_normal_backoff`: close after a data frame -> backoff 2 s, no 60 s rule.
- `test_error_frame_tolerated`: `{"error": "…key…"}` -> same handling as rejected, key replaced by `***`.
- `test_parse_position_report`, `test_parse_class_b_position`, `test_parse_ship_static_data`, `test_parse_static_data_report_halves`.
- `test_parse_unavailable_values`: heading 511, cog 360, sog 102.3, lat 91, lon 181, (0, 0), IMO 0 -> nulls or dropped.
- `test_parse_metadata_key_case_variants`: `MMSI`/`mmsi`, `Latitude`/`latitude`; body coordinates preferred over MetaData; MetaData fallback when the body lacks them.
- `test_parse_time_formats`: Go-style, nanosecond fraction truncated, ISO 8601, missing -> received_at, +11 min future dropped, older than 24 h dropped.
- `test_parse_ignores_valid_dimension_eta_timestamp` (`Valid: false` still yields a row).
- `test_parse_malformed_never_raises`.
- `test_flush_writes_hourly_partitions_with_source`: rows across an hour boundary -> two files; `source == "aisstream"`; `scan_vessel_states` returns them; duplicates collapse.
- `test_flush_failure_keeps_buffer_then_recovers` (error cleared after success; no duplicates).
- `test_static_merge_with_digitraffic_no_lost_update`: two threads, 200 iterations through `update_static` -> union of mmsi sets, null-fill kept; `AisPoller.poll_static` uses it.
- `test_digitraffic_rows_still_have_source_digitraffic` (regression).
- `test_reconnect_backoff`: plain connect failures -> waits 2, 4, 8, 16 s (jitter pinned to 0), capped at `backoff_max_s`; reset after a connection that saw a frame.
- `test_quiet_connection_not_reconnected_before_stale_limit`: no frames for 600 s after connect with a frame delivered -> no reconnect; after 900 s -> reconnect. Keepalive timeout -> reconnect.
- `test_key_absent_thread_not_started`: env unset or blank -> no `AisStreamIngest`, no status file, no feed; `--no-ais` with key set -> same.
- `test_key_never_logged_or_persisted`: sentinel key; caplog at DEBUG, status JSON, `repr(settings)`, `repr(ingest)`, exception paths -> sentinel only in the frame sent to the fake socket.
- `test_status_feed_entry`: runner with ingest -> feed `aisstream` with `last_ok_at`/`last_error`; stale file -> "aisstream not running"; no runner and no file -> no entry; `--no-ais` -> no entry.
- `test_idle_heartbeat_keeps_status_fresh`: no eligible ports -> status rewritten every 60 s with `state: "idle"`, `last_error` null.
- `test_shutdown_is_prompt`: `stop` while blocked in `recv` -> join within 2 s, final flush written.
- `test_port_catalog_has_portuguese_ports`: the five codes present, country PT, lat 36..42, lon -10..-6, radius 12 (PTSIN 15, PTFAO 8). Does NOT pin the catalog total; the 17 existing codes are still present.
- `test_vessel_detector_source_agnostic`: aisstream-sourced rows for a listed MMSI inside the PTLIS zone give a `watchlist_vessel` event whose track evidence `source == "aisstream"` and provenance licence matches `SOURCE_LICENSES["aisstream"]`.
- Full suite stays green (`uv run pytest`); count-pinning catalog tests updated where needed.

## Out of scope
- Port baselines or `port_disruption` for Portuguese ports (no AIS history).
- Historical AISStream data; MMSI filtering; other AISStream message types.
- Spoofing or dark-vessel detection.
- Seeding the Portuguese ports into the registry; alerts app or console changes (the board needs none; ships for Portugal show only after the user adds a PT port).
- Persisting the key, loading it from `.env`, or a key UI.

## Review
Verdict: **CHANGES** (design sound and consistent with Contract §4.5/§4.7; the blocking items are Revision-0 leftovers plus a few unspecified behaviours). Checked against the code: `STATIC_LOCK`/`update_static` fits `poll_static` (`merge_static` + `write_static_atomic`, poller.py:167); the thread pattern matches `MaritimeLoop` (non-daemon, shared `stop`, `close()` joins); the detector is source-agnostic (reads `source` only for the track label); websockets 17.4 is in `uv.lock` only transitively (via uvicorn[standard]), so the `pyproject.toml` line is legitimate. Allowed files are disjoint from T31 (`live_positions.py`, `routes_live.py`) and `src/alertsapp`.

Blocking
1. **Leftover contradictions with Revision 0 (the implementer will be confused).** Rewrite or delete: (a) step 5 "frame with an `error` key ... closes the socket; reconnect uses backoff" and step 10 "error frame" / "HTTP 401/403 style failures back off at the max (120 s)": replace with the Revision-0 rule (close within ~10 s and no `SubscriptionConfirmation` and no data frame -> `last_error` "subscription rejected or invalid key", backoff >= 60 s; error frame is a tolerant extra with the same handling). Define what counts as "confirmation seen" (a confirmation or any data frame) and that it resets `n`. (b) Step 6 says MetaData `latitude`/`longitude` are "preferred ... only as a fallback" in the same bullet, and lowercase only: say body lat/lon preferred, MetaData keys case-insensitive (`MMSI`/`mmsi`, `ShipName`, `Latitude`/`latitude`, ...). Also `Message` body must be located case-tolerantly only if needed; state it. (c) Step 3 "within 1 s" vs the verified 3 s limit: keep "send immediately, well inside 3 s" and drop the "about 3 s" guess. (d) Step 4 last sentence "If AISStream rejects a mid-stream resubscribe ... fall back to reconnect": keep only as the tolerant fallback and say a mid-stream close without confirmation does NOT use the 60 s key-rejected backoff when the connection previously delivered data. (e) "Errors and edge cases" bullet 1 ("docs were not fetched", "bad key yields an error frame or a close", `MAX_BOXES` "conservative assumption", "subscription must be sent right after connect") and the `websockets`/`pyproject.toml` bullet ("may not edit pyproject.toml, report it") contradict Revision 0 and the Files list: remove/replace. (f) Body of "Interfaces" still has `stale_after_s: 90` and `static_flush_interval_s` fine, but see item 3. (g) Tests `test_reconnect_backoff` (2/4/8/16 s, fine for plain connect failures) and `test_error_frame_sets_last_error_and_reconnects` need the new rule; see item 8.
2. **No-network guarantee for existing tests.** `live_runner` starts the thread when `AISSTREAM_API_KEY` is set and `config.ais` is true. Any developer or CI env with the key set makes the existing live-runner tests open a real websocket. Require an injectable factory (e.g. `LiveRunner(..., aisstream_factory=None)` or `aisstream_connect=`) and an autouse `monkeypatch.delenv("AISSTREAM_API_KEY", raising=False)` in the live-runner test fixtures (or `tests/conftest.py` only if the file already exists and the spec lists it under Files). State which; the spec currently lists neither.
3. **`stale_after_s = 90` causes reconnect churn on quiet boxes.** Faro or Setubal can legitimately deliver nothing for minutes; a forced reconnect every 90 s burns the 3-connection/IP budget and re-triggers the 3 s subscription window for nothing. Use websockets' own ping keepalive (default 20 s/20 s) for dead-socket detection and make `stale_after_s` default >= 600 (or apply it only after the connection has delivered at least one data frame). Update `test_stale_stream_reconnects`.
4. **Status/feed rules are internally inconsistent.** Step 1 ("no status file written, no `aisstream` entry unless started") vs step 11 ("entry when the status file exists or the key is set", "`aisstream not running` when file older than 5 min and layer runs with ais on") vs test `with --no-ais runner -> no entry`. Pick one: entry iff the runner has an `AisStreamIngest` (key set and not `--no-ais`), read via `runner` like `_ais_feed` does; without a runner (standalone API) entry iff a status file exists. Also: while idle (no eligible port, `boxes: 0`) the thread must still rewrite the status file at least every 60 s (heartbeat), otherwise the 5-min "not running" rule fires falsely; and `last_error` for idle should be null. Define `last_ok_at` once: step 11 says last message or flush, the status model says "last flush that wrote rows, or last message received": use `max(last_message_at, last flush)`, and a `SubscriptionConfirmation` sets it too (Revision 0).
5. **Step 9 (`missing_columns="insert"` "if not already working") is a guess and conflicts with T31's approved note.** Verified: `scan_vessel_states` does not tolerate missing columns, but `_conform` always writes `source`, so no real file lacks it, and `live_maritime._scan_candidates` (not editable here) has the same limitation. Delete step 9's second half and `test_old_files_without_source_read_as_digitraffic`; keep only the regression `test_digitraffic_rows_still_have_source_digitraffic`. T31 uses `fill_null("digitraffic")` and needs nothing from T33 in `writer.py` beyond `STATIC_LOCK`/`update_static`.
6. **Provenance licence for Portuguese events.** `SOURCE_LICENSES` in `detectors/watchlist_vessel.py` has no `aisstream`, so events carry `license="unstated"`. Step 15 only records a deviation. Better: allow a one-line edit adding `"aisstream": "AISStream.io terms (free API key)"` (check the exact wording on aisstream.io/terms; do not claim an open licence) to `src/seclayer/detectors/watchlist_vessel.py`, plus the matching assertion in `test_vessel_detector_source_agnostic`. If the orchestrator refuses the edit, keep the deviation, but say so explicitly.
7. **Resubscribe timing undefined.** Revision 0 says "debounced at least 2 s", step 4 polls the revision every 5 s. State: the first subscription is sent immediately after open; any later subscription is sent only when (box list changed) and (>= 2 s since the last send), at most one pending; a failure to send (closed socket) falls into the normal reconnect, which then subscribes with the current boxes. Add a test with an injected clock: two registry changes within 2 s -> one extra frame with the final boxes.
8. **Missing tests for Revision-0 behaviour.** Add: binary frame (bytes) decode; `SubscriptionConfirmation` frame -> connected, `last_ok_at` set, no row; close within 10 s with no confirmation -> `last_error`, backoff >= 60 s, key absent from logs/status; MetaData key case variants and body-preferred coordinates; nanosecond `time_utc` truncated; `Valid`/`Dimension`/`Eta`/`Timestamp` ignored (state whether `Valid: false` drops the row; recommend: ignore the field); `MAX_BOXES` 20 cap with warning; exactly one connection (second `connect` call never made while the first is open, including across resubscribes).

Non-blocking
9. (nit) `port_boxes` exists in `live_maritime.py` with a different signature/return type (tuples lat_lo..lon_hi); rename the new one `subscription_boxes` to avoid import confusion. Clamp lat to [-90, 90] and lon to [-180, 180] in boxes.
10. (nit) `DIGITRAFFIC_BBOX` skip rule: verified all 17 existing catalog ports (FI, EE, SESTO) fall inside lat 58.5..70.5, lon 17.0..32.5, and the five PT ports fall outside. A custom port added in the Baltic outside the box (e.g. Gdansk) would be subscribed on AISStream: intended, say so in a sentence.
11. (nit) Step 7 flush performs synchronous Parquet writes inside the asyncio loop (blocks `recv` for a few ms; the "final flush bounded to 5 s" cannot be enforced). Either use `asyncio.to_thread` with `wait_for(5)` or drop the bound.
12. (nit) The key must be in the process environment; `.env` is only read by pydantic fields, so a key placed in `.env` is not seen. Say so in the runbook note or load it explicitly (no logging).
13. (nit) Step 7 "static rows ... new rows only" vs "latest wins by mmsi": say `update_static` receives the batch since the last static flush, and an empty batch writes nothing. `STATIC_LOCK` must wrap read + merge + write (as written); `AisPoller._static` stays a cache only and must not be used as the merge base after the change (it is only for `vessels_known`).
14. (nit) Existing catalog tests (`tests/test_sites.py`, `tests/api/test_api_sites.py`) may pin counts; the full-suite run covers it, but list them as "may need a count update" under Files.
15. (nit) Out of scope should say the alerts board needs no change, but the ship layer for Portugal shows ships only after the user adds the PT port (already stated); add a runbook line (RUNBOOK.md is outside the allowed files, so give the orchestrator the text).

### Round 2
Verdict: **APPROVE** (all 15 round-1 issues are resolved in the body; no contradiction left between Revision 1, Behaviour, Interfaces, Errors and Tests; Revision-0 is fully folded in). `tests/conftest.py`: no root conftest exists; the seven sub-conftests (`a2a, alerts, api, detectors, devconsole, facilities, ingest/ais`) live in `__init__`-less dirs as today, so a root autouse `delenv` composes with them and cannot clash; tests that set the key do it inside the test, after the fixture. Apply these during implementation:
1. (small, fix in code) Step 11 heartbeat covers only the idle state. A connected socket on a quiet box with an empty buffer writes no status for more than 5 min, so `/v1/status` would wrongly show "aisstream not running". Rewrite the file every `idle_heartbeat_s` (60 s) in every state (connected, backoff, idle), not only idle; `last_ok_at` stays the last frame time while connected. Add that to `test_idle_heartbeat_keeps_status_fresh` (a connected-but-quiet case).
2. (nit) Step 5 "at least 60 s, further doubling up to `backoff_max_s`": say the wait is `max(rejected_backoff_s, normal backoff)` for the first rejection and doubles per consecutive rejection (60, 120, capped 120).
3. (nit) `AisStreamStatus` has no `last_message_at`; step 11 uses `last_ok_at` only, which is consistent, just confirm the old field is not expected by tests.

## Deviations
- Key also read from `.env` (user request, orchestrator): `resolve_api_key()` in aisstream.py takes os.environ first, else the `.env` value via `AisSettings.aisstream_api_key` (SecretStr, `validation_alias=AISSTREAM_API_KEY`, repr hidden; empty = unset). `aisstream_enabled()` uses it; the runner's default factory uses it. `tests/conftest.py` autouse fixture also sets `aisstream.ENV_FILE = None` so the real `.env` is never read; `test_resolve_api_key_env_first_then_env_file` covers a tmp `.env`. `settings.py` edited (was not in the original Files list). Step 1's "`.env` is NOT read" no longer applies.
- Licence string used: "AISStream.io terms of use (free API key)"; the terms wording on aisstream.io was NOT verified (no network access used): unverified.
- `parse_message` also returns an `ErrorFrame` variant (tolerant error-frame handling); `AisStreamIngest.__init__` has an extra keyword `jitter` (testability). `AisStreamSettings` uses `env_ignore_empty` and no env_file.
- Status file is rewritten every `idle_heartbeat_s` in every state; rejected backoff is max(normal, 60 * 2^(k-1)) capped at max(backoff_max_s, 60); no `last_message_at` field anywhere.
- `normalize.py` unchanged: the private helpers are imported by name from aisstream.py.
- Websockets logger pinned to INFO (`seclayer.ingest.ais.aisstream.ws`) so DEBUG frame logging cannot leak the subscription.
- `tests/ingest/ais/test_ais_poller.py` edited: the write-failure test now patches `writer.write_static_atomic` (poller goes through `update_static`). `tests/test_sites.py::test_port_catalog` relaxed (first 17 codes; non-PT radius/box checks). Tests live in `test_aisstream_parse.py` and `test_aisstream_runtime.py`.
- `pyproject.toml` gained `websockets>=13`; `uv.lock` was updated by `uv run`.
- Known flake (pre-existing, not from T33): `tests/ingest/ais/test_ais_writer.py::test_scan_range_dedupe_sort` assumes file-name order within the same millisecond, but names carry a random uuid suffix; fails intermittently.
- No live connection was attempted.
