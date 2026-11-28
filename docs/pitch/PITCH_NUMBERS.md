# Pitch numbers: single source of truth

Written 28 Nov 2026 (T15b). Every number below carries its denominator and the file it comes from. Nothing here is estimated. If a number is not in this file, do not quote it.

**Source files.** Copies of the small result files are in `docs/pitch/results/<run>/` (`summary.json`, `events.csv`, `controls.csv`; the local-path prefix inside `summary.json` was replaced with `<repo>`). The originals are in `data/backtest/<run>/` (gitignored). Raw ADS-B data is not copied.
Detector: `airport_disruption@0.1`, frozen defaults, 2 baseline weeks, 1 h pad (`config` in each `summary.json`). Ground truth: `backtest/ground_truth.csv` (9 rows). Scripts used for the case studies were run read-only (`run_backtest_event` with `dry_run=True`); their output matches the CSVs.

Run names used below:
- `final` = `--events all`, one continuous control window 16 Oct to 7 Nov 2025 (strict leakage rule).
- `ctl-10-16`, `ctl-10-23`, `ctl-10-30`, `ctl-11-06` = four single-day "rolling" control runs (each day gets its own two prior same weekdays as baseline, as the live system does).
- `all` (data/backtest/all, not copied): continuous window 14 to 17 Oct. Only used in the method note in section C.

---

## A. Headline numbers

1. **Closure hit rate: 2 of 3 evaluable closures** (EKCH 22 Sep, EBBR 4 Nov; miss EYVI 30 Oct). Denominator: 9 closures in the ground truth; 6 could not be scored (3 no archive data, 3 insufficient coverage, see B). Caveat: 3 is a tiny, hand-picked sample, so this is descriptive, not a performance estimate. Source: `results/final/summary.json` (`hits 2`, `misses 1`, `evaluated_events 3`, `excluded_events 6`).
2. **Onset offset: 0 and +30 min (median 15 min)** between the detector's hourly onset and the labelled closure start, over the 2 hits. It is hourly-grid resolution against news-estimated times, not alert latency (the backtest does not measure `detected_at`). Source: `results/final/events.csv` (`signed_onset_offset_minutes` 30.0 and 0.0), `summary.json` (`median_signed_onset_offset_minutes 15.0`).
3. **Peak-hour traffic collapse in both hits:** EKCH 0 movements/h vs 43 expected (20:00 UTC, 22 Sep); EBBR 0 vs 27.5 expected (19:00 UTC, 4 Nov). Expected = mean of the same weekday and hour in the 2 prior weeks (EKCH: only 1 of the 2 prior weeks had data). Source: case studies in D.
4. **False alarms, two separate lines (never merge):**
   - Adequately covered days (rolling): **1 false alarm on 4 EKCH days** (30 Oct 04:00 to 05:00 UTC), 95 eligible EKCH hours. Cause: clock-change artefact, see D.4.
   - Sub-bar days (rolling): 20 airfield-days (5 airfields x 4 days) fail the strict coverage bar (at least 18 eligible hours and at least 95%); they hold 283 eligible hours and **0 candidates**. No rate is claimed for them.
   - Source: `results/ctl-*/controls.csv`, details in C.
5. **Archive coverage is the real constraint:** of 899 distinct 30-minute slots planned for the 2025 backtest, 346 (38.5%) are `missing_in_archive`, including 4 whole days (30 Sep, 2 Oct, 14 Oct, 15 Oct). Source: `logs/fetch_*.log`, see section G.

Do not say: "detects drones", "2/3 = 67% accuracy in general", or "false alarm rate 0.25/day" without the line-1 denominators above. The detector sees the operational effect on traffic, not the cause.

---

## B. Full backtest table (all 9 closures)

Source: `results/final/events.csv`. "Truth h" = distinct UTC hours touched by the labelled closure interval; "archive h" = of those, hours with archive data; "eligible h" = of those, hours with a usable baseline and feeder reference.

| Closure id | Field | Labelled UTC window | Kind / label confidence | Truth h | Archive h | Eligible h | Status | Result | Onset offset |
|---|---|---|---|---|---|---|---|---|---|
| ekch-2025-09-22 | EKCH | 22 Sep 18:30 to 22:30 | drone / medium | 5 | 5 | 5 | evaluated | **hit** (candidate 19:00 to 22:00) | +30 min |
| engm-2025-09-22 | ENGM | 22 Sep 22:00 to 23 Sep 01:20 | drone / medium | 4 | 4 | 0 | insufficient_coverage | excluded (`control_unavailable` x4) | n/a |
| eddm-2025-10-02 | EDDM | 2 Oct 20:18 to 3 Oct 03:00 | drone / high | 7 | 0 | 0 | no_data | excluded (14 slots missing in archive) | n/a |
| eddm-2025-10-03 | EDDM | 3 Oct 19:30 to 4 Oct 05:00 | drone / low | 10 | 0 | 0 | no_data | excluded (19 slots missing) | n/a |
| ebbr-2025-11-04 | EBBR | 4 Nov 19:00 to 22:15 | drone / medium | 4 | 4 | 3 | evaluated | **hit** (candidate 19:00 to 21:00) | 0 min |
| eblg-2025-11-04 | EBLG | 4 Nov 19:00 to 5 Nov 02:00 | drone / low | 7 | 7 | 1 | insufficient_coverage | excluded (`outage` x5, `no_baseline` x1) | n/a |
| eyvi-2025-10-04 | EYVI | 4 Oct 19:16 to 5 Oct 01:50 | balloon / low | 7 | 2 | 0 | insufficient_coverage | excluded (`incomplete` x5, `no_baseline` x2; 10 slots missing) | n/a |
| eyvi-2025-10-25 | EYVI | 25 Oct 18:30 to 26 Oct 00:30 | balloon / medium | 7 | 0 | 0 | no_data | excluded (12 slots missing) | n/a |
| eyvi-2025-10-30 | EYVI | 30 Oct 18:00 to 20:45 | balloon / medium | 3 | 3 | 2 | evaluated | **miss** (no candidate) | n/a |

Truth-hour counts are computed with the backtest's own `_truth_hours` helper on the labelled windows (the CSV has no truth-hours column); archive and eligible hours are `archive_covered_hours` and `baseline_eligible_hours` in the CSV. Rule for "evaluated": at least ceil(50%) of truth hours must be baseline-eligible (`specs/T06-backtest.md`, Behaviour 5).

Summary line: 9 closures = 2 hits + 1 miss + 6 excluded (3 `no_data`, 3 `insufficient_coverage`). Excluded closures are neither hits nor misses.

---

## C. False alarms: two methods, kept separate

### C.1 Rolling controls (live-like): four single-day runs

Method: for each control day, the detector uses its own two prior same weekdays as baseline, exactly as the live system would. 6 monitored airfields (EKCH, ENGM, EDDM, EBBR, EBLG, EYVI) x 4 days = 24 airfield-days, all with 24/24 archive hours. Days: 16 Oct, 23 Oct, 30 Oct, 6 Nov 2025 (all Thursdays). Source: `results/ctl-10-16`, `ctl-10-23`, `ctl-10-30`, `ctl-11-06` (`controls.csv`, `summary.json`).

| Line | Airfield-days | Eligible hours | Candidates (false alarms) | Note |
|---|---|---|---|---|
| **Adequately covered** (at least 18 eligible h and at least 95% of non-excluded hours) | 4 (EKCH on all 4 days) | 95 (23 + 24 + 24 + 24) | **1** (EKCH, 30 Oct 04:00 to 05:00 UTC) | rate = 1 false alarm over 4 EKCH days; one airfield only |
| **Below the strict bar** | 20 (EBBR, EBLG, EDDM, ENGM, EYVI x 4 days) | 283 | 0 | not a clean negative: coverage too thin to certify; no rate is claimed |

Check: 95 + 283 = 378 = sum of `control_eligible_hours` in the four `summary.json` (94 + 96 + 93 + 95).

How to say it: "On the 4 days where we had full coverage, 1 false alarm, and we know why (clock change). On the other 20 airfield-days the data was too patchy to count as a test." Do not merge into "1 false alarm in 24 days".

### C.2 One continuous window under the strict leakage rule

Method: one control window with a rule that a control hour used as baseline for a later day cannot itself count as a negative day (T06 leakage rule). Earlier days become baseline inputs for later ones, so only the last day in each weekday chain survives.
- `final`, 16 Oct to 7 Nov: 132 airfield-days (6 airfields x 22 days), **1 adequate** (EKCH 6 Nov, 24/24 eligible), 0 false alarms; 117 eligible hours in total; 3,051 inadequate hours. Source: `results/final/summary.json` (`control_days 132`, `adequately_covered_control_days 1`, `control_eligible_hours 117`, `inadequate_control_hours 3051`, `false_alarm_candidates 0`, `observed_false_alarms_per_day 0.0`).
- `all`, 14 to 17 Oct (not copied): 18 airfield-days, 1 adequate (EKCH 16 Oct, 23 eligible h), 0 false alarms (`data/backtest/all/summary.json`).
- In `final`, EKCH 30 Oct is not scored as a negative day at all (24 of its hours are baseline samples for 6 Nov: `excluded_control_baseline_sample_hours 24` in `results/final/controls.csv`), which is why the false alarm does not appear there. The "0.0 false alarms/day" in `final` is a rate over 1 day and must not be quoted on its own.

Which number is which: the rolling runs (C.1) answer "what does the live system do day by day" (4 adequate days, 1 false alarm). The strict continuous run (C.2) answers "is there any leakage-free evidence in one window" (1 adequate day, 0 false alarms). They are different tests of different days; do not add or average them.

---

## D. Case studies (observed vs expected movements per hour)

"Expected" = mean of the same weekday and UTC hour in the 2 prior weeks. Score = how unusual (0 to 1), confidence = how sure it is real (0 to 1) as defined in `specs/T05-airport-disruption.md`. Event objects are the `airport_disruption@0.1` output of a read-only re-run (dry_run, no store write); their time window and baseline numbers match `events.csv`.

### D.1 EKCH 22 Sep 2025: hit

- Labelled closure: 18:30 to 22:30 UTC (ops suspended about 20:26 CEST), kind drone, label confidence medium.
- Event: 19:00 to 22:00 UTC, **primary metric movements_per_hour**, score 0.77, confidence 0.40 (low because only 1 of 2 baseline weeks existed: 8 Sep slots are `missing_in_archive`, 15 Sep used).
- Hourly movements, observed / expected: 18:00 22/41 (not flagged), **19:00 1/42**, **20:00 0/43**, **21:00 0/37**, 22:00 5/9, 23:00 18/3 (recovery backlog).
- Supporting: holds 3 at 18:00 and 3 at 19:00 UTC (aircraft holding, expected 0), 3 diversions at 18:00 UTC.
- Event summary text: "Movements fell to 0/h vs 43 expected at EKCH (peak 20:00 UTC, 3 h); 3 aircraft holding."
- No DST mismatch (22 Sep and 15 Sep are both CEST).
- Onset offset +30 min: the hourly candidate (19:00) starts 30 min after the labelled start (18:30). The 18:00 hour (22 vs 41) is already low but below flag level.

### D.2 EBBR 4 Nov 2025: hit

- Labelled closure: 19:00 to 22:15 UTC, kind drone, label confidence medium (two suspensions).
- Event: 19:00 to 21:00 UTC, **primary metric movements_per_hour**, score 0.748, confidence 0.567.
- Hourly movements, observed / expected: 18:00 25/38, **19:00 0/27.5**, **20:00 7/26.0**, 21:00 0/15.5 (hour classed `outage` by the detector, see below), 22:00 9/12.5.
- Supporting: 2 diversions at 19:00 and 20:00 UTC; 2 aircraft holding at 20:00. Event summary: "2 aircraft holding, 2 diversions".
- Baseline: 2 of 2 weeks used. `dst_mismatch` is set (4 Nov is CET, one baseline week, 21 Oct, is CEST), which applies a 0.85 factor to confidence. It was flagged, not corrected.
- 21:00 UTC is classed `outage` by the detector (possible feeder outage) and made ineligible, which is why 3 of 4 truth hours were eligible. Nearby EBLG (same night) was too patchy to score (B).
- Source: `results/final/events.csv` plus the re-run.

### D.3 EYVI 30 Oct 2025: miss (explained, not hidden)

- Labelled closure: 18:00 to 20:45 UTC (restrictions extended to 23:05), kind balloon, label confidence medium.
- Truth hours 18, 19, 20 (3); archive 3; **eligible 2** (19:00, 20:00). The 18:00 hour is `control_unavailable`: the detector had no usable reference feed level to separate a closure from a receiver outage, so it will not test that hour.
- Movements, observed / expected: 17:00 1/2.5, 18:00 0/3.5 (ineligible), **19:00 0/5.5** (surprise 1.59), **20:00 1/2.5** (surprise 0.39), 21:00 3/2.5 (ineligible). The flag threshold is surprise 4.0.
- **Why it was a miss:** the normal Vilnius traffic in those hours is only about 2.5 to 5.5 movements/h. The drop test requires an expected rate of at least 6 movements/h (`min_expected = 6` in `src/seclayer/detectors/baselines.py`, the `movements_per_hour` spec), so `testable` was false for every one of these hours. Observed traffic (0, 0, 1) was consistent with a closure but cannot be told apart from an ordinary quiet evening. This was checked with the numbers above, not assumed.
- Also set: `dst_mismatch` (30 Oct is after the 26 Oct clock change, both baseline weeks, 16 and 23 Oct, are before it).
- Honest framing: a movements-drop test has no power at low-traffic airports and at night. A balloon-specific signal (holds, diversions, go-arounds) did not fire either (0 observed in each).
- Related: the other two Vilnius closures were not scored at all (EYVI 4 Oct: insufficient coverage; EYVI 25 Oct: no archive data).

### D.4 EKCH 30 Oct 2025: false alarm (cause identified)

- Rolling control day (ctl-10-30), no known closure at EKCH that day. Candidate 04:00 to 05:00 UTC, **movements_per_hour**, observed 5 vs expected 34.5 (ratio 0.145, surprise 5.16), score 0.436, confidence 0.289. Source: `results/ctl-10-30/controls.csv` (`false_alarm_ids`) plus the re-run.
- **DST hypothesis: confirmed.** The European clock change was on 26 Oct 2025 (CEST to CET). Copenhagen's morning ramp-up is tied to local time, so on UTC it moved one hour later. Movements per UTC hour, 00:00 to 08:00 (read-only re-run):

  | Date (EKCH) | Clock | 03h | 04h | 05h | 06h | 07h |
  |---|---|---|---|---|---|---|
  | 9 Oct | CEST | 4 | 33 | 56 | 62 | 31 |
  | 16 Oct | CEST | 3 | 37 | 50 | 56 | 29 |
  | 23 Oct | CEST | 2 | 32 | 52 | 57 | 36 |
  | **30 Oct** | **CET** | 3 | **5** | 28 | 42 | 53 |
  | 6 Nov | CET | 4 | 6 | 32 | 34 | 62 |

  The baseline for 30 Oct was 16 and 23 Oct (both CEST): expected 34.5 at 04:00 UTC (mean of 37 and 32), observed 5. The same shift is visible on 6 Nov (6 at 04:00 UTC). The detector's `dst_mismatch` flag was set to true on every hour of 30 Oct, so confidence was reduced (0.85 factor) but the event still fired. It is flagged, not corrected: baselines are aligned in UTC by design (`specs/T05-airport-disruption.md`, DST section).
- Why 6 Nov did not fire: its baseline was 30 Oct (CET) and 23 Oct (CEST), expected 18.5 at 04:00 UTC, observed 6; no candidate was emitted that day (`results/ctl-11-06/controls.csv`).
- Implication for the pitch: a real operational weakness that we found and can name. A fix (local-time aligned baselines) is a follow-up, not done. Only 2 weekly baselines exist, so it cannot be averaged out.

---

## E. Honest limits (slide inputs)

- **Effect, not cause.** ADS-B shows the operational effect on traffic (movements drop, holds, diversions). It does not identify a drone or a balloon, a weather event, or an ATC decision. Every `summary.json` says so (`limitations`).
- **Archive gaps.** 346 of 899 planned 30-minute slots (38.5%) are `missing_in_archive`, including 4 whole days; 6 of 9 closures could not be scored because of that (B, G).
- **Small, selected case set.** 3 evaluable closures, all news-reported, hand-picked. Hit rate is descriptive. Labelled times are news estimates (label confidence low/medium/high is in the CSV). EKCH, EBBR and EBLG radii overlap, so attribution between them is uncertain.
- **Low-traffic hours.** Drop tests need an expected rate of at least 6 movements/h. Balloon closures at Vilnius are at night and fall below that (D.3).
- **Clock changes (DST).** Baselines are aligned in UTC. A clock change shifts the daily schedule by one hour and can cause a false alarm (D.4) or be a handicap in the next 2 weeks. It lowers confidence but is not corrected.
- **Thin baseline.** 2 same-weekday weeks. The EKCH hit used 1 week (confidence 0.40 for that reason). Not a 90-day baseline.
- **Hourly resolution.** Event onset is on the hour grid (offsets of 0 and +30 min include label error). The backtest does not measure alert latency.
- **Heatmap data.** Backtest data is the adsb.lol heatmap (10 s decimation, volunteer feeders, ODbL), not full-rate tracks; feeder outages can look like closures, so the detector marks hours it classes as outages as ineligible (EBBR 21:00 UTC, D.2).
- **Sentinel-2 is context, not detection.** EBBR chip: scene 7 Nov 2025 10:47:10Z (Sentinel-2C, tile 31UES), **63.79 h after the event start** (19:00 UTC on 4 Nov), cloud cover 0.02% for the tile. Optical, daytime only, revisit of days. It cannot show a drone or balloon; it gives the airfield's surroundings at the nearest clear pass. The evidence JSON states this itself. Source: `data/evidence/53/533cbbbb...json` (`gap_hours 63.79`, `cloud_cover_pct 0.02`, `scene_time`), image `data/evidence/15/15b4605c...png` (both local, gitignored). Earlier research (`docs/research/data-sources.md`): near Copenhagen on 22 Sep the best same-day scene had 88% cloud and passes at about 10:20 UTC while the event was in the evening.
- **Live feed depends on community feeders and public API terms.** Primary adsb.fi opendata (1 request/s, personal non-commercial use, must cite), fallback adsb.lol (about 500 requests per window; the rate is read from headers and "dynamic"); airplanes.live returns 403 without approval; ODbL on history; OpenSanctions is CC BY-NC. A commercial service would need new licences (`docs/research/data-sources.md`, "Live API limits and terms" and "Licences").
- **Alert demo uses a synthetic aircraft.** The alert shown in the demo is the **SYNTHETIC XX-SYN01** replay (a fictitious aircraft, summary text prefixed `SYNTHETIC`, run_id `synthetic-...`, source `synthetic-replay`). A real (non-synthetic) layer-to-alerts webhook was not observed at the time of the runbook; it needs a live detection. Say this on stage. Source: `docs/demo/RUNBOOK.md`, section 3.
- **Live detection has no backtested track record.** Live mode with an empty baseline reports `no_baseline` and produces no disruption event (RUNBOOK section 1).

---

## F. Concrete user and metric framing (suggestions only)

These are suggested framings for the deck, not market research. No customer interviews exist in the files.

- **Airport security / operations centre duty officer** (airport or national aviation authority). Question: "Is the traffic collapse and diversion pattern at my field, or at a neighbouring field, unusual right now, and is there evidence I can hand to the authority?" Metric to show: observed vs expected movements at the closure peak (EKCH 0 vs 43, EBBR 0 vs 27.5) with the evidence bundle.
- **Situational-awareness analyst (EU or NATO-style air-domain desk).** Question: "Which European airports show an anomalous operation pattern today, and which watchlist aircraft are in my airspace?" Use the platform angle: events through REST, webhooks and MCP; the alerts app uses only the public API.
- **Agent builder.** An AI agent that needs verified, evidence-backed security events instead of raw images: "Copernicus gives you images; we give agents and analysts verified security events, with evidence." (CLAUDE.md section 2.)
- Suggested honest framing of value: "An early, explainable cross-check of airfield disruption, in minutes, from open data, not a replacement for an NOTAM or the airport's own report." Avoid claims like "detect drones".
- Suggested metrics for the slide, in this order: closure hit 2 of 3 evaluable (6 not scorable); onset 0 and +30 min; false alarm 1 on 4 adequately covered EKCH days, explained by the clock change; 346 of 899 archive slots missing.

---

## G. Archive coverage facts (T02 fetch)

Source: `logs/fetch_core.log`, `logs/fetch_more.log`, `logs/fetch_stage2.log`. Counts are distinct (date, slot) pairs, taking a slot as fetched if any log shows it fetched, otherwise as missing. The `done:` lines in the logs are per-batch and repeat slots across batches (retries and re-runs), so summing them double counts; this table does not.

| Item | Value |
|---|---|
| Distinct 2025 slots planned (30-min slots, 41 distinct days) | 899 |
| fetched | 553 |
| `missing_in_archive` | 346 (38.5% of 899) |
| Whole days missing (all 48 slots) | 4: 30 Sep, 2 Oct, 14 Oct, 15 Oct |
| Largest partial gaps (missing slots per day) | 27 Sep 24, 4 Oct 24, 26 Sep 19, 3 Oct 19; 13 each on 8 Sep, 11 Oct, 25 Oct |
| 2026 slots in the stage-2 log (LKPR rehearsal, not the backtest) | 48 fetched, 16 missing (22 Nov 2026 slots 18 to 33); excluded from the 899 |
| Downloaded (sum of per-slot MB in logs) | 2025 backtest slots: 9,820.7 MB (core 1,765.4 + more 6,058.9 + stage2 1,996.4); 2026 rehearsal slots: 809.4 MB; **total 10,630.1 MB (about 10.6 GB)** |
| Stored on disk | `data/` is 241 MB (`du -sh data`); of which `data/states` 238 MB. About 2.3% of the downloaded bytes (241/10,630) |

Why the ratio: the log shows about 17 to 23 MB downloaded per slot (core run: 1,765 MB over 85 slots), while the stored Parquet keeps only per-airfield rows (EKCH, ENGM, EDDM, EBBR, EBLG, EYVI, LKPR; row counts per airfield are on each log line). Download used range requests on the release archive (`docs/research/data-sources.md`).

Effect on the backtest: the missing whole days 2 Oct (EDDM closure `no_data`), 14 and 15 Oct (a hole in baselines and control days: `all` controls show 0 archive hours for 14 and 15 Oct), and 30 Sep.

Note on the earlier board remark about 26 Sep slots 0 to 7: the logs show 19 missing slots on 26 Sep and 24 on 27 Sep. That is counted above; whether they are truly absent or a transient failure was not tested here (no fetch was run).

---

## H. Open issues and cautions for the deck writer

- The `all` run (14 to 17 Oct) is quoted from `data/backtest/all/summary.json` and not copied under `docs/pitch/results/`.
- The "Largest partial gaps" row in G lists the largest numbers from the log counts by day; the full per-day table is reproducible from the logs (the script was local only, in `/tmp`).
- The EKCH hit has confidence 0.40 only because of the missing 8 Sep baseline; it would be higher with both weeks. Do not claim "high confidence".
- The ground-truth labels (`backtest/ground_truth.csv`) are news-derived; the EKCH start "18:30" is the one used for the +30 min offset.
- If time allows: re-run the control days with a local-time-aligned baseline to remove the clock-change false alarm; this was not done (no code changes in this task).
