# T25 Monitoring board: port/vessel targets, maritime rendering, live sites board, console Sites tab
Status: done
Brief: The alerts app learns `port` and `vessel` rule targets, shows maritime alerts and tracks, and gets a "Monitoring" page (map + per-site status + add/remove sites). The dev console's Airfields tab becomes Sites, and the customer view gets a monitoring summary.

Depends on: T18 (schema v1), T19 (site registry REST), T21/T22 (vessel data), T23 (`watchlist_vessel` detector), T24/T20 (`/v1/status`, live sites). Contract: CLAUDE.md §4.1 (alerts app uses only public REST + webhooks) and §4.5. T25a and T25b have disjoint file lists and run in parallel. T25b does not depend on T25a (the console talks to the layer through its own proxy).

## Goal
Business ask: "monitor different ports and airports in real time". An operator opens the alerts app, sees every monitored airfield and port on one map with a live state, adds or removes sites by searching the catalog, and gets alerts for vessels on the watchlist, all through the layer's public API. The dev console exposes the same site operations for developers.

## Files

### T25a: alerts app
- create: `src/alertsapp/sites.py` (merge helper + request models for the sites proxy, pure)
- create: `src/alertsapp/static/board.js` (monitoring board, classic script, no module)
- create: `src/alertsapp/static/board-helpers.js` (pure helpers; classic script that sets `window.BoardHelpers` and, when `typeof module !== "undefined"`, `module.exports`)
- create: `tests/alerts/test_alerts_targets.py`, `tests/alerts/test_alerts_sites.py`, `tests/alerts/test_alerts_seed.py`
- create: `tests/alerts_js/board-helpers.test.cjs` (run with `node --test tests/alerts_js/*.cjs`)
- modify: `src/alertsapp/models.py` (target kinds, validators, nothing else)
- modify: `src/alertsapp/matching.py` (two new target branches, normalizers)
- modify: `src/alertsapp/seed.py` (two new seed rules, idempotent seeding with a `seeded_rules.json` sibling file)
- modify: `src/alertsapp/layer_sync.py` (subscription filter + reconcile on filter change)
- modify: `src/alertsapp/layer_client.py` (site and status calls, error message)
- modify: `src/alertsapp/app.py` (routes under `/api/sites`; call the new `seed_demo_rules(rules, seeded_path)`)
- modify: `src/alertsapp/static/index.html` (nav, board pane, two script tags, rule form options)
- modify: `src/alertsapp/static/app.js` (maritime row/detail/track labels; view switch hook)
- modify: `src/alertsapp/static/styles.css` (board styles; file is 3 lines of minified CSS, append, do not reformat)
- modify: `tests/alerts/test_alerts_layersync.py`, `tests/alerts/test_alerts_matching.py`, `tests/alerts/test_alerts_api.py`, `tests/alerts/test_alerts_ui.py`, `tests/alerts/test_alerts_hooks.py` (add cases only; do not change existing ones)
- modify: `tests/alerts/alerts_fixtures.py` (add `make_vessel_event`; keep `make_event` unchanged)

### T25b: dev console
- create: `src/devconsole/static/js/dev-sites.js` (the Sites tab; replaces `dev-airfields.js`)
- create: `src/devconsole/static/js/sites.js` (pure helpers, ES module, no DOM at import time)
- delete: `src/devconsole/static/js/dev-airfields.js`
- modify: `src/devconsole/static/index.html` (module list: replace `dev-airfields` with `dev-sites`)
- modify: `src/devconsole/static/js/dev-events.js` (vessel subjects, extra filter fields)
- modify: `src/devconsole/static/js/customer.js` (`who`, monitoring summary panel)
- modify: `src/devconsole/static/js/dev-baselines.js` only if it links to the `airfields` tab id (grep shows it only calls the endpoint; leave unchanged if so)
- modify: `src/devconsole/static/styles.css` (append site-state dot styles)
- create: `tests/devconsole_js/sites.test.mjs`
- modify: `tests/devconsole/test_proxy.py` (add cases only)
- No change to `src/devconsole/proxy.py` (allowlist `v1(/.*)?` already covers every site route; if a new test shows otherwise, report it, do not widen silently).

## Interfaces

### Layer REST used (CLAUDE.md §4.5; do not re-define)
`GET /v1/airfields`, `GET /v1/ports` (each item `{icao|locode, name, point:[lon,lat], h3, radius_nm, added_at, source}`), `POST /v1/airfields` body `{icao}` or `{icao, name, point:[lon,lat], radius_nm?}`, `POST /v1/ports` body `{locode}` or `{locode, name, point, radius_nm?}`, `DELETE /v1/airfields/{icao}`, `DELETE /v1/ports/{locode}`, `GET /v1/airfields/catalog?q=&country=&limit=` (items `{icao, name, country, point}`), `GET /v1/ports/catalog?...` (items `{locode, name, country, point}` per `PortCatalogOut`), `GET /v1/status` (shape in §4.5). Error body: `{"detail": {"code", "message"}}`. Codes seen: `airfield_exists`/`port_exists` (409), `*_not_in_catalog` (404), `site_cap_reached`, `invalid_radius`, `name_required` (422), `*_not_found` (404).

### T25a

**`models.py`**
- `TargetKind = Literal["airfield", "aircraft", "operator", "area", "port", "vessel"]`.
- `Target.validate_value`, new branches:
  - `port`: `value.strip().upper()`, must match `^[A-Z]{2}[A-Z0-9]{3}$` (UN/LOCODE), else `ValueError("port must be a five-character UN/LOCODE")`.
  - `vessel`: call `matching.normalize_vessel_id(value)` (below); on `None` raise `ValueError("vessel must be a 9-digit MMSI or a 7-digit IMO number")`. Import `normalize_vessel_id` lazily inside the validator branch (`from .matching import normalize_vessel_id`), as the `aircraft`, `operator` and `area` branches already do for their helpers, because `matching` imports `models` (a top-level import is circular). The `port` branch needs no `matching` import (inline regex). The stored value is the canonical form `mmsi:<9 digits>` or `imo:<7 digits>`.
- `LayerSubject` already has `mmsi/imo/name/flag/port`. Nothing else in models changes (risk is read from the `watchlist_hit` evidence JSON only).

**`matching.py`**
```python
def normalize_vessel_id(value: str) -> str | None:
    """'244630000' | 'MMSI 244630000' | 'mmsi:244630000' -> 'mmsi:244630000';
    '9074729' | 'IMO 9074729' | 'imo:9074729' -> 'imo:9074729'; anything else -> None."""
def normalize_locode(value: str) -> str: ...   # strip + upper
```
Rules for `normalize_vessel_id`: strip; casefold; drop an optional prefix `mmsi`, `imo` followed by optional space, `:` or `-`; remaining must be digits only (spaces removed). A bare 9-digit string is an MMSI, a bare 7-digit string an IMO. A prefix that contradicts the length (`mmsi:1234567`) returns `None`. A leading "IMO" with a 9-digit number returns `None`.

`rule_matches` new branches (after `operator`, before area parsing):
- `port`: `subject.port is not None and subject.port.upper() == target.value`. Do not fall back to `subject.airfield`.
- `vessel`: split `target.value` on `:`. `mmsi` matches if `subject.mmsi` equals the digits; `imo` matches if `subject.imo` (strip a leading `IMO`/spaces) equals the digits. A rule with an MMSI target does not match on IMO and vice versa (users add two rules if they want both).
- The existing `airfield` branch keeps requiring `subject.airfield`; a maritime event never matches an airfield rule because its `airfield` is null.

**`seed.py`**: seeding becomes idempotent per seed key, so existing data dirs get the new rules once and user-deleted seed rules stay deleted. Rule ids are random ULIDs, so the identity of a seed rule is a stable string key, tracked in `<data_dir>/seeded_rules.json` (`{"version": 1, "seeded": ["ekch-airport", ...]}`, written with `atomic_write_json`, mode as the other state files).
```python
SEED_RULES: tuple[tuple[str, RuleCreate], ...] = (   # replaces DEMO_RULES; order = creation order
  ("ekch-airport",        RuleCreate(name="EKCH airport disruptions", target=Target(kind="airfield", value="EKCH"), event_types=["airport_disruption"])),
  ("any-watchlist-flight",RuleCreate(name="Any watchlist flight", target=None, event_types=["watchlist_flight"])),
  ("demo-aircraft",       RuleCreate(name="Synthetic demo aircraft XX-SYN01", target=Target(kind="aircraft", value="XX-SYN01"), event_types=[])),
  ("any-watchlist-vessel",RuleCreate(name="Watchlist vessel at any monitored port", target=None, event_types=["watchlist_vessel"])),
  ("helsinki-port",       RuleCreate(name="Helsinki port activity", target=Target(kind="port", value="FIHEL"), event_types=[])),
)
LEGACY_SEEDED = ("ekch-airport", "any-watchlist-flight", "demo-aircraft")   # the three seeded before T25
def seed_demo_rules(rules: RuleStore, seeded_path: Path) -> int:
    """Create every seed rule whose key is not in seeded_rules.json; return how many were created."""
```
Algorithm (`rules.initialized` is read before any creation, as today):
1. Load `seeded`: if `seeded_path` exists, parse it (invalid JSON or wrong shape: log a warning and use the same fallback as a missing file, i.e. `set(LEGACY_SEEDED)` when `rules.initialized` was true, else `set()`; never a crash, and never duplicates of the three legacy rules on an existing install). If it does not exist and `rules.initialized` is true (an existing pre-T25 install), `seeded = set(LEGACY_SEEDED)`; if it does not exist and the rules file did not exist (fresh install), `seeded = set()`.
2. For each `(key, body)` in `SEED_RULES` in order, skipping keys already in `seeded`: `rules.create(body)`; on `RuleLimitError` stop and do not record that key (retry next start); otherwise add the key to `seeded`.
3. Write `seeded_rules.json` if the set changed, or if the file did not exist (so a fresh install records all five and an upgraded install records the two new keys plus the legacy three). Return the number created.
`create_app` calls it as `seed_demo_rules(rules, settings.data_dir / "seeded_rules.json")` only when `settings.seed_demo_rules` is true (unchanged guard). Consequences, stated in the spec on purpose: deleting a seed rule in the UI never brings it back; an old install that deleted one of the three legacy rules is not given it back either; an install that has the file but wants the rules back deletes `seeded_rules.json`.

**`layer_sync.py`**
- `SUBSCRIPTION_FILTER = {"type": ["airport_disruption", "watchlist_flight", "watchlist_vessel"], "min_score": 0}`.
- Problem: `ensure_subscription` returns early when the stored subscription id and url are still listed, so a changed filter would never reach an existing layer subscription. Add:
```python
@staticmethod
def _filter_current(listed_filter: dict | None) -> bool:
    """True if the layer-side subscription filter covers SUBSCRIPTION_FILTER."""
```
  Rule: `set(listed_filter.get("type") or []) == set(SUBSCRIPTION_FILTER["type"])` and `(listed_filter.get("min_score") or 0) == 0`. A missing/None `type` list means "all types" in the layer and is also accepted as current only if the stored filter is empty-of-type AND domain is not restricted; simpler and stricter: treat missing `type` as NOT current (forces one re-create; harmless).
- Change `listed` to a dict `{(id, url): filter}` built from `item.get("filter")`. In the early-return branch require `_filter_current(listed[(stored.id, stored.url)])`. If the stored subscription is listed but its filter is stale, fall through: the existing code then deletes the stored subscription (second `if`), deletes other same-callback subscriptions, creates a new one with a new secret, and saves it. No other logic changes. Log once at INFO: `"Layer subscription filter changed; re-creating"`.
- The periodic `ensure_subscription()` (every 10th cycle) therefore also heals filters. Order of operations, changed from the existing code so there is never a window without air alerts: create the NEW subscription first (new secret); only after it succeeded and `SubscriptionFile.save` ran, delete the old subscription (and any other same-callback ones). If the create fails (e.g. an older layer rejects `watchlist_vessel`), keep the old subscription and its secret untouched, log a WARNING with the layer's message and set `last_error`; air alerts keep flowing. Small window: between create and save, a delivery for the NEW subscription is signed with a secret not yet persisted and gets 401; the layer retries and backfill (no type filter, so maritime events are fetched even before re-create) covers it. Deliveries for the old subscription keep verifying until the old one is deleted, because `secret` reads from the saved file only after save. The existing code's cleanup-on-save-failure path (delete the unsaved new subscription) stays.

**`layer_client.py`**
- `LayerRejected.__init__(self, status_code, code=None, message=None)`, store `self.message`. `_error` fills `code`/`message` from `detail` in two shapes: a dict `{code, message}` (use both when they are str) and a FastAPI validation list (`detail` is a list, e.g. `[{"loc": [...], "msg": "String should match pattern", "type": "..."}]`): `code=None`, `message` = the first item's `msg` when it is a str. Truncate `message` to 200 chars. Existing callers keep working (the `LayerNotFound` path keeps its dict-only `code`).
- New methods (all return parsed JSON, errors as today):
```python
async def list_sites(self, kind: Literal["airfields", "ports"]) -> list[dict]
async def site_catalog(self, kind, *, q: str | None, country: str | None, limit: int) -> list[dict]
async def add_site(self, kind, body: dict) -> dict          # POST /v1/{kind}
async def remove_site(self, kind, ident: str) -> None       # DELETE /v1/{kind}/{ident}; 204; LayerNotFound propagates here (do not swallow)
async def layer_status(self) -> dict                        # GET /v1/status
```
  `ident` is URL-quoted with `urllib.parse.quote(ident, safe="")`.

**`sites.py`** (pure)
```python
SiteKind = Literal["airfields", "ports"]
```
Two request models, both `extra="forbid"`:
```python
class AirfieldAdd(BaseModel):
    icao: str                         # strip().upper(), ^[A-Z]{4}$ (letters only, as the layer's AirfieldCreate)
    name: str | None = None           # 1..100 chars when present
    point: tuple[float, float] | None = None   # (lon, lat), validated -180..180 / -90..90
    radius_nm: float | None = Field(None, gt=0, le=250)
class PortAdd(BaseModel):
    locode: str                       # strip().upper(), ^[A-Z]{2}[A-Z0-9]{3}$
    name, point, radius_nm            # same as above
```
`name` and `point` must be both present or both absent (`ValueError("name and point go together")`). `def to_layer_body(model) -> dict` drops `None` fields and returns `{"icao"|"locode", ["name","point","radius_nm"]}`.

```python
def merge_overview(airfields: list[dict], ports: list[dict], status: dict | None, status_error: str | None) -> dict
```
Returns:
```jsonc
{"generated_at": "…Z",               // status.generated_at, or now UTC if status is None
 "status_error": null,               // str when status could not be fetched
 "feeds": [{"name","domain","last_ok_at","last_error"}],   // [] when status is None
 "airfields": [ {...layer airfield fields, "status": {...status.airfields entry} | null} ],
 "ports":     [ {...layer port fields,     "status": {...status.ports entry}     | null} ]}
```
Join key: `icao` / `locode` (case-insensitive upper). A site missing in status gets `"status": null` (just added, next poll cycle). A status entry without a registry site is dropped. Sort each list by id.

**Routes in `app.py`** (all same-origin, API key stays in `LayerClient`; no auth change; none are cached):
| Method | Path | Behaviour |
|---|---|---|
| GET | `/api/sites/overview` | calls `list_sites("airfields")`, `list_sites("ports")` and `layer_status()` concurrently (`asyncio.gather(..., return_exceptions=True)`). If either site list fails → 502 `layer_unavailable`/`layer_rejected` as for evidence. If only status fails → 200 with `status_error="status unavailable"` and all `status: null`. Returns `merge_overview(...)`. |
| GET | `/api/sites/catalog/{kind}` | `kind` in `airfields|ports` else 404 `unknown_site_kind`. Query `q` (max 60 chars), `country` (2 letters), `limit` (1..50, default 20). Pass through to the layer; response is the layer list. |
| POST | `/api/sites/{kind}` | body validated by `AirfieldAdd` or `PortAdd` (422 on invalid via FastAPI). Forward `to_layer_body`. Success: 201 with the layer's site JSON. |
| DELETE | `/api/sites/{kind}/{ident}` | `ident` validated by the same regexes as the add models (airfields `^[A-Z]{4}$` after upper-casing, ports `^[A-Z]{2}[A-Z0-9]{3}$`; else 404 `site_not_found`). 204 on success. |
Layer error mapping for POST/DELETE (new helper `_site_error(exc)` in `app.py`): `LayerRejected` → same status code as the layer when it is 409 or 422 (clamped: any other 4xx becomes 502 `layer_rejected`), with `{"code": exc.code or "layer_rejected", "message": exc.message or "layer rejected the request"}` (a native FastAPI 422 with a list `detail` therefore arrives as code `layer_rejected` and the first validation message, never as a raw list); `LayerNotFound` → 404 with the layer's code (`airfield_not_in_catalog` etc.) or `site_not_found`; `LayerUnavailable` → 502 `layer_unavailable`. This lets the UI show "already monitored", "cap reached (25 airfields / 50 ports)" and "not in the catalog" verbatim.
No new settings. These routes are registered before the static mount.

### Alerts UI (T25a)

**Navigation.** In `index.html` add, inside `.topmeta` before the Sync button, a two-button segmented control `<nav class="views" aria-label="Views"><button id="viewFeed" class="view-tab active" aria-pressed="true">Alerts</button><button id="viewBoard" class="view-tab" aria-pressed="false">Monitoring</button></nav>`. Add `<section id="boardPane" class="board-pane" hidden aria-labelledby="boardTitle"></section>` as a sibling of `#main`. Add `<script src="/board-helpers.js" defer></script><script src="/board.js" defer></script>` before `/app.js` (all `defer`, executed in order). URL hash `#monitoring` selects the board on load; `#` or empty selects the feed. Switching hides `#main` or `#boardPane` (use the `hidden` attribute), updates `aria-pressed`, and starts/stops the board's refresh timer (timer runs only while the board is visible and `document.hidden` is false). `app.js` does not own the switch; `board.js` does, via `window.Board = { show(), hide() }` called from its own click handlers. `app.js` changes only as listed under "Rendering".

**Map.** Real basemap for the business demo: Leaflet 1.9.4 with OpenStreetMap tiles, loaded lazily from unpkg exactly as the dev console's `loadLeaflet()` does (`src/devconsole/static/js/core.js:320`), but with an equivalent loader written in `board.js` (no shared code across the two apps). `loadLeaflet()` in `board.js`: returns `window.L` if present; otherwise appends `<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">` and `<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js">`, resolves `window.L` on load, resolves `null` on error or after 5 000 ms (clears the cache so a later show retries). Duplicate guard: before appending, reuse an existing `link[href*="leaflet@1.9.4"]` / `script[src*="leaflet@1.9.4"]` instead of adding another; if the script tag already exists, attach `load`/`error` listeners to it and re-check `window.L`; a late `onload` after the 5 s timeout still sets `window.L`, and the next retry then resolves immediately. Add `crossorigin=""` to both tags; an SRI `integrity` attribute is optional (use the hashes from the Leaflet 1.9.4 docs only if the implementer can verify them, else omit). Called the first time the board is shown, not at page load. No other CDN dependency.
- With Leaflet: `L.map` into a `<div id="boardMap" role="region" aria-label="Map of monitored airfields and ports">`, tile layer `https://tile.openstreetmap.org/{z}/{x}/{y}.png`, `maxZoom: 18`, attribution `&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors` (required, always visible). After each overview load, `fitBounds` over all site circles with padding 30 px, but only on the first load, after a site is added or removed, or on a "Fit all" button press; periodic refreshes must not move the user's view.
- Per site: `L.circle([lat, lon], {radius: radius_nm * 1852, color: stateColor, weight: 2, fillColor: stateColor, fillOpacity: 0.12})` plus an `L.circleMarker([lat, lon], {radius: 7, ...})` as the click target (airfields get a `className: "marker-airfield"` with a dashed stroke, ports a solid one, so type is not colour-only). Popup (`bindPopup` with a DOM node built via `textContent`, never an HTML string): `"EKCH · Copenhagen"`, the state label, and the same status line as the side list (`formatAirfieldLine` / `formatPortLine`, plus the watchlisted line for ports). Tooltip (permanent off) shows the id: `bindTooltip` given a plain string is parsed as HTML by Leaflet, so pass a DOM node (a `<span>` with `textContent`), never a string. Custom site names reach popups and tooltips, so this is mandatory. Markers and circles are kept in a `Map` keyed `kind:id` and updated in place on refresh (`setStyle`, `setPopupContent`); removed sites are removed from the map.
- Selecting: clicking a marker opens its popup and highlights the list row (`aria-current="true"`, scroll into view); clicking a list row pans to the site (`map.flyTo` at current zoom, or `fitBounds(circle.getBounds())` when zoomed far out) and opens its popup. Escape closes popups and clears the selection.
- **Offline fallback.** If `loadLeaflet()` resolves `null` (offline room, blocked CDN), show a one-line notice "Basemap unavailable, showing a schematic" and use the canvas schematic instead (same data, same colours, same click-to-select): equirectangular projection `x = (lon - lon0) * cos(lat_mid)`, `y = lat`, bounding box of all sites plus radii with 10% padding, recomputed on resize and site-set change; lon/lat grid with a step from `gridStep`; circles of radius `radius_nm / 60` degrees at 12% alpha with a 1.5 px stroke; airfield marker a diamond (9 px), port marker a ring-ed dot (7 px); label the id to the right at 11 px; click within 12 px selects. The canvas has `role="img"` and `aria-label` "Schematic map of N airfields and M ports". A "Retry basemap" button re-runs the loader and swaps to Leaflet if it now loads. Only one of the two views exists in the DOM at a time. The pure projection helpers live in `board-helpers.js` and are unit-tested.
- State colours (map and list dots): `ok` #3f7d4e, `no_baseline` #8a8f98, `unknown` #b9bec6 with a dashed circle stroke (label "Status unavailable"), `alert` #c4452d, `down` #b58105. The list shows a text label next to every dot, so colour is not the only signal.
- Empty state: no sites → map hidden, text "No monitored sites. Search the catalog to add one."

**Layout.** Two columns (grid `minmax(0,1.4fr) minmax(320px,1fr)`), below 900 px stacked. Left: toolbar (`Refresh`, `Fit all`, "Updated hh:mm:ss UTC", feed pills), the map (Leaflet div, or the canvas fallback). Right: "Add site" panel (see below), then the site list. Header text: eyebrow `LIVE MONITORING`, `<h1 id="boardTitle">Monitoring board</h1>`.

**Site state function** (in `board-helpers.js`, pure; the tests pin it):
```js
siteState(site, kind, feeds, nowMs) -> "down" | "unknown" | "alert" | "no_baseline" | "ok"
```
- feed for airfields is the one with `domain === "air"`; for ports `domain === "maritime"`. If that feed has `last_error` set and (`last_ok_at` missing or older than 5 minutes before `nowMs`), the state is `down`. `down` means only a real feed problem.
- Else, if `site.status` is null and the overview has `status_error` (the status call failed, e.g. a layer without `/v1/status` returns 404, or 503), the state is `unknown`: grey, label "Status unavailable", list sub-text "Live status unavailable"; the board never shows `down` for this. Precedence: `down` > `unknown` > `alert` > `no_baseline` > `ok`; `unknown` only occurs when no status data exists, so it never competes with `alert`.
- Else if `site.status.events_24h > 0` → `alert`.
- Else for airfields, `site.status.baseline_status === "no_baseline"` → `no_baseline`.
- Else `ok`. (Ports never report a baseline; a port with no events is `ok`.)
- A site with `status === null` and no `status_error` (just added) is `no_baseline` with the list sub-text "Waiting for first poll".

**Side list row** (one per site, airfields first, then ports; each is a `<button>` with `data-kind` and `data-id`):
- Line 1: state dot + text label (`OK`, `No baseline`, `Alert`, `Feed down`, `Status unavailable`), id (mono), name, small `source` tag (`seed|catalog|custom`), and a remove button (`aria-label="Stop monitoring EKCH"`) shown for all sources.
- Airfield line 2: `"{aircraft_now} aircraft now · {movements_last_hour} movements last hour vs {expected_movements} expected (×{ratio})"`; when `baseline_status === "no_baseline"` replace the comparison with `"no baseline yet"`. Format `movements_last_hour` (a float per T24) and `expected` with at most 1 decimal (`22`, `22.5`), `ratio` with 2, `-` when null.
- Port line 2: `"{vessels_now} vessels · {underway} underway · {at_anchor} at anchor · {moored} moored"`.
- Port line 3 (only when `watchlisted_now.length`): red text `"Watchlisted now: NAME (risk), NAME (risk)"`, capped to 3 names then `+N more`; a missing name shows the MMSI.
- Line 4 (small, muted): `"last poll {fmtAge(last_poll_at)} · {events_24h} events in 24 h"`; when `events_24h > 0` it is a link-button "Open alerts" that switches to the feed view (`Board.hide()`) and filters the feed to that site: `board.js` calls `window.AlertsFeed.setSiteFilter(id)`. `app.js` exposes `window.AlertsFeed = { setSiteFilter(id|null) }`; `renderList()` then also keeps only alerts with `event.subject.airfield === id || event.subject.port === id` (client-side, over the alerts already loaded; it forces the "All" status filter) and shows a removable chip "Site: FIHEL ×" above the list (`textContent`, button clears with `setSiteFilter(null)`). Test via `tests/alerts_js/board-helpers.test.cjs` with a pure `alertMatchesSite(alert, id)` in `board-helpers.js`.
- Removing: `confirm()`-free inline two-step. The remove button turns into "Confirm remove" for 4 s, a second click sends `DELETE`, then the list refreshes immediately. On error show the message under the row (`role="alert"`).

**Add site panel.** A tab pair `Airfield | Port` (radio-like buttons), a search box (debounced 250 ms, min 2 chars) calling `GET /api/sites/catalog/{kind}?q=…&limit=8`, results as a listbox of buttons `"EFHK · Helsinki-Vantaa (FI)"` with an "Add" action. Click Add → `POST /api/sites/{kind}` with `{icao}` or `{locode}` only. Already-monitored catalog hits show a disabled "Monitored" state (compare with the current overview). After success: toast "Added EFHK. It shows no baseline until history builds up." (airfield) or "Added FIHEL." (port), refresh overview, select the new site. Below the search, a `<details>` "Add a custom site" with a form: id (`icao` 4 chars or `locode` 5 chars, depending on the active kind), name, lon, lat, radius_nm (optional, placeholder 40 for airfields and 12 for ports). Client validation uses `BoardHelpers.validateCustomSite(kind, fields)` which returns `{ok, body} | {ok:false, error}` with the same rules as the Python models (ranges, id regex, name and point together). Server errors (409 already monitored, 422 cap reached, 404 not in catalog) are shown inline, using the response `message`.

**Refresh.** `GET /api/sites/overview` on show, then every 15 000 ms while visible; `Refresh` button forces it. No overlapping requests (skip a tick if one is in flight). On failure keep the last good data on screen, mark the "Updated" text `stale since hh:mm:ss` in the warning colour, and show a notice `Layer unavailable: <message>`. Alerts arriving over the existing SSE stream (`/api/stream`) do not need to touch the board in v1 (the 15 s poll picks them up via `events_24h`).

**Rendering maritime alerts (`app.js`, small surgical edits to the minified lines)**
- `row()`: the `who` fallback chain becomes `s.registration || s.name || s.airfield || s.port || s.callsign || s.icao24 || s.mmsi || s.operator || ''` (vessel name first for vessels).
- `renderDetail()` meta pills: after the existing pills add `if(s.name)add(\`Vessel ${s.name}\`); if(s.mmsi)add(\`MMSI ${s.mmsi}\`); if(s.imo)add(\`IMO ${s.imo}\`); if(s.flag)add(\`Flag ${s.flag}\`); if(s.port)add(\`Port ${s.port}\`)`. The existing `Airfield` pill stays.
- `renderTrack()`: the label expression becomes `props.name||props.callsign||props.registration||props.mmsi||props.icao24||'Track'` (vessel track features carry `name`, `mmsi`, `imo`, `callsign`, `port` in properties per T23; aircraft features have no `name`, so their labels are unchanged) (strings only; `String()` as today). A vessel track is the same GeoJSON `FeatureCollection` the layer already serves, so no other change; the title text remains "Track positions (schematic; no basemap)".
- `renderEvidenceObject()`: add a branch before the raw JSON fallback: `item.kind==='watchlist_hit'` → `renderWatchlistHit(obj, host)`. The payload is specified in `specs/T23-watchlist-vessel.md` (evidence `ev2`):
  `{"mmsi", "static_imo", "match_kind", "samples", "first_seen", "last_seen", "port", "matches": [{"entity_id","name","imo","mmsi","flag","risk_class","risk_tags":[...],"match_kind","datasets":[...],"source_url","imo_conflict":bool}], "watchlist": {"dataset_version","retrieved_at","license"}, "synthetic": true}` (`watchlist` is omitted when the dataset metadata is missing; `synthetic` only on demo events). `match_kind` values: `mmsi+imo`, `imo`, `mmsi`. `risk_class` values: `sanction`, `shadow_fleet`.
  Rendering (all via `textContent`): a heading line `"Watchlist match (mmsi+imo)"` with a "SYNTHETIC DEMO" badge when `synthetic` is true; a facts list `MMSI`, `IMO (AIS static)` (`static_imo`, `-` when null), `Port`, `Seen` (`first_seen` to `last_seen`, `samples` positions); then one card per entry of `matches` (max 5, then "+N more"): `name`, `flag`, risk label (`sanction` → "Sanctioned", `shadow_fleet` → "Shadow fleet"), `risk_tags` as small tags, `datasets` joined by ", ", a link `source_url` only when it starts with `https://` (`rel="noopener noreferrer" target="_blank"`), and a warning line "IMO differs from AIS static data" when `imo_conflict` is true; finally the watchlist provenance line `watchlist.dataset_version · retrieved_at · license` when present, and a collapsed `<details>` "Raw JSON". Missing fields are skipped (a hit without `matches` still shows the facts list); if `obj` is not an object, fall back to the existing raw view. Helper `describeWatchlistHit(obj)` in `board-helpers.js` returns the plain-data structure (`{title, synthetic, facts:[[label,value]], matches:[{name, flag, riskLabel, tags, datasets, sourceUrl, imoConflict}], provenance}`) and is unit-tested; `app.js` only turns it into DOM.
- Evidence proxy: `/api/alerts/{id}/evidence/{ev_id}` already streams any media type and checks sha256; `watchlist_hit` JSON works unchanged. A test pins this (below).
- `renderList()` empty text unchanged.

### T25b

**`src/devconsole/static/js/sites.js`** (pure, exported; no DOM, no `window` access at import):
```js
export const AIRFIELD_ID = /^[A-Z]{4}$/;  export const LOCODE = /^[A-Z]{2}[A-Z0-9]{3}$/;
export function subjectLabel(subject)            // string for tables, see below
export function siteState(site, kind, feeds, nowMs)   // "down"|"unknown"|"alert"|"no_baseline"|"ok"; identical rule set to the alerts board (copy the spec above, including `unknown`/"Status unavailable")
export function mergeSites(airfields, ports, status)  // -> {airfields:[...site+status|null], ports:[...]}
export function buildSiteBody(kind, fields)           // -> {ok:true, body} | {ok:false, error}
export function statusSummary(status, nowMs)          // -> {airfields:{total, ok, noBaseline, alert, down, unknown}, ports:{...}, vessels_now, watchlisted:[{locode,name,risk}], text}
```
- `subjectLabel(s)`: join with " · " the truthy values of, in order, `s.airfield`, `s.port`, `s.name`, `s.mmsi`, `s.imo && "IMO " + s.imo`, `s.icao24`, `s.registration`, `s.callsign`; if none, `s.kind || ""`.
- `buildSiteBody(kind, {id, name, lon, lat, radius_nm})`: `kind` is `"airfields"` or `"ports"`; uppercase+trim `id`; validate by the regexes; empty `name`, `lon`, `lat` all empty → body `{icao|locode}`; any of the three present → all required, `lon` in -180..180, `lat` in -90..90, → body adds `name`, `point:[lon,lat]` (numbers); `radius_nm` empty → omitted, else number in (0, 250]. Error strings are short sentences (`"ICAO must be 4 letters"`, `"LOCODE must be 5 characters, e.g. FIHEL"`, `"name, lon and lat go together"`, `"lon must be between -180 and 180"`, ...).
- `statusSummary.text` example: `"7 airfields (5 ok, 1 no baseline, 1 alert) · 4 ports · 12 vessels in view · 1 watchlisted now"`; omit zero-count parts except the totals.

**Sites tab (`dev-sites.js`)**: `registerTab({ id: "sites", title: "Sites", group: "dev", order: 40, mount })`. Tab order and nav title replace "Airfields". No other tab linked to the `airfields` tab id (verify with grep; `navigate("#dev/airfields")` has no callers outside the deleted file). If an old bookmark `#dev/airfields` is opened, the router already falls back to the last/default tab; no alias needed.
Layout, top to bottom:
1. View head "Sites" + `Refresh` button + "auto-refresh 15 s" (use `poll(fn, 15000)`; return its stop function from `mount`).
2. Two tables, "Airfields" and "Ports", columns `state | id | name | lon | lat | radius nm | source | live | actions`. `live` column: airfield `"{aircraft_now} ac · {movements_last_hour}/{expected_movements}"`, port `"{vessels_now} vessels · {at_anchor} anch · {moored} moored"`. State cell is a dot (CSS class `site-dot ok|no_baseline|alert|down`) + text. Actions: `Events` (sets `events.filter` via `store` like the old tab, using `airfield` for airfields and `port` for ports, then navigates to `#dev/events`), `Baselines` (airfields only, `navigate("#dev/baselines", {airfield})`), `Remove` (inline two-step confirm as in the alerts board; `DELETE` via `api("layer", "/v1/airfields/EKCH", {method: "DELETE"})`, so it is recorded in Traffic).
3. "Add site" panel: kind select, catalog search (`q`, `country`, `limit` 10) calling `/v1/<kind>/catalog`, result table with `Add` buttons; below it a custom form (`id`, `name`, `lon`, `lat`, `radius_nm`) using `buildSiteBody`; the result of the last POST (status code + JSON body, including error bodies) is shown in a `renderJson` box so developers see the exact contract responses.
4. "Raw /v1/status" panel: `renderJson(statusData, {collapsed: false})` and the `generated_at` age; `feeds` shown as pills (`ok`, or `error: …`).
All requests go through `api("layer", path, opts)` from `core.js` (check its signature and option names for method and JSON body before use; it is the same helper `dev-webhooks.js` uses for POST /v1/subscriptions). Failures (401, network) render a `notice bad` with the status like the old tab did, including the "Set the layer API key in Settings." hint on 401.

**Events tab (`dev-events.js`)**
- `TYPES = ["airport_disruption", "watchlist_flight", "watchlist_vessel"]`.
- `filterToQuery` gains `domain`, `port`, `mmsi`, `imo` (comma lists, via the existing `list()` helper; `emptyArr` already nulls empty arrays). `domain` is a free-text list (`air,maritime`). Add four inputs next to `airfield` using the same `inp(...)` helper; defaults `""` in the `filter` object.
- The row subject helper (`subj`, line ~104) becomes `subjectLabel(e.subject)` imported from `./sites.js`.
- The detail key/value list adds `["name", s.name], ["mmsi", s.mmsi], ["imo", s.imo], ["flag", s.flag], ["port", s.port]` next to the existing subject fields (how undefined values are skipped is whatever the current code does; keep it).
- Evidence map: a vessel track GeoJSON is rendered by the existing Leaflet code unchanged.

**Customer view (`customer.js`)**
- `who` gets the same chain as the alerts UI: `s.registration || s.name || s.airfield || s.port || s.callsign || s.icao24 || s.mmsi || s.operator || ""`.
- New panel "Monitoring" between the alert feed and Rules, read-only. Uses `poll(fn, 15000)` on `api("layer", "/v1/status")` plus `api("layer", "/v1/airfields")` and `/v1/ports` only if the status call succeeded; shows `statusSummary(...).text`, then up to 8 site chips (`EKCH ok`, `FIHEL alert`) coloured with the dot classes, and a red line per watchlisted vessel now (`"NAME at PORT (risk)"`). If status fails: `"Monitoring status is unavailable right now."` (no codes in the customer view). A link "Open the monitoring board" points to `<alerts_url>/#monitoring` (reuse the existing `getConfig()` link logic; hide the link if config fails). Return a stop function that clears this poll in addition to the existing cleanup.
- Rules text: `Watches ${kind} ${value}` already works for the new kinds; for `vessel` targets display the value as stored (`mmsi:244630000`).

**`styles.css`**: append `.site-dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;background:#8a8f98}` and modifiers `.site-dot.ok{background:#3f7d4e}`, `.alert{background:#c4452d}`, `.down{background:#b58105}`, `.no_baseline{background:#8a8f98}`, `.unknown{background:#b9bec6;outline:1px dashed #8a8f98}` (same palette as the alerts board).

## Behaviour (order of work)

### T25a
1. `models.py`/`matching.py`: add kinds, normalizers, matching, with unit tests first.
2. `seed.py`: new rules; fix the count assertion.
3. `layer_client.py` + `layer_sync.py`: client methods, filter, reconcile. Test against `respx` as the existing layersync tests do.
4. `sites.py` + routes in `app.py`; tests with `respx` standing in for the layer (the existing `test_alerts_api.py` shows how the app is built with a `LayerClient`).
5. `board-helpers.js` with its node tests; then `board.js`, `index.html`, `styles.css`; then the `app.js` edits.
6. UI static test: add to `test_alerts_ui.py` that `/`, `/board.js`, `/board-helpers.js` return 200 and that `index.html` contains `id="boardPane"`, `id="viewBoard"` and both script tags.
7. Run `uv run pytest tests/alerts -q` and `node --test tests/alerts_js/*.cjs`. Do not run a headless check; the orchestrator does it.

### T25b
1. `sites.js` + node tests first.
2. `dev-sites.js`, `index.html` module list, delete `dev-airfields.js`, `styles.css`.
3. `dev-events.js`, `customer.js` edits.
4. proxy tests (below). Run `uv run pytest tests/devconsole -q` and `node --test tests/devconsole_js/*.mjs`.

## Data examples

Overview response from `GET /api/sites/overview` (layer returned one airfield, one port):
```json
{"generated_at": "2026-11-28T14:02:11Z", "status_error": null,
 "feeds": [{"name": "adsb.fi", "domain": "air", "last_ok_at": "2026-11-28T14:02:05Z", "last_error": null},
           {"name": "digitraffic", "domain": "maritime", "last_ok_at": "2026-11-28T14:01:40Z", "last_error": null}],
 "airfields": [{"icao": "EKCH", "name": "Copenhagen", "point": [12.656, 55.618], "h3": "871f05a8dffffff", "radius_nm": 40,
                "added_at": "2026-11-28T08:00:00Z", "source": "seed",
                "status": {"icao": "EKCH", "name": "Copenhagen", "last_poll_at": "2026-11-28T14:02:03Z", "aircraft_now": 31,
                           "movements_last_hour": 22, "expected_movements": 24.5, "ratio": 0.9, "baseline_status": "ok", "events_24h": 0}}],
 "ports": [{"locode": "FIHEL", "name": "Helsinki", "point": [24.95, 60.16], "h3": "871126…", "radius_nm": 12, "added_at": "…", "source": "seed",
            "status": {"locode": "FIHEL", "name": "Helsinki", "last_poll_at": "2026-11-28T14:01:41Z", "vessels_now": 14, "underway": 5,
                       "at_anchor": 2, "moored": 7, "watchlisted_now": [{"mmsi": "273123456", "name": "EXAMPLE TANKER", "risk": "sanction"}], "events_24h": 1}}]}
```
UI result: EKCH green "OK", line `31 aircraft now · 22 movements last hour vs 24.5 expected (×0.90)`; FIHEL red "Alert", line `14 vessels · 5 underway · 2 at anchor · 7 moored`, red `Watchlisted now: EXAMPLE TANKER (sanction)`.

Rule normalization: `{"kind": "vessel", "value": "IMO 9074729"}` is stored as `{"kind": "vessel", "value": "imo:9074729"}`; `{"kind": "port", "value": "fihel"}` as `FIHEL`.

Maritime event row text: `watchlist vessel` / `EXAMPLE TANKER · Sanctioned tanker EXAMPLE TANKER (IMO 9074729) entered Helsinki port zone`.

Custom port add: form `{id:"FIKTK", name:"Kotka", lon:26.95, lat:60.46, radius_nm:10}` → `POST /api/sites/ports` body `{"locode":"FIKTK","name":"Kotka","point":[26.95,60.46],"radius_nm":10}` → layer 201 → 201.

## Errors and edge cases
- Layer down: `/api/sites/overview` 502 `layer_unavailable`; the board keeps the last data and flags it stale. Status down only: sites render with state `down` and a notice.
- `POST /api/sites/airfields` for an existing site: layer 409 `airfield_exists` → 409 with the same code and message; the UI shows it inline and does not refresh-select.
- Cap reached (25 airfields, 50 ports): layer 422 `site_cap_reached` → 422, message shown inline.
- Catalog search with 1 character: the UI does not call; with `limit` outside 1..50 the backend returns 422 (FastAPI `Query` bounds).
- `kind` path param other than `airfields`/`ports`: 404 `unknown_site_kind` (never forwarded to the layer; no path injection). `ident` is validated by regex before it is placed in the layer URL.
- Vessel target with a 8-digit or IMO-prefixed 9-digit number: 422 from rule creation.
- Old events (no `subject.port`, `mmsi`, etc.) never match `port`/`vessel` rules; events with a null `name` render the MMSI instead.
- Missing numbers in status (`expected_movements: null`, `ratio: null`): show `-`, never `NaN`.
- All text from the layer (names, vessel names, catalog entries) is inserted with `textContent` (alerts app: `document.createElement` + `textContent`, it has no `h()` helper; dev console: `h()`'s `text` attribute), never `innerHTML` or an HTML string passed to Leaflet. This includes inline error and toast text built from a layer `message`.
- Subscription re-create changes the webhook secret; `layer_subscription.json` is rewritten atomically by the existing `SubscriptionFile.save`; no other state changes.
- `radius_nm` bounds: the layer is the authority; the client-side check (0 < r <= 250) is a convenience and the server message is shown if the layer disagrees.
- Console `Remove` of an unknown site: layer 404 shown in the result box, no crash.

## Tests

### T25a (`uv run pytest tests/alerts -q`; `node --test tests/alerts_js/*.cjs`)
`tests/alerts/test_alerts_targets.py` and additions:
- `test_normalize_vessel_id_forms`: `"244630000"`, `"MMSI 244630000"`, `"mmsi:244630000"` → `mmsi:244630000`; `"9074729"`, `"IMO 9074729"`, `"imo-9074729"` → `imo:9074729`; `"12345678"`, `"mmsi:1234567"`, `"IMO 244630000"`, `""`, `"abc"` → `None`.
- `test_target_port_normalizes_and_validates`: `fihel` → `FIHEL`; `FIH` and `FI-EL1` raise.
- `test_target_vessel_rejects_bad_ids` (pydantic `ValidationError`).
- `test_rule_matches_port_target`: vessel event with `subject.port="FIHEL"` matches port rule `FIHEL`, not `FITKU`, not an air event.
- `test_rule_matches_vessel_target_mmsi_and_imo`: event with mmsi+imo matches `mmsi:` rule and `imo:` rule; event with only `imo` does not match the `mmsi:` rule.
- `test_airfield_rule_does_not_match_vessel_event`.
- `test_rule_matches_type_filter_watchlist_vessel`: `event_types=["watchlist_vessel"]` matches the vessel event and not an `airport_disruption` event.
- `test_seed_rules_match_vessel_event`: the seeded vessel rule and FIHEL rule match `make_vessel_event`.
- Existing tests that run with `seed_demo_rules=True` (checked in review): `tests/alerts/test_alerts_ui.py` line ~89 (feeds a `watchlist_flight` and an `airport_disruption` event and asserts alerts exist), `tests/alerts/test_alerts_hooks.py` line ~23 (`_setup`, asserts `alerts == 1` for `make_event()`) and line ~66 (real-layer test, same assertion). None asserts a rule count of 3 and nothing imports `DEMO_RULES` (only `app.py` imports `seed_demo_rules`). The two new seed rules do not match `make_event()` (type `airport_disruption`/`watchlist_flight`, no `subject.port`; the vessel rule needs type `watchlist_vessel`), so these tests must pass unchanged; the implementer confirms by running them and adds one explicit assertion in `test_alerts_hooks.py::_setup`'s test that `alerts == 1` still holds with five seed rules (a comment, no logic change). Replacing `DEMO_RULES` with `SEED_RULES` needs no test edits; keep a `DEMO_RULES = tuple(body for _, body in SEED_RULES)` alias in `seed.py` for any external caller.
- Doc follow-up, not done by T25: `docs/demo/RUNBOOK.md` line ~46 shows `"rules_total":3`; with five seed rules a fresh data dir shows 5. T25 does not edit docs; this goes on the T26 documentation follow-up list for the orchestrator.
- `make_vessel_event(**overrides)` fixture: `type="watchlist_vessel"`, `domain="maritime"`, subject `{kind:"vessel", mmsi:"273123456", imo:"9074729", name:"EXAMPLE TANKER", flag:"RU", port:"FIHEL"}`, evidence `[track, watchlist_hit]`, valid ULID id, same timing shape as `make_event`.
- `test_engine_creates_alert_for_vessel_event` through `AlertEngine.handle_event` with the seeded rule; `test_webhook_accepts_vessel_event` through `/hooks/layer` with a valid signature (copy the signing pattern from `test_alerts_api.py`).

`tests/alerts/test_alerts_hooks.py` addition (real layer, existing `test_alerts_uses_real_t11_subscription_rest_and_signed_hook`; extend, do not duplicate): call `await alerts.state.layer_sync.ensure_subscription()` twice (after the existing first call); assert subscription id and secret are identical after the second call, the layer still lists exactly one subscription for the callback URL, and the listed `filter["type"]` as a set equals the three types in `SUBSCRIPTION_FILTER`. This pins that `_filter_current` terminates against the real `SubscriptionOut.filter` echo (enum list, `min_score` `0.0` or null, many null fields). If the real echo makes it re-create, fix `_filter_current` (compare `str(x)`/`.value` of types), not the test.

`tests/alerts/test_alerts_seed.py` (`seed_demo_rules(rules, tmp_path/"seeded_rules.json")`, `RuleStore` on `tmp_path`):
- `test_fresh_install_creates_five_and_records_keys`: returns 5; `rules.list()` has the 5 names; the file lists the 5 keys.
- `test_second_start_is_noop`: a second call returns 0, still 5 rules, file unchanged.
- `test_legacy_install_gets_only_new_rules`: rules file with the 3 legacy rules and no `seeded_rules.json` → returns 2 (`any-watchlist-vessel`, `helsinki-port`), 5 rules, file lists 5 keys.
- `test_legacy_install_with_deleted_legacy_rule_is_not_readded`: legacy rules minus "Any watchlist flight", no seeded file → only the 2 new rules are created.
- `test_user_deleted_seed_rule_stays_deleted`: seed, delete "Helsinki port activity", call again → 0 created, rule still absent.
- `test_corrupt_seeded_file_does_not_crash`: file contains `not json` (also try `{"seeded": 5}`): with a pre-existing rules file (initialized) → warning logged, no exception, only the 2 new rules are created, no duplicates of the legacy 3 (assert rule names are unique); with a fresh data dir (no rules file) → 5 rules.
- `test_rule_limit_stops_and_retries`: store at `MAX_RULES - 1` → one rule created, its key recorded, the other key not recorded; after a delete the next call creates it.
- `test_create_app_respects_seed_flag`: `seed_demo_rules=False` → no rules, no `seeded_rules.json`.

`tests/alerts/test_alerts_layersync.py` additions:
- `test_subscription_filter_includes_vessels`: `SUBSCRIPTION_FILTER["type"]` contains `watchlist_vessel`; the POST body sent by bootstrap carries it.
- `test_stale_filter_triggers_recreate`: stored subscription listed with `filter={"type": ["airport_disruption", "watchlist_flight"], "min_score": 0}` → one POST first, then DELETE of the old id (assert call order), new secret differs, file rewritten, `connected` true.
- `test_recreate_failure_keeps_old_subscription`: POST returns 422 → old subscription not deleted, saved file unchanged, `last_error` set, exception does not escape `run_forever`'s retry path (the existing `ensure_subscription` raising `LayerRejected` is acceptable; assert no DELETE happened).
- `test_current_filter_keeps_subscription`: listed with the full three types plus extra null fields (`"domain": null`, `"min_score": 0.0`) → no delete, no POST (existing test must keep passing: the existing `router.get("/v1/subscriptions")` mock returns items without a `filter` key; update that existing second mock in the existing test to include `filter=SUBSCRIPTION_FILTER`, and record the edit in Deviations).
- `test_missing_filter_key_is_treated_as_stale`.

`tests/alerts/test_alerts_sites.py` (app built with `respx` for the layer):
- `test_overview_merges_sites_and_status`: the Data-examples payload in, joined output out; a site without a status entry gets `status: null`; a status-only entry is dropped.
- `test_overview_status_down_still_returns_sites`: status 503 → 200, `status_error` set, every `status` null.
- `test_overview_status_404_still_returns_sites`: `/v1/status` 404 (layer without it, `LayerNotFound`) → 200 with `status_error` set and every `status` null; the sites still list.
- `test_overview_sites_down_is_502`.
- `test_catalog_passthrough_and_params`: `q=hel&limit=8` forwarded; `limit=0` → 422; `kind=ships` → 404 `unknown_site_kind`.
- `test_add_airfield_catalog_forwards_only_icao`: body `{"icao":"efhk"}` → layer receives `{"icao":"EFHK"}` with `X-API-Key`; 201 returned.
- `test_add_custom_port_forwards_point_and_radius`.
- `test_add_validation`: airfield id `EK1H` (digit) → 422 and the layer is not called; `name` without `point` → 422; lon 181 → 422; unknown field → 422; bad locode → 422; the layer is not called.
- `test_layer_native_422_list_detail`: layer returns 422 `{"detail":[{"loc":["body","icao"],"msg":"String should match pattern","type":"string_pattern_mismatch"}]}` → our 422 `detail` is `{code: "layer_rejected", message: "String should match pattern"}`; same check at `LayerClient` level (`LayerRejected.message`).
- `test_add_conflict_cap_and_not_in_catalog_codes`: layer 409/422/404 error bodies surface with the same status and `detail.code` (and message).
- `test_delete_site_204_and_not_found_and_bad_ident`: layer 204 → 204; layer 404 → 404 `airfield_not_found`/`site_not_found`; ident `../x` → 404, layer not called.
- `test_api_key_never_in_responses` (sites routes don't echo headers or the key).
- `test_evidence_proxy_serves_watchlist_hit_json`: alert holding a vessel event with a `watchlist_hit` evidence; layer returns JSON bytes whose sha256 matches → 200, `X-Sha256` set, content-type `application/json`; mismatching hash → 502 `evidence_integrity_error`.
- `test_isolation`: the existing isolation test (`test_alerts_isolation.py`) must still pass, i.e. `src/alertsapp` imports nothing from `seclayer`. `sites.py` defines its own models.

`tests/alerts_js/board-helpers.test.cjs` (`require("../../src/alertsapp/static/board-helpers.js")`):
- `siteState`: feed error older than 5 min → `down`; status null with `status_error` → `unknown` (not `down`); feed error + status null with `status_error` → `down`;  `events_24h: 2` → `alert`; airfield `no_baseline` → `no_baseline`; port with zeros → `ok`; precedence (`down` over `alert`, `alert` over `no_baseline`); just-added site (status null, no error) → `no_baseline`.
- `formatAirfieldLine` / `formatPortLine` / `formatWatchlisted` (text builders): null expected → `-`; no_baseline replaces the comparison; 5 watchlisted → 3 names + `+2 more`; missing name falls back to MMSI.
- `validateCustomSite`: valid airfield with and without name/point; `name` without point; lon 181; radius 0; radius 251; id `ek` rejected; locode lower-case accepted and upper-cased.
- `projectSites`: two sites 1 degree apart fit inside the canvas with padding; a single site does not divide by zero; `nmToPixels(60 nm)` equals the pixel height of one degree of latitude.
- `describeWatchlistHit`: full T23 payload → title `Watchlist match (mmsi+imo)`, facts, one match with riskLabel `Sanctioned` / `Shadow fleet`, `sourceUrl` null when not `https://`, `imoConflict` true; payload without `matches` and `watchlist` → facts only; `synthetic: true` → `synthetic` true; non-object → `null`.
- `loadLeaflet` fallback is DOM-bound and is not unit-tested; the orchestrator's headless check blocks unpkg once to see the schematic and the retry button.
- `gridStep(spanDegrees)` returns a step giving 4 to 8 lines for spans 0.3, 2, 9, 40.

### T25b (`uv run pytest tests/devconsole -q`; `node --test tests/devconsole_js/*.mjs`)
`tests/devconsole_js/sites.test.mjs`:
- `subjectLabel`: air subject → `EKCH`; vessel subject → `FIHEL · EXAMPLE TANKER · 273123456 · IMO 9074729`; empty subject → kind or `""`.
- `siteState`: same cases as the alerts helper (so the two stay in sync), including `unknown` for status null with a status error, and `down` precedence over `unknown`.
- `mergeSites`: join, null status, sorting.
- `buildSiteBody`: `("airfields", {id:"efhk"})` → `{icao:"EFHK"}`; custom with radius; `name` without lon → error; lat 91 → error; `("ports", {id:"FIKTK", name:"Kotka", lon:"26.95", lat:"60.46", radius_nm:"10"})` → numbers, not strings; bad ids.
- `statusSummary`: counts and the `text` string for the example in this spec; empty status → zeros and `"0 airfields · 0 ports"`.
- `dev-events.js` is not imported in node (it imports DOM-only code); only `filterToQuery` changes there. If it can be imported in node without errors (check how `core.js` guards `HAS_DOC`), add one test that `filterToQuery({... port:"FIHEL, FITKU", mmsi:"", domain:"maritime"})` yields `port:["FIHEL","FITKU"]`, `mmsi:null`, `domain:["maritime"]`; otherwise skip and record it in Deviations.
`tests/devconsole/test_proxy.py` additions (follow the existing parametrized style):
- `test_site_routes_allowed_and_forwarded` (only add what `test_proxy.py:221-231` does not already cover: status, catalog query, DELETE 204 with an empty body, POST body forwarding with key injection): `GET /proxy/layer/v1/ports/catalog?q=hel`, `POST /proxy/layer/v1/ports` (JSON body forwarded, key injected), `DELETE /proxy/layer/v1/airfields/EKCH` (204 passes through with no body), `GET /proxy/layer/v1/status` all reach the fake layer with the right method, path and query, and each is recorded in traffic.
- `test_site_ids_with_traversal_rejected`: `/proxy/layer/v1/ports/..%2f..%2fmetrics` and `/proxy/layer/v1/ports/%2e%2e` are rejected (existing allowlist logic; the test pins it).

## Out of scope
- CDN dependencies other than Leaflet 1.9.4 and OSM tiles; self-hosting tiles; clustering; drawing zones other than circles; editing a site's radius (remove and re-add instead).
- A `port_disruption` or `ais_gap` event view, port baselines.
- Pushing site changes over SSE; the board polls every 15 s.
- Changing the layer, its REST contract, or MCP/A2A. If the layer's real `PortCatalogOut`, `/v1/status` or `watchlist_hit` shapes differ from §4.5 or from this spec, the implementer follows the layer's real shape and records the difference in Deviations.
- Slack message formatting for vessel alerts (the generic summary is used).
- Authentication for the new alerts routes. Limit, accepted for the demo: `/api/sites` add/remove is unauthenticated, exactly like the existing rule edits (`/api/rules`); the alerts app is a trusted-network demo service. State this in the pitch limits if asked.
- Headless-browser verification (orchestrator, after both parts land).

## Review
CHANGES

Blocking or likely-bug issues:
1. Status failure paints the whole board red. `siteState` returns `down` when `site.status` is null and `status_error` is set, and `/v1/status` is not implemented yet (T24 in review, so it 404s and `LayerClient` raises `LayerNotFound`). Every site would show "Feed down" in the demo. Fix: add a fifth state `unknown` (grey, label "Status unavailable", precedence below `down`) for "no status because the status call failed"; keep `down` only for a feed with `last_error` and a stale `last_ok_at`. Apply the same in `sites.js` (T25b) and pin it in both JS tests. The overview route should also treat `LayerNotFound` from `layer_status()` as `status_error`, which `return_exceptions=True` already does, so state that explicitly in a test (`test_overview_status_404_still_returns_sites`).
2. Airfield id rule contradicts the layer. `src/seclayer/api/schemas.py` has `AirfieldCreate.icao` as `^[A-Za-z]{4}$` (letters only, `PortCreate.locode` as `^[A-Za-z]{2}[A-Za-z0-9]{3}$`), but `AirfieldAdd`, the DELETE ident regex, the board's `validateCustomSite` and the console's `AIRFIELD_ID` say "4 alnum" / `[A-Z0-9]{4}`. Digit ids pass client checks and then get a native FastAPI 422 whose `detail` is a LIST, not `{code, message}`. Fix: use `^[A-Z]{4}$` for site ids in both parts (the airfield rule target keeps its alnum check), and in `_site_error` / `LayerClient._error` handle a list `detail` (use the first item's `msg` as `message`, `code=None`), with a test where the layer returns `{"detail":[{"msg":"String should match pattern"}]}`.
3. Seed migration can duplicate rules. A corrupt or unreadable `seeded_rules.json` is treated as an empty set, so an existing install (rules file present) gets all five rules again, including duplicates of the three legacy ones. Fix in step 1: on corrupt/wrong-shape file use `set(LEGACY_SEEDED)` when `rules.initialized` was true, else `set()`. Make `test_corrupt_seeded_file_does_not_crash` assert both cases (initialized: only 2 new rules; fresh: 5).
4. No test proves the stale-filter check terminates against the real layer. `_filter_current` depends on how the real `SubscriptionOut.filter` (an `EventFilter` dump: enum `type` list, `min_score` possibly `0.0`/null, many null fields) is echoed. Add to the existing real-layer test `tests/alerts/test_alerts_hooks.py::test_alerts_uses_real_t11_subscription_rest_and_signed_hook`: call `ensure_subscription()` twice and assert the subscription id and secret are unchanged the second time (no re-create loop), and that the listed filter's `type` set equals the three types. Also correct the description of the gap: the old subscription is deleted first, and the new secret is only usable after `SubscriptionFile.save`, so a delivery for the NEW subscription in that window gets 401 (old-secret deliveries cannot happen after the delete). Backfill covers it either way.

Required additions (brief asked for these to be named):
5. Name the existing tests that seed rules: `tests/alerts/test_alerts_ui.py` line 89 (`seed_demo_rules=True`, feeds a watchlist_flight and airport_disruption event), `tests/alerts/test_alerts_hooks.py` lines 23 (`_setup`, asserts `alerts == 1` for `make_event()`) and 66 (real-layer test, same assertion). None asserts a rule count of 3 and none imports `DEMO_RULES` (only `app.py` imports `seed_demo_rules`), and the two new seed rules do not match `make_event()` (no port, other type), so they should pass unchanged; say so, and add an explicit check that the `alerts == 1` assertions still hold. `docs/demo/RUNBOOK.md` line 46 shows `"rules_total":3`; update it to 5 (docs only, allowed to the orchestrator).
6. `models.py` imports `matching` lazily inside the validator (it already does so for `aircraft`, because `matching` imports `models`); state that the `vessel` branch must do the same, otherwise a circular import.

Nits:
- `bindTooltip(id)` with a string is parsed as HTML by Leaflet. Say "pass a DOM node or use `textContent`" for tooltips too; registry ids are regex-safe but custom names reach the popup. Inline error and toast text built from layer `message` must use `textContent` (the alerts `app.js` has no `h()` helper, it uses `document.createElement`; fix the wording "`h()`'s text" for the alerts side).
- `watchlist_hit` / vessel track shapes verified against `src/seclayer/detectors/watchlist_vessel.py` (properties `mmsi, imo, name, callsign, port`; evidence keys `mmsi, static_imo, match_kind, samples, first_seen, last_seen, port, matches[], watchlist{dataset_version,...}, synthetic`) and `/v1/status` against T24 (`WatchedVesselOut {mmsi,name,risk}`, airfield `movements_last_hour` is a float): consistent. Format `movements_last_hour` with at most 1 decimal rather than as an int.
- `layer_sync` deletes the old subscription before creating the new one. If the layer rejects the new filter (older layer without `watchlist_vessel`), air alerts stop until the layer is upgraded. Acceptable here (T18 is in), but log the failure clearly or create first and delete after.
- `loadLeaflet` after a 5 s timeout can still receive a late `onload`; guard against appending duplicate script tags on retry (check `document.querySelector('script[src*="leaflet"]')`). Consider an SRI `integrity` attribute for the unpkg files.
- "Show alerts" link-button only switches views; either drop it or call it "Open alerts".
- T25b `test_site_routes_allowed_and_forwarded` overlaps existing cases at `tests/devconsole/test_proxy.py:221-231`; fine, but only add what is new (status, catalog query, DELETE 204 body empty).
- File lists are disjoint, `src/seclayer` is untouched, and the unauthenticated `/api/sites` routes match the stated orchestrator acceptance.

### Round 2
APPROVE
All six round-1 issues are addressed (unknown state in board and console, `^[A-Z]{4}$` plus list-detail errors, `LEGACY_SEEDED` fallback for a corrupt file, ensure-twice real-layer test, named seed tests, lazy import). Nits for the implementer: (a) with create-then-delete, the "delete other same-callback subscriptions" loop must exclude the newly created id, and between `save` and the old delete, old-subscription deliveries signed with the old secret get 401 (retry/backfill covers it); (b) `AlertsFeed.setSiteFilter` adds an `app.js` hook beyond the earlier "Rendering" list, keep it a surgical edit and add the `alertMatchesSite` unit test as specified.

## Deviations
- T25b: `filterToQuery` keeps returning `[]` (not `null`) for empty list fields; the existing `emptyArr()` in `mountEvents` nulls them before the request, and `dev-events.js` imports in node fine, so the test asserts `mmsi: []`.
- T25b: `siteState` reads a `status_error` flag on the site object (set by `mergeSites` when the whole status call failed) instead of a separate overview argument, since the console has no overview endpoint.
- T25b: `statusSummary` text appends a breakdown only for airfields, and for ports only when some are not ok; a port with `ok` state shows just "N ports".
- T25b: no headless browser check: Playwright 1.65 has no browser installed here and no system Chrome. Replaced by a node import of `dev-sites.js`, `customer.js`, `dev-events.js` (no errors) plus HTTP 200 for the module files against a real layer + console.
