# T27 Demo polish for live monitoring
Status: done
Brief: Fix nine demo defects found in a headless end-to-end run: board layout, port state, duplicate alert rows, evidence loading text, vessel flag chip, branding (alerts app, T27a); SIGINT hang, ignored `--port`, capped customer chips (dev console, T27b).

## Goal
Make the live monitoring demo (alerts app board + feed, dev console) look and behave correctly. UI and process polish only. No change to `src/seclayer`, no Contract change (CLAUDE.md §4), no change to the alerts REST/SSE API shapes. T27a and T27b touch disjoint files and run in parallel.

## Files

### T27a (alerts app)
- modify: `src/alertsapp/static/index.html` (branding, title)
- modify: `src/alertsapp/static/styles.css` (sticky map, scrollable site list, compact cards, group line)
- modify: `src/alertsapp/static/board.js` (board layout wrapper classes, compact site card with Remove inline)
- modify: `src/alertsapp/static/board-helpers.js` (`siteState` precedence, new `groupAlertsByEvent`)
- modify: `src/alertsapp/static/app.js` (grouped feed, group ack, evidence loading text, flag chip)
- modify: `tests/alerts_js/board-helpers.test.cjs`
- modify: `tests/alerts/test_alerts_ui.py` (static markup assertions)
- No change to `engine.py`, `storage.py`, `models.py`, `app.py`.

### T27b (dev console)
- modify: `src/devconsole/__main__.py` (argparse, graceful shutdown)
- modify: `src/devconsole/app.py` (end SSE generators on shutdown)
- modify: `src/devconsole/static/js/customer.js` (all site chips, grouped)
- modify: `src/devconsole/static/css/*.css` only if a `.chips` wrap rule is missing (check first; it must be `flex-wrap:wrap`)
- create: `tests/devconsole/test_main_cli.py`
- modify: `tests/devconsole/test_traffic.py` (shutdown test) and, if the customer chip logic is extracted to a pure function, `tests/devconsole_js/sites.test.mjs`

## Interfaces

### T27a: `board-helpers.js`
```js
// Port/airfield state precedence, first match wins:
// 1. feed down (last_error and last_ok_at stale/absent)      -> 'down'
// 2. no status object                                         -> statusError ? 'unknown' : 'no_baseline'
// 3. events_24h > 0                                           -> 'alert'
// 4. kind is port AND watchlisted_now is a non-empty array    -> 'alert'   (NEW)
// 5. airfield with baseline_status === 'no_baseline'          -> 'no_baseline'
// 6. otherwise                                                -> 'ok'
function siteState(site, kind, feeds, nowMs, statusError) // unchanged signature

// Group alerts that share an event id. Pure, no DOM.
// input: Alert[] (API shape), output rows sorted newest first by event time.
function groupAlertsByEvent(alerts) -> Array<{
  event_id: string,
  alerts: Alert[],          // all alerts of the event, oldest alert id first
  primary: Alert,           // alerts[0]; its event snapshot is rendered
  status: 'new' | 'ack',    // 'new' if ANY alert in the group is new
  rule_names: string[],     // unique, in alert order
  new_ids: string[],        // ids of alerts with status 'new'
  sort_key: number          // Date.parse(event.time.detected_at || primary.created_at)
}>
```
Export `groupAlertsByEvent` in the `api` object. Alerts without `event_id` (defensive) form their own group keyed by alert id.

## Behaviour

### T27a

**1. Board layout** (`styles.css`, `board.js`)
1. The board grid is two columns: map column left, site list right. Both columns get explicit classes (`.board-map-col`, `.board-list-col`); add them in `board.js` where the grid children are created (keep the existing `.board-grid`, `.board-map`, `.board-canvas` classes so tests and Leaflet init still work).
2. `.board-map-col { position: sticky; top: 74px; align-self: start; }` (topbar is 62 px, plus a 12 px gap). The map element inside gets `height: calc(100vh - 74px - 24px); min-height: 360px;` (replaces the fixed 460 px for `.board-map` and 420 px for `.board-canvas`). Call `map.invalidateSize()` after render if the board already does so for resizes; no new Leaflet logic otherwise.
3. `.board-list-col { max-height: calc(100vh - 74px - 12px); overflow-y: auto; padding-right: 4px; }`. The add-site panel stays at the top of this column (it scrolls with the list).
4. Narrow screens (`max-width: 900px`, existing breakpoint): the map is not sticky (`position: static`), map height 300 px, list column has no max-height.
5. Compact site card: line 1 holds dot, state label, id, name, source badge and the Remove link-button on the same flex row (Remove pushed right with `margin-left:auto`). Then one line for counts (existing `formatAirfieldLine` / `formatPortLine` output), and the watchlisted line only when non-empty. Remove the separate `.site-tools` row for the Remove button (keep other tools in it only if any exist; if the row becomes empty, do not render it). Target: 2 to 3 text lines per card, card padding 6 px 8 px, margin-bottom 6 px.

**2. Port state precedence** (`board-helpers.js`)
Implement the precedence table in Interfaces. Rule 4 applies only when `kind` is `'ports'` or `'port'` and `site.status.watchlisted_now` is an array with length > 0. Feed-down still wins over alert (existing tests keep passing). The state label and dot colour come from the existing state map; no new state.

**3. Duplicate alert rows: client-side grouping, API unchanged**
Chosen approach: group by `event_id` in the feed UI. The server keeps one `Alert` per (rule, event), so `AlertStore`, the engine, SSE and `/api/alerts*` are untouched and all existing tests stay valid.
1. `app.js` `renderList()`: after the existing filter (status filter and site filter), call `BoardHelpers.groupAlertsByEvent(filteredAlerts)` and render one row per group. Filter semantics: with filter `new`, a group is shown when `status === 'new'`; with `all`, every group.
2. Row content as today, from `group.primary.event`. Additions: the status badge uses `group.status`; below the summary add a line `.row-rules` (small, muted): `Matched: <rule A>, <rule B>` when `rule_names.length > 1`; with one rule show `Rule: <name>`. Row `data-id` is `primary.id`; `selected` is true if `state.selected` is any alert id in the group.
3. Detail pane (`selectAlert`/`renderDetail`) works on the primary alert as today; the header time line shows `rule_names.join(' · ')` instead of one rule name. `selectAlert` fetches the primary alert by id (unchanged call).
4. Acknowledge: the button handler posts `/api/alerts/<id>/ack` for every id in `group.new_ids` (parallel, `Promise.all`), puts each returned alert with `putAlert`, then reconciles, as today. If some calls fail: toast `Could not acknowledge N of M alerts`, re-enable the button, and re-render (partially acked groups still show as new).
5. SSE: a streamed alert is stored by `putAlert` as today; the re-render regroups, so a second rule matching the same event joins the existing row. If `state.selected` is in the group, `selectAlert(group.primary.id)` re-renders the detail only when the selected id equals the streamed alert id (keep current behaviour; do not loop).
6. Badge count (`#newBadge`): if `state.cursor` is null (everything loaded) show the number of groups with `status === 'new'`; otherwise show server `new_total` (alert count). Do not add server fields.
7. Site filter: `alertMatchesSite` is evaluated per alert before grouping (all alerts of an event share the same event snapshot, so behaviour is identical).

**4. Evidence "Loading evidence…"** (`app.js` `viewEvidence`)
The placeholder text is the `textContent` of `content`; `renderEvidenceObject` and the track/coverage/watchlist renderers use `host.append(...)`, which keeps the text node. Fix: clear the placeholder before rendering. Concretely, in `viewEvidence`, after the response has been parsed and before any `renderEvidenceObject(item, obj, content)` call, run `content.replaceChildren()`. The PNG branch already uses `replaceChildren(img)`; the error branch sets `textContent` (fine). Pressing View again replaces the old `.evidence-content` (already done).

**5. Vessel flag chip** (`app.js` `renderDetail`)
The `Flag <flag>` pill already exists in the meta row but is added after IMO and before Port, and can be missed. Make it explicit: render the flag pill immediately after the MMSI and IMO pills (order: Vessel, MMSI, IMO, Flag, Port) with class `pill flag-pill` and text `Flag <s.flag>` (the layer sends the ISO alpha-2 code or a country name; show as given, uppercase when 2 letters). Add `.flag-pill{border-color:#c9d6e0;background:#f3f7fb;font-weight:650}` to `styles.css`. If `s.flag` is absent, no chip. Verify against the actual subject: the `LayerSubject` model already carries `flag`; if the layer event puts it elsewhere (e.g. only in the watchlist-hit evidence), also fall back to `describeWatchlistHit` data is NOT required: keep the subject field only.

**6. Branding**
`index.html`: `<title>SECLAYER · Air &amp; Maritime alerts</title>`; the brand link `aria-label="SECLAYER alerts home"`; brand text `SECLAYER <small>AIR &amp; MARITIME ALERTS</small>`; the `.mark` letter becomes `S`. Eyebrow `LIVE MONITOR` stays. No other copy changes. (`tests/alerts/test_alerts_ui.py` may assert on the old strings; update those assertions.)

### T27b

**7. SIGINT hang** (`__main__.py`, `app.py`)
1. `uvicorn.run(app, host=..., port=..., timeout_graceful_shutdown=3)`.
2. In `app.py` add `app.state.shutdown = asyncio.Event()`-like flag created lazily inside `lifespan` (create the `asyncio.Event` in `lifespan` startup, store on `app.state.shutdown`); in `lifespan` after `yield` call `shutdown.set()` first, then close the clients. In `traffic_stream.gen()`, wait on `asyncio.wait({q.get task, shutdown.wait() task}, timeout=KEEPALIVE_S, return_when=FIRST_COMPLETED)` instead of `wait_for(q.get())`; on shutdown set, `return` (ends the stream cleanly, runs the `finally`). Cancel the pending tasks in all branches. Do not touch `proxy.py` (proxied upstream streams are cut by the 3 s timeout). Keep the keepalive and event framing byte-identical.
3. Note: uvicorn runs lifespan shutdown only after connections close, so the `timeout_graceful_shutdown` is the real fix; the event is an extra for in-process test servers and for `Server.should_exit`. Do not claim more in the code comments.

**8. `--host` / `--port`** (`__main__.py`)
```python
def parse_args(argv: list[str] | None = None) -> argparse.Namespace   # --host str, --port int, both default None
def build_settings(args) -> Settings   # Settings() then model_copy(update=...) for non-None overrides
def main(argv: list[str] | None = None) -> None
```
1. `--port` must be an int in 1..65535 (argparse `type=` validator raising `argparse.ArgumentTypeError`); `--host` any non-empty string.
2. Overrides are applied to the settings object before `log_startup`, so the non-loopback warning (`warn_if_exposed`) uses the effective host. Note `public_url` is NOT rewritten (env-only); log a one-line hint when `--port` differs from the port in `public_url`: `public_url=%s does not match --port; set CONSOLE_PUBLIC_URL if webhooks must reach this console`.
3. `uvicorn.run` receives the effective host and port.
4. `main()` with no args behaves exactly as today.

**9. Customer monitoring chips** (`static/js/customer.js`, ~line 73)
1. Remove `.slice(0, 8)`.
2. Build three groups from `m.airfields` and `m.ports`: render in this order, alert sites first inside each group (state `alert`, then `down`, then `unknown`, then others, then by id): a labelled row per kind: `Airfields (n)` and `Ports (n)`; each row is a `div.chips` wrapping its chips (`monChips` becomes a `div.stack` containing two labelled `div.chips`; an empty group is omitted). Label element: `h("div", { class: "muted small", text: "Ports (12)" })`.
3. Chip markup unchanged (`site-dot <state>` + `ID state-label`). Extract the ordering to an exported pure function `orderSites(items)` (in the same module or `core.js` if that is where `siteState` helpers live; follow the existing import pattern) so it can be unit-tested with `node --test`.
4. `.chips` must wrap (`display:flex;flex-wrap:wrap;gap:6px`); add the rule only if missing.

## Data examples
- Grouping: alerts `alr_A` (rule "Watchlist vessel at any monitored port", event `evt_1`) and `alr_B` (rule "Helsinki port activity", event `evt_1`), both `new` → one row, `status: 'new'`, `rule_names: [both]`, `new_ids: [alr_A, alr_B]`; Acknowledge → two POSTs → row leaves the `New` filter.
- Port state: `siteState({status:{events_24h:0, watchlisted_now:[{mmsi:'273000000'}]}}, 'ports', okFeeds, NOW)` → `'alert'`; with `watchlisted_now: []` → `'ok'`; same site with the port feed down → `'down'`.
- CLI: `python -m devconsole --port 8301 --host 127.0.0.1` → uvicorn bound to 8301.

## Errors and edge cases
- Grouping: alert without `event_id`, empty input, same rule twice (cannot happen server-side; dedupe `rule_names`), mixed new/ack within a group (status `new`, `new_ids` only the new ones; Acknowledge acks only those).
- Group ack partial failure (see 3.4). A rule deleted after matching: `rule_name` snapshot is still present.
- `watchlisted_now` missing, `null` or not an array: treated as empty.
- `--port 0`, `--port abc`, `--port 70000`: argparse error exit code 2; no server start.
- SSE test server must not hang the test suite: use a short timeout.
- `siteState` for kind `airfields` ignores `watchlisted_now` (airfields never carry it).

## Tests

### T27a (`tests/alerts_js/board-helpers.test.cjs`, run with `node --test tests/alerts_js/*.cjs`)
- `siteState port watchlisted_now with events_24h 0 -> alert`
- `siteState port watchlisted_now empty array / null / missing -> ok`
- `siteState port watchlisted + feed down -> down`
- `siteState airfield with watchlisted_now ignored -> ok`
- existing siteState tests unchanged and green
- `groupAlertsByEvent two rules one event -> one group, rule_names length 2, new_ids both`
- `groupAlertsByEvent mixed new/ack -> status new, new_ids only the new one`
- `groupAlertsByEvent all ack -> status ack, new_ids empty`
- `groupAlertsByEvent sorts groups newest first by event time; alerts inside oldest id first`
- `groupAlertsByEvent missing event_id -> own group; empty array -> []`

### T27a (`tests/alerts/test_alerts_ui.py`, static markup, same style as `test_board_static_assets_and_markup`)
- `test_branding_neutral`: GET `/` contains `SECLAYER` and `Air &amp; Maritime alerts`, does not contain `AIR OPS`.
- `test_styles_sticky_board`: `/styles.css` contains `position:sticky` for `.board-map-col` and `overflow-y:auto` for `.board-list-col`.
- `test_app_js_groups_and_clears_loading`: `/app.js` contains `groupAlertsByEvent`, `new_ids`, and `content.replaceChildren()` before `renderEvidenceObject`; `/board-helpers.js` exports `groupAlertsByEvent`.
- `test_flag_chip_markup`: `/app.js` contains `flag-pill`.
- Existing alerts suite (engine, storage, API, stream) passes unchanged, proving the API is backward compatible.
- Manual check (headless, optional, report in Deviations): two rules on one event give one row; Acknowledge clears both; evidence card shows no "Loading evidence…" after render; map stays visible while the list scrolls.

### T27b
- `test_main_cli.py`:
  - `parse_args([])` → host None, port None.
  - `parse_args(["--port","8301"])` → 8301; `["--port","0"]`, `["--port","abc"]`, `["--port","70000"]` → `SystemExit(2)`.
  - `build_settings` with env `CONSOLE_PORT=8300` and `--port 8301` → settings.port 8301; without args → 8300; `--host 0.0.0.0` → settings.host `0.0.0.0` and `warn_if_exposed` returns True.
  - `main(["--port","8301"])` with `uvicorn.run` monkeypatched → called with `port=8301`, `host="127.0.0.1"` and `timeout_graceful_shutdown=3`.
- `test_traffic.py`: `test_traffic_stream_ends_on_shutdown`: run the existing live-server fixture, open `/console/api/traffic/stream`, read the first frame (`retry: 3000`), signal shutdown (set `app.state.shutdown`), assert the stream closes within 2 s. Also: keepalive and normal event delivery tests stay green.
- JS (`tests/devconsole_js/sites.test.mjs` or a new `customer-order.test.mjs`): `orderSites` puts `alert` before `down` before `ok`, ties by id; 20 sites in → 20 out (no cap).
- Full suites: `pytest tests/alerts tests/devconsole -q`, `node --test tests/alerts_js/*.cjs tests/devconsole_js/*.mjs`.

## Out of scope
- Server-side grouping or a new alerts API field; collapsing alerts in storage.
- Changing rule semantics (e.g. suppressing the broader rule when a narrower one matches).
- Refreshing port status cache lag in the layer (T27a only fixes the UI precedence).
- Rewriting `public_url` from `--port`; proxy-side SSE cancellation; SSRF screening.
- Any change under `src/seclayer`.

## Review
APPROVE

No blocking defects. uvicorn 0.54.0 supports `timeout_graceful_shutdown`. Fix the following in the implementation (the spec is workable as is):

1. Group ack with pagination (likely bug): the `New` filter loads only `status=new` pages, so a group can be split across pages. After Acknowledge, the unloaded sibling alert reappears as a new row on the next `reconcile()`. Fix: resolve the group at click time (`groupAlertsByEvent(all cached alerts)` looked up by selected alert id, not a render-time closure, since SSE can change it), and after the acks call `reconcile()`; accept and document this limitation in Deviations. Also note the primary can change when an older-ULID alert arrives late via backfill; keep `state.selected` valid by matching any id in the group.
2. `#newBadge` mixes units (groups when `cursor` is null, alerts otherwise) and flips when paging. Compute the groups count over ALL cached alerts, not the site-filtered list, so the site filter does not change the badge. Add a one-line label rule: when `cursor` is non-null use `new_total` with a `+` suffix, or accept the alert/group mismatch in Deviations.
3. Spec paths: dev console CSS is `src/devconsole/static/styles.css`, not `static/css/*.css`. `.chips{display:flex;gap:6px;flex-wrap:wrap}` already exists (line 62), so no CSS change is needed. Correct the Files list.
4. `orderSites(items)` is under-specified. The state comes from `siteState(s,k,feeds,now)`, so define the input as `[{kind,id,state}]` and put it in `src/devconsole/static/js/sites.js` (orchestrator answer 3; the spec says "same module or core.js", so name sites.js). Test it in `tests/devconsole_js/sites.test.mjs`, which is already in the Files list.
5. The dev console `siteState` (sites.js line 14-25) has the same port bug (`watchlisted_now` ignored), so customer chips would put a watchlisted port with `events_24h` 0 under `ok`, not first. Mirror rule 4 there and add a test. This is src/devconsole only, so it is in scope for T27b.
6. Sticky: the topbar is 62 px, but 56 px at `max-width:760px`. The non-sticky rule at 900 px covers this. Say explicitly that `.board-pane` and its ancestors must have no `overflow` (none found today) and that `.board-grid` keeps `align-items:start`. The `.board-list-col` max-height scroll area needs `min-width:0`.
7. Evidence: put `content.replaceChildren()` in a single place, right before the non-PNG `renderEvidenceObject` calls (both the Response and the plain-object branches). The test asserts the string appears before `renderEvidenceObject` in app.js, which is fragile (the function definition also contains that name); assert it appears inside `viewEvidence`.

Nits: `--port` public_url hint is acceptable. The shutdown test should use `asyncio.wait` timeouts. In the flag chip, `subject.flag` only (the layer-side fix is done).


## Deviations
- T27a: group ack resolves the group at click time from all cached alerts (`groupOf`), acks only `new_ids` via `Promise.allSettled`, then `reconcile()`. Limitation: with the `New` filter a group can span pages; an unloaded sibling alert may reappear as a separate new row after the next reconcile. `state.selected` matches any id in the group.
- T27a: `#newBadge` shows new groups over all cached alerts (not site-filtered), with a `+` suffix when `cursor` is non-null. It no longer uses server `new_total` (alert count); the number can lag until older pages load.
- T27a: map height is `calc(100vh - 74px - 24px - 64px)` (extra 64 px for the toolbar/notice inside the sticky column), not the spec's value. The canvas fallback sets `canvas.height` from its CSS height in `drawCanvas`. Remove is absolutely positioned top-right of the card (`.site-head`), since a button cannot nest in the row button; `.site-line1` gets right padding. The 900 px responsive rules sit at the end of styles.css so they win over the base rules. `.board-pane` and its ancestors have no overflow.
- T27a: `content.replaceChildren()` appears once in `viewEvidence`, after the response is parsed (PNG, JSON blob and plain-object cases), before `renderEvidenceObject`. The test asserts it inside `viewEvidence`.
- T27a: headless check (Chromium, layer demo replay XX-SYN01 + FIHEL, alerts app): 3 rows for 5 alerts (two rules per event, "Matched: ..."); ack of the vessel group cleared both alerts (badge 3 to 2); no "Loading evidence…" left after viewing both evidence cards; board list scrolled to the bottom with the map visible; 0 console errors. The synthetic vessel carries no flag, so the `Flag RU` chip screenshot used a Playwright-intercepted alert response with `subject.flag='ru'`.
- T27b: CSS file is `src/devconsole/static/styles.css`; `.chips` already wraps, no CSS change. `orderSites([{kind,id,state}])` is in `static/js/sites.js`.
- T27b: console `siteState` treats a port with non-empty `watchlisted_now` as `alert` (after `events_24h`); the existing `statusSummary` test expectation changed accordingly ("4 ports (3 ok, 1 alert)").
- T27b: shutdown test sets `app.state.shutdown` through its loop (`_loop.call_soon_threadsafe`, a private attribute) because the event lives in the server thread.
- T27b: SIGINT measured 3 s (the `timeout_graceful_shutdown=3` bound) with a traffic SSE client attached.
