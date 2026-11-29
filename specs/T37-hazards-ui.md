# T37 Hazards UI: LifeGuard hazard chip (T37a), alerts board layer and event detail list (T37b)
Status: approved
Brief: LifeGuard gains a "Hazards" source chip with a labelled scenario wildfire on the LPFR approach that flips the recommendation to LPPT (T37a, demo-critical, do first); the alerts app board gains a toggleable "Hazards" layer and the event detail lists nearby hazards (T37b). Contract §4.8. The two parts have disjoint file sets: dispatch two implementers in parallel.

## Goal
- **T37a, `landing/index.html`:** a "Hazards" chip (default OFF), a hazard zone on the SVG map, route legs and sites inside it degraded and penalised in the ranking, on-page attribution and an honest "scenario hazard" label. Static, self-contained, no network calls.
- **T37b, `src/alertsapp`:** toolbar toggle "Hazards" next to "Flights"/"Ships" drawing `GET /v1/hazards/geojson` (colour by kind and severity, popup with name, kind, status, source, observed time, area, refresh about every 5 min) through a same-origin proxy; the event detail gets a "Nearby hazards" section from `GET /v1/events/{id}/context` field `hazards`.
- Public API only; the key stays server-side. Nothing changes in `src/seclayer`, no new static file, no `pyproject.toml` change. Reuse the T30/T32 patterns.
- **Cut order if behind (T37b only):** first the board legend and `countHazardsByKind`, then the Retry button, then `hazardPointRadius` and the `past` style. T37a has no cuts.

## Files
- **T37a:** modify `landing/index.html`; create `tests/test_landing_hazards.py`.
- **T37b:** modify `src/alertsapp/layer_client.py`, `src/alertsapp/app.py`, `src/alertsapp/static/board-helpers.js` (pure helpers, exported on `window.BoardHelpers` and CommonJS as today), `board.js`, `app.js` (hazards section; small `contextFor` refactor), `styles.css`; create `tests/alerts/test_alerts_hazards.py`, `tests/alerts_js/hazards-helpers.test.cjs`.
- Not touched: `pyproject.toml`, `src/seclayer`, `src/alertsapp/static/index.html`, the T35/T36 files.
- Test commands: `pytest tests/alerts tests/test_landing_hazards.py`, `node --test tests/alerts_js/*.cjs`.

# Part T37a: LifeGuard landing

## B1. Scenario hazard (concrete)
Serra de Monchique wildfire in the Algarve hills, on the approach to LPFR. Numbers below were produced by running the page's real script (loaded in node with a stub DOM) plus the rules in B2.
```js
const HAZ=[{id:'scenario-wf-monchique',kind:'wildfire',status:'active',severity:'high',name:'Scenario wildfire, Serra de Monchique',area_ha:22300,
  poly:[[37.40,-8.62],[37.38,-8.50],[37.30,-8.46],[37.25,-8.55],[37.28,-8.66],[37.35,-8.68]], // [lat,lon], ~223 km2
  source:'EFFIS / Copernicus EMS',real:false}];
const HAZ_RULES={buffer:12,site:5,approach:10,airport:20,hospital:15,ground:10}; // km, km, then minutes
```
`real:false` -> label "Scenario hazard: illustrative, not a real observation". A future real snapshot uses the same record with `real:true`, `observed`, `retrieved` (label "Real snapshot: <source>, observed <date>"); embedding one is out of scope (late-November fire activity is low).

## B2. Rules (pure helpers inside the script)
- `hazDist(p)`: km from `[lat,lon]` to the polygon (0 inside; point-in-polygon in local equirectangular km, then min point-to-edge distance; same flat-earth approximation as `km`).
- `legDist(pts)`: min `hazDist` over the polyline sampled 10 times per segment.
- Applied only when `st.haz`; each category at most once per option:
  1. Approach `routeTo(a)` within `buffer` of a zone: `+approach` min; note "Approach passes N km from <name> (+10 min smoke deviation)".
  2. Airport within `site` km: `+airport` min; note "<ID> is N km from the fire (+20 min)"; airport drawn with an orange dashed ring and label suffix " ⚠".
  3. Hospital point within `site` km: its transfer gets `+hospital` min; note "<hospital> is N km from the fire (+15 min)"; marker drawn with an orange outline.
  4. Ground transfer (straight line airport to hospital point `[h.lat,h.lon]`) within `buffer`: `+ground` min.
  5. Helicopter leg measured exactly as `evaluate()` times it, from the hospital point to the airport (`legDist([[h.lat,h.lon],[a.lat,a.lon]])`, same `d1`; `at` is only the ring centre) within `buffer`: the helicopter is not used (smoke, fire-fighting aircraft), the option falls back to the car; note "Helicopter leg crosses the fire zone: not used".
- Hospital selection compares `tr + pen` (candidate key); `best.tr` stays the raw transfer time and `best.pen` holds the penalty. `r.haz` = approach + airport + `best.pen`; `total = flight + hold + 5 + best.tr + r.haz`.

## B3. Verified scenario numbers (STEMI, plane position t, all other chips on)
| State | LPPT | LPFR | Recommendation |
|---|---|---|---|
| Hazards OFF (default, today), t=1 | 71 (23 flight + 30 hold + 5 + 13 ambulance to Lisbon University) | 65 (23 + 0 + 5 + 37 helicopter to Algarve Heart Centre) | LPFR |
| Hazards ON, t=1 | 71 | **75** (65 + 10 approach) | **LPPT, 4 min sooner** |
| Hazards OFF, t=0.15 (replay start) | 95 | 102 | LPPT |
| Hazards ON, t=0.15 | 95 | 112 | LPPT (hazard not decisive) |
| Stroke or trauma, t=1 (LPFR has no capable hospital in reach) | 71 | 238 off, 248 on | LPPT both |
Distances at t=1: LPFR approach 10.1 km from the zone (inside buffer 12), LPPT approach 73 km; LPFR airport 54 km; Algarve Heart Centre 13.0 km (site rule 5), its helicopter leg 13.0 km and the LPFR ground leg 13.0 km (both outside buffer 12); LPPT-side legs to that hospital cross the zone but are never chosen. At t=0.15 the LPFR approach is 9.2 km. Only rule 1 fires. The implementer recomputes these with the real script and any mismatch is a Deviation.

## B4. UI changes
- Chip: `<button class="chip" type="button" data-src="haz" aria-pressed="false"><i></i>Hazards</button>` after the "Air-ambulance range" chip; `st` gains `haz:false`; the generic chip handler works unchanged. With the chip off everything (numbers, texts, drawing) equals today's.
- Map (inside `draw()`, after the coast, before the HEMS rings), only when `st.haz`: first the smoke buffer, the polygon with `fill="none" stroke="#ff7a45" stroke-opacity=".14" stroke-width="2*rpx(12)" stroke-linejoin="round"`, then the polygon `fill="#d9480f" fill-opacity=".38" stroke="#ff7a45" stroke-width="1.6" stroke-dasharray="5 4"`, and (not when `narrow`) the label "Scenario wildfire · Monchique" (`paint-order` stroke as other labels). A non-winning degraded approach is drawn as a dashed `#ff7a45` polyline (width 2.5); a winning degraded route stays magenta with a white-outlined `✕` at its first point inside the buffer (same glyph as the HEMS crossing).
- Options (`renderOpts`): a bar segment `<span style="width:w(r.haz);background:#ff7a45">` after the holding segment (include `r.haz` in `max`), one `#ff9b73` 13 px line per note, a legend entry `<i style="background:#ff7a45"></i>Hazard delay`.
- `why`: when `win` and `other` exist and `other.haz>0 && win.haz===0 && other.total-other.haz<=win.total` the hazard decides: "Divert to LPPT: heart attack care in about 71 min, 4 min sooner than LPFR. LPFR's approach passes 10 km from an active wildfire (scenario hazard): +10 min." and the "live holding decides" sentence is skipped. At t=1 with the chip on this holds (65 <= 71).
- Attribution: caption `#hazSrc` (13 px, muted, shown only when `st.haz`) under the legend: "Hazards: EFFIS / Copernicus EMS and GDACS. Scenario hazard shown: illustrative, not a real observation." The `.note` under the iPad gains "Switch Hazards on to see a scenario wildfire on the Faro approach; the layer serves real EFFIS and GDACS zones." "How it works": h2 becomes "Five data sources, one ranked answer" plus a source card "Hazard zones / Wildfire and flood areas from Copernicus EMS EFFIS and GDACS"; a limits bullet "Hazard zones show burnt areas and satellite-detected fires with a delay of hours; the penalties in this demo are illustrative assumptions."
- Test hook: `window.LG={st,evaluate,HAZ}` (used by the headless check only).

## T37a Errors and edge cases
- At 400 px: label hidden (`narrow`), notes wrap, chips wrap, no horizontal scroll. Replay (t from .15 to 1) recomputes penalties each frame with no JS error. A polygon that touches nothing gives no penalty while the caption still shows. Reduced-motion path unchanged.

## T37a Tests
- `tests/test_landing_hazards.py` (static): file contains `data-src="haz"`, `aria-pressed="false"` on that chip, `Scenario hazard`, `EFFIS / Copernicus EMS`, `scenario-wf-monchique`, `37.40,-8.62`, and no `fetch(` / `XMLHttpRequest`.
- Headless check (orchestrator) at 1280 and 400 px: opening state has the chip not pressed, no zone/buffer/`#hazSrc`, numbers LPPT 71 / LPFR 65, LPFR recommended (identical to today); click the chip -> zone and buffer drawn, `#hazSrc` visible, LPPT 71 / LPFR 75, LPPT recommended, `#why` names the wildfire, an orange note on LPFR; click again -> back to the opening state; condition `stroke` and `trauma` still work; replay with the chip on runs to the end and the numbers at t=.15 are LPPT 95 / LPFR 112 (read via `window.LG.evaluate()` after setting `LG.st.t`); `scrollWidth <= innerWidth` at 400 px; 0 console errors; no request other than fonts.

# Part T37b: alerts app

## Layer responses relied on (T36 `specs/T36-hazards-api.md`, Contract §4.8)
- `GET /v1/hazards/geojson?kind=&status=&limit=` -> `{"type":"FeatureCollection","truncated":bool,"features":[{"type":"Feature","id":"<hazard id>","geometry":{Polygon|MultiPolygon|Point}|null,"properties":{...Hazard fields except geometry..., "distance_km": null}}]}`; `properties`: `id, kind, status, name, point, h3, bbox, country, severity, area_ha, observed_at, updated_at, source:{name, license, url, retrieved_at}`. Order: status (active, recent, past), then distance. `geometry` may be null (valid GeoJSON, e.g. a GDACS item without footprint).
- `GET /v1/events/{id}/context` (proxied unchanged by `/api/alerts/{alert_id}/context`) always has `hazards` (T36; `[]` when none): up to 10 within 50 km, ordered active, recent, past, then distance; each `{id, kind, status, name, severity, area_ha, observed_at, country, source:{name,...}, point, distance_km}` plus `geometry: null`, `h3`, `bbox`, `updated_at` (ignored). An older layer omits the key.

## Layer client (`layer_client.py`)
```python
async def hazards_geojson(self, *, kinds: Sequence[str] | None, statuses: Sequence[str] | None,
                          limit: int) -> dict[str, Any]:
    # GET /v1/hazards/geojson?kind=wildfire&status=active&limit=N (repeated params, omit when None or empty); returns response.json()
```
Same style as `list_facilities`.

## Proxy route (`app.py`)
`GET /api/hazards/geojson`: `kind` (repeatable, in `wildfire, burnt_area, flood, other`), `status` (repeatable, in `active, recent, past`), `limit` (1..500, default 500, as T36).
- The proxy is deliberately stricter than T36: repeated params only (no comma lists), exact lower case. Bad `kind` -> 422 `invalid_kind`; bad `status` -> 422 `invalid_status`; `limit` out of range is the FastAPI 422. De-duplicated. No `bbox`/`near`/`cursor`/`geometry`: the board loads all of Europe once per tick. Other params are ignored, not forwarded (T36 answers 422 `unknown_parameter` for them).
- Errors (`_err`): `LayerNotFound` -> 502 `hazards_unsupported`; `LayerRejected` -> 502 `layer_rejected`; `LayerUnavailable` -> 502 `layer_unavailable`; body not a dict with `type == "FeatureCollection"` and a list `features` -> 502 `layer_bad_response`.
- Success: cut `features` to 500, keep `truncated` as the layer sent it and set it to true if the proxy cut; return `JSONResponse(content=body, headers={"Cache-Control": "no-store"})`. Empty `features` is a normal 200.
- `/api/alerts/{alert_id}/context` is NOT modified.

## Helpers (`board-helpers.js`, pure, exported)
Constants: `HAZARD_REFRESH_MS = 300000`, `HAZARD_LIMIT = 500`, `HAZARD_KINDS = ['wildfire','burnt_area','flood','other']`, `HAZARD_ATTRIBUTION = 'Hazards: EFFIS (Copernicus EMS) · GDACS (EC JRC / UN)'`.
```js
hazardsQuery()                 // '/api/hazards/geojson?status=active&status=recent&limit=500'
hazardKindMeta(kind)           // {label, color}: wildfire 'Wildfire' #d9480f; burnt_area 'Burnt area' #6b3e26; flood 'Flood' #1c7ed6; other/unknown 'Other hazard' #7950f2
hazardStyle(props)             // {color, weight, fillColor, fillOpacity, dashArray}: high 3/.45; medium 2/.30; low or null 1.5/.20; status 'past' -> dashArray '4 4' and fill halved
hazardPointRadius(props)       // high 10, medium 8, else 6
mergeHazards(fc)               // valid features only; id = properties.id else Feature.id (string, else dropped); geometry Polygon|MultiPolygon|Point with finite in-range coordinates (all rings walked); geometry null and properties.point a valid [lon,lat] -> synthesised Point feature; last wins on duplicate id; non-FeatureCollection -> []; cut to HAZARD_LIMIT
countHazardsByKind(features)   // {wildfire, burnt_area, flood, other} (unknown -> other)
formatArea(ha)                 // '13,000 ha' | '12.5 ha' (<100) | '-'
formatHazardDistance(km)       // 'inside the zone' for 0, '3.4 km' (<10), '27 km', '-' when null
hazardSafeUrl(url)             // url only when it starts with http:// or https://, else null
hazardPopupModel(props, nowMs) // {title: name||kind label, subtitle: 'Wildfire · Active', rows:[[label,value]] (Country, Severity, Area, Observed 'date UTC (3 h ago)', Updated), source, license, url: safe or null}; null rows omitted
sortHazards(list)              // T36 order: status rank (active<recent<past, unknown last), then finite distance_km ascending (null last), then severity high>medium>low>null, then id
hazardsStatusText({on, count, byKind, error, truncated}) // 'Hazards: 3 (2 wildfire, 1 flood)' + ' (first 500)' when truncated | 'No active or recent hazards in Europe' | 'Hazards unavailable (msg)' | '' when off
hazardsShouldRun({on, boardVisible, docHidden, mode})    // same truth table as liveShouldRun
hazardsInitialOn(storedValue)  // '1' -> true, anything else -> false
```
Reuse `liveRequestGate`, `ageLabel`, `humanize`.

## Behaviour
### Board layer
1. Toolbar: `build()` adds `#boardHazards` ("Hazards", `button fac-toggle`, `aria-pressed`, disabled with title "Needs the map basemap" until Leaflet is ready) after `#boardShips`, and `#boardHazardStatus` (`role="status"`) after `#boardLiveStatus`. `hazSyncButton()` mirrors `liveSyncButtons` (`disabled`, `aria-pressed`, `.active`); call it from `build()`, `startLeaflet`, `startCanvas` and after every `setHazards`. Canvas mode: disabled, status "Map unavailable". Pref in localStorage `seclayer.board.hazards` ('1'/'0', written only on user toggle, storage errors ignored); default OFF.
2. State `st.haz = {on, pref, group, inflight, seq, timer, lastOk, count, byKind, truncated, error}`. `hazStart()` runs in `startLeaflet` after `liveStart()`: pane `hazPane` (z-index 420: above site zones 400, below ships 440), apply pref, fetch if on. `stopView()` calls `hazTeardown()` (abort, clear timer, REPLACE `st.haz` with a fresh object keeping `on`). Callbacks guard identity `st.haz === h` plus `!st.map || st.mode !== 'leaflet'`.
3. `hazFetch()`: clear timer; return unless `hazardsShouldRun`; `seq = ++h.seq`; `AbortController`; `api(H.hazardsQuery(), {signal})`; on success gate with `liveRequestGate` and identity, `hazDraw(body)`, `h.lastOk`, `h.truncated = body.truncated === true`, reschedule `setTimeout(..., H.HAZARD_REFRESH_MS)` (never `setInterval`). `AbortError`: silent. Other errors: keep the drawn layer, set `h.error`, status "Hazards unavailable (msg)" plus a Retry link button, still reschedule. No bbox, no `moveend` refetch.
4. `hazDraw(body)`: `features = H.mergeHazards(body)`; build a NEW `L.geoJSON` (`pane:'hazPane'`, `style` from `hazardStyle`, `pointToLayer` -> `L.circleMarker` with `hazardPointRadius`, one `L.canvas({pane:'hazPane'})` renderer per layer), `onEachFeature` click -> one delegated `L.popup()` with DOM-only content from `hazardPopupModel` (`el()`/`textContent`; link only when `hazardSafeUrl` is non-null, `target="_blank" rel="noopener noreferrer"`). Add the new group, then remove the old (no flicker).
5. Toggle on: add `H.HAZARD_ATTRIBUTION`, fetch now. Off: abort, clear timer, remove group and attribution, reset status. `hide()` -> stop (drawing stays); `show()` and visible `visibilitychange` -> immediate fetch after `invalidateSize` in the same `setTimeout(0)` as T32; hook the same places as `liveStop`/`liveResume`.
6. Legend (cuttable): when on and count > 0, `#boardHazardLegend` with non-interactive chips (dot, label, count per kind). Status line from `hazardsStatusText` plus `updated HH:MM:SS UTC`.

### Event detail "Nearby hazards"
7. `app.js`: extract the cached context promise into `contextFor(a)` (existing cache and eviction logic from `renderResponders`, behaviour unchanged); add `renderHazards(a)` right after `renderResponders(a)`: `<section class="detail-section hazards">`, h3 "Nearby hazards", awaits `contextFor(a)`, guarded by `state.selected === a.id && sec.isConnected`.
8. `paintHazards`: `ctx.hazards` not an array, a `context_not_found` 404 or any other error -> remove the section (no retry button; the responders panel has one). Empty array: "No hazards within 50 km". Otherwise the first 5 of `BH.sortHazards(ctx.hazards)`, plus "+N more" when longer; per item: bold name (`unnamed` when null), pills kind label, humanised status, severity if present, then a subtle line `formatHazardDistance(distance_km) · formatArea(area_ha) · observed <ageLabel>` (null parts omitted). Footer: `Source: ` + distinct `source.name` joined by " · " + ". Satellite-derived and delayed; not an official warning."

## Data examples
`GET /api/hazards/geojson?status=active&status=recent&limit=500` -> proxy `GET /v1/hazards/geojson?status=active&status=recent&limit=500` with the key:
```json
{"type":"FeatureCollection","truncated":false,"features":[{"type":"Feature","id":"effis-ba-123456",
 "geometry":{"type":"Polygon","coordinates":[[[-8.1,40.2],[-8.0,40.2],[-8.0,40.3],[-8.1,40.2]]]},
 "properties":{"id":"effis-ba-123456","kind":"burnt_area","status":"recent","name":"Pampilhosa da Serra","country":"PT",
  "severity":"medium","area_ha":1234.5,"observed_at":"2026-11-27T10:41:00Z","updated_at":"2026-11-28T06:00:00Z","distance_km":null,
  "source":{"name":"EFFIS","license":"CC BY 4.0","url":"https://effis.jrc.ec.europa.eu","retrieved_at":"2026-11-29T09:00:00Z"}}}]}
```
-> one brown (#6b3e26) polygon, weight 2, fill .30; popup title "Pampilhosa da Serra", subtitle "Burnt area · Recent", rows Country PT, Severity Medium, Area 1,235 ha, Observed "27 Nov 10:41 UTC (1 d ago)"; status "Hazards: 1 (1 burnt area)". A feature with `geometry: null` and `properties.point: [-8.2, 40.1]` draws as a point marker.
Context `hazards: [{"id":"gdacs-wf-1","kind":"wildfire","status":"active","name":"Wildfire PRT","severity":"high","area_ha":null,"distance_km":3.4,"source":{"name":"GDACS"},"geometry":null}]` -> "Wildfire PRT", pills "Wildfire", "Active", "High", line "3.4 km · observed 3 h ago", footer "Source: GDACS. Satellite-derived and delayed; not an official warning."

## T37b Errors and edge cases
- Older layer (404): proxy 502 `hazards_unsupported`; status "Hazards unavailable (layer has no hazards API)". Layer 5xx or down: `layer_unavailable`, drawn layer kept, next tick retries. Empty collection: 200 and "No active or recent hazards in Europe" (expected in late November).
- Bad features (geometry type, NaN, missing id) are skipped, never throw. Over 500: cut, `truncated` true, "(first 500)". Large polygon payloads are the layer's concern.
- Past hazards are not requested; the style supports them. `source.url` is untrusted (http(s) only); all strings via `textContent`.
- Retry basemap / `stopView`: state replaced, `on` kept. Hidden board or tab: no requests. Canvas mode: toggle disabled.

## T37b Tests
### `tests/alerts/test_alerts_hazards.py` (pytest, respx fake layer, `make_app` as in `test_alerts_live.py`)
- `test_hazards_proxy_forwards_filters_and_key` (repeated `kind`, `status`, `limit=100`, `X-API-Key`, body passed through, `Cache-Control: no-store`); `test_default_limit_500`; `test_invalid_kind_422` (`lava`, `Wildfire`, `wildfire,flood`); `test_invalid_status_422`; `test_limit_out_of_range_422` (0, 501); `test_kinds_deduplicated`; `test_unknown_params_not_forwarded` (`bbox`, `near`).
- `test_layer_404_hazards_unsupported`; `test_layer_422_rejected`; `test_layer_500_unavailable`; `test_layer_down_unavailable` (`httpx.ConnectError`); `test_bad_body_502` (`{"items": []}`, non-dict).
- `test_empty_feature_collection_200`; `test_features_capped_at_500_sets_truncated` (600 -> 500, `truncated` true); `test_truncated_passthrough` (layer `truncated: true` kept); `test_api_key_not_in_response`.
- `test_context_passes_hazards_through` (stored alert, layer context with `hazards`, route unchanged).
- `test_ui_assets_reference_hazards`: read `board.js`, `board-helpers.js`, `app.js` from `src/alertsapp/static` (as `test_alerts_ui.py` does): `boardHazards`, `hazPane`, `/api/hazards/geojson`, `Nearby hazards`.

### `tests/alerts_js/hazards-helpers.test.cjs`
- `hazardsQuery`; `hazardKindMeta` (four kinds, unknown -> other); `hazardStyle` (severities, null, past); `hazardPointRadius`.
- `mergeHazards`: drops non-collections, missing id, bad geometry type, NaN or out-of-range coordinates in nested rings, duplicate id (last wins), cap 500; accepts Polygon, MultiPolygon, Point; id from `Feature.id` when `properties.id` is missing; null geometry with valid `properties.point` -> Point, with missing or invalid point -> dropped.
- `countHazardsByKind`; `formatArea` (13000, 12.5, null); `formatHazardDistance` (0, 3.4, 27, null); `hazardSafeUrl` (`javascript:`, relative -> null; https kept).
- `hazardPopupModel` (rows, nulls omitted, XSS-looking strings verbatim, unsafe url -> null); `sortHazards` (stale `past` 1 km sorts after `active` 40 km; ties by distance, severity, id; null distance last); `hazardsStatusText` (count, zero, error, truncated, off -> ''); `hazardsShouldRun` truth table; `hazardsInitialOn`.

### Headless check (orchestrator; Chromium against layer + alerts app)
- Board: toggle enabled once the basemap loads; on -> one `/api/hazards/geojson` request, status count or "No active or recent hazards in Europe"; with a fake or seeded response polygons draw in kind colour, popup shows name, kind, status, source, observed time; off removes layer and attribution; reload keeps the pref; layer stopped -> "Hazards unavailable" + Retry, recovers next tick; hiding the board stops requests; a second request about 5 min later (shorten `HAZARD_REFRESH_MS` for the check only); 0 JS errors.
- Event detail: alert whose context has `hazards` -> "Nearby hazards" (active first, then distance) with source footer; context with `[]` -> "No hazards within 50 km"; context without the key -> no section; responders panel unchanged.

## Out of scope
- Hazard forecasts, flood gauges, hazard-based alert rules or events, per-bbox hazard loading, clustering, a `past` toggle, hazards on the alerts feed or devconsole.
- A real embedded EFFIS/GDACS snapshot on the landing (the record shape allows it later).
- Any change to the layer, T35 or T36.
- Realistic road, airspace or smoke modelling on LifeGuard: the penalties are labelled illustrative assumptions.

## Review
**Verdict: CHANGES** (Part A, the alerts app, is sound; Part B, LifeGuard, rests on wrong numbers and contradicts decision (a)). I checked the numbers by running the page's actual script in node.

**Blocking**
1. **The baseline numbers in B2, "Data examples" and the headless check are wrong.**
   - Today's STEMI result at t=1 is **LPPT 71 (23+30+5+13) and LPFR 65 (23+0+5+37)**, not 72.
   - The helicopter time is `6+2*d1/4.2+3` with `d1` measured from the *hospital* position (`b.lat,b.lon`) to the airport (about 58 km), giving 37, not 44.
   - So **LPFR is already recommended by default today** (6 min sooner). The spec's "before: LPPT recommended" is false.
   - With the spec's Arrábida zone and its +10 on LPPT, the result is LPPT 81 vs LPFR 65: LPFR wins by 16, and nothing flips.
   - Orchestrator decision (a) ("opening state LPPT recommended, Hazards on flips to LPFR") cannot be met with the current data.
   - Fix: move the zone so the hazard penalises **LPFR**, so that with the chip ON the recommendation flips LPFR to LPPT (the opening state stays unchanged with the chip off). Verified candidate: a scenario fire in the Serra de Monchique, `poly:[[37.40,-8.62],[37.38,-8.50],[37.30,-8.46],[37.25,-8.55],[37.28,-8.66],[37.35,-8.68]]`, with `area_ha` recomputed from the polygon.
     - LPFR approach min distance 10.1 km (inside the 12 km buffer); +10 gives LPFR 75 vs LPPT 71, so LPPT is recommended 4 min sooner.
     - No other rule fires: Algarve Heart Centre is 13.0 km away (site rule 5 km), the helicopter leg is 14.7 km, the ground leg is 13.0 km (buffer 12 km), the LPFR airport is 54 km away.
     - STROKE and TRAUMA stay unchanged: LPFR is 238, LPPT is 71, and neither approach is penalised differently.
     - Rewrite the `why` example and the headless expectations as "ON: LPFR 75 / LPPT 71, LPPT recommended; OFF: LPFR 65 / LPPT 71, LPFR recommended".
   - The `why` condition (`other.haz>0 && win.haz===0 && other.total-other.haz<=win.total`) holds for this flip (65 <= 71).
   - If the orchestrator insists on the Arrábida zone and "flip to LPFR", the spec must instead add a penalty large enough on LPPT. That is not possible with +10 alone, so the Monchique option is the one to take.
   - The implementer must recompute all scenario numbers with the real script before writing them into the spec's tests.
2. **B3 contradicts decision (a).** The chip is written `aria-pressed="true"` and `st` gains `haz:true`. It must be `aria-pressed="false"` and `st.haz=false`. The caption `#hazSrc`, the zone, the buffer and the ✕ are hidden when off, and the headless check must assert the opening state off first, then on.
3. **Rule 5 uses the wrong helicopter leg.** B2 says "straight base `at` to airport", but `evaluate()` times the helicopter from the hospital point `[b.lat,b.lon]` to the airport, and `at` is only the ring centre. State that `legDist` uses `[[h.lat,h.lon],[a.lat,a.lon]]` (same `d1` as `evaluate`), or the penalty and the timing disagree.
4. **sortHazards drops T36's ordering.** T36 returns `hazards` active, then recent, then past, then by distance, capped at 10. T37 sorts by distance then severity and shows 5, so a stale `past` burnt area 1 km away can push out an active fire 40 km away. Fix: sort by status rank (active<recent<past), then distance, then severity, then id. Also change the empty text from "No active hazards within 50 km" to "No hazards within 50 km", because recent and past items are included.

**Shape mismatches with T36 (non-blocking, but fix)**
5. T36 `/v1/hazards/geojson` also returns `truncated: boolean` and a top-level `Feature.id`. T37 ignores both. Fix:
   - `mergeHazards` falls back to `f.id` when `properties.id` is missing.
   - The proxy keeps `truncated` through the 500 cut (set `truncated: true` itself if it had to cut).
   - The status text shows "(first 500)" when truncated.
6. T36 says a Feature's `geometry` may be null (valid GeoJSON). T37's `mergeHazards` silently drops those. Fix: when geometry is null and `properties.point` is a valid `[lon,lat]`, synthesise a `Point` feature, so the hazard is not lost (a flood or GDACS item without a footprint).
7. The proxy `kind`/`status` validation matches T36's sets, but T36 also accepts comma-separated and upper-case values. State in the spec that the proxy is deliberately stricter (repeat only, exact case) and that `limit` 1..500 default 500 mirrors T36; no other mismatch found (param names `kind`, `status`, `limit` match; the proxy sends nothing T36 would reject under `strict_query`).
8. The context `hazards` entry fields used by T37 (`id, kind, status, name, severity, area_ha, observed_at, country, source.name, point, distance_km`) all exist in T36's `hazard_row`; keep, but note T36 entries also carry `geometry: null`, `h3`, `bbox`, `updated_at` (ignored).

**Scope, tests and files**
9. **2-hour budget.** Part A (about 15 helpers, a proxy, the board layer, the detail section, three test files) plus Part B in one implementer is too much. Say in the spec: dispatch **two implementers in parallel** (the file sets are disjoint): A = `src/alertsapp/*`, `tests/alerts*`; B = `landing/index.html`, `tests/test_landing_hazards.py`. Define the cut order if behind: legend and `countHazardsByKind` first, then Retry button, then `hazardPointRadius` and the past style. Part B is the demo-critical part, so do it first.
10. **Allowed-file list.** Complete and non-overlapping with T35 (`src/seclayer/hazards/*`, `live_runner`, `api/status.py`) and T36 (`src/seclayer/api/*`, `a2a_agent/*`, `tests/api`, `tests/a2a`). No existing test breaks: `test_alerts_ui.py` only checks script order and assets; no JS test asserts the exact key set of `BoardHelpers`. Add one sentence that `board.js`/`app.js` string checks in `test_ui_assets_reference_hazards` must read the files from `src/alertsapp/static` (as `test_alerts_ui.py` does). Test commands are fine as written: `pytest tests/alerts tests/test_landing_hazards.py`, `node --test tests/alerts_js/*.cjs`.
11. Headless check, LifeGuard: it expects "LPPT 81 / LPFR 72" (see 1); also add "at t=.15 (replay start) the numbers recompute without a JS error", since the approach distance, and so the penalty, changes while the plane moves.
12. No regression risk found for the existing chips: the generic `.chip` handler and `max` over `r.total` work unchanged; `hazSrc` and the `.note` text are additive. The h2 change to "Five data sources" is fine.

## Revision 1
Addressed the reviewer's 12 items and the orchestrator decisions:
1. Zone moved to the Monchique polygon on the LPFR approach (`scenario-wf-monchique`, area recomputed: ~223 km2, 22,300 ha). All numbers re-derived by running the page's real script in node plus the B2 rules: OFF t=1 LPPT 71 / LPFR 65 (LPFR); ON LPPT 71 / LPFR 75 (flips to LPPT); t=0.15 OFF 95/102, ON 95/112; stroke and trauma LPFR 238 off / 248 on (reviewer's "unchanged" corrected: the approach penalty applies, ranking unchanged). Only rule 1 fires. Why-text and headless checks updated, including the replay at t=0.15.
2. Chip default OFF (`aria-pressed="false"`, `st.haz=false`); the headless check asserts the opening state first.
3. Helicopter leg measured from the hospital point to the airport, as `evaluate()` does.
4. `sortHazards` follows T36 (status rank, distance, severity, id); empty context text "No hazards within 50 km".
5-7. `truncated` and top-level `Feature.id` used (proxy keeps or sets `truncated`, status "(first 500)", `mergeHazards` id fallback); null geometry falls back to a Point from `properties.point`; the proxy is stated to be deliberately stricter than T36.
8. Ignored context fields listed. 9. Split into T37a (landing) and T37b (alerts app) with separate Files and Tests, parallel dispatch, cut order. 10. Test asset reads from `src/alertsapp/static`. 11. Replay check at t=0.15 added. 12. No change needed.

### Round 2
Checked issues 1-12 against Revision 1; re-ran the page's script in node with the Monchique polygon.
- **T37a (landing): APPROVE.** Issues 1-4 and 11 resolved. Numbers confirmed: OFF LPPT 71 / LPFR 65 (LPFR); ON LPPT 71 / LPFR 75 (LPPT, 4 min sooner); stroke/trauma LPFR 238 off, 248 on (the writer's correction is right: the approach penalty applies; ranking unchanged). Chip default OFF; rule 5 uses the hospital-point leg; no other rule fires. Implementer note: recompute the t=0.15 numbers (95/102 off, 95/112 on) with the real script before pinning them.
- **T37b (alerts app): APPROVE.** Issues 4-10 resolved: `sortHazards` follows T36 (status rank, distance, severity, id); `truncated` and `Feature.id` used; null geometry falls back to `properties.point`; the proxy is stated to be stricter than T36; test assets are read from `src/alertsapp/static`; the split, parallel dispatch and cut order are present. No new breakage found.

## Deviations
T37a implementation:
- t=0.15 numbers re-derived with the real script in headless Chrome and confirmed: OFF LPPT 95 / LPFR 102, ON LPPT 95 / LPFR 112. STEMI t=1 OFF 71/65 (LPFR), ON 71/75 (LPPT); stroke and trauma ON LPFR 248, LPPT 71. Only rule 1 fires everywhere.
- Added a note for the ground-transfer penalty (rule 4): "Road transfer passes N km from the fire (+10 min)", so the penalty is never unexplained. It never fires in the scenario.
- Rule 5 note is attached to the chosen hospital only, and only when its helicopter leg crosses the buffer; notes for rules 3-5 describe the chosen option only.
- `#hazSrc` and the "Hazard delay" legend entry are always in the DOM and toggled with `hidden`; the delay bar segment is only emitted when `r.haz>0`, so the chip-off markup equals the old one.
- Headless check used the system Google Chrome (`channel='chrome'`) because no Playwright Chromium was found in the user cache.
- Map label is drawn below the polygon (above it collided with the plane at t=1).

T37b implementation:
- `mergeHazards` requires a ring of at least 3 positions (lenient vs the GeoJSON 4) so a hand-made triangle still draws; coordinates beyond lon/lat (altitude) are accepted.
- `formatHazardDistance` shows `<0.1 km` for 0 < km < 0.05 (spec silent; avoids "0 km" for a non-zero distance).
- Canvas mode: the hazard status shows "Map unavailable" only when the Hazards pref is on (the Flights/Ships status already prints it for every canvas case; avoids the text twice). The toggle is disabled either way.
- The `renderHazards` footer lists the distinct sources of the shown (first 5) items, not of the "+N more".
- Leaflet names the pane class `leaflet-haz-pane` (it strips "Pane" from `hazPane`); only matters for test selectors.
- `node --test tests/alerts_js/` (directory form) fails on Node 24 with "test failed" before running anything (pre-existing; directory is treated as a module); `node --test tests/alerts_js/*.cjs` runs all 70 tests green.
- Headless check used the system Chrome (`channel='chrome'`), a fake layer + in-process alerts app, `HAZARD_REFRESH_MS` patched to 3 s via route interception; script at the T37b scratchpad `check.py`. All 25 checks passed, 0 JS errors (the one console 502 line is the deliberately failed layer request).
