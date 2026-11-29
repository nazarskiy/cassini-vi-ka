# Pitch source: security event layer + watchlist alerts

Single source for slides and talk track. Written 28 Nov 2026 from the repo docs and the final backtest outputs.

**How to read the numbers.** Backtest numbers are FINAL (run 28 Nov 2026, detector frozen, no tuning). Facts come from: CLAUDE.md (CL), docs/research/data-sources.md (DS), docs/demo/RUNBOOK.md (RB), specs/T05, specs/T06, backtest/ground_truth.csv (GT).

---

## 1. One-liner and 30-second version

**One-liner:** Copernicus gives you images; we give agents and analysts verified security events, with evidence.

**30 seconds:**
In autumn 2025, drones and balloons shut airports in Copenhagen, Oslo, Munich, Brussels, Liège and Vilnius. Each time, analysts pieced together what happened from news and flight maps. We built a layer that watches public ADS-B traffic at European airports, flags when an airport's traffic breaks its normal pattern, and attaches evidence: the flight tracks, a hash of each file, a coverage record and, when one exists, a Sentinel-2 image chip. People get it through a REST API and signed webhooks. AI agents get it through MCP. On top, a separate alerts app shows that anyone can build on the layer using only its public API. We backtested it on the 2025 closures and we state what it misses.

---

## 2. Concrete user

### Primary: airport or aviation security operations analyst (also fits a national watch officer)
- **Job today:** watch a mix of sources (flight maps, NOTAMs, news, partner reports) to decide whether an airport's problem is weather, technical or security related, and to write up what happened.
- **Pain:** each source answers part of the question. Nothing says "this airport's traffic is far from its normal for this hour, here are the tracks, here is what the data cannot tell you". Write-ups are manual and hard to check later.
- **The moment the product helps:** a closure starts at night. The analyst gets an alert (Slack, UI feed or webhook) for the airport on their watchlist. The alert says what changed against the baseline and links to the track file and its sha256. They open the evidence in minutes, not hours, and know which claims are supported.
- We have not interviewed users. This persona is a hypothesis from the problem, not a validated customer. Say so if asked.

### Secondary users
- **AI agents (via MCP):** an analyst's assistant calls `query_events`, `explain_event`, `get_evidence` and gets sourced answers with caveats, instead of raw images or unverified text.
- **Analysts at insurers, risk or logistics firms (hypothesis):** want a machine-readable history of airport disruptions and a baseline to compare against. Not validated.

---

## 3. Problem

- Autumn 2025: repeated airport closures in Europe from reported drone sightings and smuggler balloons. Our ground truth has 9 labelled closures at 6 airports (GT):
  - Copenhagen EKCH, 22 Sep: [Al Jazeera](https://www.aljazeera.com/news/2025/9/22/copenhagen-airport-shut-after-sighting-of-unidentified-drones). DS: about 100 cancellations, 31 diversions, 20,000 passengers.
  - Oslo ENGM, 22-23 Sep: same Al Jazeera article.
  - Munich EDDM, 2-3 Oct: [Munich Airport press release](https://www.munich-airport.de/press-drone-sighting-at-munich-airport-35709068); 3-4 Oct: [Al Jazeera](https://www.aljazeera.com/news/2025/10/4/munich-airport-resumes-operations-after-more-drone-sightings-halted-flights).
  - Brussels EBBR and Liège EBLG, 4 Nov: [Brussels Times](https://www.brusselstimes.com/belgium/1825792/brussels-airport-shut-down-after-drone-sighting).
  - Vilnius EYVI (balloons), 4 Oct: [Espreso](https://global.espreso.tv/military-news-vilnius-airport-shuts-down-after-25-balloons-from-belarus-breach-airspace); 25 Oct and 30 Oct: LRT ([25 Oct](https://www.lrt.lt/en/news-in-english/19/2727069/lithuanian-airports-shut-three-times-over-weekend-due-to-smugglers-balloons), [30 Oct](https://www.lrt.lt/en/news-in-english/19/2730510/vilnius-airport-temporarily-closes-again-over-threat-from-smuggler-balloons)).
- The data to see the effect is public (ADS-B), but there is no open, structured, evidence-backed event feed. Copernicus offers imagery, but imagery alone does not say "something happened here at 20:30".
- The gap: raw data exists; checked, citable events with provenance do not. That is what an analyst, or an AI agent, needs.

---

## 4. What we built

Only items marked done in CLAUDE.md §5. 1011 tests pass, 5 skipped, plus 46 JS tests (28 Nov, after the live-sites and maritime work, section 12).

**The layer**
- Detector `airport_disruption`: compares each hour at an airport with the same hour on previous same weekdays (default 2 weeks, 14-day window; T05). Looks at movements (drop), holds, diversions, go-arounds (spikes). Only hours with complete data can raise an event, so "no data" is not read as "closed" (T05).
- Detector `watchlist_flight`: matches aircraft against OpenSanctions aircraft entities (T08).
- Evidence per event: track GeoJSON with sha256, coverage evidence, Sentinel-2 chip from CDSE (T09, T10). S2 only; Sentinel-1 is not built.
- Event schema v0: id (ULID), type, time, location (H3 res 7), subject, score and confidence (kept separate), baseline, summary, evidence, provenance (CL §4.2).

**Access**
- REST `/v1` with API key and OpenAPI docs (events, evidence, baselines, airfields, subscriptions, health).
- Signed webhooks: HMAC-SHA256 header, 3 retries (4 attempts), at-least-once, receivers dedupe on event id (CL §4.3, T11).
- MCP at `/mcp`, read-only, 5 tools: `query_events`, `get_event`, `explain_event`, `compare_to_baseline`, `get_evidence`.

**Alerts app (separate service, public API only):** own subscriptions and rules, webhook receiver, matching, alert feed with evidence view and track map, optional Slack channel (T13, T14).

```
 adsb.lol history ---+                       +--> REST /v1 ------+
 adsb.fi / adsb.lol  |   +-----------------+ |                   |
   live APIs --------+-->| ingest (Parquet)| +--> signed webhooks +--> alerts app (own store)
 OpenSanctions ------+   |  tracks, hourly |  |                  |     rules, feed, Slack, UI
 CDSE Sentinel-2 ----+   |  features       |  +--> MCP /mcp ------+--> AI agents
                         |  detectors      |     (one layer process owns all writes)
                         |  evidence store |
                         +-----------------+
```

---

## 5. Demo script (about 4 minutes)

Source for commands: docs/demo/RUNBOOK.md. Run it once on the demo machine before the pitch. Keep the 60-second fallback ready (RB §5) in case the public ADS-B APIs or venue wifi fail.

| Time | Step | What to say and show |
|---|---|---|
| 0:00-0:30 | Problem | One slide: the 2025 closures and the ground-truth sources. |
| 0:30-1:30 | Backtest | Show the T06 result table (section 6): 2 hits of 3 evaluated, 6 excluded. Say the sample is small, read the limits aloud. Show the chart `docs/pitch/assets/ekch-2025-09-22_movements_per_hour.png`: movements 1, 0, 0 at 19, 20, 21 UTC vs 42, 43, 37 expected. Second chart: `ebbr-2025-11-04_movements_per_hour.png` (0 vs 27.5 expected at 19 UTC). Commands are in the runbook (Backtest section). |
| 1:30-2:00 | Live feed | Start the layer and live runner (RB §1). Show `GET /v1/health` with `last_ingest_at` advancing: real ADS-B from the public APIs, no own receiver. Be honest: with a fresh data directory the runner prints `no_baseline` and creates no live disruption event. State whether the demo machine has a warmed-up baseline. |
| 2:00-3:00 | Alert fires | Alerts app is up and subscribed (RB §2). Run the layer with `--demo-replay XX-SYN01`. **Say plainly: this is a synthetic aircraft, labelled SYNTHETIC in the summary and run id; it exercises the real path (detect, store, signed webhook, match, alert) but is not a real sighting.** Show the alert in the UI, open the track evidence, show `last_webhook_at` set, and a bad signature rejected with 401 (RB §3). |
| 3:00-3:40 | MCP | Run the MCP check or an agent: `query_events`, then `explain_event`. Read out the caveat line: evidence supports the detection and does not establish attribution or intent (RB §4). Use `127.0.0.1` in the URL, or set the allowed-hosts env var (CL §3). |
| 3:40-4:00 | Close | Business and limits in two sentences (sections 7 and 8). |

Not verified in the runbook: UI looked at in a browser; Slack; a real (non-synthetic) layer-to-alerts webhook (needs a live detection). Do not claim them unless checked before the pitch. Sentinel-2 chip verified separately on a real event (CL §3): EBBR chip, scene 7 Nov, 0.02% cloud, 64 h after the event.

---

## 6. Metrics

### 6.1 Backtest (T06, FINAL)
Run 28 Nov 2026, `--events all`, detector frozen, no tuning on outcomes. Command and outputs: RUNBOOK "Backtest (T06)". Charts: `docs/pitch/assets/ekch-2025-09-22_movements_per_hour.png`, `docs/pitch/assets/ebbr-2025-11-04_movements_per_hour.png`.

| Metric | Value | Note |
|---|---|---|
| Closures in ground truth | 9 | 6 airports; news-sourced |
| Evaluated | 3 | enough archive coverage and a usable baseline |
| Hits / evaluated | 2 / 3 (hit rate 0.667) | hit = detector event overlaps the label window widened by 1 h each side |
| Signed onset offset per hit | EKCH 22 Sep: +30 min; EBBR 4 Nov: 0 min. Median +15 min (n=2) | positive = detector onset after the reported start; the detector works on whole UTC hours, so offsets are hour-binned; not alert latency |
| Misses | 1: EYVI 30 Oct | 3 archive-covered hours, 2 baseline-eligible, 1 control_unavailable |
| Excluded | 6 | excluded, not counted as misses; reasons below |
| Archive slots missing (event plan) | 164 of 363 half-hour slots, 14 dates | whole or most of 26-27 Sep, 2-4 Oct, 25 Oct missing |

Hit details:
- EKCH 22 Sep: event 19:00-22:00 UTC. Movements 1, 0, 0 observed at 19, 20, 21 UTC vs 42, 43, 37 expected.
- EBBR 4 Nov: event 19:00-21:00 UTC. 0 observed vs 27.5 expected at 19 UTC; 7 vs 26 at 20 UTC. 21 and 23 UTC were flagged `outage` (zero traffic treated as possible reception loss, not as closure).

Excluded events:
| Event | Reason |
|---|---|
| EDDM 2 Oct, EDDM 3 Oct, EYVI 25 Oct | no data in the adsb.lol archive |
| ENGM 22 Sep | insufficient coverage: 4 of 4 hours control_unavailable |
| EYVI 4 Oct | insufficient coverage: closure-night slots missing, 0 eligible hours |
| EBLG 4 Nov | insufficient coverage: 1 of 7 hours eligible, 5 outage. The detector did emit a candidate 18:00-19:00 UTC, but the event is not scored |

**False alarms on held-out control days.** Always quote with the denominator. Two protocols, labelled:

| Protocol | False alarms / adequately covered airfield-days | Rate |
|---|---|---|
| Strict single window, 9 Oct - 7 Nov (hours used as baseline for another control day are not counted as negatives; T06 leakage rule) | 0 / 1 (EKCH 6 Nov) | 0 per day, n=1 |
| Per-day windows (each Thursday its own window with its own 2 prior same-weekday baselines, as the live detector runs) | 1 / 4 (EKCH 16, 23, 30 Oct, 6 Nov). The one false alarm: EKCH 30 Oct 04:00-05:00 UTC, one hour, early morning | 0.25 per adequately covered airfield-day |

Notes for the slide:
- Adequate = at least 95% of non-excluded hours baseline-eligible and at least 18 eligible hours.
- Only EKCH reached that bar. No other airfield did on any control day (missing baselines, outage, control_unavailable hours). 9 Oct is inadequate everywhere because its baseline day, 2 Oct, is missing from the archive.
- Only Thursdays 9, 16, 23, 30 Oct and 6 Nov were fetched as control days. Other days in the window are empty because we did not fetch them, not because the archive lacks them.
- This is an observation on 4 days at one airport, not a rate estimate.

Rules from T06 to repeat: metrics are descriptive on a small, selected set, not a general performance estimate. Hours in the same control day are not independent samples.

### 6.2 System metrics (verified)
| Metric | Value |
|---|---|
| Automated tests | 1011 pass, 5 skipped (Python) + 46 JS tests (28 Nov) |
| Tasks done | T00-T17 and the live-sites / maritime tasks (section 12) |
| Event schema | v0, approved 27 Nov; H3 res 7; score and confidence separate |
| MCP tools | 5, read-only (RB §4 lists them) |
| Webhooks | HMAC-SHA256 signature, 3 retries (4 attempts); bad signature returns 401 (RB §3); smoke test: 500 then 200 |
| Watchlist | 342 OpenSanctions aircraft entities, 343 rows; 201 resolved to an icao24 via the tar1090-db registration-to-hex join (T08); 8 had a raw hex in OpenSanctions. Rebuilt 28 Nov with identical counts |
| Live feed | adsb.fi primary, adsb.lol fallback (airplanes.live not used: 403 until approved); LKPR polls returned 14 rows (T03) and 39 rows (runbook) |

---

## 7. Honest limits (limits slide inputs)

1. **Soft ground truth.** Closure times come from news, sources differ by 10-30 min; treat as +/- 30 min; some are single-source (DS §2). Mitigation: ask Eurocontrol or airports for official records. Offsets are hour-binned.
2. **Small sample.** 3 evaluated closures. 2 of 3 is not a rate we would defend. False alarms: 1 in 4 adequately covered airfield-days, EKCH only. Mitigation: more airports, more control days.
3. **Archive gaps.** The adsb.lol archive lacks whole days (30 Sep, 2 Oct, 14 Oct, 15 Oct), so 6 of 9 closures are excluded (164 of 363 planned half-hour slots missing). Mitigation: a second history source or our own recording.
4. **Operational disruption, not cause.** We detect that traffic broke its norm. We cannot tell a drone from a balloon from weather. Not a drone detector.
5. **Imagery rarely matches the event.** Sentinel-2 passes about 10:20 UTC; closures happen in the evening; cloud (88% over Copenhagen on 22 Sep, DS §5). Chips are context, not proof. The EBBR chip came 64 h after the event.
6. **Thin baseline.** Same hour on the previous 2 same weekdays (14 days, T05). Mitigation: longer history.
7. **Live baseline must warm up.** A fresh data directory gives `no_baseline` and no event (RB §1). Mitigation: preload history for each airport.
8. **Small watchlist.** 342 OpenSanctions aircraft entities (343 rows), mostly OFAC; 201 resolve to an icao24 through a registration-to-hex join, 8 had a raw hex. No EU or UK aircraft entries (DS §4).
9. **No own receivers.** Coverage depends on community feeders. Gaps look like silence. We mark incomplete hours and do not treat them as closures.
10. **Licences.** ADS-B history is ODbL (attribution, share-alike on derived databases). adsb.fi (live feed) is non-commercial. OpenSanctions is CC BY-NC. A commercial product needs licensed feeds (DS §6).
11. **Results are leads, not proof.** A human decides; the explain output says so.

---

## 8. Business value

- **Who pays (hypothesis):** airport and airline security teams, aviation insurers and risk analysts, national and EU agencies running watch functions, and builders of AI agents that need trustworthy event data. None validated.
- **Pricing hypothesis (not tested):** per-seat for the alerts app, plus usage-based API and MCP access for integrators. Figures to be set only after talking to users; we state none.
- **Why a platform, not a dashboard:** the same events serve a human feed, a webhook into a customer's system, and an agent over MCP. The alerts app is a second consumer built only on the public API, which is the proof. A dashboard serves one of these.
- **Path from hackathon to product:**
  1. Replace community feeds with licensed ADS-B (commercial licence) and a commercial-use sanctions feed.
  2. Official closure records for validation (Eurocontrol, airports).
  3. More detectors: `gnss_interference` (NIC/NACp per H3 cell) and `transponder_gap`. Future steps, not built.
  4. More airports and a longer baseline.
  5. Sentinel-1 chips (not built).
- Why Copernicus: free, open, and gives a before/after view of a site, so the layer can attach independent imagery as context.

---

## 9. Team fit

Fill in before the pitch. A third of the score is team fit. Do not leave placeholders.

| Name | Role in this project | Relevant experience (domain, data, security, aviation, ML, product) | Built in this event |
|---|---|---|---|
| TODO | | | |
| TODO | | | |
| TODO | | | |
| TODO | | | |

Suggested line to complete: "We are N people with experience in [..]; we chose this problem because [..]."

---

## 10. Judge Q&A prep

**1. Isn't this just Flightradar24?**
No. Flightradar shows where planes are. We turn traffic into dated events against a baseline, attach hashed evidence and provenance, and serve them to software and agents. The ADS-B is the same kind of public data; the product is the event record.

**2. How do you know it was a drone?**
We don't. We detect that airport traffic broke its norm. Cause comes from news or authorities. The explain output says the evidence does not establish cause or intent.

**3. What about false alarms?**
Reported only as false alarms per adequately covered control day, with the number of days. Current figure: 1 false alarm in 4 adequately covered airfield-days (0.25 per day), all EKCH; the strict protocol gives 0 in 1. Days with missing data are excluded from the denominator, not counted as zero. Only EKCH met the coverage bar, so this is an observation, not a rate estimate.

**4. Your hit rate is 2 of 3. Is that good?**
It is 3 evaluated closures, and 6 of 9 could not be scored because of archive gaps. We show them as excluded, not as hits or misses. We would not quote a rate before more data.

**5. Why Copernicus if images arrive days later?**
Sentinel passes are not timed to incidents. We use imagery as context (what the site looked like near the event), not as proof. Example: EBBR chip 64 h after the event, 0.02% cloud. The value is the combined record: tracks plus independent imagery plus provenance.

**6. Data licences? Can you sell this?**
Not on today's feeds. ADS-B history is ODbL; adsb.fi (live feed) is non-commercial; OpenSanctions is CC BY-NC. A product needs licensed ADS-B and sanctions data. This is a hackathon prototype on open data.

**7. Why would an agent need MCP rather than the REST API?**
REST is for software. MCP lets an assistant discover and call five read-only tools and get a plain-text explanation with caveats. Same data, same query code, no extra integration work.

**8. Is the alert in the demo real?**
The webhook path is real. The aircraft (XX-SYN01) is synthetic and labelled so. We did not observe a real non-synthetic layer-to-alerts alert in the runbook check.

**9. Who is the user, have you talked to one?**
Primary persona is an airport or aviation security analyst. We have not interviewed users this weekend; the persona is a hypothesis.

**10. What stops a state or a vendor with better data from doing this?**
Nothing structural today. Our bet is the open event schema, evidence discipline, and API/MCP-first design. A larger vendor with licensed data would have better coverage.

**11. Does it work outside the airports you tested?**
Monitored airfields are a fixed list (`/v1/airfields`). Adding one needs history for its baseline. We tested 6 airports in the backtest and used LKPR for the live smoke runs.

---

## 11. Contradictions found and their resolution

Resolved (28 Nov):
- Baseline: the code uses the median of the same UTC hour on the 2 previous same weekdays (14 days). The `window_days: 90` in the CL §4.2 schema is only an example value. Slides use 2 weeks.
- Live feed: adsb.fi primary, adsb.lol fallback (RUNBOOK verified). airplanes.live is not used. CL §2 wording is outdated.
- Watchlist: 342 entities, 343 rows, 201 with icao24 via the registration-to-hex join, 8 with a raw hex. Research doc counts are the raw OpenSanctions view.
- Onset sign: positive = detector onset after the reported start.
- Ground truth: the 9 rows in `backtest/ground_truth.csv`. The research doc lists extra Vilnius and Brussels/Liege nights that are not scored.
- False-alarm rate: final, both protocols reported in 6.1.

Still open:
- Whether the final demo machine has a warmed-up baseline for the live airfield (otherwise `no_baseline`, no live event).
- Not verified: the UI in a browser, Slack, a real non-synthetic layer-to-alerts webhook.
- Team fit table (section 9) is empty.

---

## 12. Live sites and the maritime domain (new, 28 Nov)

**Business ask:** "monitor different ports and airports in real time." The monitored set is a runtime setting, not a deployment: a site registry (`data/sites.json`) is edited through REST and picked up on the next poll cycle, no restart.

### 12.1 The story
- **Why ports.** Shadow-fleet and sanctioned tankers move through the Gulf of Finland, next to Baltic undersea cables, pipelines and ports. An analyst wants to know when a listed vessel enters a zone they care about, with evidence, not to stare at a ship map.
- **Same layer, new domain.** Events now have `domain` air or maritime and a new type `watchlist_vessel`. They use the same store, the same evidence discipline (track GeoJSON + sha256, watchlist hit), the same REST, signed webhooks, MCP and A2A. The alerts app got port and vessel targets and a Monitoring board using only the public API. This is the platform claim made concrete: a second domain without a second product.
- **Any EU airport or port, at runtime.** Airfield catalog: 754 European large and medium airports (OurAirports, public domain). Port catalog: 17 ports inside AIS coverage (Finland, Estonia, Åland, Stockholm), 8 seeded. Custom zones with any point and radius. Caps: 25 airfields, 50 ports.
- **Status for people and agents.** `GET /v1/status`, MCP `get_status`, A2A "status": feed health, vessels and aircraft now, baseline status, listed vessels in zone.

### 12.2 Metrics (verified 28 Nov)
| Metric | Value |
|---|---|
| Live AIS | Digitraffic Marine (Fintraffic, CC BY 4.0), about 1,080 vessels per snapshot |
| Vessel watchlist | OpenSanctions maritime (CC BY-NC 4.0): 5,795 rows, 5,772 entities (4,876 sanction, 896 shadow fleet) |
| Port zones at 12 nm | 0 listed vessels inside any port at snapshot time |
| Same ports at 30 nm "approaches" | 18 listed tankers inside across the 17 ports |
| End-to-end run | custom zone XXGOF (59.95 N, 25.6 E, 30 nm) added from the board: real alerts within about 1 minute for sanctioned tankers GELIOS (MMSI 273124520, IMO 9308950), KHRIZOLIT (273125430, IMO 9346720), NERO (574005510, IMO 9374868), delivered as signed webhooks to the alerts app |
| Runtime airfield add | EFHK via POST: polled on the next cycle (adsb.fi); status showed 3-69 aircraft per airfield and e.g. 46 vessels at FIHEL, 52 at EEMUG; detector reports `no_baseline` for the new airfield |
| Synthetic fallback | `--demo-replay-vessel FIHEL` emits a labelled SYNTHETIC SEC-DEMO vessel event through the real webhook path |

Read this honestly: the zone in the end-to-end run was chosen by us after the 12 nm result, and the three alerts are what was in the zone that minute. It shows the pipeline works on real data, not a detection rate.

### 12.3 Live demo beat (about 60-90 s; commands: RUNBOOK "Live sites demo")
1. Open the Monitoring board: airports and ports on a map, live counts from `/v1/status`.
2. Add EFHK from the airfield catalog: traffic appears on the next cycle. Say: no history yet, so `no_baseline`, no disruption verdict.
3. Add the custom zone "Gulf of Finland approaches" (30 nm). Say: 12 nm port zones had zero hits, approaches matter.
4. About a minute later a real alert appears for a sanctioned tanker; open the evidence (track and watchlist hit, sha256).
5. Ask an agent the same thing: A2A or MCP `status`, then `events at port XXGOF last 24h`.
6. Fallback if no real vessel is in the zone: the synthetic SEC-DEMO replay; say it is synthetic.

### 12.4 Honest limits (maritime and sites)
- AIS only where Digitraffic covers: Finland, Estonia, Åland, Stockholm area. Not all of Europe, and no open-sea coverage elsewhere.
- AIS can be spoofed or switched off; dark vessels are not detected. We see vessels that choose to broadcast.
- No AIS history, so no port baseline; `port_disruption` is reserved, not built. Maritime detection is a watchlist match, not an anomaly score.
- New airfields have `no_baseline` until history builds, so no `airport_disruption` events there.
- Zone size decides the result: 12 nm gave 0 hits, 30 nm gave 18. A zone is an analyst's choice, not ground truth.
- A watchlist hit means the listed vessel's position is inside the zone, not that it did anything wrong there. Matches use MMSI and IMO; MMSIs get reused (confidence reflects this).
- OpenSanctions maritime is CC BY-NC 4.0: commercial use needs a commercial data licence. adsb.fi live feed is non-commercial too. Digitraffic is CC BY 4.0 (attribution).
- Caps: 25 airfields (adsb.fi allows about 1 request per second), 50 ports. The site registry has one writer, the layer process.

### 12.5 Extra Q&A
**Is the tanker alert real?** Yes for the end-to-end run: real AIS positions matched to real OpenSanctions entries, through real signed webhooks. The fallback replay (SEC-DEMO, MMSI 999000001) is synthetic and labelled.
**Can I watch the Baltic / my port?** Inside Digitraffic coverage, add a port or custom zone in seconds. Outside it, no AIS feed; a commercial AIS licence would be the next step.
**Why did you pick 30 nm?** 12 nm port zones matched no listed vessel at snapshot time; ships wait and transit in the approaches. We report both numbers.

---

## 13. IRIS² secure delivery (roadmap; simulated in LifeGuard)

### 13.1 Story
- Copernicus detects (Sentinel imagery and EMS hazard zones feed our events and LifeGuard's hazard chip). Galileo positions (the aircraft positions in ADS-B come from the aircraft's own GNSS receivers; we do not process Galileo signals ourselves). IRIS² would deliver: the answer reaches the cockpit, the airline and the receiving hospital over an EU link. That is the full EU space stack in one scenario.
- Resilience: when ground networks fail or are degraded (outage, disaster, jamming of terrestrial links), a satellite path still carries the pre-alert. This fits "Space for Peace and Resilience".
- IRIS² (Infrastructure for Resilience, Interconnectivity and Security by Satellite) is an EU programme for a multi-orbit constellation with governmental and commercial services; services are expected around 2030.

### 13.2 What the demo shows
- A chip "IRIS² link" (default off, labelled simulated everywhere). On: a satellite glyph and dashed violet lines from the aircraft to the winning hospital and airport, and a Delivery card: cockpit EFB, airline operations, receiving hospital (pre-alert and ETA), ambulance or air ambulance at the winning airport. Each row reads "delivered, end-to-end encrypted".
- The ranking does not change with the chip: IRIS² is the channel, not a data source.

### 13.3 Honest limits
- IRIS² is not in service until about 2030. The link in the demo is a drawing and a text card; nothing is sent over any satellite.
- No IRIS² API exists, so there is nothing to integrate or fetch today. We claim no partnership and no access.
- Airliners already have commercial satcom and ACARS; the same message could be sent that way today. IRIS² would add a sovereign, encrypted EU option, not a new capability that does not exist.
- We do not use Galileo directly; ADS-B positions come from the aircraft's GNSS, which may include Galileo.
- The recipients and the "end-to-end encrypted" wording describe the intended design in the simulation, not a tested system.

### 13.4 Q&A
**Is IRIS² live?** No. Services are expected around 2030. The demo labels the link as simulated.
**Why not just Inmarsat or Iridium?** Those work today and an airliner can use them for this message; we would use them first. IRIS² is the roadmap option for a European, governmental-grade, resilient link. The product value (the ranked answer) does not depend on which link carries it.
**What would integration take?** A delivery adapter behind the existing webhook and A2A push: the layer already sends signed, at-least-once pushes; an IRIS² (or satcom, or ACARS) gateway would be one more subscriber. No claim of partnership; it needs access to a service that does not exist yet.
**Does the chip change the recommendation?** No. The ranking is identical with it on or off.

## 14. Weather: was it just fog? (new, 29 Nov)

### 14.1 Story
- The first question about any airport disruption is "wasn't that just the weather?". The layer now answers it on every event: `/v1/events/{id}/context` carries `weather`, and `explain_event` (MCP and A2A) has a "Weather at event time" section with a fixed benign / marginal / severe rule (CLAUDE.md §4.9).
- Live: METAR (NOAA Aviation Weather Center) at monitored airfields and Open-Meteo at ports, refreshed every 10 min. Past events: ERA5 reanalysis (Copernicus Climate Change Service, via Open-Meteo). The board shows a weather chip per site.

### 14.2 Backtest check (archived METARs, `docs/pitch/results/weather/closures_metar.md`)
- **Weather was benign at the onset of all 9 ground-truth closures** (EKCH, ENGM, EDDM ×2, EYVI ×3, EBBR, EBLG).
- **Benign for the whole closure in 7 of 9** (EKCH 22 Sep: 9999, 6–9 kt; EBBR 4 Nov: CAVOK, ≤ 16 kt; ENGM 22 Sep, EDDM 3 Oct, EYVI 4 and 25 Oct, EBLG 4 Nov: CAVOK or 9999).
- Two exceptions, shown and not hidden:
  - **EDDM 2 Oct:** CAVOK at onset; fog patches from 20:50 UTC and fog at 900 m visibility by 22:50. Weather may have prolonged the closure; it did not start it.
  - **EYVI 30 Oct (our one miss):** low cloud (ceiling 500–700 ft) with light rain, so marginal. Low cloud plausibly hid the balloons and kept traffic patterns odd.
- Both backtest hits (EKCH, EBBR) had benign weather. A traffic collapse there is not a weather signature.

### 14.3 Honest limits
- These archive METARs come from the Iowa Environmental Mesonet. The shipped backfill uses ERA5, which has no visibility, so it cannot rule out fog for past events.
- METAR is hourly and only covers airports with a station. Open-Meteo current values come from a model, not a measurement.
- The rule is a fixed heuristic, not an aviation weather briefing. Weather does not change event score or confidence. It is context for the analyst.

### 14.4 Q&A
**Do you suppress events in bad weather?** No. The weather is shown next to the event, and the analyst decides. Folding weather into confidence is the next step. It needs its own backtest first.
**Why not use Copernicus for live weather?** ERA5 arrives days late. For live conditions, METAR is the aviation standard. Copernicus ERA5 covers the history.
