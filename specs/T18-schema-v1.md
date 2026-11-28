# T18 Schema v1 core (maritime domain, vessel subject fields, extended EventFilter)
Status: done
Brief: Add `domain: maritime`, event type `watchlist_vessel`, subject kinds `vessel`/`port` and subject fields `mmsi/imo/name/flag/port`, store columns, and `EventFilter` fields `domain/port/mmsi/imo` through every filter entry point. Strictly additive (CLAUDE.md §4.5).

Baseline before this task: `uv run pytest -p no:warnings` = **622 passed, 5 skipped** (28 Nov). Polars is **2.2.0**.

## Goal
Make the event model, the Parquet store, `EventFilter` and the REST / MCP / A2A / webhook filter parsing able to carry maritime events and filter on vessel and port fields. No detector, ingest, live runner, site registry or UI work. Every v0 event, every v0 Parquet file and every existing test must stay valid and unchanged in behaviour (air events must serialize and render exactly as before, except for the five new null subject keys in full-event JSON).

## Files
- create: `tests/test_schema_v1.py` (model, store, filter tests)
- create: `tests/api/test_api_maritime.py` (REST, subscription, MCP tests)
- modify: `src/seclayer/models.py`
- modify: `src/seclayer/filters.py`
- modify: `src/seclayer/store.py`
- modify: `src/seclayer/api/params.py` (query params and allow-list)
- modify: `src/seclayer/api/mcp_server.py` (`query_events` arguments)
- modify: `src/seclayer/api/shared_views.py` (compact row and `explain_event_text`)
- modify: `src/seclayer/testing.py` (add `make_vessel_event`; do not change `make_event`)
- modify: `src/alertsapp/models.py` (`LayerSubject`, `LayerEvent` accept new fields)
- modify (append tests only): `tests/a2a/test_a2a_oneshot.py`, `tests/alerts/test_alerts_matching.py`

Nothing else. Checked and needing **no** change: `src/seclayer/api/routes.py` and `routes_subscriptions.py` / `schemas.py` (they take `EventFilter` directly, so the subscription body filter and webhook matching gain the fields automatically); `src/seclayer/a2a_agent/parser.py` (data-part `filter` is passed to `EventFilter(**raw)`, so the strict validation is inherited; text keywords are T24); `src/seclayer/a2a_agent/watches.py` (uses `filter.matches`); `src/alertsapp/matching.py` (see Behaviour 9). `src/devconsole` (see Behaviour 10) needs no change.

## Interfaces

### models.py
```python
class EventType(StrEnum):            # add one member
    watchlist_vessel = "watchlist_vessel"

class SubjectKind(StrEnum):          # add two members
    vessel = "vessel"
    port = "port"

_MMSI_RE   = re.compile(r"^\d{9}$")
_IMO_RE    = re.compile(r"^\d{7}$")
_FLAG_RE   = re.compile(r"^[A-Z]{2}$")
_LOCODE_RE = re.compile(r"^[A-Z0-9]{5}$")

def normalize_imo(value: Any) -> Any:
    """str: strip, drop a leading 'IMO' (case-insensitive) and following whitespace, '' -> None.
    Non-str / None returned unchanged. Does NOT check the digits."""

class Subject(_Base):                # new fields appended AFTER `airfield`, all `str | None = None`
    mmsi: str | None = None
    imo: str | None = None
    name: str | None = None
    flag: str | None = None
    port: str | None = None

class Event(_Base):
    domain: Literal["air", "maritime"] = "air"
```
`models.py` exports `normalize_imo`; `filters.py` imports it (and the regexes if convenient, otherwise defines its own identical ones).

### filters.py
```python
class EventFilter(BaseModel):        # new fields, appended after `icao24`/before `h3` is irrelevant; all `list[...] | None = None`
    domain: list[Literal["air", "maritime"]] | None = None
    port: list[str] | None = None     # UN/LOCODE, 5 chars, upper-cased
    mmsi: list[str] | None = None     # 9 digits
    imo: list[str] | None = None      # 7 digits, leading "IMO" stripped
```

### store.py
```python
EVENT_SCHEMA  # add after "subject_airfield" (in this order):
    "subject_mmsi": pl.Utf8, "subject_imo": pl.Utf8, "subject_name": pl.Utf8,
    "subject_flag": pl.Utf8, "subject_port": pl.Utf8,
_SUBJECT_FIELDS = ("icao24", "registration", "callsign", "type_code", "operator", "airfield",
                   "mmsi", "imo", "name", "flag", "port")      # same order as EVENT_SCHEMA

def _scan(files: Sequence[Path]) -> pl.LazyFrame:
    """The only way the store opens event Parquet files."""
    return pl.scan_parquet(files, schema=EVENT_SCHEMA, missing_columns="insert")
```

### api/params.py
`get_event_filter` gains `domain`, `port`, `mmsi`, `imo`: `list[str] | None = Query(None)` (same repeat-or-comma style as `airfield`), passed through `_join`. `EVENT_QUERY_PARAMS` gains `"domain", "port", "mmsi", "imo"`.

### api/mcp_server.py
`query_events` gains `domain`, `port`, `mmsi`, `imo`, each `list[str] | str | None = None`, forwarded to `EventFilter(...)`.

### api/shared_views.py
`compact_event_row` and `explain_event_text` change as in Behaviour 7 and 8.

### testing.py
```python
def make_vessel_event(
    *, id: str | None = None, start: datetime | None = None, end: datetime | None = None,
    detected_at: datetime | None = None, lon: float = 27.183, lat: float = 60.564,   # Hamina
    mmsi: str | None = "273272850", imo: str | None = "9302139", name: str | None = "GEFEST",
    flag: str | None = "RU", port: str | None = "FIHMN",
    score: float = 0.75, confidence: float = 0.9, **overrides: Any,
) -> Event
```
Builds an `Event` with `type=watchlist_vessel`, `domain="maritime"`, `subject=Subject(kind=vessel, mmsi, imo, name, flag, port)`, `baseline=None`, one `track` evidence (as `make_event`), provenance `watchlist_vessel@0.1` with source `Digitraffic Marine` / license `CC BY 4.0`, summary `"Listed vessel GEFEST (MMSI 273272850) in port FIHMN"`. Same defaults for times/id as `make_event` (copy its logic). `**overrides` is applied last, like `make_event`.

## Behaviour

1. **Subject validators (models.py).** All use the existing `_opt_str` (strip; empty becomes None):
   - `mmsi`: before: `_opt_str()`; after: if not None must match `_MMSI_RE`, else `ValueError("mmsi must be 9 digits")`.
   - `imo`: before: `normalize_imo`; after: must match `_IMO_RE`, else `ValueError("imo must be 7 digits")`. Input `"IMO 9302139"`, `"imo9302139"` and `" 9302139 "` all become `"9302139"`. Numbers are not accepted (`9302139` as int fails type validation; the model is strict str).
   - `name`: `_opt_str()` only (plain trimmed string; no case change, no length rule beyond non-empty).
   - `flag`: before: `_opt_str(upper=True)`; after: must match `_FLAG_RE`, else `ValueError("flag must be ISO 3166-1 alpha-2")`. No check against the real country list.
   - `port`: before: `_opt_str(upper=True)`; after: must match `_LOCODE_RE`, else `ValueError("port must be a 5-char UN/LOCODE")`.
   - Put the new `before`/`after` validators in the same style as the existing ones (`_n_upper` list can be extended for `flag`, `port`; keep one validator per concern).

2. **Event cross-checks (models.py, in the existing `_cross_checks` after-validator, appended after the current checks).** Error messages as given:
   - `self.type == watchlist_vessel` and `self.domain != "maritime"` -> `"watchlist_vessel requires domain maritime"`.
   - `self.type in {airport_disruption, watchlist_flight}` and `self.domain != "air"` -> `"<type> requires domain air"`.
   - `self.domain == "maritime"` and `self.subject.kind not in {vessel, port}` -> `"maritime events need subject.kind vessel or port"`.
   - `self.subject.kind in {vessel, port}` and `self.domain != "maritime"` -> `"subject.kind vessel/port requires domain maritime"`.
   - Not enforced (on purpose): reserved types `gnss_interference` / `transponder_gap` keep any domain; an air event is not forced to a particular air `kind`; no rule requires mmsi or port on a vessel event (the detector decides what it fills).
   - **Existing data and tests cannot break:** before this task `domain` was `Literal["air"]`, so every stored and test event has `domain == "air"`. Grep of `tests/` and `src/` finds no event with `kind` `vessel`/`port` or domain other than `air`. Checks 1 and 2 are therefore vacuously satisfied by all existing data.

3. **EventFilter validators (filters.py).**
   - `domain`: its own `mode="before"` validator `_listify_domain`: `_to_list(v)` then lower-case each str item; do NOT add `domain` to the existing `_listify` field list (avoids validator-order ambiguity). Pydantic's `Literal` then rejects unknown values (`domain=sea` -> ValidationError).
   - `port`, `mmsi`, `imo`: add to the `_listify` before-validator field list. Add after-validators: `port` upper-cased then each must match `^[A-Z0-9]{5}$` (`"port must be a 5-char UN/LOCODE: 'X'"`); `mmsi` each `^\d{9}$`; `imo` each passed through `normalize_imo` then `^\d{7}$`. Messages in the style of `_check_icao24` (`f"mmsi must be 9 digits: {x!r}"`).
   - Duplicates are kept as given (same as the other list fields).

4. **`matches()` (filters.py), appended next to the icao24 check:**
   ```python
   if self.domain is not None and event.domain not in self.domain: return False
   if self.port   is not None and event.subject.port not in self.port: return False
   if self.mmsi   is not None and event.subject.mmsi not in self.mmsi: return False
   if self.imo    is not None and event.subject.imo  not in self.imo:  return False
   ```
   (`None not in list` is True, so an air event never matches a port/mmsi/imo filter.)

5. **`_filter_expr` (store.py), same position:**
   ```python
   if flt.domain is not None: exprs.append(pl.col("domain").is_in(list(flt.domain)))
   if flt.port   is not None: exprs.append(pl.col("subject_port").is_in(flt.port).fill_null(False))
   if flt.mmsi   is not None: exprs.append(pl.col("subject_mmsi").is_in(flt.mmsi).fill_null(False))
   if flt.imo    is not None: exprs.append(pl.col("subject_imo").is_in(flt.imo).fill_null(False))
   ```
   `domain` is never null in stored data (always written; v0 files carry it), so no `fill_null`.

6. **Store (store.py).**
   - `event_to_row` / `row_to_event` already iterate `_SUBJECT_FIELDS`; extending the tuple adds the five columns (`row_to_event` reads `row[f"subject_{n}"]`, which is always present after `_scan`). Column order of `event_to_row` must equal `EVENT_SCHEMA` order (`tests/test_store.py` asserts this).
   - **Old files:** replace every `pl.scan_parquet(...)` on event files with `_scan(...)`: in `_append_locked` (the dedupe `select("id")`), `get`, `query`, `count`, `latest_detected_at`. Verified on Polars 2.2.0 that `pl.scan_parquet(files, schema=S, missing_columns="insert")` over a mix of old (fewer columns) and new files returns null for the missing columns, supports `.filter(...)` on them and `.select("id")`. Do not rewrite or migrate old files. New writes use the full `EVENT_SCHEMA` (`pl.DataFrame(rows, schema=EVENT_SCHEMA)` already does).
   - Dedupe/append/cursor/sort logic is unchanged. A forward-compat limit to note, not solve: a file with columns NOT in `EVENT_SCHEMA` would fail (`extra_columns` default `raise`); the store never writes such files.
   - Other readers of the events dir: `src/devconsole/datainspect.py` only counts rows (`select(pl.len())`), unaffected. No other module reads event Parquet.

7. **`compact_event_row` (shared_views.py).** Currently `subject = event.subject.model_dump(mode="json")`. Change to: dump, then drop each of the five new keys (`mmsi, imo, name, flag, port`) **whose value is None**. Air events then produce byte-identical rows (the golden tests in `tests/api/test_api_mcp_golden.py` and `tests/a2a/test_a2a_oneshot.py` pin the exact JSON and must pass unmodified); vessel events show `mmsi`, `name`, `port` etc. when set. Key order of the kept keys stays model order. Implement as a small private helper `_compact_subject(subject)`.

8. **`explain_event_text` (shared_views.py).** Output for air events must stay byte-identical (golden). Additions only when `event.subject.kind` is `vessel` or `port`:
   - After the `Score: ...` line insert one line `Subject: <what>.` where `<what>` is built from set fields only: `vessel <name or "unnamed">` (kind vessel) or `port <port>` (kind port), then in parentheses the comma-joined list of `MMSI <mmsi>`, `IMO <imo>`, `flag <flag>`, then, for a vessel with `port`, ` at port <port>`. Example: `Subject: vessel GEFEST (MMSI 273272850, IMO 9302139, flag RU) at port FIHMN.`
   - Before the final caveat line insert: `AIS identity is self-reported and can be wrong or spoofed; a list match is not proof of sanctions evasion.` The final line `Event evidence supports the stated detection and does not establish attribution or intent.` stays last and unchanged.

9. **Alerts app (compat only).** In `src/alertsapp/models.py`: `LayerSubject` gains `mmsi`, `imo`, `name`, `flag`, `port` (`str | None = None`); `LayerEvent` gains `domain: str = "air"`. `LayerEvent.type` and `LayerSubject.kind` are already plain `str`, and the models use `extra="ignore"`, so a maritime webhook already validates; the new fields are for T25. `src/alertsapp/matching.py` does not break on vessel subjects: airfield/aircraft/operator targets test `is not None` on the air fields and return False for a vessel; an area (H3/bbox) target works from `event.location`; a rule with no target and no `event_types` matches every event including maritime (accepted). `layer_sync.SUBSCRIPTION_FILTER` limits the alerts app's own layer subscription to the two air types, so it will not receive maritime events until T25 changes it; do not touch it here.

10. **Dev console (check only).** Hard-coded lists exist in `src/devconsole/static/js/dev-events.js`, `dev-webhooks.js` (`TYPES = ["airport_disruption", "watchlist_flight"]`) and `dev-a2a.js` (filter form types). They only limit what the type checkboxes offer; the proxy forwards query strings, so maritime events still show in the raw lists. No change here; T25 adds `watchlist_vessel` and the new filter inputs.

11. **A2A.** No code change. `parser._build_filter` constructs `EventFilter(**raw)`, so `{"filter": {"port": ["fihel"]}}` is accepted and upper-cased, and `{"filter": {"port": ["X"]}}` returns the existing `input-required`/failed reply with `Invalid filter: port: ...`. The `SkillRequest`/artifact `filter` echo uses `model_dump(mode="json", exclude_none=True)`, which now includes the new keys only when set. Do not add text keywords (T24). The Agent Card text is left as is.

12. **REST.** Routes need no change; `GET /v1/events?domain=maritime&port=FIHMN&mmsi=273272850&imo=IMO9302139` works with repeat/comma values. Event JSON gains `"mmsi":null,...` keys in `subject` (always present, nulls kept, as the contract's "nulls are part of the schema"); `domain` was already in the JSON. `tests/api/test_api_events.py` compares `item == event.model_dump(mode="json")` and top-level key sets, so it stays green.

## Data examples
Shadow-fleet tanker in a monitored port (all fields; `baseline` null; `evidence` `ev1` is the vessel track GeoJSON, `ev2` the watchlist hit):
```json
{
  "id": "evt_01M8HD0D4069JP2H57J1GDYBNS",
  "type": "watchlist_vessel",
  "domain": "maritime",
  "time": {"start": "2026-11-28T15:12:00Z", "end": "2026-11-28T15:40:00Z", "detected_at": "2026-11-28T15:41:00Z"},
  "location": {"h3": "871122135ffffff", "point": [27.183, 60.564], "geometry": null},
  "subject": {"kind": "vessel", "icao24": null, "registration": null, "callsign": null, "type_code": null,
              "operator": null, "airfield": null, "mmsi": "273272850", "imo": "9302139",
              "name": "GEFEST", "flag": "RU", "port": "FIHMN"},
  "score": 0.75,
  "confidence": 0.9,
  "baseline": null,
  "summary": "Listed vessel GEFEST (MMSI 273272850, shadow fleet) in port FIHMN",
  "evidence": [
    {"id": "ev1", "kind": "track", "uri": "evidence/evt_01M8HD0D4069JP2H57J1GDYBNS/ev1.geojson",
     "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
     "source": "Digitraffic Marine", "captured_at": "2026-11-28T15:41:00Z"},
    {"id": "ev2", "kind": "watchlist_hit", "uri": "evidence/evt_01M8HD0D4069JP2H57J1GDYBNS/ev2.json",
     "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
     "source": "OpenSanctions", "captured_at": "2026-11-28T15:41:00Z"}
  ],
  "provenance": {"detector": "watchlist_vessel@0.1", "run_id": "live-20261128T1541",
                 "sources": [{"name": "Digitraffic Marine", "license": "CC BY 4.0", "retrieved_at": "2026-11-28T15:40:00Z"},
                             {"name": "OpenSanctions", "license": "CC BY-NC 4.0", "retrieved_at": "2026-11-28T06:00:00Z"}]},
  "related": []
}
```
The corresponding `compact_event_row` subject: `{"kind":"vessel","mmsi":"273272850","imo":"9302139","name":"GEFEST","flag":"RU","port":"FIHMN"}` plus the six null air keys left in place (`icao24`... `airfield`, unchanged behaviour: only the five NEW keys are dropped when None).
Compact-row decision restated: air row subject stays exactly `{"kind":"airfield","icao24":null,"registration":null,"callsign":null,"type_code":null,"operator":null,"airfield":"EKCH"}`.

`explain_event` text for it:
```
watchlist_vessel: Listed vessel GEFEST (MMSI 273272850, shadow fleet) in port FIHMN
Score: 0.75; confidence: 0.9.
Subject: vessel GEFEST (MMSI 273272850, IMO 9302139, flag RU) at port FIHMN.
Evidence ev1: kind=track, ...
Evidence ev2: kind=watchlist_hit, ...
AIS identity is self-reported and can be wrong or spoofed; a list match is not proof of sanctions evasion.
Event evidence supports the stated detection and does not establish attribution or intent.
```

## Errors and edge cases
- `Subject(kind="vessel", mmsi="12345678")` (8 digits) -> ValidationError; `mmsi="27327285A"` -> error; `imo="IMO9302139"` -> `"9302139"`; `imo="930213"` -> error; `flag="ru"` -> `"RU"`; `flag="RUS"` -> error; `port="fihmn"` -> `"FIHMN"`; `port="FIHM"` -> error; `name="  "` -> None.
- `Event(type=watchlist_vessel)` with domain `air` (default) fails with the cross-check message, so constructing a maritime event without `domain="maritime"` is an error by design.
- REST `mmsi=abc` -> 422 `invalid_filter` (the `err()` path in `params.py` already maps ValidationError); `domain=sea` -> 422; `portt=FIHMN` -> 422 `unknown_parameter`.
- MCP bad `mmsi` -> tool error `invalid_filter` (existing `except (ValueError, TypeError)` path; Pydantic `ValidationError` is a `ValueError`).
- Reading a store that mixes v0 and v1 partition files, and a store of only v0 files, both work; filtering v0 rows by `port`/`mmsi`/`imo` never matches them; `domain=air` matches all v0 rows.
- Subscriptions persisted before this change (filter JSON without the new keys) still load.
- Old hard-coded webhook body in `tests/alerts/test_alerts_signature.py` is a static byte string for the alerts HMAC check and is unaffected.

## Tests
Run `uv run pytest -p no:warnings` at the end: expect the baseline 622 passed, 5 skipped plus the new tests, 0 failed; no existing test edited (only the two files marked "append tests only" gain tests at the end).

**tests/test_schema_v1.py**
- `test_subject_vessel_fields_normalised`: `Subject(kind="vessel", mmsi=" 273272850 ", imo="IMO 9302139", name="  GEFEST ", flag="ru", port="fihmn")` -> `("273272850","9302139","GEFEST","RU","FIHMN")`; `imo="imo9302139"` and `" 9302139"` also `"9302139"`; `name="  "` -> None.
- `test_subject_bad_values` (parametrize): mmsi `"12345678"`, `"1234567890"`, `"27327285A"`; imo `"930213"`, `"IMO"`, `"93021399"`; flag `"RUS"`, `"R1"`; port `"FIHM"`, `"FIHMN1"`, `"FI-MN"` -> each `ValidationError`.
- `test_air_event_unchanged`: `make_event()` has all five new subject fields None, `domain == "air"`; its `model_dump(mode="json")["subject"]` contains the five keys as null.
- `test_vessel_event_valid_and_roundtrips_json`: `make_vessel_event()`; `Event.model_validate_json(e.model_dump_json()) == e`; `e.domain == "maritime"`.
- `test_cross_checks` (parametrize, each expects ValidationError with the message fragment): `make_event(type="watchlist_vessel")` (domain air) -> "requires domain maritime"; `make_vessel_event(type="watchlist_flight")` -> "requires domain air"; `make_vessel_event(type="airport_disruption")` -> fails (domain air check; give it a baseline so only the domain check can fail, or just assert ValidationError); `make_event(domain="maritime")` (kind airfield/aircraft) -> "need subject.kind vessel or port"; `make_event(kind="vessel")` with domain air -> "requires domain maritime"; `make_vessel_event(kind="port", mmsi=None, imo=None, name=None, flag=None)` -> valid (a port-kind maritime event is allowed); `make_event(type="gnss_interference", domain="maritime", kind="vessel", ...)` -> valid (reserved types unconstrained); `domain="sea"` -> error.
- `test_store_roundtrip_maritime`: `store.append([make_vessel_event()])`; `store.get(id) == event`; `store.query().items == [event]`; `event_to_row(e)` keys equal `list(EVENT_SCHEMA)`; the written file schema equals `pl.Schema(EVENT_SCHEMA)` and has `subject_mmsi`.
- `test_store_reads_v0_partition_file`: build a v0 file by hand in `tmp_path/"events"/"dt=2026-11-28"/"part-OLD.parquet"`: take `event_to_row(make_event(...))` for two air events (ids on 2026-11-28), drop the five new `subject_*` keys, write `pl.DataFrame(rows, schema={k: v for k, v in EVENT_SCHEMA.items() if k not in NEW5}).write_parquet(...)`. Open `EventStore(tmp_path/"events")`: `query()` returns both events equal to the originals with new subject fields None; `count() == 2`; `get(id)` works; `latest_detected_at()` works; `query(EventFilter(port="FIHMN"))` is empty and `query(EventFilter(domain="air"))` has both. Then append a vessel event in the same partition (same ULID date): a second file appears, `query()` returns 3 newest first, `query(EventFilter(mmsi="273272850"))` returns only the vessel event, and re-appending one of the v0 events inserts 0 (dedupe sees old ids).
- `test_filter_new_fields_normalised`: `EventFilter(domain="MARITIME")` -> `["maritime"]`; `port="fihmn,FIHEL"` -> `["FIHMN","FIHEL"]`; `imo="IMO9302139,9302139"` -> `["9302139","9302139"]`; `mmsi=["273272850"]` ok. Bad: `domain="sea"`, `port="FIH"`, `mmsi="123"`, `imo="12345"` -> ValidationError.
- `test_matches_new_fields` (extend the pattern of `test_matches_each_field`): with `make_vessel_event()` match/non-match for `domain` (`maritime` / `air`), `port` (`FIHMN` / `FIHEL`), `mmsi` (`273272850` / `273000000`), `imo` (`9302139` / `9999999`); and `make_event()` (air) does not match `port`, `mmsi`, `imo` filters and does match `domain="air"`.
- `test_store_filter_parity_new_fields`: seed one store with a mix (3 air events as in `test_api_events._mixed_events` style, 3 vessel events with different mmsi/imo/port/domain incl. one with `port=None`); for each of `domain`, `port`, `mmsi`, `imo` single and combined (`domain`+`port`, `port`+`type`) assert `[e.id for e in store.query(flt, limit=100).items]` equals the newest-first ids of `[e for e in events if flt.matches(e)]` and `store.count(flt)` equals their number; assert each case is non-empty.
- `test_make_event_default_unchanged`: `make_event().subject` has `kind` airfield and nothing else changed (guards the helper).

**tests/api/test_api_maritime.py** (use the fixtures of `tests/api/conftest.py`: `client`, `app`, `seed`, `settings`; MCP via the pattern of `test_api_mcp.py::test_mcp_protocol_and_tools`)
- `test_rest_events_maritime_parity` (parametrize over `domain=maritime`, `port=FIHMN`, `port=fihmn&port=FIHEL`, `mmsi=273272850`, `imo=IMO9302139`, `domain=air`, combination `domain=maritime&port=FIHMN&min_score=0.5`): seeded mixed events; response ids equal `sorted(e.id for e in events if EventFilter(**kw).matches(e), reverse=True)`; non-vacuous.
- `test_rest_maritime_event_json`: the vessel item equals `event.model_dump(mode="json")`, and `subject.mmsi == "273272850"`.
- `test_rest_bad_maritime_filters`: `mmsi=abc`, `imo=123`, `port=FIH`, `domain=sea` -> 422 `invalid_filter`; `portt=X` -> 422 `unknown_parameter`.
- `test_subscription_filter_accepts_new_fields`: `POST /v1/subscriptions` with `filter={"domain":["maritime"],"port":["fihmn"],"mmsi":["273272850"]}` -> 201 (check the exact body helper used in `test_api_subscriptions.py`); `GET /v1/subscriptions` shows `port == ["FIHMN"]`; a bad `mmsi` -> 422.
- `test_mcp_query_events_mmsi_and_port`: seed air + vessel events; `query_events {"mmsi": "273272850"}` returns one row whose `subject` has `mmsi`, `name`, `port` and whose id is the vessel event; `{"port": "FIHMN"}` same; `{"domain": "air"}` returns only air rows and each air row's `subject` keys equal exactly `{"kind","icao24","registration","callsign","type_code","operator","airfield"}`; `{"mmsi": "abc"}` -> `isError`.
- `test_mcp_explain_event_vessel`: text contains the `Subject: vessel GEFEST (MMSI 273272850, IMO 9302139, flag RU) at port FIHMN.` line and the AIS caveat line, and ends with the standard last line.
- `test_golden_air_rows_unchanged`: existing golden tests pass untouched (no new code; listed to make the requirement explicit).

**tests/a2a/test_a2a_oneshot.py (append)**
- `test_query_by_data_port_filter`: seed an air event and a vessel event; data part `{"skill":"query_events","filter":{"port":["fihmn"]}}` -> task completed, `data["count"] == 1`, `data["events"][0] == compact_event_row(vessel)`, the echoed `data["filter"]["port"] == ["FIHMN"]`.
- `test_query_by_data_bad_mmsi`: `{"skill":"query_events","filter":{"mmsi":["12"]}}` -> not completed (the same failure/input-required state the existing bad-filter test expects; copy its assertion), message mentions `mmsi`.
- `test_watch_filter_accepts_domain`: `parse_request` of `{"skill":"watch","filter":{"domain":["maritime"]}}` (use `seclayer.a2a_agent.parser`) returns a `SkillRequest` with `filter.domain == ["maritime"]`.

**tests/alerts/test_alerts_matching.py (append)**
- `test_maritime_event_validates_and_matches_by_area_only`: `LayerEvent.model_validate` of `make_event(type="watchlist_vessel", domain="maritime", subject={"kind":"vessel","mmsi":"273272850","imo":"9302139","name":"GEFEST","flag":"RU","port":"FIHMN"}, location={"h3":"871122135ffffff","point":[27.183,60.564]})` (the `make_event` of `tests/alerts/alerts_fixtures.py`); fields readable (`event.subject.mmsi`, `event.domain == "maritime"`); an `airfield` target rule does not match; an `aircraft` target rule does not match; an area rule on parent H3 cell of `871122135ffffff` matches; a rule with no target matches. Also: a v0 event dict still validates with `domain == "air"`.
- Optional extra in the same file: `test_unknown_future_subject_fields_ignored` is already covered by the existing "unknown upstream fields" test; no new test.

**Whole suite:** `uv run pytest -p no:warnings` -> all previous 622 tests pass unchanged; JS tests not touched.

## Out of scope
- Site registry, catalogs, `/v1/ports`, `/v1/status`, MCP `get_status` (T19, T24).
- A2A text keywords (`watch mmsi`, `events at port`, `status`) (T24); Agent Card wording.
- Vessel ingest, watchlist build, `watchlist_vessel` detector, demo replay (T21–T24).
- Alerts app target kinds `port`/`vessel`, UI, `layer_sync` subscription filter; dev console type lists and filter inputs (T25).
- Migrating or rewriting old Parquet files; handling Parquet files with columns unknown to `EVENT_SCHEMA`.
- Checking `flag` against ISO country codes or `port` against a real LOCODE list.
- `port_disruption`, `ais_gap` event types (reserved in §4.5, not added to the enum).

## Review
APPROVE

Checked: Polars 2.2 `scan_parquet(files, schema=..., missing_columns="insert")` over mixed old/new files returns nulls and supports filter on the missing column, sort, head, select("id") and pl.len() (scratch test). All EventFilter construction sites (params.py, mcp_server.py, parser.py, detectors) are covered or inherit; webhooks/watches use filter.matches; MCP golden tests pin only the compact row and static byte strings, so they stay green; no overlap with T19's files (T18 touches only api/params.py and api/mcp_server.py in api/). Contract section 4.5 matches.

Issues (likely bug, fix while implementing):
1. Behaviour 3, `imo` filter after-validator: `normalize_imo("IMO")` or `""` returns None; running the 7-digit regex on None raises TypeError, which pydantic does not wrap, so REST would return 500 and A2A/MCP might miss it (MCP catches TypeError, A2A parser catches TypeError, REST `get_event_filter` catches only ValidationError). Fix: in the after-validator raise `ValueError(f"imo must be 7 digits: {x!r}")` when the normalized value is None or does not match; add `imo="IMO"` to the bad-filter test.

Nits (non-blocking):
- Data example summary ("..., shadow fleet) in port FIHMN") differs from the `make_vessel_event` summary ("Listed vessel GEFEST (MMSI 273272850) in port FIHMN") and from the explain example's first line; the explain test should use the helper's summary or pass `summary=` explicitly.
- Strict kind/domain cross-check ("maritime needs kind vessel or port") blocks a future area-kind maritime event (e.g. port_disruption with kind area); acceptable now, T23+ must use kind port.
- `_append_locked` dedupe passes the full EVENT_SCHEMA for an id-only select; fine, just note `extra_columns` default raises for foreign columns (already documented).

## Deviations
- `Subject(imo="IMO")` (bare prefix) raises "imo must be 7 digits" instead of becoming None: the `_n_imo` before-validator rejects a non-empty input that normalizes to nothing, to satisfy the `test_subject_bad_values` case `imo="IMO"`; `normalize_imo("IMO")` itself still returns None as specified. Reviewer Issue 1 (filter imo ValueError) and the explain-test nit (explicit `summary=`) are implemented.
- Cross-check test cases use `type="gnss_interference"` for the "maritime needs vessel/port" case and give the airport_disruption case a baseline, because the baseline check runs first.
- `tests/api/test_api_maritime.py` copies the small MCP client factory instead of importing from `test_api_mcp.py` (tests dir has no package).
