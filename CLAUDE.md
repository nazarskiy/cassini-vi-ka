# CLAUDE.md

> **Main session:** you are the orchestrator. Follow [ORCHESTRATOR.md](ORCHESTRATOR.md).
> **Subagent:** follow your brief. This file gives you project context and the Contract (§4).

## 1. Task
CASSINI Hackathon Prague, 27–29 Nov 2026, "Space for Peace and Resilience". **Track #3:** countering transnational crime and terrorism with space data.
- **Deadline:** Sun 29 Nov 2026, 15:00 CET.
- **Rule:** all project code is written during the event. Public libraries, APIs and pretrained models are fine. Never paste in code that existed before the event.
- Brainstorm history and parked ideas: [docs/ideas/](docs/ideas/README.md).

## 2. Goal
Build a **security event layer**: European air-domain events detected from ADS-B, checked against Copernicus imagery, and served with evidence through MCP, REST and webhooks.

On top of it, build a **watchlist-alerts app** that uses only the layer's public API. It proves the layer is a platform.

**Pitch:** "Copernicus gives you images; we give agents and analysts verified security events, with evidence."

**Demo:**
- A backtest on the 2025 European airport drone and balloon closures.
- A live ADS-B feed from public APIs: adsb.fi primary, adsb.lol fallback (no own receiver; airplanes.live not used, 403 until approved).
- An alert firing in the alerts app.

**Judging:** a third of the score is team fit; business value and the pitch also count. Show a concrete user, real metrics and honest limits.

## 3. Current state (update after every task)
- **29 Nov, 14:50** (demo site): favicon is now the team mark `brand/mark.png` (shield, pulse, orbit): `landing/favicon.png` (512), `favicon.ico` (16/32/48), `apple-touch-icon.png` (180); old `favicon.svg` removed. Linked from all landing pages + data-layer animation, copied by `scripts/build_cf_site.sh`. Logos in `brand/`. Not redeployed.
- **29 Nov, 14:35** (demo site): `presentation/data-layer-animation.html` now scroll-snaps to a second slide, "Potential integrations · Czech Republic" (8 partner cards from `partners/` screenshot, IRIS² marked simulated), and has a vertical diagram for portrait/phone screens (shown below aspect 4:5). Headless Chrome 1440×900 + 390×844: 0 JS errors, no horizontal scroll.
- **29 Nov, 14:00** (public demo site): the scroll film is now `landing/index.html` (old platform landing moved to `landing/tmp-index.html`); its Lisbon ending links to `presentation/data-layer-animation.html`, restyled to the film's look. `scripts/build_cf_site.sh` → `dist/cf-site/` (film + animation only) for Cloudflare Pages; how-to in [docs/deploy/DEPLOY.md](docs/deploy/DEPLOY.md). Not deployed yet.
- **29 Nov, 13:50** (weather, T39–T41, Contract §4.9; user ask "add weather data", option 1, minimal tests):
  - New `seclayer.weather`: METAR (NOAA AWC) at airfields, Open-Meteo current at ports, ERA5 backfill for past events. `python -m seclayer.weather fetch|backfill|stats`; live thread every 10 min (`--no-weather`). Real fetch: 7 METAR + 8 Open-Meteo; EKCH marginal (ceiling 1400 ft).
  - Exposure: REST `/v1/weather`, context `weather`, status site `weather` + `weather` feed, MCP `get_weather`, explain "Weather at event time", A2A `get_weather` + `weather at EKCH`. Board weather chip + event-detail line.
  - PITCH.md §14: archived METARs (Iowa Mesonet) show weather benign at onset of all 9 closures, benign throughout in 7 of 9 (EDDM 2 Oct fog later; EYVI 30 Oct low ceiling, our miss).
  - Orchestrator e2e 14:02 (live runner on real `data/` + alerts app, headless system Chrome via CDP): weather thread 30 records (METAR + Open-Meteo); `/v1/weather?airfield=EKCH&at=now` → METAR 12:50Z marginal; alerts overview carries weather for 15/15 sites; board draws 15 weather chips, `weather: ok` feed, 0 JS errors. Screenshot in session scratchpad `e2e-wx/board.png`.
  - Not verified: non-null event context on real data (stored events are > 3 h before the first weather record; the FIHEL demo replay was deduped by the visit guard); ERA5 backfill on real backtest events (none in `data/events` here).
  - Note: the §4.9 rule can say `benign` while METAR says MVFR (ceiling 1500–3000 ft); both are shown on the chip.
  - Suite: 1793 passed, 5 skipped; alerts JS 78.
- **29 Nov, 11:20** (IRIS², T38; user ask "add IRIS² to the project", option B):
  - LifeGuard landing: "IRIS² link" chip (default off) draws a labelled simulated EU secure-satellite link (aircraft → satellite → winning hospital and airport) and a "Delivery" card (cockpit EFB, airline ops, hospital pre-alert with ETA, ambulance/air ambulance). Ranking unchanged. "Secure delivery" box in How it works, limits bullet.
  - PITCH.md §13: story (Copernicus detects, GNSS positions, IRIS² delivers), honest limits (not in service until ~2030, no API, commercial satcom exists today), Q&A. No layer or Contract change.
- **29 Nov, 10:20** (hazard zones, T35–T37, Contract §4.8; business ask "fetch dangerous potential areas from space data", shown on LifeGuard too):
  - New `seclayer.hazards`: EFFIS burnt areas (`modis.ba.poly.month`, last 30 days), GDACS wildfire/flood alerts with footprints, CEMS Rapid Mapping activations (area of interest). `python -m seclayer.hazards fetch` (~33 s) → `data/hazards.parquet`; live runner refreshes every 15 min (`--no-hazards`); `hazards` feed in `/v1/status`.
  - Real fetch 29 Nov: 346 records (EFFIS 325, GDACS 14 floods, CEMS 7); 4 active (floods IT/HR/SI, one PT burnt area). No European GDACS wildfires right now. A recent GDACS "Flood in Portugal" footprint contains LPFR (distance 0).
  - Exposure: REST `/v1/hazards`, `/v1/hazards/geojson`, `/v1/hazards/{id}`, context `hazards`, MCP `find_hazards`, explain "Nearby hazards", A2A `find_hazards` + text (`hazards near LPFR`, `fires near FIHEL`, `floods near EKCH`).
  - Alerts board "Hazards" layer + event detail list. LifeGuard: "Hazards" chip (default off) with a labelled scenario Monchique wildfire; chip on flips STEMI from LPFR (65) to LPPT (71 vs 75).
  - Orchestrator e2e on this Mac (layer `--no-ais` on real `data/` + alerts app): all hazard endpoints 200, proxy 346 features, board 333 drawn, 0 JS errors. Screenshot in session scratchpad `e2e/board-hazards-pt.png`.
  - Suite: 1750 passed, 5 skipped; alerts JS 70.
- **28 Nov, 15:50** (live sites: airports + seaports, T18–T26; business ask "monitor different ports and airports in real time"):
  - Contract §4.5 approved and implemented. The layer now has:
    - a runtime site registry (`data/sites.json`; 7 seed airfields, 8 seed ports; catalogs of 754 EU airfields and 17 ports);
    - REST CRUD for airfields and ports, plus `GET /v1/status`, MCP `get_status` and the A2A `status` skill;
    - schema v1 (`maritime`, `watchlist_vessel`, vessel subject fields);
    - live AIS from Digitraffic, running as a thread in the layer process;
    - a vessel watchlist from OpenSanctions maritime (5,795 rows);
    - the `watchlist_vessel` detector.
  - The alerts app has a Live monitoring board (Leaflet/OSM, add/remove sites, live status) and port/vessel rule targets. The dev console has a Sites tab.
  - **E2E in headless Chromium (Playwright Chromium installed in the user cache), all 8 checks passed:**
    - Board: 0 JS errors; tiles loaded; 7 + 8 sites shown; adsb and digitraffic feeds ok.
    - EFHK added from the catalog and the custom zone XXGOF (Gulf of Finland approaches, 30 nm) added through the UI. About 1 min later, **real** alerts for sanctioned tankers GELIOS, KHRIZOLIT and NERO arrived as signed webhooks.
    - Synthetic SEC-DEMO and XX-SYN01 alerts arrived as well.
    - The "Open alerts" site filter works.
    - All console tabs: 0 JS errors.
    - `/v1/status`, MCP and A2A all answered.
    - Screenshots are in the session scratchpad.
  - Real AIS snapshot: 12 nm port zones gave 0 listed vessels inside; 30 nm approach zones gave 18.
  - Suite: 1011 passed, 5 skipped; JS: 46 passed.
  - Orchestrator fix: the vessel event's `subject.flag` now falls back to any match's flag. GELIOS's primary match, "Seasons I", has no flag.
  - T27 polish done (sticky map, one feed row per event, port alert state, flag chip, "SECLAYER · Air & Maritime alerts" branding, console `--port` + 3 s shutdown). Suite 1020 passed, 5 skipped; JS 57.
  - Open for the team: build slides from PITCH.md §12; the demo zone XXGOF (30 nm) is the reliable real-alert beat; new airfields show `no_baseline`.
- **28 Nov, 13:45** (dev console, T17):
  - New process `python -m devconsole` (port 8300; env `CONSOLE_LAYER_URL`, `CONSOLE_LAYER_API_KEY`, `CONSOLE_ALERTS_URL`, `CONSOLE_PUBLIC_URL`, `CONSOLE_LAYER_DATA_DIR`). One page, Dev | Customer switch. Dev tabs: Overview, Events (+evidence map, sha256 check), Baselines, Airfields, Webhooks (test subscription + HMAC check), MCP, A2A (composer, stream, watch, push to console, tasks, timeline, raw JSON-RPC), Traffic (every proxied REST/MCP/A2A call + inbound pushes/webhooks, live), Data (read-only data dir). Customer: alert feed, ack, rules, "ask the layer".
  - Same-origin recording proxy (`/proxy/layer`, `/proxy/alerts`, path allowlist, key injection, secrets redacted). Changes nothing in `src/seclayer` or `src/alertsapp`. Limit: clients that call the layer directly are not recorded.
  - Verified in headless Chromium against layer + alerts app + `--demo-replay-every-s 45`: all tabs 0 JS errors; A2A watch via stream and via push, cancel; webhook HMAC verified; evidence sha256 match. Suite: 622 passed, 5 skipped; JS `node --test tests/devconsole_js/*.mjs` 32 passed.
- **28 Nov, 13:15** (A2A, T16):
  - The layer is now an A2A agent (§4.4): public Agent Card, `/a2a` with X-API-Key, skills `query_events`, `explain_event`, `watch` (push + streaming).
  - Orchestrator e2e on this Mac (`live_runner --demo-replay XX-SYN01 --demo-replay-every-s 20` + alerts app + `scripts/demo_a2a_customer.py`): push mode got 2 distinct synthetic events, 0 duplicates, then cancelled; stream mode 1 event, then cancelled. Raw-curl `explain` over A2A returned the event explanation. The alerts app still got the signed webhooks (4 alerts), with no errors in the layer log. Runbook: last section of `docs/demo/RUNBOOK.md`.
  - Suite without `tests/devconsole*`: 569 passed, 5 skipped (2 new skips: matplotlib not installed in this env).
  - Limits: watches are in memory (lost on restart); push URLs not SSRF-screened; only events emitted in the layer process reach watches; data-part numbers come back as floats; text queries by registration/callsign not supported (icao24 only).
  - Someone else's uncommitted T17 dev console (`specs/T17-dev-console.md`, `src/devconsole/`, `tests/devconsole*`, a `pyproject.toml` packages line) is in the working tree; not part of T16 commits.
- **28 Nov, 12:15** (third machine, macOS, fresh clone):
  - History re-fetched into `data/` here (`--events all`: 199 slots fetched, 164 of 363 missing in the archive), plus whole control days 9, 16, 23, 30 Oct and 6 Nov (240/240 slots). Watchlist rebuilt (342 entities, 343 rows, 201 with icao24).
  - **Final backtest** (`data/backtest/final`, control window 9 Oct–7 Nov): 2 hits / 3 evaluated (EKCH +30 min, EBBR 0 min, median +15; miss EYVI 30 Oct); 6 excluded (EDDM ×2 and EYVI 25 Oct no data; ENGM, EYVI 4 Oct, EBLG insufficient coverage). False alarms: strict single window 0 / 1 adequate airfield-day; per-day windows (`data/backtest/perday-*`) 1 / 4 (EKCH 30 Oct 04–05 UTC) = 0.25 per adequate airfield-day. Only EKCH reaches the adequacy bar on control days.
  - T15b done: `docs/pitch/PITCH.md` (pitch, metrics, limits, Q&A; team table still to fill by the team) + RUNBOOK backtest section. T15c done: `scripts/pitch_chart.py`; charts in `docs/pitch/assets/` (EKCH, EBBR).
  - Full suite: 500 passed, 3 skipped. Demo path re-verified on this Mac (demo replay → signed webhook → 2 alerts, UI 200).
  - Open for the team: fill the team-fit table; build slides from PITCH.md; live LKPR disruption detection needs a warmed-up baseline (shows `no_baseline` on a fresh data dir).
- **28 Nov, 12:00** (second machine, fresh clone; at most 3 agents run at once):
  - All of T00–T14 done; 496 tests pass. Review of the T07/T12/T14 commit found that the live runner crashed at startup (fixed). MCP Host check made configurable (`SECLAYER_MCP_ALLOWED_HOSTS`). The demo alert now goes through the real webhook path (`live_runner --demo-replay XX-SYN01`, T07b).
  - Demo verified end to end on this machine: `docs/demo/RUNBOOK.md`.
  - History is now in `data/` (core + all + control days). Backtest `--events all` (control 14–16 Oct): 2 hits / 3 evaluable (EKCH +30 min, EBBR 0 min; miss EYVI 30 Oct); 6 excluded for archive gaps (EDDM ×2, EYVI 25 Oct no data; ENGM, EBLG, EYVI 4 Oct insufficient coverage). The adsb.lol archive lacks whole days (30 Sep, 2 Oct, 14 Oct, 15 Oct). More control days (23 Oct, 30 Oct, 6 Nov) are being fetched. Next: T15b.
  - CDSE verified again on this machine (EBBR chip, scene 7 Nov, 0.02% cloud, 64 h after the event).
- **28 Nov, earlier** (first machine):
  - Contract fully approved (schema, REST, webhooks, MCP). Plan and task board approved.
  - No RTL-SDR: the live feed comes from public APIs.
  - T00–T06 and T08–T11 are implemented, along with the T13 alerts backend. Full suite verified with 474 passed and 2 optional real-data fixture skips.
  - The Copenhagen replay passed the detector-to-alert integration check, including REST coverage evidence and signed webhook deduplication. The core benchmark scored one evaluable hit with a +30 minute onset offset. Munich and Brussels had no local replay data. No held-out control rate was measured.
  - Copenhagen replay data in `/tmp/cassini-ekch-backtest`: 24 of 36 planned slots fetched. The archive lacked all 12 requested 8 Sep slots, leaving 15 Sep as the only comparison week. T04 measured 1, 0 and 0 movements at 19:00–21:00 UTC on 22 Sep, versus 42, 43 and 37 the previous Monday.
  - CDSE credentials verified (token + catalog search OK, 28 Nov 00:10).

## 4. Contract (frozen once approved; changes need the user's OK)

### 4.1 Decided
- **Stack:** Python, FastAPI, the official MCP SDK, h3-py, Polars. Events are stored as Parquet and processed in Polars; there is no database server. A single layer process owns all writes.
- **Geography:** Europe first.
- **MVP detectors:**
  - `airport_disruption`: holding patterns, diversions and go-arounds at an airport against its baseline. Backtest on the 2025 drone and balloon closures (Copenhagen, Munich, Brussels/Liège, Vilnius).
  - `watchlist_flight`: sanctioned or re-registered Russia-linked aircraft in EU airspace (OpenSanctions aircraft entities).
- **Future steps (not in the MVP):** `gnss_interference` (NIC/NACp per H3 cell, Baltic/Kaliningrad); `transponder_gap`.
- **Alerts app:** a separate service that uses only the layer's public REST API and webhooks, never its storage.

### 4.2 Event schema v0 (approved 27 Nov)
```jsonc
{
  "id": "evt_01JD…",                       // ULID, sortable by time
  "type": "airport_disruption | watchlist_flight", // reserved for later: gnss_interference, transponder_gap
  "domain": "air",
  "time": {"start": "…Z", "end": "…Z", "detected_at": "…Z"},
  "location": {"h3": "872a1072bffffff", "point": [lon, lat], "geometry": null},
  "subject": {"kind": "aircraft | area | airfield",
              "icao24": "…", "registration": "…", "callsign": "…",
              "type_code": "…", "operator": "…", "airfield": "EKCH"},
  "score": 0.87,                            // 0–1, how unusual or severe
  "confidence": 0.6,                        // 0–1, how sure we are it's real
  "baseline": {"metric": "holds_per_hour", "observed": 14, "expected": 1.2,
               "ratio": 11.7, "window_days": 90},
  "summary": "14 aircraft holding at EKCH, 11.7× the 90-day norm",
  "evidence": [{"id": "ev1", "kind": "track | image_chip | watchlist_hit | gnss_quality | coverage",
                "uri": "…", "sha256": "…", "source": "adsb.lol", "captured_at": "…"}],
  "provenance": {"detector": "airport_disruption@0.1", "run_id": "…",
                 "sources": [{"name": "adsb.lol", "license": "ODbL", "retrieved_at": "…"}]},
  "related": ["evt_…"]
}
```
- Store the H3 cell at resolution 7 and compute parent cells for aggregation.
- `score` and `confidence` stay separate: an event can be very unusual and still have weak evidence.
- All times are UTC in ISO 8601.

### 4.3 REST API, webhooks, MCP tools (approved 28 Nov)

**Shared filter** `EventFilter` (all optional, AND-combined): `type[]`, `airfield[]` (ICAO), `icao24[]`, `h3[]` (any resolution ≤7; matched via parent cell), `bbox` (`minLon,minLat,maxLon,maxLat`), `since`, `until`, `min_score`, `min_confidence`. `since`/`until` match events whose `[time.start, time.end]` overlaps the range (approved 28 Nov); pollers page by ULID instead.

**REST** (FastAPI, prefix `/v1`, JSON, auth `X-API-Key` from env; OpenAPI at `/docs`):
| Method | Path | Returns |
|---|---|---|
| GET | `/v1/events?<EventFilter>&limit=50&cursor=` | `{items: Event[], next_cursor}`, newest first (ULID order) |
| GET | `/v1/events/{id}` | `Event` (404 if unknown) |
| GET | `/v1/events/{id}/evidence/{ev_id}` | evidence file (GeoJSON track, PNG chip, JSON hit) with `X-Sha256` header |
| GET | `/v1/baselines?airfield=EKCH&metric=holds_per_hour&since&until` | `{metric, window_days, series:[{t, observed, expected, ratio}]}` (hourly) |
| GET | `/v1/airfields` | monitored airfields `[{icao, name, point, h3}]` |
| POST | `/v1/subscriptions` | body `{url, filter: EventFilter, secret}` → `{id, created_at}` |
| GET | `/v1/subscriptions` · DELETE `/v1/subscriptions/{id}` | list · 204 |
| GET | `/v1/health` | `{status, last_ingest_at, events_total}` |

**Webhook delivery:** `POST <url>` with body `{subscription_id, delivery_id, event: Event}`, header `X-Signature: sha256=<HMAC(secret, body)>`. 3 retries with backoff; at-least-once (receivers dedupe on `event.id`).

**MCP tools** (official SDK, streamable HTTP mounted at `/mcp` in the same process; read-only):
| Tool | Args | Returns |
|---|---|---|
| `query_events` | `EventFilter` + `limit` (≤100) | compact list: `id, type, time.start, subject, score, confidence, summary` |
| `get_event` | `id` | full `Event` |
| `explain_event` | `id` | plain-text: what fired, baseline comparison, each evidence item, limits/caveats |
| `compare_to_baseline` | `airfield`, `metric`, `since`, `until` | same as `/v1/baselines` |
| `get_evidence` | `event_id`, `evidence_id` | evidence metadata + inline content (GeoJSON/JSON text, PNG as image) |

### 4.4 A2A agent interface (approved 28 Nov)
- **Library:** the public `a2a-sdk` (Python). Runs in the layer process and reads the same stores as REST and MCP; the layer agent itself is deterministic (no LLM).
- **Agent Card:** `GET /.well-known/agent-card.json`, public. It declares an `apiKey` security scheme (`X-API-Key` header), streaming and push notifications.
- **Endpoint:** `/a2a` (A2A 1.0 JSON-RPC as in a2a-sdk 1.3: `SendMessage`, `SendStreamingMessage`, `GetTask`, `CancelTask`, `SubscribeToTask`, push-notification config methods; header `A2A-Version: 1.0`). Auth is `X-API-Key`.
- **Skills:**
  - `query_events`: takes an `EventFilter` and `limit` (≤100). Returns an artifact holding the compact event list (as in MCP `query_events`) plus a text summary.
  - `explain_event`: takes an `id`. Returns an artifact with the same plain text as MCP `explain_event`, plus the full `Event` as data.
  - `watch`: takes an `EventFilter`. The task stays `working`, and each new matching event is sent as an artifact update, by streaming and by push notification. `CancelTask` ends the watch.
- **Requests:** a message part carrying the data `{skill, filter | id, limit}`, or short text read by a keyword parser (e.g. `watch icao24 4b1814`, `events at EKCH last 24h`, `explain evt_…`). Text the parser does not understand gets an `input-required` reply listing examples.
- **Push delivery:** at-least-once, and receivers dedupe on `event.id`. The push carries the customer's token (A2A push-notification auth). Watches live in memory and are lost on restart.
- **Demo customer agent:** a separate, scripted process that uses only A2A (Agent Card + `/a2a`).

### 4.5 Live sites (airports + seaports) and maritime domain (approved 28 Nov)
Business ask: monitor different ports and airports in real time; the monitored set changes at runtime.
- **Additive.** Every v0 event stays valid. Old Parquet files without the new columns still read (missing columns = null).
- **Schema v1 changes (§4.2):**
  - `domain`: `"air" | "maritime"`.
  - `type`: add `watchlist_vessel` (maritime). Reserved for later: `port_disruption`, `ais_gap`.
  - `subject.kind`: add `vessel` and `port`.
  - New optional `subject` fields, null for air events: `mmsi` (9-digit string), `imo` (7-digit string, no "IMO" prefix), `name` (vessel name), `flag` (ISO 3166-1 alpha-2, uppercase), `port` (site id: 5-char UN/LOCODE, e.g. `FIHEL`).
- **EventFilter (§4.3):** add `domain[]`, `port[]`, `mmsi[]`, `imo[]`. They apply to REST, webhooks, MCP `query_events` and A2A.
- **Site registry:** the monitored airfields and ports. Persisted in `data/sites.json`; the layer process is the only writer. On first start it is seeded with the 7 current airfields plus the seed ports. Changes take effect on the next poll cycle, with no restart.
  - Airfield `{icao, name, point, h3, radius_nm (default 40), added_at, source: seed|catalog|custom}`.
  - Port `{locode, name, point, h3, radius_nm (default 12), added_at, source}`.
  - Airfield catalog: European large and medium airports with an ICAO code, from OurAirports (public domain), bundled as a CSV.
  - Port catalog: a curated list of ports inside AIS coverage (Finland, Estonia, Åland, Stockholm).
  - Caps: 25 airfields (adsb.fi allows about 1 request per second) and 50 ports.
- **REST additions** (all under `X-API-Key`):
  | Method | Path | Returns |
  |---|---|---|
  | GET | `/v1/airfields` | monitored airfields from the registry (the shape gains `radius_nm`, `added_at`, `source`) |
  | POST | `/v1/airfields` | body `{icao}` (from the catalog) or `{icao, name, point, radius_nm?}` (custom) → 201 Airfield; 409 if already monitored; 404 if not in the catalog and no point was given; 422 when the cap is reached |
  | DELETE | `/v1/airfields/{icao}` | 204: polling stops on the next cycle; events and data are kept |
  | GET | `/v1/airfields/catalog?q=&country=&limit=` | catalog search `[{icao, name, country, point}]` |
  | GET · POST · DELETE | `/v1/ports`, `/v1/ports/{locode}`, `/v1/ports/catalog` | same pattern as airfields |
  | GET | `/v1/status` | live snapshot, see below |
- **`/v1/status`** returns `{generated_at, feeds:[{name, domain, last_ok_at, last_error}], airfields:[{icao, name, last_poll_at, aircraft_now, movements_last_hour, expected_movements, ratio, baseline_status: ok|no_baseline, events_24h}], ports:[{locode, name, last_poll_at, vessels_now, underway, at_anchor, moored, watchlisted_now:[{mmsi, name, risk}], events_24h}]}`.
- **MCP:** add read-only `get_status` (same content as `/v1/status`). Sites are edited only through REST.
- **A2A:** `query_events` and `watch` take the extended filter. The text parser adds `watch mmsi <9 digits>`, `events at port FIHEL last 24h` and `status`.
- **Maritime sources:**
  - Live AIS: Digitraffic Marine (Fintraffic, CC BY 4.0, no key, `Digitraffic-User` header). Whole-coverage `/api/ais/v1/locations` every 60 s; `/api/ais/v1/vessels` metadata (IMO, name, destination) every 10 min. Stored as vessel-state Parquet in `data/vessels/`.
  - Watchlist: OpenSanctions `maritime` dataset (CC BY-NC 4.0), vessels tagged `sanction` or `mare.shadow`, kept in `data/vessel_watchlist.parquet`.
- **`watchlist_vessel` detector:** fires when a listed vessel (matched by MMSI, or by IMO from AIS static data) reports a position inside a monitored port zone. One event per vessel per port visit; a gap of 6 h or more starts a new visit.
  - `score`: sanction 0.9, shadow fleet 0.75.
  - `confidence`: MMSI + IMO match 0.9; IMO only 0.75; MMSI only 0.6 (MMSIs get reused).
  - Evidence: `track` (vessel GeoJSON in the zone) and `watchlist_hit`.
  - Demo fallback: `--demo-replay-vessel` emits a labelled synthetic event (as XX-SYN01 does for aircraft).
- **Alerts app:** new target kinds `port` and `vessel` (mmsi/imo). New page: a live monitoring board (map plus status per site, add/remove through the public API).
- **Limits:**
  - AIS covers only the Digitraffic area.
  - There is no AIS history, so ports have no baseline (`port_disruption` is reserved).
  - Dark or spoofed AIS is not detected.
  - A runtime-added airfield shows `no_baseline` until live history builds up.

### 4.6 Facilities: hospitals, police, fire stations (approved 28 Nov)
Business ask: the platform holds emergency-service facilities with their speciality and metadata, and shows the nearest responders for each event. The event schema is unchanged; event context is computed on read.
- **Source:** OpenStreetMap via the Overpass API (ODbL), with retry and mirror fallback. Built offline by `python -m seclayer.facilities build` into `data/facilities.parquet` plus `data/facilities_meta.json`. The layer never calls Overpass on a request path; it reads the file and reloads it when it changes.
- **Coverage:** all of Czechia, plus a 50 km ring around every monitored EU airfield and port. A site added at runtime triggers a best-effort background fetch of its ring (T28b).
- **Kinds:** `hospital`, `police`, `fire_station`.
- **Facility record:**
```jsonc
{
  "id": "osm-way-123",                     // URL-safe, from the OSM element
  "kind": "hospital | police | fire_station",
  "name": "…", "name_en": "…",
  "point": [lon, lat], "h3": "…",          // res 7
  "country": "CZ",                          // ISO 3166-1 alpha-2
  "address": {"street": "…", "housenumber": "…", "postcode": "…", "city": "…"},
  "operator": "…", "operator_type": "public | private | government | …",
  "phone": "…", "website": "…", "email": "…", "opening_hours": "…", "wikidata": "Q…",
  "subtype": "…",   // hospital: general|university|psychiatric|children|rehabilitation|specialised|other
                    // police: state|municipal|border|other; fire_station: professional|volunteer|company|other
  "specialities": ["trauma", "paediatrics"],
  "speciality_source": "osm | inferred_from_name | null",
  "emergency": true, "beds": 1200,
  "helipad": true,                          // aeroway=helipad within 300 m
  "description": "…",                       // generated, 1–2 lines
  "source": {"name": "OpenStreetMap", "license": "ODbL", "osm_id": "way/123", "retrieved_at": "…Z"}
}
```
  Hospital-only fields (`specialities`, `speciality_source`, `emergency`, `beds`, `helipad`) are null for other kinds.
- **REST** (all under `X-API-Key`):
  | Method | Path | Returns |
  |---|---|---|
  | GET | `/v1/facilities?kind[]&country&bbox&near=lon,lat&radius_km&speciality[]&emergency&q&limit&cursor` | `{items, next_cursor}`. `radius_km` ≤ 100 (default 25, used with `near`); `limit` ≤ 500 (default 100). With `near`, items are sorted by distance and carry `distance_km`. |
  | GET | `/v1/facilities/{id}` | Facility (404 if unknown) |
  | GET | `/v1/facilities/coverage` | counts per kind and country, regions, `retrieved_at` |
  | GET | `/v1/events/{id}/context` | `{event_id, point, radius_km, responders: {hospital: [...], police: [...], fire_station: [...]}}`: nearest 3 per kind, emergency hospitals first, each with `distance_km` |
- **MCP** (read-only): `find_facilities(kind, near | airfield | port | event_id, radius_km, speciality, emergency, limit ≤ 50)`, `get_event_context(id)`. `explain_event` (MCP and A2A) gains a "Nearby responders" section.
- **A2A:** skill `find_facilities`; the text parser adds `hospitals near LKPR`, `police near FIHEL`, `fire stations near EKCH`, `responders for evt_…`.
- **Alerts app:** the event detail shows a "Nearby responders" panel, and the board map has a toggleable facilities layer. Both use only the public API.
- **Limits:** OSM completeness varies by country. Only about 10% of Czech hospitals (31 of 303) tag specialities; the rest are inferred from names and labelled `inferred_from_name`. There is no capacity or live availability data, and this is not an official registry.

### 4.7 Live positions: aircraft and vessels (approved 28 Nov)
Business ask: the board draws the real aircraft and ships behind each site's counts. Additive: events and the event schema are unchanged.
- **REST** (under `X-API-Key`; latest position per object, newest first; at most 2000 items):
  | Method | Path | Returns |
  |---|---|---|
  | GET | `/v1/live/aircraft?airfield=&bbox=&max_age_s=120` | `{generated_at, items: [{icao24, callsign, registration, type_code, point: [lon, lat], alt_ft, gs_kt, track_deg, vrate_fpm, on_ground, squawk, seen_at, airfield, watchlisted, source}]}` |
  | GET | `/v1/live/vessels?port=&bbox=&max_age_s=600` | `{generated_at, items: [{mmsi, imo, name, point: [lon, lat], sog_kn, cog_deg, heading, nav_status, ship_type, destination, seen_at, port, watchlisted, risk, source}]}` |
  - Aircraft come from the live ADS-B poll (inside the polled radius of monitored airfields). `airfield` is the nearest monitored airfield whose radius contains the point.
  - Vessels come from the live Digitraffic AIS feed (its whole coverage, filtered by `port` zone or `bbox`). `port` is the monitored port zone containing the point, else null.
  - `watchlisted` and `risk` (`sanction | shadow_fleet | null`) come from the existing aircraft and vessel watchlists.
  - Unknown values are null. `max_age_s` is capped at 3600.
- **Alerts app:** the board gains "Flights" and "Ships" toggle layers, drawn through a same-origin proxy (public API only):
  - markers rotated by track or course; watchlisted objects in red;
  - aircraft below 8,000 ft in amber;
  - a popup with callsign or name, altitude or speed, and the destination;
  - a refresh about every 15 s.
- **Second AIS source for Portugal (approved 28 Nov):** AISStream.io (free live AIS over a websocket, global terrestrial coverage). It needs the env var `AISSTREAM_API_KEY`; without the key the source is off and nothing changes.
  - It subscribes to bounding boxes around the monitored ports outside the Digitraffic area.
  - It writes into the same vessel-state and static Parquet in `data/vessels/`, with a `source` column (`digitraffic | aisstream`).
  - It appears as a feed `aisstream` in `/v1/status`.
  - The port catalog gains Portuguese ports: PTLIS Lisbon, PTLEI Leixões, PTSIN Sines, PTSET Setúbal, PTFAO Faro.
  - `watchlist_vessel` and `/v1/live/vessels` cover these ports with no further change.
  - Limit: AISStream coverage is community-receiver based and has gaps offshore.
- **Limits:** positions are only as fresh as the last poll (about 60 s); aircraft are only seen inside the polled radius of monitored airfields; there is no track history in this API.

### 4.8 Hazard zones from Copernicus and satellite services (approved 29 Nov)
Business ask: fetch potentially dangerous areas (fires, floods) derived from space data, attach them to events, sites and facilities, and show them on the board and on LifeGuard. Additive: the event schema is unchanged; hazard context is computed on read.
- **Sources** (public, no key; each fetcher fails soft, a failing source never blocks the others):
  - EFFIS (Copernicus EMS, European Forest Fire Information System) WFS `https://maps.effis.emergency.copernicus.eu/effis`: near-real-time burnt-area polygons (`effis.nrt.ba.poly`, MODIS/VIIRS derived) and recent active-fire layers where the WFS offers them.
  - GDACS (EC JRC / UN) events API: current wildfire (`WF`) and flood (`FL`) alerts with footprint geometry where available, else a point.
  - Copernicus EMS Rapid Mapping: activation polygons when an activation is known (best effort; optional).
- **Hazard record:**
```jsonc
{
  "id": "effis-ba-123456",                 // URL-safe, source prefix + source id
  "kind": "wildfire | burnt_area | flood | other",
  "status": "active | recent | past",
  "name": "…",                              // e.g. GDACS event name or EFFIS place
  "geometry": {…},                          // GeoJSON Polygon/MultiPolygon/Point, WGS84
  "point": [lon, lat], "h3": "…",           // centroid, res 7
  "bbox": [minLon, minLat, maxLon, maxLat],
  "country": "PT",                          // ISO 3166-1 alpha-2 or null
  "severity": "low | medium | high | null", // GDACS alert level green/orange/red; EFFIS by area
  "area_ha": 1234.5,                        // null if unknown
  "observed_at": "…Z", "updated_at": "…Z",
  "source": {"name": "EFFIS | GDACS | CEMS-RM", "license": "…", "url": "…", "retrieved_at": "…Z"}
}
```
- **Storage and ingest:** `data/hazards.parquet` plus `data/hazards_meta.json`, written only by the layer process. `python -m seclayer.hazards fetch` runs once; the live runner runs a hazards thread every 15 min (`--no-hazards` disables it). Europe bbox by default. The layer never calls the sources on a request path; it reads the file and reloads it when it changes. A `hazards` feed appears in `/v1/status` (feed `domain` gains the value `hazard`). `since` filters on the hazard's latest activity time. Sources verified 29 Nov: EFFIS WFS has no usable live active-fire layer and `effis.nrt.ba.poly` has no attributes, so EFFIS uses `modis.ba.poly.month` (last 30 days of burnt areas); GDACS list gives points, footprints via its geometry endpoint; CEMS-RM gives the activation area of interest, not the damage footprint.
- **REST** (under `X-API-Key`):
  | Method | Path | Returns |
  |---|---|---|
  | GET | `/v1/hazards?kind[]&status[]&country&bbox&near=lon,lat&radius_km&since&limit&cursor` | `{items, next_cursor}`. `radius_km` ≤ 500 (default 50, used with `near`); `limit` ≤ 500 (default 100). With `near`, items sorted by distance (to the geometry, 0 if inside) and carry `distance_km`. Items omit `geometry` unless `geometry=true`. |
  | GET | `/v1/hazards/{id}` | Hazard with geometry (404 if unknown) |
  | GET | `/v1/hazards/geojson?<same filter>` | GeoJSON FeatureCollection (for maps) |
  | GET | `/v1/events/{id}/context` | gains `hazards`: hazards within 50 km of the event point, each with `distance_km` |
- **MCP** (read-only): `find_hazards(kind, near | airfield | port | event_id, radius_km, status, limit ≤ 50)`. `explain_event` gains a "Nearby hazards" section.
- **A2A:** skill `find_hazards`; text parser adds `hazards near LPFR`, `fires near FIHEL`, `floods near EKCH`.
- **Alerts app:** the board gains a toggleable "Hazards" layer (polygons coloured by kind and severity, popup with source and observed time); the event detail lists nearby hazards.
- **LifeGuard landing:** the mocked diversion demo gains a "Hazards" source chip. A hazard zone (from a real snapshot when one exists near the scenario, otherwise a clearly labelled scenario hazard) is drawn on the map, and an airport, hospital or route leg inside it is marked degraded and penalised in the ranking.
- **Limits:** burnt areas show what has already burned, not what is burning; satellite fire detection lags hours; GDACS footprints are approximate; late-November fire activity in Europe is low, so the live layer may be near-empty; this is not an official warning service.

### 4.9 Weather at sites and events (approved 29 Nov)
Business ask: fetch weather for the project. Main use: rule weather in or out as the cause of an `airport_disruption` ("wasn't that just fog?"). Additive: the event schema and detectors are unchanged; weather context is computed on read.
- **Sources** (public, no key; each fails soft, verified 29 Nov):
  - METAR (NOAA Aviation Weather Center, `https://aviationweather.gov/api/data/metar?ids=…&format=json`, US public domain): official observations at monitored airfields.
  - Open-Meteo forecast API (`https://api.open-meteo.com/v1/forecast`, CC BY 4.0): current conditions at monitored ports (and airfields without a METAR).
  - Open-Meteo archive API (`https://archive-api.open-meteo.com/v1/archive`, ERA5 reanalysis from Copernicus C3S, CC BY 4.0): hourly history for past events (backtest). ERA5 has no visibility or ceiling.
- **Weather record:**
```jsonc
{
  "id": "metar-EKCH-20261129T1050Z",       // URL-safe: source prefix + site + observed time
  "site": "EKCH", "site_kind": "airfield | port | point",
  "point": [lon, lat],
  "observed_at": "…Z",
  "kind": "observation | reanalysis",       // METAR / Open-Meteo current = observation; ERA5 = reanalysis
  "temp_c": 1.0, "wind_dir_deg": 150, "wind_kt": 19, "gust_kt": null,
  "visibility_m": 10000, "ceiling_ft": 1400, "cloud_cover_pct": 100,
  "precip_mm": 0.0, "weather_code": 3,      // WMO code (Open-Meteo); null for METAR
  "wx": "-RA BR",                           // METAR present weather; null otherwise
  "flight_category": "VFR | MVFR | IFR | LIFR | null",
  "raw": "METAR EKCH 291050Z …",            // raw METAR text or null
  "assessment": "benign | marginal | severe",
  "assessment_reasons": ["ceiling 1400 ft"],   // this sample is marginal under the rule below
  "source": {"name": "NOAA AWC METAR | Open-Meteo | Open-Meteo ERA5", "license": "…", "url": "…", "retrieved_at": "…Z"}
}
```
  - **Assessment rule** (fixed; unknown values are skipped): `severe` if visibility < 1500 m, ceiling < 500 ft, wind ≥ 30 kt, gust ≥ 40 kt, thunderstorm (METAR `TS`, WMO 95–99) or freezing precipitation (METAR `FZ`, WMO 56, 57, 66, 67); else `marginal` if visibility < 5000 m, ceiling < 1500 ft, wind ≥ 20 kt, gust ≥ 30 kt, snow (WMO 71–77, 85, 86, METAR `SN`) or fog (WMO 45, 48, METAR `FG`); else `benign`. Each trigger adds a reason string.
- **Storage and ingest:** `data/weather.parquet` (append, dedupe on `id`, rows older than 14 days dropped except `reanalysis`) plus `data/weather_meta.json`, written only by the layer process. `python -m seclayer.weather fetch` runs once for all monitored sites; `python -m seclayer.weather backfill` fetches ERA5 hourly rows for every stored event's airfield or port (event window ± 3 h). The live runner runs a weather thread every 10 min (`--no-weather` disables it). The layer never calls the sources on a request path. A `weather` feed appears in `/v1/status` (feed `domain` gains `weather`).
- **REST** (under `X-API-Key`):
  | Method | Path | Returns |
  |---|---|---|
  | GET | `/v1/weather?airfield=&port=&near=lon,lat&radius_km=25&at=&limit=` | `{items}`: without `at`, the latest record per site (all monitored sites if no site filter); with `at` (ISO time), the record nearest that time within ± 3 h per site. `limit` ≤ 200 (default 50). With `near`, items carry `distance_km`. |
  | GET | `/v1/events/{id}/context` | gains `weather`: the record nearest `time.start` within ± 3 h at the event's airfield or port (else the nearest site within 25 km), or null |
  - `/v1/status` site rows gain `weather: {assessment, flight_category, wind_kt, visibility_m, observed_at} | null`.
- **MCP** (read-only): `get_weather(airfield | port | event_id | near, at?)`. `explain_event` gains a "Weather at event time" section: conditions, assessment, and a one-line verdict ("benign: weather unlikely to explain the disruption" / "marginal: weather may have contributed, not conclusive" / "severe: weather may explain it").
- **A2A:** skill `get_weather`; text parser adds `weather at EKCH`, `weather at port FIHEL`, `weather for evt_…`.
- **Alerts app:** board site rows show a weather chip (assessment colour, wind, visibility); the event detail shows a "Weather at event time" line. Both via the public API.
- **Limits:** METAR is hourly and only at airports with a station; Open-Meteo current values are model-based, not measured; ERA5 is ~31 km reanalysis without visibility, so fog cannot be ruled out for backtest events; this is not an aviation weather briefing.

## 5. Plan and task board
Approved 28 Nov.

**Demo path (never cut):** T01 → T02 → T04 → T05 → T06 (backtest) · T03 → T07 (live feed from public APIs) · T09 → T11 → T13 → T14 (alert fires).
**Cut order when behind (first cut first):** T14 Slack/email channel (keep UI feed) → T10 Sentinel-1 (keep S2) → MCP tools beyond `query_events`/`explain_event` → T07 live detection on the in-room feed (show the feed on a map only).

| ID | Task | Depends on | Spec | Status | Notes |
|---|---|---|---|---|---|
| T00 | Data-source spike: adsb.lol history for 2025 closure dates, live APIs, OpenSanctions aircraft, CDSE access | – | [research](docs/research/data-sources.md) | done | backtest = adsb.lol heatmap slots via Range requests; live = adsb.fi primary, adsb.lol fallback |
| T01 | Skeleton: `pyproject` (uv), package layout, Pydantic `Event` model per §4.2, ULID, Parquet event store (append/query with Polars), config | – | T01 | done | 67 tests pass; orchestrator fix: pytest asyncio loop-scope line in pyproject |
| T02 | Historical ADS-B ingest → normalized state-vector Parquet (icao24, t, lat, lon, alt, gs, track, callsign, squawk, nic, nacp) for airport radius + dates | T00, T01 | T02 | done | T02a decoder+plan, T02b Range download. Copenhagen replay available with one baseline week. The core plan is 123 slots and about 2.34 GB. A transient HEAD disconnect can abort a fetch that can be resumed. |
| T03 | Live ADS-B ingest from public APIs (adsb.lol, airplanes.live) by point/radius → same schema | T01 | T03 | done | 61 tests; smoke run vs adsb.fi LKPR: 14 rows |
| T04 | Track segmentation + manoeuvre features: holding, go-around, diversion per airfield | T02 | T04 | done | T04a+T04b. The current replay detected 3 airframes holding and 3 diversions in the 18:00 UTC hour at EKCH on 22 Sep. |
| T05 | `airport_disruption` detector: hourly metrics, hour-of-week baseline, score/confidence, event emission | T04 | [T05](specs/T05-airport-disruption.md) | done | 21 detector tests passed. Copenhagen replay emitted one event at 19:00–22:00 UTC with 0 movements vs 43 expected at the peak hour. Orchestrator bound the REST baseline reader to the configured data directory. |
| T06 | Backtest: CPH, MUC, BRU/LGG, VNO closures → events + metrics (hit rate, signed onset difference, false alarms/day) | T05 | [T06](specs/T06-backtest.md) | done | 12 tests passed. First run (first machine): 1/1 evaluable. Rerun on full data: see §3. |
| T07 | Live runner: rolling-window detection on live feed → store → webhook dispatch | T03, T05, T09 | [T07](specs/T07-live-runner.md) | done | Orchestrator fix: `_stop` set before use (startup crash). T07b: `--demo-replay XX-SYN01` emits a labelled synthetic event inside the layer process, so the webhook fires; fast shutdown. |
| T08 | OpenSanctions aircraft → watchlist table + `watchlist_flight` detector | T02 | T08 | done | real watchlist: 343 rows, 201 with icao24; synthetic replay XX-SYN01 + guard verified |
| T09 | Evidence store: track GeoJSON + sha256, served files | T01 | T09 | done | 19 tests; golden sha256 reproduced |
| T10 | Copernicus chips: Sentinel-2 (and S1) airfield chip at event time via CDSE → evidence | T09 | T10 | done | Phase 1 (S2 best chip); S1 + pairs = phase 2; smoke EKCH: 24 Sep scene, 5.5% cloud, cache hit on rerun |
| T11 | REST API + webhooks (subscriptions, HMAC, retries) | T01, T09 | T11 | done | T11a REST + T11b webhooks (HMAC, 4 attempts); smoke: 500 then 200, HMAC verified |
| T12 | MCP server (5 tools) on the shared query module | T11 | [T12](specs/T12-mcp-server.md) | done | Slashless streamable HTTP endpoint. Follow-up: Host allowlist via env (default off, API key still required); empty query returns a text block. |
| T13 | Alerts app backend: own subscriptions (target, rule, channel), webhook receiver, matching, alert feed | T11 | [T13](specs/T13-alerts-backend.md) | done | Alerts and layer REST suite: 137 passed. Real replay verified one alert and the coverage evidence proxy. Orchestrator added `src/alertsapp` to the wheel package list. |
| T14 | Alerts app UI: subscriptions, alert feed, evidence view with track map; Slack channel | T13 | [T14](specs/T14-alerts-ui.md) | done | Same-origin UI on the existing service. |
| T15 | Demo script, pitch metrics, limits slide inputs | T06, T14 | – | done | T15a: verified runbook + `scripts/demo_*.py`. T15b: `docs/pitch/PITCH.md` with final backtest numbers, limits, Q&A; RUNBOOK backtest section; `docs/pitch/PITCH_NUMBERS.md` + `docs/pitch/results/`. Rolling controls: EKCH 1 false alarm / 4 days (DST shift on 26 Oct, confirmed). LKPR baseline prepared for 28 Nov (2 weeks) and 29 Nov 09–17Z (1 week; 22 Nov not in archive); live rehearsal polled adsb.fi OK. T15c: `scripts/pitch_chart.py` + charts. Orchestrator fix: test count in PITCH.md. Optional: DST fix (local-time baseline alignment). |
| T16p | A2A text/data request parser (pure) | – | [T16](specs/T16-a2a.md) | done | 20 tests; strict data-part validation (see spec Deviations) |
| T16a | A2A server: Agent Card, `/a2a`, skills `query_events` + `explain_event`, data and text requests | T11, T12 | [T16](specs/T16-a2a.md) | done | §4.4. 541 tests; golden MCP test passes on old and refactored server. Card: watch, streaming, push off until T16b. Data-part numbers come back as floats (protobuf). |
| T16b | A2A `watch` skill: streaming + push notifications, fed by new events | T16a, T07 | [T16](specs/T16-a2a.md) | done | Dispatcher listener (a raising listener can't block webhooks); push retries 0/1/4/16 s, pending cap 1000; TTL + watch cap. |
| T16c | Scripted A2A customer agent + runbook section | T16a, T16b | [T16](specs/T16-a2a.md) | done | `scripts/demo_a2a_customer.py` (push / stream). Orchestrator e2e verified, see §3. |
| T17 | Dev/Customer console: recording proxy, A2A/MCP/REST/webhook/data UI, shallow customer view | T11, T12, T13, T16 | [T17](specs/T17-dev-console.md) | done | T17a server (53 tests), T17b shell + layer tabs + customer, T17c A2A/MCP/Traffic (32 JS tests). One fix round after a headless-browser check. Orchestrator fix: `src/devconsole` + static in pyproject wheel. Open: A2A Tasks action buttons wrap; v1 push-config-set params are a guess (button marked experimental). |
| T18 | Schema v1 core: domain `maritime`, `watchlist_vessel`, subject mmsi/imo/name/flag/port, store columns (old files still read), EventFilter domain/port/mmsi/imo through REST/MCP/A2A filter parsing | – | [T18](specs/T18-schema-v1.md) | done | §4.5. 51 new tests; full suite 869 passed, 5 skipped. Old Parquet read via `missing_columns="insert"` (tested with a hand-built v0 file; no real event files on this machine) |
| T19 | Site registry (`data/sites.json`), airfield catalog (OurAirports) + port catalog, REST airfields/ports GET/POST/DELETE/catalog | T18 | [T19](specs/T19-site-registry.md) | done | 75 new tests; catalog 754 EU airfields, 17 ports (8 seeded). Live smoke: POST EFHK/FITKU 201, DELETE 204. Orchestrator fix: dropped duplicate `src/devconsole/static` force-include in pyproject (wheel build failed since T17) |
| T20 | Live runner + detectors use the registry (dynamic airfield set, no restart) | T19 | [T20](specs/T20-dynamic-airfields.md) | done | Suite 919 passed. Live smoke (adsb.fi): POST EFHK → polled next cycle (12 rows), skipped `no_baseline`; DELETE → polling stops; SIGINT 0.43 s. `--airfield` now only seeds the registry (RUNBOOK follow-up in T26) |
| T21 | Live AIS ingest (Digitraffic) → vessel-state Parquet + static metadata | – | [T21](specs/T21-ais-ingest.md) | done | 71 tests. Smoke vs Digitraffic: 1081 positions + 968 static rows first poll; incremental `from` ~515 rows/cycle; status `data/status/ais_ingest.json` |
| T22 | Vessel watchlist (OpenSanctions maritime: sanction + shadow fleet) | – | [T22](specs/T22-vessel-watchlist.md) | done | 32 tests. Real build: 5795 rows / 5772 entities (4876 sanction, 896 shadow); GEFEST (mmsi 273272850) matches. `data/vessel_watchlist.parquet` built here |
| T23 | `watchlist_vessel` detector + port status computation | T18, T19, T21, T22 | [T23](specs/T23-watchlist-vessel.md) | done | 32 tests (guard: 6 h visit gap + 24 h continuation horizon). Real AIS snapshot, 17 ports: 0 events at 12 nm, 18 real sanctioned/shadow tankers at 30 nm (approach zones, e.g. DOZOR at FIKTK, GELIOS/NERO at FISKV) |
| T24 | Live runner maritime loop, vessel demo replay, `GET /v1/status`, MCP `get_status`, A2A text additions | T20, T23 | [T24](specs/T24-live-maritime-status.md) | done | T24a: AIS thread in the layer, `--no-ais`, `--demo-replay-vessel`, 19 tests. Live smoke: synthetic event webhooked; runtime zone XXGOF (30 nm) caught 3 real shadow-fleet tankers (GELIOS, NERO, KHRIZOLIT) → signed webhooks; SIGINT ~1 s. T24b: `/v1/status` (10 s cache), MCP + A2A `status`, `count_by`; smoke FIHEL 46 vessels |
| T25 | Alerts app: port/vessel targets, maritime rendering, live monitoring board; dev console Sites | T19, T24 | [T25](specs/T25-monitoring-board.md) | done | T25a: board (Leaflet/OSM, canvas fallback), `/api/sites` proxy, seed top-up (5 rules), subscription filter re-sync incl. watchlist_vessel; 84 py + 8 JS tests. T25b: console Sites tab; 64 py + 38 JS tests. Suite 1011 passed. Headless browser check still open (no Chromium on this Mac) |
| T26 | Runbook, pitch, state update for live sites | T25 | – | done | RUNBOOK "Live sites demo" section + stale `--airfield`/rules_total lines fixed; PITCH §12 maritime story, metrics, demo beat, limits |
| T27 | Demo polish: sticky board map, one feed row per event, port alert state on watchlisted_now, flag chip, branding; console SIGINT hang, `--port`, uncapped chips | T25 | [T27](specs/T27-demo-polish.md) | done | Headless check: grouped feed ("Matched: …"), group ack, sticky map, 0 console errors; console exits ~3 s after SIGINT with SSE open. Suite 1020 passed, 5 skipped; JS 57 |
| T28 | Facilities data: Overpass client (retry, mirrors), OSM tags → Facility normaliser (CZ operator rules, speciality inference, description, helipad join), build CLI → `data/facilities.parquet`, `FacilityStore` query module | – | [T28](specs/T28-facilities-data.md) | in progress | §4.6; spec approved after 2 review rounds; split into part 1 (model/store) + part 2 (overpass/normalise/build) |
| T28b | Background ring fetch for sites added at runtime | T28 | [T28](specs/T28-facilities-data.md) | approved | §4.6 |
| T29 | Facilities exposure: REST `/v1/facilities*`, `/v1/events/{id}/context`, MCP `find_facilities` + `get_event_context`, explain "Nearby responders", A2A skill + text | T28 | [T29](specs/T29-facilities-api.md) | approved | §4.6; waits on T28 code |
| T30 | Alerts app: "Nearby responders" panel, board facilities layer | T29 | [T30](specs/T30-facilities-ui.md) | implemented | §4.6; spec approved after 2 rounds. Alerts pytest 134 passed, 1 skipped; node 33 passed (fake layer). Browser check vs real layer pending T29 |
| T31 | Live positions REST: `/v1/live/aircraft`, `/v1/live/vessels` (latest per object, watchlist flags) | – | [T31](specs/T31-live-positions-api.md) | done | §4.7 |
| T32 | Alerts board "Flights" + "Ships" layers via same-origin proxy | T31 | [T32](specs/T32-live-positions-board.md) | done | §4.7 |
| T33 | AISStream.io ingest (websocket, PT port boxes) → shared vessel Parquet; PT ports in catalog; `aisstream` feed in status | – | [T33](specs/T33-aisstream-ingest.md) | done | §4.7 |
| T34 | LifeGuard landing page with mocked diversion demo (`landing/index.html`) | – | – | done | User pivot 28 Nov: pitch landing + mock EFB demo (heart attack, LPPT vs LPFR, hospital capability, HEMS range, airport holding). Orchestrator-written (pitch asset, not layer code; no spec round, user time pressure). Headless check desktop + 400 px: 0 JS errors, no overflow |
| T35a | Hazards store side: model, geometry (pure Python), `HazardStore` (order, keyset cursor, coverage), testing helpers | – | [T35](specs/T35-hazards-data.md) | done | §4.8; spec approved (reviewer round 1 + orchestrator round 2). 32 tests; full suite 1587 passed, 5 skipped |
| T35b | Hazards fetch side: EFFIS `modis.ba.poly.month` + GDACS + CEMS-RM fetchers, normaliser, `python -m seclayer.hazards fetch`, live-runner thread `--no-hazards`, `hazards` status feed | T35a | [T35](specs/T35-hazards-data.md) | done | §4.8; 113 tests; full suite 1688 passed, 5 skipped. Real fetch 33 s: 346 records (EFFIS 325 burnt areas, GDACS 14 floods, CEMS-RM 7); 4 active (floods IT/HR/SI); no European GDACS wildfires now. WF fixtures synthetic (noted) |
| T36a | Hazards REST `/v1/hazards*`, context `hazards`, MCP `find_hazards`, explain "Nearby hazards" | T35a | [T36](specs/T36-hazards-api.md) | done | §4.8; spec approved (reviewer round 1 + orchestrator round 2). tests/api + tests/a2a 429 passed (A2A golden explain unchanged); full suite 1626 passed, 5 skipped |
| T36b | Hazards A2A skill `find_hazards` + text phrases | T36a | [T36](specs/T36-hazards-api.md) | done | §4.8; A2A 176 passed (63 old parser tests unchanged, golden explain unchanged); full suite 1750 passed, 5 skipped |
| T37a | LifeGuard landing hazard chip (default off), scenario Monchique wildfire zone, degraded ranking | – | [T37](specs/T37-hazards-ui.md) | done | §4.8; spec approved after 2 rounds. 4 tests; headless (system Chrome) 1280 + 400 px: 0 JS errors, no overflow. STEMI t=1: chip off LPFR 65 vs LPPT 71; on LPFR 75 → LPPT |
| T37b | Alerts board "Hazards" layer + event detail "Nearby hazards" via proxy | T36 | [T37](specs/T37-hazards-ui.md) | done | §4.8. Alerts pytest 200 passed, 1 skipped; node 70 passed; headless vs fake layer 25/25; orchestrator e2e vs real layer + real data: 333 hazards drawn, 0 JS errors |
| T38 | LifeGuard "IRIS² link" chip (simulated EU secure-satellite delivery: map link + Delivery card, ranking unchanged) + PITCH.md §13 | – | [T38](specs/T38-iris2-link.md) | done | User ask 29 Nov "add IRIS² to the project", option B (pitch + landing only, no Contract change). IRIS² not in service (~2030), no API: everything labelled simulated. Spec approved by orchestrator (no separate reviewer, deadline). 9 static tests (landing 13 passed); headless system Chrome 1280 + 400 px 36/36: ranking identical chip on/off for all conditions, 0 JS errors, no overflow |
| T39 | Weather data: `seclayer.weather` (model, assessment rule, METAR + Open-Meteo + ERA5 fetchers, `WeatherStore`), `fetch`/`backfill` CLI, 10-min live thread `--no-weather` | – | [T39](specs/T39-weather.md) | done | §4.9; user ask 29 Nov, option 1; minimal tests (user). 21 tests. Real fetch: METAR 7 airfields + Open-Meteo 8; EKCH marginal (ceiling 1400 ft, MVFR). Backfill: 5 stored events all <5 days old → ERA5 skipped (no backtest events in `data/events` on this Mac) |
| T40 | Weather exposure: REST `/v1/weather`, context `weather`, status site `weather` + `weather` feed, MCP `get_weather`, explain "Weather at event time", A2A skill + text | T39 | [T39](specs/T39-weather.md) | done | §4.9. api+a2a+weather 527 passed; full suite 1793 passed, 5 skipped. Smoke on real data: `/v1/weather` 15 sites, status feed + site weather OK; context `weather` null (no stored event within ± 3 h, no ERA5 rows on this Mac) |
| T41 | Alerts app: board weather chip per site, event detail weather line (status + context pass-through, no new proxy) | – | [T39](specs/T39-weather.md) | done | §4.9. node 78 passed, alerts pytest passed (1 skip); fake data only, real check after T40 |

## 6. Repo map
- [CLAUDE.md](CLAUDE.md): project context, Contract, current state, task board.
- [ORCHESTRATOR.md](ORCHESTRATOR.md): how the main agent runs subagents.
- [docs/ideas/](docs/ideas/README.md): brainstorm and parked ideas.
- `specs/`: one markdown spec per task (`T<NN>-<slug>.md`).
- [docs/deploy/DEPLOY.md](docs/deploy/DEPLOY.md): deploying the film + data-layer animation to Cloudflare Pages.
