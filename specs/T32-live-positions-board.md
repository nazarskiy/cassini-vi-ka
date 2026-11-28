# T32 Alerts board: "Flights" and "Ships" live layers
Status: approved
Brief: The alerts app's Live monitoring board draws the real aircraft and ships from the layer's public REST API (Contract §4.7), as two toggleable Leaflet layers refreshed about every 15 s, through same-origin proxy routes.

## Goal
- Two toolbar toggles, "Flights" and "Ships", next to "Facilities". Each draws the latest known position per object for the current map view (`GET /v1/live/aircraft`, `GET /v1/live/vessels`, Contract §4.7).
- Demo focus is Portugal: a "Zoom to Portugal" toolbar button (next to "Zoom to Prague") flies to the Lisbon area at zoom 9; with Flights on the user sees about 19 planes moving, with Ships on the vessels there (from a second AIS source, AISStream, T33, served through the same `/v1/live/vessels`). Over the Gulf of Finland, Ships shows vessels and the sanctioned or shadow-fleet tankers in red.
- Markers are rotated by `track_deg` (aircraft) or `heading`/`cog_deg` (ships). Colour: watchlisted red; aircraft below 8,000 ft amber; others neutral (aircraft blue, ships teal).
- Refresh every ~15 s while the layer is on, the board is visible and the browser tab is visible. Markers are updated in place by `icao24` / `mmsi` (no flicker); vanished objects are removed.
- The API key stays server-side. The browser only calls `/api/live/aircraft` and `/api/live/vessels`.
- Nothing changes in `src/seclayer`. No new static file, no `pyproject.toml` change. Reuse the T30 patterns (custom pane, toggle plus localStorage pref, bbox clamp, debounce, `AbortController` plus seq gate, `startLeaflet`/`stopView` lifecycle, DOM-only popups, proxy validation and error mapping).

## Files
- modify: `src/alertsapp/layer_client.py` (two methods)
- modify: `src/alertsapp/app.py` (two routes plus small validators)
- modify: `src/alertsapp/static/board-helpers.js` (pure helpers, exported as today on `window.BoardHelpers` and CommonJS)
- modify: `src/alertsapp/static/board.js` (two layers, toolbar toggles, timer lifecycle)
- modify: `src/alertsapp/static/styles.css` (markers, toggles, status line)
- modify: `src/alertsapp/static/index.html` only if needed (expected: no change; the toolbar is built in `board.js`)
- create: `tests/alerts/test_alerts_live.py`, `tests/alerts_js/live-helpers.test.cjs`
- Not touched: `pyproject.toml`, anything in `src/seclayer`.

## Interfaces

### Layer client (`layer_client.py`)
```python
async def live_aircraft(self, *, bbox: tuple[float, float, float, float] | None,
                        airfield: str | None, max_age_s: int) -> dict[str, Any]:
    # GET /v1/live/aircraft?bbox=w,s,e,n&airfield=EKCH&max_age_s=120 (omit params that are None)
async def live_vessels(self, *, bbox: tuple[float, float, float, float] | None,
                       port: str | None, max_age_s: int) -> dict[str, Any]:
    # GET /v1/live/vessels?bbox=...&port=FIHEL&max_age_s=600
```
- Same style as `list_facilities`: bbox as `",".join(repr(float(v)))`, `self._request("GET", ...)`, return `response.json()` (a `{generated_at, items}` dict). A bare list is wrapped as `{"items": list, "generated_at": None}`.

### Proxy routes (`app.py`)
| Route | Query | Validation |
|---|---|---|
| `GET /api/live/aircraft` | `bbox?`, `airfield?`, `max_age_s=120` | see below |
| `GET /api/live/vessels` | `bbox?`, `port?`, `max_age_s=600` | see below |

Validation (error body `{"detail": {"code", "message"}}` via `_err`, as T30):
- `bbox` (AND-combined with `airfield`/`port` by the layer, T31): reuse `_parse_bbox` (4 finite numbers, in range, min<max, at most 8 x 5 degrees, else 422 `invalid_bbox`). The browser clamps tighter (6 x 4), so the proxy limit is only a guard. The layer (T31) validates bbox like `EventFilter.bbox` (no span limit; 422 `invalid_parameter`), so the proxy is never looser than the layer. The proxy forwards only `bbox`, `airfield`/`port`, `max_age_s`, because the layer answers 422 `unknown_parameter` for anything else.
- `airfield`: regex `^[A-Za-z0-9]{3,4}$`, upper-cased, else 422 `invalid_airfield`. `port`: regex `^[A-Za-z]{2}[A-Za-z0-9]{3}$`, upper-cased, else 422 `invalid_port`.
- Order of checks: first `missing_filter` (no `bbox` and no site id -> 422 `missing_filter`, no unbounded whole-feed calls from the browser), then validate the site id, then call `_parse_bbox` ONLY when `bbox` is given (`_parse_bbox(None)` raises 422 `invalid_bbox`; `bbox` is optional here). `_parse_bbox` is also used by T30 and must keep its behaviour unchanged; do not edit it, guard the call.
- `max_age_s`: `Query(default, ge=1, le=3600)` (FastAPI 422 on violation).
- Unknown browser query parameters are ignored (not forwarded). A layer 422 is mapped to 502 `layer_rejected`.

Error mapping (same as T30 `/api/facilities`):
- `LayerNotFound` with `exc.code` in (`airfield_not_found`, `port_not_found`) -> 404 with that code (a removed site must not read as a missing API); a code-less 404 (route missing, older layer) -> 502 `live_unsupported` ("layer has no live positions API")
- `LayerRejected` (4xx other than 404, e.g. 422, 401) -> 502 `layer_rejected`
- `LayerUnavailable` (layer 5xx or connection error; `LayerClient._error` maps status >= 500 to it) -> 502 `layer_unavailable`
- body not a dict with a list `items` -> 502 `layer_bad_response`
- On success: pass the body through, but cut `items` to the first 2000 (guard), and return it as `JSONResponse(content=body, headers={"Cache-Control": "no-store"})` (the T30 route returns a bare dict; this one needs the explicit response to set the header).

### Helpers (`board-helpers.js`, all pure, exported)
Constants: `LIVE_REFRESH_MS = 15000`, `LIVE_LIMIT = 2000`, `LIVE_SHIP_MIN_ZOOM = 8`, `LIVE_CIRCLE_THRESHOLD = 600`, `LIVE_AIRCRAFT_MAX_AGE_S = 120`, `LIVE_VESSEL_MAX_AGE_S = 600`, `LIVE_LOW_ALT_FT = 8000`, `LIVE_STALE_MS = 60000`, `LIVE_SHIP_ATTRIBUTION = 'AIS: Fintraffic Digitraffic (CC BY 4.0) · AISStream.io'`, `LIVE_AIRCRAFT_ATTRIBUTION = 'ADS-B: adsb.fi'` (both added to the map attribution control while their layer is on, removed when off).

```js
liveAircraftQuery(bounds, maxAgeS)  // '/api/live/aircraft?bbox=w,s,e,n&max_age_s=120' or null (invalid bounds)
liveVesselQuery(bounds, maxAgeS)    // '/api/live/vessels?bbox=...&max_age_s=600' or null
// bbox formatting reuses facilityBboxParam; bounds clamping reuses facilityClampBounds (6 x 4 degrees)
liveShipZoomOk(zoom)                // zoom >= 8 (about 5 degrees of longitude on a normal screen, inside the 6 x 4 clamp, so "centre of view only" is not shown constantly; at 7 it would be about 11 degrees)
liveUseCircles(count)               // count > LIVE_CIRCLE_THRESHOLD (600)
livePortugalView()                  // {center: [38.72, -9.14], zoom: 9} (Lisbon area)
aircraftKey(it) / vesselKey(it)     // icao24 lowercased, matches ^~?[0-9a-f]{6}$ (the `~` prefix of TIS-B / non-ICAO ids is accepted and kept) / mmsi (9 digits) as string; null if missing or malformed
mergeLive(items, keyFn)             // drop non-objects, items without key or without a finite point [lon,lat] in range; last one wins on duplicate key
diffLive(existingKeys, items, keyFn) // {add:[items], update:[items], remove:[keys]}
aircraftClass(it)                   // 'live-watch' | 'live-low' | 'live-ground' | 'live-neutral'
shipClass(it)                       // 'live-watch' | 'live-neutral'
aircraftRotation(it)                // finite track_deg normalised to [0,360), else null (dot, no rotation)
shipRotation(it)                    // heading if finite and 0..359 (511 = n/a), else cog_deg if finite and 0..359.9, else null (T31 already nulls 511 / 360; the n/a checks are defensive)
formatAlt(altFt, onGround)          // 'on ground' | '3,200 ft' | 'FL350' for >= 18000 | '-'
formatSpeed(v, unit)                // '240 kt' / '12.4 kn' (one decimal under 100) / '-'
navStatusLabel(v)                   // T31 gives lowercase string labels ('under_way_engine', 'at_anchor', 'moored', 'towing_astern', ...): humanise = underscores to spaces, first letter upper-case ('Under way engine'); numeric AIS codes 0..15 also mapped (purely defensive; T31 sends labels); null -> '-'
humanize(v)                         // generic underscores -> spaces + capitalise; used for nav_status and ship_type ('tanker' -> 'Tanker'); non-string/empty -> ''
riskLabel(risk)                     // 'sanction' -> 'Sanctioned', 'shadow_fleet' -> 'Shadow fleet', else ''
ageLabel(seenAt, nowMs)             // '12 s ago' / '3 min ago' / '' when seen_at missing or unparsable
aircraftPopupModel(it, nowMs)       // {title, subtitle, rows:[[label,value]], watchlisted, source}
vesselPopupModel(it, nowMs)         // same shape
liveStatusText({air, ship})         // per layer {on, zoomHint, count, watch, truncated, error, clamped}; see Behaviour 9
liveRequestGate({on, latestSeq}, seq) // 'drop' when !on or seq !== latestSeq, else 'apply'
liveShouldRun({on, boardVisible, docHidden, mode}) // on && boardVisible && !docHidden && mode === 'leaflet'
liveIsStale(lastOkMs, nowMs)        // true when lastOkMs is null or nowMs - lastOkMs > LIVE_STALE_MS
```
- Rules for `aircraftClass`: `watchlisted === true` -> `live-watch`; else `on_ground === true` -> `live-ground`; else finite `alt_ft` < 8000 -> `live-low`; else `live-neutral`. Unknown altitude is neutral, not amber.
- `liveRequestGate` is deliberately different from `facilityRequestGate`: live layers must refetch on every tick even with an unchanged bbox, so there is no 'skip'.

## Behaviour

### Toolbar and state
1. `board.js` state gains `st.live = { air: mk(), ship: mk() }`, `mk()` = `{on, pref, layerGroup, markers: Map, inflight, seq, timer, lastOk (ms or null), count, watch, truncated, clamped, error, zoomHint}`. Prefs in localStorage `seclayer.board.flights` / `seclayer.board.ships`, stored as '1' (on) or '0' (off); storage errors ignored. Defaults when no stored value: Flights ON (demo), Ships OFF. Helper `liveInitialOn(storedValue, layer)` (pure, tested): '1' -> true, '0' -> false, anything else -> true for air, false for ship. `setLive(..., byUser)` always writes '1' or '0' (not removal), so a user's explicit off survives reload.
2. `build()` adds two buttons after the Facilities toggle: `#boardFlights` ("Flights") and `#boardShips` ("Ships"), classes `button fac-toggle live-toggle`, `aria-pressed`, disabled with title "Needs the map basemap" until Leaflet is ready (same as `facSyncButton`; in canvas mode they stay disabled and the status says "Map unavailable"). One shared status span `#boardLiveStatus` (`role="status"`), placed after `#boardFacilityStatus`. A third button `#boardPortugal` ("Zoom to Portugal", `button quiet`) is placed next to `#boardPrague`; `zoomToPortugal()` mirrors `zoomToPrague()`: canvas mode -> toast; Leaflet not ready -> pending view then `ensureView()`; else `setLive('air', true, false)`, `setLive('ship', true, false)` (turn both layers on without persisting) and `map.setView([38.72, -9.14], 9)`.
   `liveSyncButtons()` (like `facSyncButton`) sets `disabled`, `aria-pressed` and the `.active` class on both buttons (`.fac-toggle.active` is the pressed style). It is called from `build()`, `startLeaflet`, `startCanvas()` (next to its `facSyncButton()` call) and after every `setLive`.

### Map layers
3. In `startLeaflet` (after `facStart()`), call `liveStart()`:
   - create panes `shipPane` (z-index 440) and `airPane` (z-index 460). Order, bottom to top: site zones (overlay 400) < ships 440 < facilities `facPane` 450 < aircraft 460 < default markers/popups (600). Aircraft above facilities because they move; site markers and popups stay on top.
   - create one `L.layerGroup()` per layer, bind `map.on('moveend', ...)` once: for each layer that is `on`, `liveSchedule(layer, 400)` (debounce). Do not bind `zoomend` separately.
   - apply prefs (`on = true`, add group, ships attribution), sync buttons, and if the board is visible fetch immediately.
4. `setLive(layer, on, byUser)`: no-op unless `st.mode === 'leaflet'`. On: add group to map (`map.attributionControl.addAttribution(...)` with `H.LIVE_AIRCRAFT_ATTRIBUTION` for flights, `H.LIVE_SHIP_ATTRIBUTION` for ships), `liveFetch(layer)`. Off: abort in flight, clear timer, `map.removeLayer(group)`, remove attribution, clear markers, reset counts and status. Persist pref ('1'/'0') only when `byUser`.
5. Teardown (one chosen design): `stopView()` calls `liveTeardown()`, which aborts inflight requests, clears timers, bumps `seq` on the old objects, then REPLACES `st.live.air` and `st.live.ship` with fresh `mk()` objects whose `on` is copied from the old ones (so `on` and the stored pref survive "Retry basemap"; everything else is dropped). `startLeaflet` then builds groups on the fresh objects. Every callback captures `f` (the object at schedule time) and `seq`, and is guarded by `st.live[layer] === f && f.seq === seq`.
   Early-return guard: every `liveFetch` / timer callback / `liveResume` / `moveend` handler first returns when `!st.map || !f.layerGroup || st.mode !== 'leaflet'` (with Flights default ON, `show()` can run before Leaflet has loaded; `startLeaflet` triggers the first fetch itself).

### Fetch and draw
6. `liveFetch(layer)` (`layer` is 'air' or 'ship'):
   - clear its timer. Return if `!H.liveShouldRun(...)`.
   - bounds from `map.getBounds()`, passed through `H.facilityClampBounds`; set `clamped`.
   - ships: if `!H.liveShipZoomOk(map.getZoom())`, abort, clear markers, set `zoomHint` ("Zoom in to see ships (zoom 8+)") and `return` (no fetch, no reschedule; the next `moveend` re-evaluates). Aircraft have no zoom floor (the clamp bounds the request).
   - build the URL with `H.liveAircraftQuery` / `liveVesselQuery` (null -> abort, status hint, return).
   - abort the previous inflight, `seq = ++f.seq`, new `AbortController`, `api(url, {signal})`. No "Loading" text on refresh ticks (it would flicker); only on the first load of an empty layer.
   - on success: `if (H.liveRequestGate({on: f.on, latestSeq: f.seq}, seq) === 'drop' || st.live[layer] !== f) return;` then `f.lastOk = Date.now()`, `liveApply(layer, body.items)`, update status, `liveSchedule(layer, H.LIVE_REFRESH_MS)`.
   - on `AbortError`: return silently. On other errors: ignore if the seq is stale or the layer is off; otherwise set `f.error = message`, keep existing markers, and if `H.liveIsStale(f.lastOk, Date.now())` clear the markers (do not show ghosts older than 60 s), status "<Flights|Ships> unavailable (msg)" with its own "Retry" link button per erroring layer (calls `liveFetch(layer)` for that layer only; two erroring layers show two buttons), and still `liveSchedule(layer, H.LIVE_REFRESH_MS)` so it recovers on its own.
7. `liveApply(layer, rawItems)`:
   - `items = H.mergeLive(rawItems, keyFn)`; `f.truncated = items.length >= H.LIVE_LIMIT`; `d = H.diffLive(Array.from(f.markers.keys()), items, keyFn)`.
   - `remove`: `group.removeLayer(marker)`, delete from the map.
   - Marker structure: the divIcon root `<div class="live-marker">` is positioned by Leaflet with `translate3d`, so NEVER put a transform on it. It holds one child (`<span class="live-glyph live-ac|live-ship live-watch|...">` wrapping the SVG) that carries the colour class and `style.transform = 'rotate(Ndeg)'`.
   - `update` (marker exists): `marker.setLatLng([lat, lon])`; store the desired state on the marker (`marker._live = item`, `marker._cls`, `marker._rot`) and apply it to the child element when `marker.getElement()` exists (it is null only while the group is off the map). The same apply function also runs in an `add` event handler on the marker, so a layer toggled off and on, or re-added after `invalidateSize`, never shows a stale class or rotation. Call `marker.setZIndexOffset(...)` when the watchlist state changes (1000 when watch, else 0). Update the `title` too. If this marker's popup is open (the delegated popup remembers `popupKey`), refresh its content in place.
   - A popup open on a marker that is removed (object vanished) closes with it; this is accepted.
   - `add`: create the marker with a `L.divIcon` (no external images, no `iconUrl`): `className: 'live-marker'`, `iconSize: [24, 24]`, `iconAnchor: [12, 12]`, `html` a constant inline-SVG string (aircraft: plane silhouette pointing up; ship: elongated hull arrow pointing up; null rotation: filled dot variant `live-dot`). The html string contains no data from the API. Colour comes only from the class (`live-watch`, `live-low`, `live-ground`, `live-neutral`) plus `live-ac` / `live-ship`. Options: `pane`, `keyboard: false`, `title` (callsign/name), `zIndexOffset: 1000` for `live-watch` (red on top of the pile), else 0. No per-marker `bindPopup`: one delegated popup per layer (`f.popup = L.popup()`); `group.on('click', function (e) { var m = e.layer; f.popupKey = key(m._live); f.popup.setLatLng(m.getLatLng()).setContent(livePopupNode(layer, m._live)).openOn(map); })`; `popupclose` clears `f.popupKey`.
   - Canvas fallback: when `H.liveUseCircles(items.length)` (more than 600 objects in one layer), the layer is drawn with `L.circleMarker` (radius 4, weight 1, fill opacity .85, no rotation) on one shared `L.canvas({padding: 0.5})` renderer, colours from the same classes (red `#c4452d`, amber `#d98a00`, aircraft blue `#1f6fb2`, ship teal `#1b8a8a`, ground `#8aa0b0`), same keys, same diff, same delegated popup. If the mode flips (divIcon vs circle) the layer's markers are cleared and redrawn once. This is a documented fallback; the realistic load (about 19 aircraft) never reaches it.
   - Order of operations is remove, update, add (so the marker count is never above the cap during a tick).
8. Popup (DOM-only, `el()`/`textContent`, never `innerHTML` with API data; links none):
   - aircraft: title `callsign || registration || icao24`; subtitle `registration · type_code` (omit empty); rows: Altitude (`formatAlt`), Speed (`formatSpeed(gs_kt,'kt')`), Vertical rate (`+1,200 fpm`, omit if null), Track (`123°`), Squawk, Near (`airfield`), icao24, Seen (`ageLabel`); pill "Watchlist" (red) when `watchlisted`; footer "Source: <source>" (omitted when `source` is null or missing; T31 fills vessel `source` with "digitraffic" and passes "aisstream" through, but older data may lack it).
   - vessel: title `name || 'MMSI ' + mmsi`; subtitle `ship_type` when present; rows: MMSI, IMO, Speed (`formatSpeed(sog_kn,'kn')`), Course (`cog_deg`) and Heading, Status (`navStatusLabel`), Destination, In port zone (`port`), Seen; pill `riskLabel(risk)` in red when `watchlisted`; footer "Source: <source>" (omitted when `source` is null or missing; T31 fills vessel `source` with "digitraffic" and passes "aisstream" through, but older data may lack it). Rows with null values are omitted (the API returns null for unknown).
9. Status line `#boardLiveStatus` via `H.liveStatusText`, joined by " · ", only for layers that are on, e.g.:
   - `Flights: 19 (1 watchlisted)`; `Ships: 312 (2 watchlisted)`
   - empty: `No live aircraft in view` / `No live ships in view` (success with zero items)
   - hint: `Zoom in to see ships (zoom 8+)`
   - truncated: appends `showing first 2000, zoom in for more`; clamped: appends `centre of view only`
   - error: `Flights unavailable (msg)` + Retry
   - plus `updated HH:MM:SS UTC` from the latest `generated_at` when valid (else local fetch time).

### Timer lifecycle
10. One `setTimeout` per layer, rescheduled after each completed fetch (never `setInterval`, so slow responses cannot overlap). `liveSchedule(layer, ms)` clears and sets it.
11. Pausing: `hide()` (board hidden) calls `liveStop()` = abort all inflight and clear both timers (markers stay in the map so reopening is instant); `show()` calls `liveResume()` = for each layer that is on, `liveFetch` now. `document.addEventListener('visibilitychange', ...)` (bound once at module load): hidden -> `liveStop()`; visible and `st.visible` -> `liveResume()`. All three go through `liveShouldRun`, so a timer that fires while paused returns without fetching.
12. Resume timing: `show()` unhides the pane and `invalidateSize` runs in a `setTimeout(0)`; `liveResume()` is called inside that same timeout, after `invalidateSize`, never before (otherwise the first request uses a stale or zero-size bbox). If `moveend` fires while paused, the debounced `liveFetch` returns on `liveShouldRun` without rescheduling; `liveResume` refetches.
13. Toggling a layer off aborts its fetch immediately (no late draw: the seq gate plus `f.on` check).

### Race handling
14. One `seq` per layer; a response is applied only if `liveRequestGate` returns 'apply' and `st.live[layer] === f` (guards against `stopView` having replaced state). Panning during an inflight request: `moveend` -> debounce 400 ms -> new fetch aborts the old one. Aborted fetches never touch markers or status.

## Data examples
Browser calls `GET /api/live/aircraft?bbox=-9.6,38.2,-8.6,39.2&max_age_s=120`; proxy forwards `GET /v1/live/aircraft?bbox=-9.6,38.2,-8.6,39.2&max_age_s=120` with the key and returns:
```json
{"generated_at": "2026-11-28T15:20:04Z", "items": [
 {"icao24": "4951a3", "callsign": "TAP1234", "registration": "CS-TNP", "type_code": "A320",
  "point": [-9.13, 38.78], "alt_ft": 3200, "gs_kt": 180, "track_deg": 214.0, "vrate_fpm": -700,
  "on_ground": false, "squawk": "1000", "seen_at": "2026-11-28T15:20:01Z", "airfield": "LPPT",
  "watchlisted": false, "source": "adsb.fi"}]}
```
Marker: key `4951a3`, class `live-ac live-low` (amber, 3,200 ft < 8,000), SVG rotated `rotate(214deg)`, popup title `TAP1234`, rows `Altitude 3,200 ft`, `Speed 180 kt`, `Vertical rate -700 fpm`. Status: `Flights: 1`.
A vessel `{mmsi:"273312345", name:"GELIOS", point:[28.1,59.9], sog_kn:11.2, cog_deg:78.0, heading:null, nav_status:"under_way_engine", ship_type:"tanker", destination:"PRIMORSK", watchlisted:true, risk:"shadow_fleet", source:"digitraffic"}` -> class `live-ship live-watch` (red), rotation 78 (heading null, so cog), popup status "Under way engine", subtitle "Tanker", pill "Shadow fleet".

## Errors and edge cases
- Layer without the live API (older layer, 404): both routes 502 `live_unsupported`; UI status "Flights unavailable (layer has no live positions API)"; other layers unaffected.
- Items with missing/invalid key or point are skipped (a malformed item never throws). Duplicate keys: last wins.
- `track_deg` null: draw the dot variant (no rotation). `on_ground` aircraft: dimmed neutral, not amber; T31 returns `alt_ft` null when on ground, so `formatAlt(null, true)` gives 'on ground' and null with `on_ground` false gives '-'.
- Positions come from polls about 60 s apart, so markers jump about once a minute even with a 15 s refresh. Do not interpolate or animate; the popup shows `ageLabel`. `risk` is `sanction | shadow_fleet | null`; `ship_type` is a coarse label (tanker, cargo, passenger), shown humanised in the popup subtitle.
- Heading 511, cog 360: treated as not available.
- `len(items) >= 2000` is treated as truncated (the layer has no flag): shown with a hint ( ships need zoom >= 7 to make this rare).
- Ships zoom floor is 8 (inside the 6-degree clamp). "centre of view only" can still appear for Flights on very wide views.
- Window resized or board toggled: `invalidateSize` path is unchanged. Opening the board with a pref set resumes via `show()`.
- Map in canvas (no Leaflet): toggles disabled, no fetches.
- No `innerHTML` with API strings anywhere (vessel names and callsigns are untrusted).
- Both layers on in a dense area: two requests per 15 s, each capped; acceptable for the 1 req/s layer (no upstream calls are made by this endpoint; it reads the layer's own state).

## Tests

### `tests/alerts/test_alerts_live.py` (pytest, respx fake layer, `make_app` as in `test_alerts_facilities.py`)
- `test_aircraft_proxy_forwards_bbox_and_key`: GET with bbox and `max_age_s=60` -> 200, upstream request has `X-API-Key`, `bbox`, `max_age_s=60`, body passed through.
- `test_aircraft_proxy_default_max_age`: no `max_age_s` -> upstream gets 120; vessels -> 600.
- `test_aircraft_airfield_only`: `airfield=ekch` (no bbox) -> upstream `airfield=EKCH`, 200.
- `test_vessels_port_only`: `port=fihel` -> upstream `port=FIHEL`.
- `test_missing_filter_422`: neither bbox nor site -> 422 `missing_filter`.
- `test_invalid_bbox_422` (garbage, min>=max, span 9 degrees), `test_invalid_airfield_422` (`../x`), `test_invalid_port_422`, `test_max_age_out_of_range_422` (0 and 3601).
- `test_layer_404_codeless_live_unsupported` (404 without code -> 502 `live_unsupported`), `test_layer_404_airfield_not_found_passthrough` (upstream 404 `airfield_not_found` -> 404 same code; same for `port_not_found`), `test_layer_500_unavailable` (upstream 500 -> 502 `layer_unavailable`), `test_layer_422_and_401_rejected` (upstream 422 and 401 -> 502 `layer_rejected`), `test_missing_filter_before_bbox` (no params -> `missing_filter`, not `invalid_bbox`), `test_facilities_bbox_behaviour_unchanged` (T30 route still 422 `invalid_bbox` without bbox), `test_unknown_params_not_forwarded`, `test_ui_assets_reference_live` (static grep: `board.js` contains `boardFlights`, `boardShips`, `boardPortugal`, `/api/live/`), `test_layer_down_unavailable` (`httpx.ConnectError` -> 502 `layer_unavailable`), `test_bad_body_502` (`{"items": 5}`).
- `test_items_capped_at_2000` (2500 upstream items -> 2000), `test_response_no_store_header` (explicit `Cache-Control: no-store` on 200).
- `test_api_key_not_in_response` (key string absent from body and headers).
- `test_client_wraps_bare_list` (layer returns a list -> `{items: [...]}`).

### `tests/alerts_js/live-helpers.test.cjs` (`node --test`)
- `liveAircraftQuery builds url and rejects bad bounds`; `liveVesselQuery uses max_age 600`.
- `liveShipZoomOk boundary at 8` (7 false, 8 true, null false); `liveUseCircles` (600 false, 601 true); `livePortugalView`.
- `aircraftKey / vesselKey normalise and reject malformed` (`"4951A3"` -> `4951a3`; `"~00A1B2"` kept as `~00a1b2`; `""`, null, 5-digit mmsi -> null).
- `mergeLive drops bad points and duplicate keys` (point out of range, string coords, missing key; last duplicate wins; non-array input -> []).
- `diffLive add update remove`.
- `aircraftClass priorities` (watchlisted+low -> watch; ground -> ground; 7999 -> low; 8000 -> neutral; null alt -> neutral).
- `shipClass watchlisted red else neutral`.
- `aircraftRotation normalises` (-10 -> 350, 361 -> 1, null/NaN/string -> null).
- `shipRotation prefers heading then cog` (heading 90 -> 90; heading null + cog 78 -> 78; defensive: heading 511 + cog 78 -> 78, cog 360 -> null; both null -> null).
- `formatAlt` (on ground, 3200, 35000 -> FL350, null -> '-'); `formatSpeed` (240 kt, 12.44 kn -> '12.4 kn', null).
- `navStatusLabel` ('under_way_engine' -> 'Under way engine', 'towing_astern' -> 'Towing astern', 'at_anchor', 'moored', numeric 0/1/5/15 fallback, unknown 99, null); `humanize` ('tanker' -> 'Tanker', '' -> '').
- `riskLabel`; `ageLabel` (12 s, 3 min, bad date -> '').
- `aircraftPopupModel callsign fallback chain` (callsign -> registration -> icao24; null rows omitted; XSS-looking strings returned verbatim as plain strings for textContent); `vesselPopupModel` (name fallback `MMSI ...`, risk pill).
- `liveStatusText` (counts, zero -> "No live aircraft in view", ship zoom hint, truncated, clamped, error, both layers joined, off layers omitted).
- `liveRequestGate` (off -> drop; stale seq -> drop; current -> apply; no 'skip').
- `liveShouldRun` truth table (hidden doc, hidden board, canvas mode, off).
- `liveInitialOn` (null/garbage -> flights true, ships false; '0' -> false; '1' -> true); `liveIsStale` (null, 59 s, 61 s).
- A `board.js` smoke is not possible in node (DOM); the DOM wiring is covered by the headless-browser check by the orchestrator (toggle, markers move between two ticks without being recreated, hide/show pauses requests, 0 console errors).

## Out of scope
- Tracks or trails, history, click-to-select from the board list, clustering, marker animation between ticks, filtering by watchlist only, per-airfield or per-port "show only this site" buttons (the proxy supports `airfield`/`port` for later).
- Alerts from live positions (events only come from the layer's detectors).
- Server push (SSE) for positions; polling only.
- Any change to the layer (T31, T33) or to the event feed. AISStream ingest is T33; the board only reads `/v1/live/vessels` and does not care about the source (popup shows `source` when present).

## Review
Verdict: CHANGES (4 blocking, rest minor). Contract §4.7 and T31 field names, params and defaults match; the API key stays server side; DOM-only popups are correct.

Blocking
1. 404 mapping is wrong. T31 returns 404 `airfield_not_found` / `port_not_found` for an unknown site, and `LayerClient._error` turns every 404 into `LayerNotFound(code)`. The spec maps all of them to 502 `live_unsupported`, so a removed site would read "layer has no live positions API". Fix: if `exc.code` is `airfield_not_found` / `port_not_found`, return 404 with that code; only a code-less 404 (route missing) is `live_unsupported`. Add a test.
2. `test_layer_500_rejected` is wrong. `_error` maps status >= 500 to `LayerUnavailable`, so a layer 500 gives 502 `layer_unavailable`. `layer_rejected` comes from 4xx other than 404 (422, 401). Fix the test (500 -> unavailable, 422 and 401 -> rejected); say that the 422 case needs a `LayerRejected` stub.
3. `_parse_bbox(None)` raises 422 `invalid_bbox` today, and `bbox` is optional here. State: call `_parse_bbox` only when `bbox` is given, check `missing_filter` first (no bbox and no site -> 422 `missing_filter`), and note that `_parse_bbox` is also used by T30 and must keep its behaviour. The spec must also say how `Cache-Control: no-store` is set. Use `JSONResponse(content=body, headers=...)` or a `Response` parameter. The T30 route returns the bare dict.
4. Teardown and state identity are contradictory. Behaviour 5 says "null groups, empty maps", but the guard `st.live[layer] !== f` only works if `liveTeardown` REPLACES `st.live.air/ship` with fresh `mk()` objects (or bumps `seq` and sets `on=false`). Pick one. Keep `on` (and the pref) across "Retry basemap" and drop everything else. Also say that every `liveFetch` / `liveSchedule` / `liveResume` returns early when `!st.map || !f.layerGroup || st.mode !== 'leaflet'` (default Flights ON, `show()` can run before Leaflet has loaded). Also hook `liveSyncButtons()` into `startCanvas()` (it calls `facSyncButton()` today) and into `build()`. Buttons need the `.active` class too, since `.fac-toggle.active` is the pressed style.

Should fix
5. In-place update: Leaflet attaches every marker icon to the DOM, whatever the viewport, so `getElement()` is null only when the group is off the map. Skipping the update then leaves a stale class or rotation after re-adding. Store the desired `{cls, rot}` on the marker and apply it in an `add` event handler as well. State that rotation goes on the INNER svg/span, never on the marker root (Leaflet positions the root with `translate3d`). Call `setZIndexOffset` when watch status changes. Define the marker structure: root div `live-marker`, child element carrying the class and the transform.
6. Resume timing: `show()` unhides the pane and only calls `invalidateSize` in a `setTimeout(0)`. `liveResume` must run after that (in the same timeout), or the first request uses a stale or zero-size bbox. Also say what happens when `moveend` fires while paused (debounce -> `liveFetch` returns on `liveShouldRun`, no reschedule; resume refetches).
7. Performance. 2000 `divIcon` + SVG + a bound popup each is heavy on first draw. Cheap mitigations to specify: (a) one delegated popup. Use `group.on('click', e => popup.setLatLng(...).setContent(livePopupNode(...)).openOn(map))` instead of `bindPopup` per marker. (b) Past a threshold (say 600 items) draw `L.circleMarker` on one shared `L.canvas()` renderer, with no rotation, and keep the same keys and diff. Set the threshold and the colours. With the 6x4 clamp and about 19 aircraft the realistic load is small, so this can be a documented fallback if you prefer, but the spec must say what happens above the threshold.
8. Test and doc corrections: T31 `nav_status` is `under_way_engine` (not `under_way_using_engine`), and T31 nulls the 511 heading. Fix the examples, or note that the 511 / numeric handling is only defensive. `aircraftKey`: allow `~` prefixed TIS-B ids (`^~?[0-9a-f]{6}$`) or say they are dropped on purpose.

Nits
9. Ships floor `LIVE_SHIP_MIN_ZOOM = 7` is always wider than the 6-degree clamp on a normal screen (about 11 degrees at zoom 7), so "centre of view only" shows constantly. Consider 8, or say it is expected.
10. The status line shares one Retry button for two layers; build one per erroring layer, and parametrise the error text ("Ships unavailable").
11. An open popup is closed when its marker is removed: acceptable, mention it.
12. Allowed files are complete (no `pyproject.toml` change needed, since static files are already packaged). Existing tests are unaffected: `test_alerts_facilities.py` only greps `boardFacilities`, and the `board-helpers` export additions are additive. Add a one-line `test_alerts_ui`-style assertion that `board.js` contains `boardFlights` and `/api/live/`.

### Round 2
Verdict: CHANGES. The spec on disk contains no "Revision 1" and no Portugal / "Zoom to Portugal" text (mtime 18:29, identical to the version reviewed in Round 1), so none of my 12 issues is resolved in the body. The revision was probably lost to an overwrite or has not been saved; please re-apply it and re-request review.
1. Re-apply Revision 1, then re-check my Round 1 items 1-4 (blocking) against the body: 404 `airfield_not_found` / `port_not_found` pass-through; the 500 -> `layer_unavailable` test; optional `bbox` with `missing_filter` first and `no-store` via `JSONResponse`; teardown replacing `mk()` objects, Leaflet-ready guards, `startCanvas` and `build()` button sync with `.active`.
2. Also check against T31 Revision 1 (T31 Round 2 still has one blocking item about `source` on older files): T32 consumes `source` from items, so keep the footer tolerant of a null `source`.

### Round 3
Verdict: APPROVE. Revision 1 resolves all 12 Round 1 issues in the body (404 pass-through, 5xx -> unavailable, guarded `_parse_bbox` with `missing_filter` first, `JSONResponse` no-store, `mk()` replacement with identity+seq guards, `liveSyncButtons` in build/startLeaflet/startCanvas, inner glyph rotation with re-apply on `add`, resume inside the `invalidateSize` timeout, delegated popup plus circle fallback above 600, T31 labels, `~` ids, zoom 8, per-layer Retry, UI-assets test). The null-source footer matches T31 (`digitraffic` default, `aisstream` passed through). No contradictions with T31. Nits for the implementer, none blocking:
1. Errors section still says "ships need zoom >= 7 to make this rare"; should be 8.
2. `zoomToPortugal` "pending view": the existing `pendingFocus` is facility-only (a point, zoom 11). Use a separate `pendingView` (or generalise it) so a Portugal request before Leaflet is ready does not zoom to 11.
3. For the circle fallback, create the circleMarkers with `renderer: sharedCanvas` (a custom pane needs `L.canvas({pane})` or the default overlay pane); state which pane, so ships stay below facilities.
4. The vessel popup footer text is repeated in both popup bullets; harmless.

## Revision 1
All Round 1 and Round 2 points addressed in the body:
1. 404 passthrough for `airfield_not_found`/`port_not_found`; code-less 404 -> `live_unsupported`; tests added.
2. Layer 5xx -> `layer_unavailable`; 4xx (422/401) -> `layer_rejected`; tests fixed.
3. `missing_filter` first, `_parse_bbox` only when bbox given and untouched (T30 safe); explicit `JSONResponse` with `no-store`.
4. Teardown replaces `st.live.*` with fresh `mk()` keeping `on`; callbacks guarded by identity plus seq plus map/mode early return; `liveSyncButtons` in `build`, `startLeaflet`, `startCanvas`, with `.active`.
5. Inner glyph element carries class and rotation; desired state stored on the marker and re-applied on `add`; `setZIndexOffset` on watch change.
6. `liveResume` runs inside the `invalidateSize` timeout; `moveend` while paused documented.
7. One delegated popup per layer; above 600 objects `L.circleMarker` on a shared canvas renderer.
8. Examples use T31 labels (`under_way_engine`, heading null); `~` ids accepted; 511/360 handling marked defensive.
9. Ships zoom floor 8.
10. Per-layer Retry buttons.
11. Popup closing with a removed marker noted as accepted.
12. UI-assets assertion test added.
R2.2: popup footer omits `source` when null.
Plus: "Zoom to Portugal" button (Lisbon, zoom 9, turns both layers on) and ship attribution "AIS: Fintraffic Digitraffic (CC BY 4.0) · AISStream.io".

## Deviations
- `L.featureGroup()` instead of `L.layerGroup()` per layer: only FeatureGroup bubbles marker clicks (`e.layer`) for the delegated popup.
- A delegated popup is not tied to a marker, so it does not close by itself when its object vanishes; `liveApply` closes it explicitly (same visible result as the spec's "accepted" note).
- `liveStatusText` returns `{parts:[{layer,text,error}], text}` (parts needed for per-layer Retry buttons); `updated HH:MM:SS UTC` is appended in `board.js`.
- Timer callbacks are guarded by `st.live[layer] === f` (identity) plus map/mode checks; the per-callback `seq` capture was dropped there because `seq` changes on every fetch (teardown replaces the object, so identity suffices). Fetch responses use identity + `liveRequestGate` seq as specced.
- `zoomToPortugal` uses its own `st.pendingView` (Round 3 nit 2); circle fallback uses one `L.canvas({pane})` renderer per layer on `shipPane`/`airPane` (nit 3); ship zoom floor is 8 everywhere (nit 1; the stale "zoom >= 7" sentence in Errors is superseded).
- `navStatusLabel(99)` returns '-' (unknown numeric code); code 15 maps to 'Undefined'.
- Not verified in a browser (no headless run by the implementer); only node helper tests and proxy tests.
