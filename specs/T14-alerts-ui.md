# T14 Alerts app UI
Status: approved
Brief: Add a native, responsive same-origin interface to the existing FastAPI alerts service for reviewing alerts, inspecting evidence and tracks, and managing alert rules. Slack remains the existing optional backend channel; this task adds no external send behavior.

## Goal
- Provide an analyst-ready alert feed and rules CRUD UI served by the existing `alertsapp` service at `/`; the static mount in `src/alertsapp/app.py` already mounts `src/alertsapp/static/` when present.
- Make event evidence useful and honest: render track GeoJSON on a compact accessible map, and explain that `coverage` evidence describes sampling/baseline coverage rather than aircraft positions. Preserve same-origin API key isolation (the browser never receives the layer key).
- Demonstrate the synthetic XX-SYN01 alert and EKCH disruption rule/feed path using existing demo seed rules and persisted demo data.

## Files
- create: `src/alertsapp/static/index.html`
- create: `src/alertsapp/static/styles.css`
- create: `src/alertsapp/static/app.js`
- create: `tests/alerts/test_alerts_ui.py` (static mount and UI/API integration smoke checks)
- modify: `pyproject.toml` only if needed to ensure static package data is included in the built wheel; keep package list and dependencies otherwise unchanged. Verify wheel inclusion and document exact configuration.

## Interfaces
Use only existing same-origin endpoints; no backend API/Contract change.

```text
GET    /api/status
GET    /api/rules
POST   /api/rules                     body: RuleCreate
PUT    /api/rules/{rule_id}            body: RuleCreate (full replacement)
DELETE /api/rules/{rule_id}
GET    /api/alerts?status={new|ack}&limit=50&cursor={id}
GET    /api/alerts/{alert_id}
POST   /api/alerts/{alert_id}/ack
GET    /api/alerts/{alert_id}/evidence/{ev_id}
GET    /api/stream                     text/event-stream, event: alert, data: Alert JSON
POST   /api/sync                       manual backfill; existing backend operation
```

`RuleCreate` fields: `name`, `target` (`null` or `{kind: airfield|aircraft|operator|area, value}`), `event_types` (strings; empty means any), `min_score`, `min_confidence`, `channels` (`feed`, optional `slack`), `enabled`. Rule update is full replacement. `AlertsPage` is `{items, next_cursor, new_total}`; each Alert includes immutable event snapshot, `status: new|ack`, and rule name snapshot. Status exposes layer connection, last webhook/backfill times, short last error, rule/new-alert totals, and `slack_configured`. Evidence response bytes may be GeoJSON, JSON, or PNG and includes `X-Sha256`.

## Behaviour
1. Serve all UI assets from the existing `/` static mount. Use plain browser JavaScript and CSS, no new runtime dependency, build step, external fonts, tile service, or third-party CDN. Keep all calls relative/same-origin. Wheel installation must include the three assets so the feature works outside a source checkout.
2. Build a two-pane operations view: persistent compact header with product name and connection state; primary alert feed with new count, New/All filter, pagination, and event summaries; selected-alert detail with UTC time, type, airfield/aircraft identifiers where present, score and confidence shown separately, summary, evidence list, and acknowledge action. At narrow widths, stack panes and retain a clear way to return to the feed.
3. Load status, rules, and first alert page on startup. Fetch alert pages from newest to oldest via `next_cursor`; do not synthesize cursors or assume arrival order equals event time. “New” maps to `status=new`, “All” requests no status filter. On selection, fetch `/api/alerts/{id}` and show details. Acknowledge by POST; update local status only from returned Alert and refresh `new_total` from a fresh list/status response. Keep page size at 50.
4. Establish `EventSource('/api/stream')` and listen for named `alert` events. Parse JSON defensively; merge/upsert by exact `alert.id` (never duplicate rows), update new count and status, and show newest alerts promptly. EventSource handles reconnect and `Last-Event-ID`; after opening/reopening the stream, after parse/connection errors, and periodically while the page is visible (30 s), reconcile the current alert page and count through REST. REST is authoritative for current state. Do not mark an SSE alert acknowledged or overwrite an acknowledged REST row with its original `new` event payload. Provide a reconnecting/connection status indicator; do not loop aggressively on failures.
5. Evidence list labels kind/source and provides a view action. Fetch evidence only when requested. For PNG, display the returned blob in an image with a revokeable object URL. For JSON/GeoJSON, parse as JSON; never insert event/evidence strings as HTML. Render text using `textContent` / DOM text nodes. Malformed/unsupported content shows a short safe error and leaves the rest of the alert usable. Evidence failure (including 404, 502, integrity error) is shown inline without exposing server internals.
6. Track map: render valid `track` evidence when it is a GeoJSON FeatureCollection of Point/LineString features with finite WGS84 coordinates. Use a self-contained HTML canvas, fitting bounds to valid features and drawing polylines/points with a legend keyed by callsign/registration/icao24. This is a local plot of evidence coordinates, not a geographic basemap; label it “Track positions (schematic; no basemap)” and provide a textual list/summary so the evidence is not canvas-only. No network basemap or remote geocoding. If track data is unavailable, malformed, or has no plottable coordinates, show an explicit empty state. The canvas must be accompanied by equivalent DOM text and a keyboard-accessible track selector.
7. For `coverage` evidence, show a distinct “Coverage and baseline evidence” panel, never draw its geometry/coordinates as flight paths. Parse known `airport_disruption_coverage@1` fields (`airfield`, window, hours, `covered_frac`, `complete`, sample counts, baseline sources, limits) and show a compact coverage-by-hour graphic/table with covered fraction and complete/partial state. Include limits/caveats as text. If a coverage document lacks that schema, show formatted JSON as escaped/preformatted text plus “Coverage evidence; not a flight track.”
8. Provide a Rules view/panel with existing rules, enabled state, target, event types, thresholds, and channels. Create/edit form supports every `RuleCreate` field, target kind/value, zero-or-more event type entries, 0..1 score/confidence thresholds, enabled, and feed/Slack selection. Feed is always included by backend. UI labels Slack as “Slack (configured)” or “Slack (not configured)” from `slack_configured`; allowing a rule to select Slack does not imply it is configured. No test send, webhook URL input, credential display, or direct Slack requests. Explain that rule changes affect future matching only; existing alert snapshots remain unchanged. Confirm destructive rule deletion with a native accessible confirmation dialog; display API validation errors inline.
9. Display backend status without secrets: connected/disconnected state, last webhook/backfill time when available, and a concise last-error indication. A “Sync now” action POSTs `/api/sync`, reports fetched/processed/new count or a human-readable failure, then reconciles feed and status. No UI action creates external subscriptions or sends notifications directly.
10. Visual direction: professional aviation operations console, restrained navy/charcoal and warm amber for new/severity cues, neutral surfaces, crisp typography via system fonts, compact high-information rows, clear focus states. Minimize labels while retaining meaning. Avoid alarm-red as a generic accent; severity and confidence must remain visually distinct. All controls have associated labels, keyboard operation, visible focus, semantic headings, and status announcements; meet WCAG AA contrast for text and controls. Respect reduced motion. The map has an equivalent textual description.

## Data examples
1. A normal alert row uses the immutable snapshot and safely renders a summary like `14 aircraft holding at EKCH, 11.7x the 90-day norm`, with separate score `0.87` and confidence `0.60`; time is formatted in browser locale with UTC clearly identified.
2. Synthetic demo aircraft event has `subject.registration="XX-SYN01"`, `type="watchlist_flight"`, track evidence of GeoJSON FeatureCollection, and an image/hit evidence item. It renders the track map only when valid track evidence is fetched.
3. EKCH airport disruption includes `coverage` JSON with schema `airport_disruption_coverage@1`, hours and limits. It renders coverage rows/bars and caveats; it does not plot the coverage JSON as a flight track.

## Errors and edge cases
- Empty rules, empty feed, and no evidence each have informative empty states; seed rules appear only when backend one-time seeding is enabled and the rules file is new.
- 401/422/404/409/500 API responses produce useful inline messages; do not display raw stack traces, headers, or secret values. Handle invalid JSON and network disconnects without taking down the whole UI.
- A deleted rule does not erase historic alerts; historic rows continue to use `rule_name` snapshot.
- Repeated/replayed SSE IDs are idempotently merged. REST reconciliation repairs missed notifications, queue overflow, browser sleep, and reconnect gaps.
- Coordinates can be absent, out of range, non-finite, or unsupported geometry; reject them from map bounds and explain when no valid track is available. Never interpret `location.point` as a track.
- Images and evidence are untrusted bytes: use blob URLs for images, `nosniff` response is already set by API, do not execute embedded content or inject HTML. Revoke object URLs when replaced/closed.
- No API key, subscription secret, or Slack URL is present in UI state or browser requests.

## Tests
- `test_ui_root_serves_static_entrypoint`: with `create_app(start_sync=False)` and TestClient, `GET /` serves HTML and asset references resolve to 200.
- `test_ui_assets_are_in_built_wheel`: build the wheel in a temporary output directory and assert all three `alertsapp/static/*` files are present. Do not modify `uv.lock`.
- `test_ui_contract_smoke`: served JS references only existing same-origin `/api/*` endpoints; stream handler listens to named `alert`; accessible semantic entrypoint and labels exist. Keep checks structural, not brittle full markup snapshots.
- `test_ui_demo_fixture_exercises_evidence_views`: deterministic backend-only fixture creates the seeded EKCH and XX-SYN01 rules, then feeds immutable representative events through `app.state.engine.handle_event` (never through browser-side mock data). The synthetic event is explicitly marked in its summary/provenance as synthetic and carries a valid small GeoJSON track plus JSON hit evidence. The EKCH fixture carries representative `airport_disruption_coverage@1` JSON with multiple hours, coverage fractions, partial state, and limits. Mock only the layer evidence HTTP response for the two fixture IDs; assert normal UI/API routes expose the alerts and evidence proxy still verifies the declared SHA-256. Assert track input reaches the track renderer and coverage data reaches the coverage renderer without invoking track rendering. This test fixture is deterministic and requires no downloaded archive, network service, or fabricated browser payload.
- Preferred local, real-data demo preparation (scratch copies only; do not change the existing checkout data): copy `/tmp/cassini-ekch-backtest` to a fresh scratch data directory, then run `python -m seclayer.detectors.airport_disruption backtest --events ekch-2025-09-22 --data-dir <scratch-copy>`. Start the layer and alerts services against that scratch layer, with `ALERTS_SEED_DEMO_RULES=true` and the normal layer URL/API key/public callback configuration. The backtest writes real EKCH event and coverage evidence to the scratch layer; first-run alerts backfill defaults to “now” and will not import this historical event, so explicitly deliver it through the layer's real signed webhook dispatcher to the running alerts callback (or POST a correctly HMAC-signed webhook using the active subscription's stored secret in a local helper; never expose that secret in the browser). To add the synthetic aircraft event and its evidence, run `python -m seclayer.detectors.watchlist_flight replay --data-dir <scratch-copy>` and deliver its emitted event through the same signed dispatcher. Verify both appear via `/api/alerts` before browser acceptance. Do not overwrite or copy back to the repository's original data.
- If `/tmp/cassini-ekch-backtest` or required archive files are unavailable, run the deterministic backend-only fixture above for UI integration verification. Manual browser acceptance in this fallback is limited to rules CRUD, feed rendering/acknowledgment, stream/reconciliation, and the fixture-backed evidence views using the same app and API; all visible test events/evidence must be explicitly marked synthetic. Capture screenshots of the populated desktop and narrow layout, with demo/synthetic provenance visible, and include the setup used in the task report.

## Out of scope
- Backend API/schema, webhook, persistence, matching, auth, or contract changes.
- A standalone UI service, separate publishing/hosting, cross-origin deployment, or frontend framework/build pipeline.
- Direct layer access from the browser, basemap/tile service, GIS framework, or live aircraft tracking beyond immutable event evidence.
- Slack configuration or send behavior changes; backend's existing best-effort notifier remains the only sender.
- New alert channels, user accounts, permissions, or authentication.

## Review
APPROVE

## Deviations
None.
