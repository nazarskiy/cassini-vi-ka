# Demo runbook (verified 28 Nov 2026 on the dev machine)

Everything below was actually run; outputs are real (trimmed). Backtest (T06): see the Backtest section at the end.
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
  .venv/bin/python -m seclayer.live_runner --airfield LKPR --port 8210
```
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
`last_ingest_at` advancing proves the live feed is flowing. Omit `--airfield` to poll every monitored airfield.

## 2. T2: alerts app
```bash
ALERTS_LAYER_URL=http://127.0.0.1:8210 ALERTS_LAYER_API_KEY=demo-key \
ALERTS_PUBLIC_URL=http://127.0.0.1:8211 ALERTS_PORT=8211 ALERTS_DATA_DIR=$S/alerts \
ALERTS_BACKFILL_INTERVAL_S=10 \
  .venv/bin/python -m alertsapp
```
It registers its own webhook subscription with the layer and seeds 3 demo rules (EKCH disruptions, any watchlist flight, XX-SYN01). Check (T3):
```bash
curl -s 127.0.0.1:8211/api/status
# {"layer_connected":true,"subscription_id":"sub_01M8...","last_webhook_at":null,"last_backfill_at":"...","rules_total":3,"alerts_new":0,"slack_configured":false}
```
UI: open http://127.0.0.1:8211/ (HTTP 200 text/html verified by curl; not visually checked in a browser by this task).

## 3. T3: make an alert fire
**Preferred (real webhook path, T07b).** Start T1 with the in-process synthetic replay, then start T2 (the alerts app must be up and subscribed before the delay ends):
```bash
SECLAYER_DATA_DIR=$S/layer SECLAYER_API_KEY=demo-key \
  .venv/bin/python -m seclayer.live_runner --airfield LKPR --port 8210 \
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
