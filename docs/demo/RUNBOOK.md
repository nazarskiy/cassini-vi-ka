# Demo runbook (verified 28 Nov 2026 on the dev machine)

Everything below was actually run; outputs are real (trimmed). Backtest (T06): see the Backtest section at the end. A2A customer agent (T16): see the last section.
Three terminals: **T1** layer + live runner + MCP (port 8210), **T2** alerts app (port 8211), **T3** presenter commands.
Ports 8210/8211 were free; the code defaults are 8000 (layer) and 8100 (alerts).

## 0. Prerequisites
```bash
cd /home/davyd/Desktop/MY_DATA/programming/tmp_project/cassini-vi-ka
uv sync                      # creates .venv; always call .venv/bin/python directly
export S=/tmp/claude-1000/demo-smoke; mkdir -p $S/layer $S/alerts   # scratch data; use ./data for the real demo
```
No `.env` is needed; everything is passed as env vars. Optional, for Sentinel-2 chips (NOT set on this machine, so chips were not tested):
`CDSE_CLIENT_ID`, `CDSE_CLIENT_SECRET`. Optional: `ALERTS_SLACK_WEBHOOK_URL` (Slack channel), `SECLAYER_INGEST_ADSBLOL_API_KEY`.

## 1. T1: layer with live ADS-B runner + MCP
```bash
SECLAYER_DATA_DIR=$S/layer SECLAYER_API_KEY=demo-key \
  .venv/bin/python -m seclayer.live_runner --airfield LKPR --port 8210 --no-ais
```
(`--airfield` only seeds the site registry now; it no longer restricts polling. The registry also holds the seed airfields and ports, so all of them are polled. `--no-ais` keeps this section aircraft-only; see "Live sites demo" for AIS.)
Presenter should see (polls every default interval, adsb.fi primary, adsb.lol fallback):
```
StreamableHTTP session manager started
live watchlist unavailable at .../watchlist.parquet ... run: python -m seclayer.watchlist build
live poll LKPR succeeded provider=adsb.fi rows=39
airport disruption skipped LKPR: no_baseline
```
`no_baseline` is expected with an empty scratch dir (no 90-day baseline built there): no live disruption event is produced, honestly. The watchlist line goes away after `python -m seclayer.watchlist build` (needs network, not run here).
Health (T3):
```bash
curl -s -H 'X-API-Key: demo-key' 127.0.0.1:8210/v1/health
# {"status":"ok","last_ingest_at":"2026-11-28T10:13:06.442377Z","events_total":0}
```
`last_ingest_at` advancing proves the live feed is flowing. Every airfield in the site registry is polled. To restrict to LKPR, `DELETE /v1/airfields/<ICAO>` for the others (see "Live sites demo"). Output from this run was captured when `--airfield` still restricted polling.

## 2. T2: alerts app
```bash
ALERTS_LAYER_URL=http://127.0.0.1:8210 ALERTS_LAYER_API_KEY=demo-key \
ALERTS_PUBLIC_URL=http://127.0.0.1:8211 ALERTS_PORT=8211 ALERTS_DATA_DIR=$S/alerts \
ALERTS_BACKFILL_INTERVAL_S=10 \
  .venv/bin/python -m alertsapp
```
It registers its own webhook subscription with the layer and seeds 5 demo rules (EKCH disruptions, any watchlist flight, XX-SYN01, watchlist vessel at any port, Helsinki port activity). Check (T3):
```bash
curl -s 127.0.0.1:8211/api/status
# {"layer_connected":true,"subscription_id":"sub_01M8...","last_webhook_at":null,"last_backfill_at":"...","rules_total":5,"alerts_new":0,"slack_configured":false}
```
UI: open http://127.0.0.1:8211/ (HTTP 200 text/html verified by curl; not visually checked in a browser by this task).

## 3. T3: make an alert fire
**Preferred (real webhook path, T07b).** Start T1 with the in-process synthetic replay, then start T2 (the alerts app must be up and subscribed before the delay ends):
```bash
SECLAYER_DATA_DIR=$S/layer SECLAYER_API_KEY=demo-key \
  .venv/bin/python -m seclayer.live_runner --airfield LKPR --port 8210 --no-ais \
  --demo-replay XX-SYN01 --demo-replay-delay-s 60 [--demo-replay-every-s 120]
# WARNING DEMO REPLAY ENABLED: synthetic watchlist_flight event for XX-SYN01 (SYNTHETIC, not a real detection) after 60 s, once
# WARNING demo replay: SYNTHETIC event(s) emitted=1 dispatched=1
curl -s 127.0.0.1:8211/api/status   # last_webhook_at set, alerts_new 2 (checked with ALERTS_BACKFILL_INTERVAL_S=600, so not backfill)
```
The layer process detects, appends to its own EventStore and dispatches the signed webhook. The event stays labelled SYNTHETIC (summary prefix, `synthetic-` run_id, source `synthetic-replay`). Off unless the flag is given. Verified 28 Nov: `last_webhook_at` 10:18:05Z, 2 alerts.

**Fallback (separate process, no layer webhook).** Replay (T08 synthetic aircraft XX-SYN01, visibly labelled SYNTHETIC) writes an event into the layer store:
```bash
SECLAYER_DATA_DIR=$S/layer .venv/bin/python -m seclayer.detectors.watchlist_flight replay --data-dir $S/layer [--allow-repeat]
# candidates=1 suppressed=0 inserted=1
# event id=evt_01M8GTAMB0... score=0.7 confidence=0.9
#   summary: SYNTHETIC: XX-SYN01 (ZZZZ; ...) fictitious aircraft, not a real sighting: 20 positions over 4 min ...
```
`--allow-repeat` is needed for a second replay. The replay is a separate process, so the layer's webhook dispatcher does not fire; the alerts app picks the event up by backfill within `ALERTS_BACKFILL_INTERVAL_S` (observed: alert created about 2 s after the replay, `last_webhook_at` stayed null). Alert row seen in `GET /api/alerts`:
`"rule_name":"Synthetic demo aircraft XX-SYN01","event_id":"evt_01M8GTAMB0...","status":"new", event.type "watchlist_flight", evidence ev1 track + ev2 watchlist_hit`.

To show the **signed webhook path** live, deliver the newest event with a correct HMAC (same format as the layer dispatcher), straight after a replay:
```bash
.venv/bin/python scripts/demo_signed_webhook.py http://127.0.0.1:8210 demo-key http://127.0.0.1:8211 $S/alerts
# evt_01M8GTBQVFBKHYNPRFHDQTTXD8 -> {"status":"processed","alerts":2}
curl -s 127.0.0.1:8211/api/status   # last_webhook_at now set, alerts_new 4
curl -s -o /dev/null -w "%{http_code}\n" -X POST -H 'X-Signature: sha256=00' -d '{}' 127.0.0.1:8211/hooks/layer   # 401 (bad signature rejected)
```
Evidence proxy: `GET /api/alerts/<alert_id>/evidence/ev1` returns 200, `content-type: application/geo+json`, `x-sha256: 8575...`. Ack: `POST /api/alerts/<id>/ack`.
A real (non-synthetic) layer-to-alerts webhook was not observed: it needs a live detection (baseline + real disruption).

## 4. MCP (official SDK client, streamable HTTP)
```bash
.venv/bin/python scripts/demo_mcp_check.py http://127.0.0.1:8210/mcp demo-key
```
Observed:
```
tools: ['query_events', 'get_event', 'explain_event', 'compare_to_baseline', 'get_evidence']
query_events: 1 item(s); first: { "id": "evt_01M8GTAMB0...", "type": "watchlist_flight", ... "score": 0.7, "confidence": 0.9, ...
explain_event:
 watchlist_flight: SYNTHETIC: XX-SYN01 ... Score: 0.7; confidence: 0.9.
 Evidence ev1: kind=track, source=synthetic-replay, sha256=6e0ae586..., Evidence ev2: kind=watchlist_hit ...
 Event evidence supports the stated detection and does not establish attribution or intent.
```
Use `127.0.0.1` in the URL, not `localhost`/other hostnames: MCP currently answers 421 for other Host values (reported by orchestrator, fix pending).

## 5. 60-second fallback if the public ADS-B APIs are down
The layer and alerts app start fine without the feed (poll failures are logged, no zeros are invented). Skip step 1's live view and do: start T1 and T2 as above, run the replay (section 3), then the MCP check (section 4). Alert plus MCP answer take well under 60 s on this machine. Say clearly that the event is a labelled synthetic replay.

## 6. Teardown
Ctrl-C in T1 and T2 (the live runner joins its worker, up to ~30 s). Then `ps aux | grep -E "seclayer|alertsapp" | grep -v grep` must be empty. Scratch data: `rm -rf $S`.

## Known issues
- `python -m seclayer.live_runner` crashed at startup (`AttributeError: 'LiveRunner' object has no attribute '_stop'`, src/seclayer/live_runner.py:74 read `_stop` before assignment). The orchestrator fixed it during this task and the stock command was re-verified (polls LKPR, health ok).
- MCP 421 for non-localhost Host headers (see section 4).
- Replay events do not trigger layer-side webhooks (separate process); only backfill or the signed-webhook helper deliver them.
- Not verified here: Sentinel-2 chips (no CDSE credentials), Slack, real watchlist build, real airport_disruption events live (no baseline in scratch dir), UI in a browser.

## Backtest (T06)
Offline; uses data already in `./data`, no network. Run 28 Nov 2026 on freshly fetched data, detector frozen, no tuning.
```bash
.venv/bin/python -m seclayer.backtest --events all \
  --control-start 2025-10-09T00:00:00Z --control-end 2025-11-07T00:00:00Z \
  --output-dir data/backtest/final     # about 10 s
```
Prints (summary): `Events: 2 hits / 3 evaluated; 1 misses, 6 excluded; hit rate 0.667`, then the control-day lines.
Outputs in `data/backtest/final/`: `events.csv`, `controls.csv`, `summary.json` (exact denominators, missing slots).
Per-day control windows (each Thursday its own window, as the live detector runs), e.g. 30 Oct:
```bash
.venv/bin/python -m seclayer.backtest --events all \
  --control-start 2025-10-30T00:00:00Z --control-end 2025-10-31T00:00:00Z \
  --output-dir data/backtest/perday-10-30
```
Same for 9, 16, 23 Oct and 6 Nov (outputs `data/backtest/perday-10-DD`, `perday-11-06`).
Pitch charts (need `uv sync --group pitch`); outputs go to `docs/pitch/assets/`:
```bash
.venv/bin/python scripts/pitch_chart.py ekch-2025-09-22 --pad-hours 1
.venv/bin/python scripts/pitch_chart.py ebbr-2025-11-04 --pad-hours 1
```
Results and caveats: `docs/pitch/PITCH.md` section 6.

## A2A customer agent (T16)
A separate customer process (`scripts/demo_a2a_customer.py`) talks to the layer only through A2A: public Agent Card, then `POST /a2a` with the a2a-sdk client. Ports: layer 8210, alerts 8211, customer push receiver 8320. Verified 28 Nov 2026 on this laptop (offline, localhost only).

**Prerequisites.** `uv sync` (the project dependency already provides `a2a-sdk`). A customer machine other than this laptop needs `pip install 'a2a-sdk[http-server]==1.3.1'` (or `uv run --with 'a2a-sdk[http-server]==1.3.1' scripts/demo_a2a_customer.py ...`); the script imports only `a2a`, `httpx`, `google.protobuf` and the stdlib.

**Only events emitted inside the layer process reach watches**, so the demo uses `live_runner --demo-replay`. The separate-process `watchlist_flight replay` and backtest CLIs write to the store but never reach the dispatcher, so they never reach A2A watches. Repeat the replay so the watch catches one (the first event may fire before the customer connects).

T1, layer (replay after 20 s, then every 45 s):
```bash
SECLAYER_DATA_DIR=$S/layer SECLAYER_API_KEY=demo-key \
  .venv/bin/python -m seclayer.live_runner --airfield LKPR --port 8210 --no-ais \
  --demo-replay XX-SYN01 --demo-replay-delay-s 20 --demo-replay-every-s 45
```
Card check (public, no key; header `X-API-Key` is needed for `/a2a`):
```bash
curl -s 127.0.0.1:8210/.well-known/agent-card.json | python -m json.tool | head -40
```
T3, customer (push mode, default):
```bash
SECLAYER_API_KEY=demo-key .venv/bin/python scripts/demo_a2a_customer.py --layer http://127.0.0.1:8210
```
Options: `--mode stream` (SSE instead of push), `--icao24 HEX6` (default `00ffee`, the synthetic XX-SYN01), `--receiver-port 8320`, `--duration-s 300`, `--max-events N`, `--no-queries`. Ctrl-C cancels the watch and prints the final state. Exit codes: 0 clean, 1 card/connect/auth failure or watch unavailable, 2 usage.
Observed (trimmed; `--max-events 2`, fresh data dir, so the queries are empty):
```
== 1. Agent Card
Security Event Layer 0.1.0 @ http://127.0.0.1:8210/a2a  streaming=True push=True  auth=apiKey(header X-API-Key)
  skill query_events - events at EKCH last 24h
  skill explain_event - explain evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC
  skill watch - watch icao24 4b1814
== 2. query_events (data part)
   -> count=0 | no events match the filter
== 3. query_events (text: "events at EKCH last 24h")
   -> count=0 | no events match the filter
== 4. guardrail ("registration XX-SYN01")
   -> TASK_STATE_INPUT_REQUIRED: I could not understand 'registration' (unknown word; ...) / Examples:
== 5. watch icao24 00ffee (push)
watch task b30b033a-... open (push -> http://127.0.0.1:8320/a2a-push); waiting for events (Ctrl-C to stop) ...
[13:05:36] EVENT evt_01M8H0QV37X8D77SZ63FX8THM9 watchlist_flight icao24=00ffee score=0.70 conf=0.90 via=push
    SYNTHETIC: XX-SYN01 (ZZZZ; synthetic demo operator) fictitious aircraft, not a real sighting: 20 positions over 4 min, ...
[13:05:44] EVENT evt_01M8H0R30112A2X8NX6M54FGHS watchlist_flight icao24=00ffee score=0.70 conf=0.90 via=push
== 6. cancel
   -> TASK_STATE_CANCELED
done: 2 distinct event(s), 0 duplicate delivery(ies)
```
Stream variant: add `--mode stream`; same event lines end with `via=stream` (observed: 1 event, `TASK_STATE_CANCELED`).

**Raw `curl` fallback** if the SDK client misbehaves on stage (always send `X-API-Key` and `A2A-Version: 1.0`):
```bash
H='-H X-API-Key:demo-key -H A2A-Version:1.0 -H Content-Type:application/json'
# query
curl -s $H 127.0.0.1:8210/a2a -d '{"jsonrpc":"2.0","id":"1","method":"SendMessage","params":{"message":{"messageId":"m1","role":"ROLE_USER","parts":[{"data":{"skill":"query_events","limit":3}}]}}}'
# watch over SSE (prints events as they arrive; Ctrl-C to stop)
curl -sN $H 127.0.0.1:8210/a2a -d '{"jsonrpc":"2.0","id":"w1","method":"SendStreamingMessage","params":{"message":{"messageId":"m2","role":"ROLE_USER","parts":[{"text":"watch icao24 00ffee"}]}}}'
# poll state / cancel (task id from the first reply)
curl -s $H 127.0.0.1:8210/a2a -d '{"jsonrpc":"2.0","id":"g1","method":"GetTask","params":{"id":"<task id>"}}'
curl -s $H 127.0.0.1:8210/a2a -d '{"jsonrpc":"2.0","id":"c1","method":"CancelTask","params":{"id":"<task id>"}}'
```
Known limits: tasks, watches and push configs live in memory in the layer process (a restart drops them; watches also end after `SECLAYER_A2A_WATCH_TTL_S`, default 3600 s, and are capped at `SECLAYER_A2A_MAX_WATCHES`, default 100); push URLs are not screened; push delivery is at-least-once (the script dedupes on `event.id`); cancel customer scripts before stopping the layer. Registration and callsign are not watch keys, only `icao24`.

## Maritime live loop and vessel demo (T24a)

(Ports 8000/8100 below are the code defaults; the earlier sections use 8210/8211.)

The layer process now runs AIS ingest (Digitraffic Marine) and the `watchlist_vessel` detector in its own thread `seclayer-ais`, next to the aircraft runner. Events go through the same store and dispatcher, so webhooks and A2A watches see them.

```bash
SECLAYER_API_KEY=demo-key uv run python -m seclayer.live_runner                       # AIS on by default
SECLAYER_API_KEY=demo-key uv run python -m seclayer.live_runner --no-ais              # aircraft only
SECLAYER_API_KEY=demo-key uv run python -m seclayer.live_runner --demo-replay-vessel --demo-replay-delay-s 20 --demo-replay-every-s 45
```
- `--demo-replay-vessel [LOCODE]` (flag alone = FIHEL) emits a labelled SYNTHETIC `watchlist_vessel` event (MMSI 999000001, summary starts `SYNTHETIC:`, run id `synthetic-...`). It shares `--demo-replay-delay-s` and `--demo-replay-every-s` with `--demo-replay`, works with `--no-ais` and without the vessel watchlist file.
- `--vessel-lookback-h` (default 6) bounds the position scan per cycle.
- One writer rule: do not run `python -m seclayer.ingest.ais` on the same `data/` while the layer runs AIS (static.parquet has a single writer). Use `--no-ais` if the standalone ingest runs.
- Needs `data/vessel_watchlist.parquet` (`python -m seclayer.watchlist.vessels`). It is re-read when its mtime changes; if missing the log shows one `vessel watchlist missing` error and ingest continues.
- Expected log lines: `DEMO REPLAY ENABLED: synthetic watchlist_vessel event for FIHEL ...`, then every 60 s `vessel detection: ports=8 candidates=0 inserted=0 suppressed=0 in 0.4 s`, and `demo replay: SYNTHETIC vessel event(s) emitted=1 dispatched=1 port=FIHEL`.
- Shutdown: SIGINT stops both threads; an in-flight HTTP request can delay it up to the request timeout.

## Live sites demo (T26): add airports and ports at runtime
Business beat: "monitor any EU airport or port in real time; sites are added and removed while the layer runs". Verified end to end on 28 Nov 2026 (real Digitraffic AIS + adsb.fi). Needs network. Ports: layer 8210, alerts 8211, console 8300.

**Prerequisites.** `data/vessel_watchlist.parquet` exists (rebuild: `.venv/bin/python -m seclayer.watchlist.vessels`; 5,795 rows / 5,772 entities, OpenSanctions maritime). Without it the layer logs one `vessel watchlist missing` error and no real vessel event can fire; use the synthetic replay below. Use the real `./data` dir for this demo (a scratch dir has no vessel watchlist).
```bash
export K=demo-key L=http://127.0.0.1:8210 H="X-API-Key: demo-key"
```

**1. T1: layer with AIS and both synthetic replays**
```bash
SECLAYER_DATA_DIR=./data SECLAYER_API_KEY=$K \
  .venv/bin/python -m seclayer.live_runner --port 8210 \
  --demo-replay-vessel FIHEL --demo-replay-delay-s 90 --demo-replay-every-s 300
```
Drop `--demo-replay-vessel ...` if you want only real detections. Do not run `python -m seclayer.ingest.ais` on the same data dir (single writer); if you do, start the layer with `--no-ais`. Expected log: `vessel detection: ports=8 candidates=... inserted=...` every 60 s, `live poll <ICAO> succeeded provider=adsb.fi` per airfield. `airport disruption skipped <ICAO>: no_baseline` is expected for airfields without history.

**2. T2: alerts app** (as section 2; it seeds 5 rules incl. "Watchlist vessel at any monitored port" and "Helsinki port activity")
```bash
ALERTS_LAYER_URL=$L ALERTS_LAYER_API_KEY=$K ALERTS_PUBLIC_URL=http://127.0.0.1:8211 ALERTS_PORT=8211 \
  ALERTS_DATA_DIR=/tmp/alerts-live .venv/bin/python -m alertsapp
```
Start it before the replay delay ends. If an old `ALERTS_DATA_DIR` exists, seeding tops up missing rules (idempotent).

**3. T3: console (optional, shows traffic)**
```bash
CONSOLE_LAYER_URL=$L CONSOLE_LAYER_API_KEY=$K CONSOLE_ALERTS_URL=http://127.0.0.1:8211 \
  CONSOLE_PUBLIC_URL=http://127.0.0.1:8300 CONSOLE_LAYER_DATA_DIR=./data \
  CONSOLE_PORT=8300 .venv/bin/python -m devconsole
```
Open http://127.0.0.1:8300/ (Sites tab) and/or http://127.0.0.1:8211/ then the **Monitoring** tab (map + one row per site, add/remove).

**4. Look at what is monitored (curl)**
```bash
curl -s -H "$H" $L/v1/status | python -m json.tool | head -60
# feeds: adsb ok + digitraffic ok (last_error null); ports e.g. FIHEL vessels_now 46, EEMUG 52; airfields aircraft_now 3-69; baseline_status no_baseline for airfields without history
curl -s -H "$H" $L/v1/ports | python -m json.tool | head -30        # 8 seed ports, radius_nm 12
curl -s -H "$H" $L/v1/airfields | python -m json.tool | head -30
curl -s -H "$H" "$L/v1/airfields/catalog?q=helsinki"             # 754 European large/medium airports (OurAirports)
curl -s -H "$H" "$L/v1/ports/catalog?country=FI&limit=20"          # 17 ports in Digitraffic coverage
```

**5. Add an airport at runtime (EFHK, Helsinki-Vantaa)**: Monitoring board > add airfield > search "EFHK" > Add. Or:
```bash
curl -s -X POST -H "$H" -H 'Content-Type: application/json' $L/v1/airfields -d '{"icao":"EFHK"}'
# 201 {"icao":"EFHK",...,"source":"catalog","radius_nm":40.0}
```
Within one poll cycle (about a minute) `/v1/status` lists EFHK with `aircraft_now` > 0 (adsb.fi). Say plainly: `baseline_status` is `no_baseline` (no history for new airfields), so there will be no disruption event for it; the board shows traffic only. Cap: 25 airfields, 50 ports (422 `site_cap_reached`); duplicate returns 409; unknown ICAO without name+point returns 404.

**6. Add the "Gulf of Finland approaches" zone (the live beat, about 1 minute to alert)**
Why: 12 nm port zones had 0 listed vessels at snapshot time; a 30 nm approach zone had 18 listed tankers across the 17 ports. Approach zones matter. On the board: add port > custom > locode `XXGOF`, name "Gulf of Finland approaches", lat 59.95, lon 25.6, radius 30 nm. Or:
```bash
curl -s -X POST -H "$H" -H 'Content-Type: application/json' $L/v1/ports \
  -d '{"locode":"XXGOF","name":"Gulf of Finland approaches","point":[25.6,59.95],"radius_nm":30}'
# 201 {"locode":"XXGOF",...,"source":"custom","radius_nm":30.0}   (point is [lon, lat])
```
Expected (observed 28 Nov): within about 1 minute (next 60 s AIS detection cycle), real `watchlist_vessel` events for sanctioned tankers GELIOS (MMSI 273124520, IMO 9308950), KHRIZOLIT (273125430, IMO 9346720) and NERO (574005510, IMO 9374868), delivered as signed webhooks; the alerts app rule "Watchlist vessel at any monitored port" creates alerts (UI feed, vessel/port subject, track evidence with sha256). Which vessels appear depends on who is in the zone at that moment; the three above are what we saw.
```bash
curl -s 127.0.0.1:8211/api/status                                          # last_webhook_at set
curl -s -H "$H" "$L/v1/events?type=watchlist_vessel&port=XXGOF&limit=5" | python -m json.tool | head -60
```
**Fallback if no real vessel is in the zone** (or AIS is down): the synthetic replay from step 1 fires `SEC-DEMO` (MMSI 999000001) at FIHEL after `--demo-replay-delay-s` and every `--demo-replay-every-s`. Summary starts `SYNTHETIC:`; say so out loud. It needs no AIS and no vessel watchlist file.

**7. Agents: MCP and A2A**
```bash
.venv/bin/python scripts/demo_mcp_check.py $L/mcp $K   # lists tools; get_status is the 6th tool
H2='-H X-API-Key:demo-key -H A2A-Version:1.0 -H Content-Type:application/json'
curl -s $H2 $L/a2a -d '{"jsonrpc":"2.0","id":"s1","method":"SendMessage","params":{"message":{"messageId":"s1","role":"ROLE_USER","parts":[{"text":"status"}]}}}'
curl -s $H2 $L/a2a -d '{"jsonrpc":"2.0","id":"s2","method":"SendMessage","params":{"message":{"messageId":"s2","role":"ROLE_USER","parts":[{"text":"events at port FIHEL last 24h"}]}}}'
# watch a vessel: parts text "watch mmsi 273124520" with SendStreamingMessage (as in the A2A section)
```
`demo_mcp_check.py` only calls `query_events` and `explain_event` (it fails on an empty store; run after an event exists); to call `get_status` use the console MCP tab, or any MCP client with tool `get_status` (no arguments).

**8. Cleanup** (events and data are kept; polling stops on the next cycle)
```bash
curl -s -X DELETE -H "$H" -o /dev/null -w "%{http_code}\n" $L/v1/ports/XXGOF        # 204
curl -s -X DELETE -H "$H" -o /dev/null -w "%{http_code}\n" $L/v1/airfields/EFHK     # 204
```
Sites live in `data/sites.json`; to reset to the seed set, stop the layer and delete that file (it is re-seeded on start). Ctrl-C T1/T2/T3.

**Limits to state:** AIS only where Digitraffic covers (Finland, Estonia, Åland, Stockholm area); no AIS history, so ports have no baseline; dark or spoofed AIS is not detected; a runtime-added airfield shows `no_baseline`; OpenSanctions maritime is CC BY-NC.
