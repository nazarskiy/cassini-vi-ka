# T30 Alerts app: "Nearby responders" panel + board facilities layer
Status: approved
Brief: In the alerts app, show nearest hospitals, police and fire stations on each alert detail, and add a toggleable Facilities layer to the monitoring board map. Both use only the layer's public REST API (Contract §4.6, §4.1).

## Goal
- Alert detail gets a "Nearby responders" panel (data from layer `GET /v1/events/{id}/context`).
- The board's Leaflet map gets a "Facilities" layer (data from layer `GET /v1/facilities?bbox=…&kind=…&limit=500`) so that, zoomed into Prague, the user sees the hospitals around LKPR.
- The alerts app keeps the API key server-side. The browser only talks to same-origin `/api/…` routes (like `/api/sites/*` and the evidence proxy).
- Nothing changes in `src/seclayer`. No new static file (so no `pyproject.toml` change; `board.js`/`board-helpers.js` are already shipped via `packages`, only 3 files are in force-include and that list is not touched).

## Files
- modify: `src/alertsapp/layer_client.py` (two methods)
- modify: `src/alertsapp/app.py` (two routes + validation helpers)
- modify: `src/alertsapp/static/board-helpers.js` (pure helpers, exported on `window.BoardHelpers` and CommonJS as today)
- modify: `src/alertsapp/static/board.js` (Facilities layer and toolbar toggle)
- modify: `src/alertsapp/static/app.js` (responders panel in `renderDetail`)
- modify: `src/alertsapp/static/styles.css` (panel, toggle, marker, legend styles)
- modify: `src/alertsapp/static/index.html` only if needed (expected: no change)
- create: `tests/alerts/test_alerts_facilities.py`, `tests/alerts_js/facilities-helpers.test.cjs`
- Not touched: `pyproject.toml`, anything in `src/seclayer`.

## Interfaces

### Layer client (`layer_client.py`)
```python
async def event_context(self, event_id: str) -> dict[str, Any]:
    # GET /v1/events/{quote(event_id, safe='')}/context -> dict (as returned)
async def list_facilities(
    self, *, bbox: tuple[float, float, float, float], kinds: Sequence[str] | None, limit: int
) -> dict[str, Any]:
    # GET /v1/facilities?bbox=minLon,minLat,maxLon,maxLat&kind=hospital&kind=police&limit=N
    # returns {"items": [...], "next_cursor": str | None}; a bare list from the layer is wrapped as {"items": list, "next_cursor": None}
```
Both go through `_request`, so errors are the existing `LayerNotFound` (404), `LayerRejected` (other 4xx), `LayerUnavailable` (5xx or transport). `kind` is sent as repeated query params (confirmed: the layer accepts repeated and comma-separated `kind`) (same style as `type` in `list_events`). Omit `kind` when `kinds` is None or all three.

### New alerts-app routes (`app.py`; all same-origin, no auth beyond the app's existing posture)
| Method | Path | Behaviour |
|---|---|---|
| GET | `/api/alerts/{alert_id}/context` | Looks up the stored alert (`get_alert`, 404 `alert_not_found` as the existing routes do; `ALERT_ID` regex), then `layer.event_context(alert.event_id)`. Returns the layer body unchanged. |
| GET | `/api/facilities?bbox=&kind=&limit=` | Validated pass-through to `layer.list_facilities`. |

The path allowlist is the route set itself: the browser cannot reach any other layer path through these two routes. `event_id` is never taken from the client, it comes from the stored alert.

Query validation for `/api/facilities`:
- `bbox` required, `minLon,minLat,maxLon,maxLat`, exactly 4 finite floats, `-180<=lon<=180`, `-90<=lat<=90`, `min<max` on both axes. Longitude span `<= 8.0` degrees and latitude span `<= 5.0` degrees (a ~1900 px wide viewport at zoom 9 spans about 5.2 degrees, so it passes; the client additionally clamps, see `facilityClampBounds`). Violations: 422 `invalid_bbox` with a short message ("bbox too large, zoom in" when only the span is exceeded).
- `kind` optional, repeatable; each in `{hospital, police, fire_station}`, de-duplicated; else 422 `invalid_kind`. Missing means all three.
- `limit` int 1..500, default 500; out of range is a normal FastAPI 422.
- No other parameters are forwarded (`q`, `near`, `cursor` etc. are ignored).

Error mapping (both routes; error body shape `{"detail": {"code", "message"}}` via `_err`):
| Layer result | Response |
|---|---|
| `LayerNotFound` on context | 404 `context_not_found` "no context for this event" (event unknown to layer, or layer older than §4.6) |
| `LayerNotFound` on facilities | 502 `facilities_unsupported` "layer has no facilities API" |
| other `LayerRejected` (4xx) | 502 `layer_rejected` (layer's 422 on a bbox we passed validation for is also 502, not echoed) |
| `LayerUnavailable` (5xx, transport) | 502 `layer_unavailable` "layer is unavailable" |
| 2xx but body not a dict/list, or `items` not a list | 502 `layer_bad_response` |
| 2xx with empty data | 200, passed through (empty is not an error) |

The API key never appears in any response or error text (existing `LayerClient` guarantee; assert in a test).

### Pure helpers (`board-helpers.js`, added to the existing `api` export object of the file; `board.js` refers to it as `H`)
```js
FACILITY_KINDS            // ['hospital', 'police', 'fire_station']
FACILITY_MIN_ZOOM         // 9
FACILITY_LIMIT            // 500
facilityKindMeta(kind)    // {label, plural, glyph, color} ; unknown kind -> {label: kind||'Facility', plural, glyph:'•', color:'#6b7280'}
                          //   hospital  {label:'Hospital', plural:'Hospitals', glyph:'H', color:'#c0392b'}
                          //   police    {label:'Police', plural:'Police', glyph:'P', color:'#1f4e9c'}
                          //   fire_station {label:'Fire station', plural:'Fire stations', glyph:'F', color:'#d35400'}
facilityClampBounds(bounds) // shrinks bounds around their centre to at most 6.0 deg lon x 4.0 deg lat (below the server cap 8 x 5); returns {west,south,east,north,clamped:bool}; invalid input -> null
facilityRequestGate(state, key, seq) // pure decision for B.6/B.7: state {lastKey, lastOk, latestSeq, on}; 'skip' when key===lastKey && lastOk, 'drop' when seq!==latestSeq or !on (for responses), else 'fetch'
facilityBboxParam(bounds) // bounds {west,south,east,north} (numbers) -> "w,s,e,n" with 5 decimals, clamped to lon/lat ranges; null if invalid/non-finite or west>=east or south>=north
facilityZoomOk(zoom)      // true iff finite zoom >= FACILITY_MIN_ZOOM
facilityQuery(bounds, kinds, limit) // -> '/api/facilities?bbox=…&kind=…&limit=…' or null when bbox invalid; kinds filtered to known, deduped, empty list -> null
formatDistance(km)        // null/NaN -> '-'; <1 -> '650 m' (rounded to 10 m); <10 -> '4.2 km'; else '23 km'
specialityLabel(f)        // -> {text, inferred}: text = specialities (max 4, '_' -> ' ', capitalised first letter) joined ', ' plus ' +N' when more;
                          //   '' and inferred=false when empty/null (non-hospital); inferred = (f.speciality_source === 'inferred_from_name')
formatAddress(address)    // {street, housenumber, postcode, city} -> 'Street 12, 160 00 Praha' ; missing parts skipped; null -> ''
telHref(phone)            // keep digits and a leading '+', strip spaces/dashes/parens; <6 digits -> null; else 'tel:+420…'
safeUrl(url)              // returns url only if it starts with http:// or https:// (after trim), else null (no javascript: links)
facilityTitle(f)          // f.name || f.name_en || 'Unnamed ' + label.toLowerCase()
facilityPopupModel(f)     // {title, kindLabel, subtype, speciality:{text,inferred}, emergency:true|false|null, helipad, beds, description,
                          //   address, phone:{text,href}|null, website:{text,href}|null, email:null|string, openingHours, operator, source:'OpenStreetMap (ODbL)'}
                          //   subtype shown as 'Subtype: university'; fields null/empty omitted by the renderer
mergeFacilityItems(items) // dedupe by id, drop entries without finite point [lon,lat], stable order -> array
countByKind(items)        // {hospital:n, police:n, fire_station:n}
sortResponders(list)      // hospital list: emergency===true first, then distance_km ascending (missing distance last); other kinds: distance ascending. Pure, returns new array.
respondersEmpty(ctx)      // true iff ctx is not an object, or responders missing, or all three arrays empty/missing
FACILITY_ATTRIBUTION      // '&copy; OpenStreetMap contributors, ODbL' (HTML string with link to https://www.openstreetmap.org/copyright)
```
All helpers tolerate null/undefined and wrong types without throwing. User-supplied strings are only ever inserted with `textContent` (never `innerHTML`), including inside Leaflet popups (build a DOM node and pass it to `bindPopup`).

## Behaviour

### A. Nearby responders panel (`app.js`, `renderDetail`)
1. Placement: a new `<section class="detail-section responders">` appended to `detail` right after the Evidence section (the last section built in `renderDetail`), with `<h3>Nearby responders</h3>`.
2. Loading: new function `renderResponders(a)` (separate from the dense one-line `renderDetail`, called at its end, leaving the evidence section and `viewEvidence` untouched) adds the section with a "Loading nearby responders…" line and fills it from a promise. Cache the in-flight promise itself in a `Map` keyed by `a.id`, and render from it; a re-render (Acknowledge rebuilds the whole detail) awaits the same promise with no second request. Delete the entry only when the promise rejects with a non-404 error (so Retry refetches). Success and 404 (empty) stay cached. To detect status, extend `app.js` `api()` additively: the thrown `Error` also gets `err.status` (HTTP status) and `err.code` (`detail.code` when the body has one); existing callers are unaffected.
3. Stale guard: because the promise is shared, a response landing in a detached section is harmless; render only if `state.selected === a.id` and that call's own section element is still attached (`section.isConnected`), else drop silently. The re-render's new section awaits the same cached promise and renders it.
4. Rendering on success (`respondersEmpty` false): a one-line caption `Within <radius_km> km of the event point` (omit if `radius_km` not numeric), then three groups in the fixed order Hospitals, Police, Fire stations. Each group shows its heading with the count; an empty group shows "None found within this radius". Each item (max 3 per group as returned by the layer; hospitals pass through `sortResponders`):
   - line 1: name (`facilityTitle`), then pills: subtype (if any), `Emergency` (green pill, hospitals with `emergency===true`), `Helipad` (hospitals with `helipad===true`);
   - line 2 (hospitals only): specialities from `specialityLabel`; when `inferred` add a small italic `inferred from name` label with a `title` tooltip "Specialities guessed from the facility name; OSM does not tag them";
   - line 3: distance (`formatDistance`), phone as `<a href="tel:…">` when `telHref` ok else plain text, website link when `safeUrl` ok (link text is the hostname via `textContent`; email, where shown, is plain text without `mailto:`) (`target=_blank rel="noopener noreferrer"`), address when present;
   - the optional `description` is shown as a muted line under the name.
   - Each item also gets a small "Show on map" button that opens the Monitoring board with the facility layer on, centred on the facility (zoom 14): `window.Board.showFacility(point)` (new method, see B.9). Hidden if `window.Board` is absent.
5. Footer line in the panel: `Source: OpenStreetMap contributors (ODbL). Not an official registry; no live availability.`
6. Empty: `respondersEmpty` true → the single line "No facility data near this event" (class `subtle`), no groups, no footer.
7. Errors: any failed fetch shows "Nearby responders unavailable (<message>)" plus a small "Retry" button that re-requests; a 404 with `err.code === 'context_not_found'` shows "No facility data near this event" (same as empty); a 404 `alert_not_found` (or any other code) is an error: "Nearby responders unavailable (alert not found)" without Retry. The rest of the detail view is unaffected, and no toast.
8. `Event.location.point` is always present, so context never lacks a point; a layer 404 only means the event is unknown to the layer (see 7). The app does not compute distances itself.

### B. Board "Facilities" layer (`board.js`)
1. Toggle: a checkbox-style button `Facilities` in `.board-toolbar` (id `boardFacilities`, `aria-pressed`), next to "Fit all", plus a count/status span (id `boardFacilityStatus`). State `st.fac = {on, layerGroup, markers: Map(id -> marker), inflight (AbortController|null), seq (also the latestSeq of facilityRequestGate), timer, lastKey, lastOk, lastTruncated}`. Default off. The choice is kept in `localStorage['seclayer.board.facilities']` (`'1'` or absent) inside try/catch (storage may be blocked); it is restored in `build()` into `st.fac.pref` (the stored preference) and `st.fac.on` starts false. The button stays disabled until `st.mode === 'leaflet'`; at the end of `startLeaflet`, if `st.fac.pref` is set, `st.fac.on` becomes true, the button is enabled and pressed, and the first fetch runs. In canvas fallback the button is shown disabled and the stored preference is kept unchanged. User clicks update both `on` and `pref` (and localStorage); `stopView()` keeps `pref` and `on`.
2. Leaflet only. The toggle is disabled (`title="Needs the map basemap"`, status "Map unavailable") until `st.mode === 'leaflet'`, including while the mode is still undecided, and stays disabled in canvas fallback.
3. When on: create `L.layerGroup()` once and add it to the map; hide (remove) it when toggled off, and cancel any in-flight request and pending timer. Kinds filter (the refetch-on-chip-toggle part is optional; re-rendering from loaded items is sufficient): three small legend chips (Hospital / Police / Fire station, each with the kind colour and a count of loaded items) that are also toggles (all on by default); toggling a chip re-renders from the loaded items without a new request when the loaded set is complete, otherwise refetches with the new `kind` list.
4. Trigger: on `moveend` (covers zoom and pan) and when toggled on. Debounce 400 ms (`clearTimeout`/`setTimeout`); the `moveend` handler is attached inside `startLeaflet` (so it is re-created whenever the map is rebuilt, e.g. "Retry basemap" = `stopView(); startLeaflet(L)`) and is ignored while `st.fac.on` is false. At the end of `startLeaflet`: create `facPane` and the layerGroup, and if `st.fac.on` add the group, add the attribution and trigger one immediate fetch; then apply `st.pendingFocus` if set.
5. Zoom threshold: if `!H.facilityZoomOk(map.getZoom())` → remove loaded markers, cancel in-flight, status text "Zoom in to see facilities (zoom 9+)". No request is made.
6. Request: build the URL with `H.facilityQuery(boundsFromMap, activeKinds, 500)`. The bounds come from `map.getBounds()` (`getWest/South/East/North`), passed through `facilityClampBounds`; when `clamped` the status adds ` · centre of view only`. If `facilityQuery` returns null, treat as "zoom in" status. Skip the request when the rounded key (bbox + kinds) equals `st.fac.lastKey` and the previous response succeeded (avoids repeat calls when the view barely moves).
7. Race handling: each request increments `st.fac.seq` and gets a fresh `AbortController` (the previous one is aborted first); `fetch(path, {signal})` is used directly (the existing `board.js` `api()` already spreads `opts` into `fetch`, so `signal` passes through; no change needed there). On resolve, discard the response if its `seq` is not the latest or the toggle is off. `AbortError` is silent.
8. Rendering: `items = H.mergeFacilityItems(body.items)`. Replace the markers wholesale (clear the layerGroup, add new `L.marker`s with a `L.divIcon`): a 22 px round marker, colour from `facilityKindMeta`, glyph H / P / F, white border, class `fac-marker fac-<kind>`; hospitals with `emergency===true` get an outer ring class `fac-emergency`. Create a custom pane once per map: `map.createPane('facPane')` with `style.zIndex = 450` (above `overlayPane` 400 where site zones and circleMarkers live, below `markerPane` 600 and popups), and pass `{pane:'facPane'}` to each `L.marker`. Only the 22 px marker icons capture pointer events, so clicks on site zones and site markers anywhere else still work with the layer on; use `zIndexOffset` hospitals 200, police 100, fire 0. Manual headless acceptance check: clicking a site still selects it with the layer on. Facility markers are not keyboard-focusable decoration: `keyboard: false`, `title = facilityTitle` for hover.
   - Popup (built as a DOM node from `facilityPopupModel`, textContent only): title, `Hospital · university` kind line, emergency / helipad / beds pills, speciality line with the `inferred` label as in A.4, description, address, phone (tel link), website (safe link), opening hours, operator, and a muted `Source: OpenStreetMap (ODbL)` line. Omit empty fields.
   - Status text: `N facilities (H hospitals, P police, F fire)`; when `body.next_cursor` is non-null append ` · showing first 500, zoom in for more`; when N is 0: `0 facilities in view`. If the layer returned nothing for this bbox but the view is zoomed in, that is not an error: no toast.
9. `window.Board.showFacility(point)` (new public method alongside the existing `show`/`hide`): shows the board, switches the toggle on, `map.setView([lat, lon], 14)`. The `moveend` fetch then loads the area. It goes through `show()` (which runs `load()` and `ensureView()`), never assuming `st.map` exists: if the map is not ready, store `st.pendingFocus` and apply it at the end of `startLeaflet`. In canvas mode it only shows the board and a notice "Basemap unavailable, facilities need the map".
10. Attribution: when the layer is on, extend the map attribution: `map.attributionControl.addAttribution(H.FACILITY_ATTRIBUTION)` on enable, `removeAttribution` on disable, so "Facility data © OpenStreetMap contributors, ODbL" shows in the corner. The popups carry the per-item source line.
11. Errors: a failed request sets the status to `Facilities unavailable (<message>)` with a "Retry" link (re-runs the fetch immediately), keeps previously drawn markers if any, and never raises a toast. Repeated failures do not auto-retry.
12. Cleanup: `stopView()` (existing) must also abort the request, clear the timer, drop `layerGroup`/pane/marker references and reset `lastKey`, `lastOk`, `lastTruncated` (`st.fac.on` is kept so B.4 re-creates the layer).
13. Demo ergonomics for Czechia: a "Prague" shortcut button (`Zoom to Prague`) next to the toggle sets view `[50.1008, 14.26]` zoom 11 when a monitored site LKPR exists use its point, else the hard-coded point (LKPR). It turns the layer on.

### Styles (`styles.css`)
`.responders` list styles, `.pill.emergency` (green), `.inferred` (italic, muted), `.fac-marker` (round, 22 px, white 2 px border, shadow), `.fac-emergency` (extra 3 px red ring), `.fac-hospital/.fac-police/.fac-fire_station` colours matching `facilityKindMeta`, `.fac-legend` chips, `#boardFacilityStatus` (muted, small). Colours must not rely on colour alone: the glyph letter is always shown.

## Data examples
Context request/response through the proxy:
```
GET /api/alerts/alr_01JD…/context
-> 200 {"event_id":"evt_01JD…","point":[14.26,50.1008],"radius_km":25,
        "responders":{"hospital":[{"id":"osm-way-1","kind":"hospital","name":"Nemocnice Na Bulovce","point":[14.47,50.12],
                       "subtype":"general","specialities":["trauma","surgery"],"speciality_source":"osm","emergency":true,"helipad":false,
                       "phone":"+420 266 081 111","distance_km":14.2, "…":"…"}],
                      "police":[…],"fire_station":[…]}}
```
Panel line: `Nemocnice Na Bulovce  [general] [Emergency]` / `Trauma, Surgery` / `14 km · +420 266 081 111`.

Facilities request: browser `GET /api/facilities?bbox=14.10,50.02,14.50,50.18&kind=hospital&kind=police&limit=500` → layer `GET /v1/facilities?bbox=14.10,50.02,14.50,50.18&kind=hospital&kind=police&limit=500` → `{items:[…], next_cursor:null}` unchanged to the browser.

## Errors and edge cases
- Layer without facilities data (empty `items`, or all three responder arrays empty): panel says "No facility data near this event"; the toggle works and shows `0 facilities in view`.
- Layer returns 5xx or is down: panel "unavailable" + Retry; board status "Facilities unavailable" + Retry; existing board and feed unaffected.
- Layer ordering without `near` is kind (hospital, police, fire_station), then name, then id, so hospitals come first under the 500 cap; the per-kind legend refetch is optional, not required (re-render from loaded items is enough).
- Layer older than §4.6 (404 on both): context route 404 → panel treats as empty; facilities route 502 `facilities_unsupported` → board shows unavailable (acceptable).
- Facility with missing name, null phone, null `specialities`, hospital-only fields null on police/fire: rendered without errors, fields omitted.
- Malicious strings (`<script>` in name, `javascript:` website): inserted as text, `safeUrl` blocks the link.
- Latitude/longitude order: layer points are `[lon, lat]`, Leaflet needs `[lat, lon]`; helpers/tests pin this.
- Antimeridian or wrapped longitudes from `worldCopyJump`: `facilityBboxParam` clamps to ±180 and returns null if west>=east after clamping (the user sees the zoom-in status; acceptable for Europe).
- More than 500 facilities in view: first 500 shown, truncation note; layer ordering is whatever the layer returns.
- `localStorage` unavailable: toggle works, not persisted.
- Detail panel race: switching alerts quickly never shows another alert's responders (A.3).

## Tests

### pytest `tests/alerts/test_alerts_facilities.py` (respx stands in for the layer, patterns from `test_alerts_sites.py`; a stored alert is created as in `test_alerts_api.py`: create a rule, process `make_event(...)` through the app engine, take `app.state.alerts.list()[0][0].id`)
- `test_context_proxy_uses_stored_event_id`: alert with event id `evt_X`; layer route for `/v1/events/evt_X/context` called once with the API key header; response body passed through unchanged.
- `test_context_unknown_alert_404`: unknown but well-formed `alr_…` id → 404 `alert_not_found`, layer not called; malformed id → 404 `alert_not_found` too (`get_alert` returns 404 for both).
- `test_context_path_not_client_controlled`: ids like `alr_x/../../v1/health`, `..%2F..%2Fx` never reach the layer (respx asserts no call); an event id with odd characters stored in an alert is `quote`d in the layer path.
- `test_context_layer_404_is_context_not_found`: layer 404 → 404 `context_not_found`.
- `test_context_layer_422_and_5xx_and_transport_error`: layer 422 → 502 `layer_rejected`; layer 500 → 502 `layer_unavailable`; `httpx.ConnectError` → 502 `layer_unavailable`.
- `test_context_empty_responders_passthrough`: layer `{responders:{hospital:[],police:[],fire_station:[]}}` → 200 same body.
- `test_context_bad_layer_body_502`: layer returns a JSON list → 502 `layer_bad_response`.
- `test_facilities_proxy_forwards_validated_params`: `bbox=14.1,50.02,14.5,50.18&kind=hospital&kind=police&limit=300` → layer receives bbox, repeated `kind`, `limit=300`; body returned unchanged.
- `test_facilities_defaults`: no `kind`, no `limit` → layer gets `limit=500` and no `kind` params.
- `test_facilities_drops_unknown_params`: extra `q=x&near=1,2&cursor=abc` are not forwarded (assert on the layer request URL).
- `test_facilities_bbox_validation` (parametrize): missing, 3 numbers, non-numeric, lon 200, lat 95, min>=max, lon span 9, lat span 6 → 422 with `invalid_bbox`; layer not called.
- `test_facilities_kind_validation`: `kind=school` → 422 `invalid_kind`; duplicates deduped; the comma form `kind=hospital,police` is rejected 422 `invalid_kind` (the app accepts only repeated params; the layer client always sends repeated).
- `test_facilities_wide_bbox_at_zoom9_ok`: bbox of 5.2 deg lon x 2.5 deg lat → 200; 9 deg lon → 422 `invalid_bbox`.
- `test_facilities_bad_items_type_502`: layer 200 `{items:"x"}` → 502 `layer_bad_response`.
- `test_facilities_limit_range`: `limit=0` and `limit=501` → 422.
- `test_facilities_layer_errors_mapped`: layer 404 → 502 `facilities_unsupported`; 400 → 502 `layer_rejected`; 503 and transport error → 502 `layer_unavailable`.
- `test_facilities_empty_is_200`: layer `{items:[],next_cursor:null}` → 200 same.
- `test_facilities_bare_list_wrapped`: layer returns a bare list → `{items:[…],next_cursor:null}`.
- `test_facility_routes_never_leak_api_key`: all error paths above, assert `KEY` not in `response.text`.
- `test_static_ui_has_responders_and_layer_hooks`: GET `/app.js` contains `Nearby responders`; GET `/board.js` contains `boardFacilities` (smoke, matches the existing `test_alerts_ui.py` style).

### node `tests/alerts_js/facilities-helpers.test.cjs` (`node --test tests/alerts_js/*.cjs`; use the same `.cjs` `require` style as `board-helpers.test.cjs`)
- `facilityKindMeta known and unknown kinds`.
- `facilityClampBounds`: ~1900 px at zoom 9 (5.2 x 2.5 deg) unchanged, `clamped:false`; 10 x 8 deg shrunk to 6 x 4 around the same centre, `clamped:true`; NaN → null.
- `facilityRequestGate`: same key after success → 'skip'; same key after failure → 'fetch'; stale seq → 'drop'; toggle off → 'drop'.
- `facilityBboxParam formats, clamps and rejects`: valid bounds → `"14.10000,50.02000,14.50000,50.18000"`; NaN, west>=east, south>=north → null; lon 190 clamped to 180.
- `facilityZoomOk threshold`: 8 → false, 9 → true, NaN/undefined → false.
- `facilityQuery builds url and rejects bad input`: kinds order/dedupe/unknown dropped; empty kinds → null; invalid bounds → null; ends with `limit=500`.
- `formatDistance`: `0.65`→`650 m`, `4.23`→`4.2 km`, `23.4`→`23 km`, null → `-`.
- `specialityLabel`: osm source, `inferred_from_name` → `inferred:true`, >4 specialities → `+N`, null/empty → `{text:'',inferred:false}`, underscore replaced.
- `formatAddress`: full, partial, null.
- `telHref and safeUrl`: `+420 266-081 (111)` → `tel:+420266081111`; `12` → null; `javascript:alert(1)` → null; `HTTP://x.cz` → accepted (scheme compared lowercase, original string returned); `ftp://x` → null.
- `facilityPopupModel omits empty and keeps source`: police record with hospital fields null; hospital with inferred specialities.
- `mergeFacilityItems dedupes and drops invalid points`: duplicate ids, point missing, point `[NaN,1]`.
- `countByKind`.
- `sortResponders emergency first then distance`: emergency far before non-emergency near; missing distance last; input not mutated.
- `respondersEmpty`: null, `{}`, all-empty arrays → true; one hospital → false.
- `helpers never throw on garbage input`: `undefined`, strings, numbers into every helper.

## Out of scope
- Writing or editing facilities, or any layer-side change; routing or travel time; capacity/availability.
- Clustering of markers (500 cap and zoom 9 floor are the mitigation); heatmaps.
- Showing facilities on the evidence track map in the alert detail (only the list).
- Rule matching or alerts based on facilities; Slack text changes.
- Server-side caching of facility queries; offline/canvas-mode facility drawing.

## Review
Verdict: CHANGES (no contract violations; proxies, key handling and XSS rules are sound. Fix the blocking items below, then it can be coded without guessing.)

Blocking
1. A.7 "404 context_not_found is not an error" cannot be implemented as written. `app.js` `api()` throws a plain `Error(message)` with no status or code (unlike `board.js` `api()`, which sets `err.status`). Say how to detect it: either extend `app.js` `api()` to set `err.status` (changes a shared helper, so keep it additive) or match on the message. Also make the "unknown alert" 404 (`alert_not_found`) render as an error, not as empty, or state that it does not matter.
2. Zoom 9 floor vs the 4.0 degree longitude cap does not fit. At zoom 9 one pixel is about 0.00275 degrees of longitude, so any map wider than about 1450 px (a wide monitor, or a full-width board column) gets 422 `invalid_bbox` "bbox too large, zoom in" while `facilityZoomOk` says OK. Pick one: raise the server cap (6 degrees lon, 3 lat, still bounded) or have the client clamp the bbox to a centred box of at most the cap, or make the zoom floor 10. Add a test with a ~1900 px viewport at zoom 9.
3. Stale guard (A.3) vs re-render (A.2) conflict. `renderDetail` rebuilds the whole detail on Acknowledge, so a request in flight lands in a detached section and is dropped. "Failures are not cached" and drops are not cached either, so the re-render fires a second request. Cache the in-flight promise in the Map (keyed by alert id), render from it, and delete the entry only on failure.
4. Z-order claim in B.8 is wrong. Site zones and markers in `board.js` are Leaflet vector layers (circles and circleMarkers in `overlayPane`, z 400). `L.marker` with `divIcon` goes to `markerPane` (z 600), so facility markers would sit above the site circles and swallow clicks on sites. Specify a custom pane (e.g. `facPane`, z-index 450, `pointer-events` auto) or draw facilities as `L.circleMarker` in a pane below the sites, and say which. Also say that clicking a site must still work with the layer on.
5. `stopView()` and "Retry basemap" (`stopView(); startLeaflet(L)`) destroy the map. B.12 covers cleanup but not re-creation: after `startLeaflet`, if `st.fac.on`, the layerGroup, attribution and `moveend` handler must be re-created and a fetch triggered. B.4 says the handler is "attached once at map start"; define it as "in `startLeaflet`", and reset `lastKey` on teardown.

Non-blocking
6. (nit) The export object in `board-helpers.js` is named `api`, not `H`; the spec says "existing `H` export object". Say "add to the `api` object". Likewise B.7 says "add `opts.signal` pass-through" and then that nothing is needed; the existing spread already passes `signal`, so just state that no change is needed.
7. (nit) Tests: `alerts_fixtures.py` has only `make_event`/`make_vessel_event`; there is no "stored alert" fixture. Name the recipe (as `test_alerts_api.py` does: create a rule, process the event, take `app.state.alerts.list()[0][0].id`). `test_context_unknown_alert_404` says "404 (or 422 per existing pattern)"; `get_alert` returns 404 for both, so state 404.
8. (nit) Add tests that the browser cannot choose the layer path: an alert id containing `../` or a `%2F` does not reach the layer; `event_id` with odd characters is `quote`d. Also a test that a layer 2xx body `{items: "x"}` gives 502 `layer_bad_response` for facilities (listed in the table, absent from tests), and that `kind=hospital,police` (comma form) is rejected 422 or split, whichever is chosen. State the choice.
9. (nit) JS tests only cover pure helpers. B.4/B.7 race logic (debounce, seq discard, abort) is untested. Either extract a tiny pure `facilityRequestGate` (seq/lastKey decision) into `board-helpers.js` and test it, or list it as a manual headless check in the task acceptance.
10. (nit) Canvas fallback: `st.mode` is set to `canvas` asynchronously (`ensureView`), and a user can enable the toggle before then. Specify the toggle is disabled until `st.mode === 'leaflet'`, and that `showFacility` in canvas mode only shows the board and sets the toggle state, with a notice. Also `showFacility` should pass through `ensureView()` (via `show()` → `load()` → `render()`), not assume `st.map` exists; `pendingFocus` is the right idea, name where it is applied (end of `startLeaflet`).
11. (nit) Popup `website` shown as a link text: say the link text is the hostname or the trimmed URL via `textContent`, and `email` is shown as text only (no `mailto:`) as written in the model; keep it. `telHref` for `+420 266-081 (111)` gives `tel:+420266081111`, ok. `safeUrl('HTTP://x.cz')` must be decided (lowercase compare, return original): spec leaves it "per rule".
12. (nit) `localStorage` persistence plus "default off" means the toggle may be on at the first Leaflet start; say the restore happens in `build()` and triggers a fetch after `startLeaflet` only.
13. (nit) Allowed files: list is complete (no new static file, so no `pyproject.toml` change; verified only three static files are in force-include and `board*.js` ship via `packages`). Add `tests/alerts/test_alerts_ui.py` only if existing assertions need a tweak; none of them (`test_board_static_assets_and_markup`, `test_app_js_groups_and_clears_loading`) should break, since `renderDetail`'s evidence section and `viewEvidence` are untouched. `app.js` is dense one-line style (105 lines); say the new code goes in a separate function `renderResponders(a)` called from the end of `renderDetail`, to keep the `viewEvidence` slice test stable.

### Revision 1 (spec writer)
1. `app.js` `api()` extended additively with `err.status`/`err.code`; only `context_not_found` is "empty", `alert_not_found` is an error (A.2, A.7).
2. Server bbox cap raised to 8 x 5 deg; client `facilityClampBounds` shrinks to 6 x 4 around the centre; ~1900 px zoom-9 tests added.
3. In-flight promise cached per alert id, deleted only on non-404 failure; stale render guarded by `isConnected` (A.2, A.3).
4. Custom `facPane` at z-index 450 (above `overlayPane` 400, below `markerPane` 600); only marker icons capture clicks, so sites stay clickable (B.8).
5. Handlers, pane, layer and attribution are created inside `startLeaflet`; `stopView` resets state; first fetch at the end of `startLeaflet` (B.4, B.12).
6-13. Nits applied: export object named `api`, signal needs no change, test recipe and 404 wording, path-injection, `items:"x"` and comma-kind tests, pure `facilityRequestGate` (race logic otherwise a manual headless check), toggle disabled until `st.mode==='leaflet'`, `showFacility` via `show()`/`pendingFocus`, link text/email/`HTTP://` decided, localStorage restore in `build()`, new code in `renderResponders(a)`.

### Round 2 (reviewer)
Verdict: CHANGES (one small contradiction; everything else resolved). Issues 1-13 are all resolved in the spec body.
1. Blocking (one-line fix): `test_facilities_bbox_validation` still lists "lon span 5, lat span 4 → 422 invalid_bbox". With the new caps (8 x 5) those pass, and `test_facilities_wide_bbox_at_zoom9_ok` expects 5.2 lon → 200. Change the row to "lon span 9, lat span 6" (consistent with the 9 deg lon case in the wide-bbox test).
2. Nit: `facilityRequestGate` state uses `lastOk`/`latestSeq`/`on`, but the B.1 `st.fac` field list has none of `lastOk`, `latestSeq` (it has `seq`); B.12 resets `lastOk`. Add `lastOk` to B.1 and say `latestSeq` is `st.fac.seq`.
3. Nit: B.1 restores `st.fac.on` from localStorage while B.2 keeps the toggle disabled until Leaflet is ready; say the button is shown pressed-but-disabled until `startLeaflet` then enabled (or restore `on` in `startLeaflet`).
With item 1 fixed, APPROVE.

Orchestrator: approved after Round 2 fixes.

## Deviations
- `facilityRequestGate(state, key, seq)`: `seq` is optional. With no `seq` it only decides skip/fetch (and drop when `!on`); with `seq` it also returns 'drop' for a stale seq. Behaviour matches the spec's four cases.
- `LayerClient.list_facilities` sends `bbox` with Python float repr (e.g. `14.1,50.02,...`), not fixed decimals.
- Test for the quoted event id calls `LayerClient.event_context` directly, because the alerts store validates event ids as `evt_<ULID>` so an odd id cannot be stored in an alert.
- Not verified in a browser: `playwright` is not importable in the uv env (Chromium exists in the user cache), so the manual headless acceptance checks (site click with layer on, race handling, Show on map) are still open. Node syntax check and pure-helper tests pass.
- `node --test tests/alerts_js/` (directory form) reports 1 failure on this Node; `node --test tests/alerts_js/*.cjs` passes (33 tests). Same for the pre-existing test file.
