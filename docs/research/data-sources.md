# T00 Data-source spike

Checked on 27-28 Nov 2026. "verified" = I fetched it or ran it myself. "unverified" = taken from docs or search snippets only.
Scratch data (not in repo): `/private/tmp/claude-501/-Users-nazarskiy-Workspace-souteze-cassini-vi-ka/f53be8fb-721c-4994-a162-7345680a7582/scratchpad/t00/`

## TL;DR

- Historical ADS-B exists for every date we need (adsb.lol `globe_history_2025`, ODbL). A full day is **about 3.4 GB**, so full-day downloads for a 28-day baseline are not feasible.
- **Trick:** each daily tar starts with 48 half-hour `heatmap/NN.bin.ttf` files (about 0.8 GB per day, 10-25 MB each). They hold position, altitude and ground speed for every aircraft at a 10 s step, plus callsign and squawk. We can fetch single half-hour files with HTTP Range requests, so one event window costs 100-200 MB and one baseline slot costs about 20 MB per day. All verified.
- Live feed: use **adsb.fi opendata** (no key, 1 req/s, v3 point endpoint) as primary and **adsb.lol** as fallback (500-request quota in the headers). **airplanes.live returns 403 unless you email them.** OpenSky works but gives only 400 credits a day anonymously.
- Watchlist: OpenSanctions has only **342 Airplane entities**, all from OFAC SDN. Only about 169 have a `registrationNumber`, only 8 contain a hex that looks like an ICAO24, and none has a proper `icao24` field. Matching has to go through the registration, via the registration that adsb.lol traces carry (`r`).
- Imagery: Sentinel Hub Process API on CDSE, OAuth client credentials, 10,000 requests per month free. **The user must create an OAuth client.**

---

## 1. Historical ADS-B

### 1.1 adsb.lol `globe_history_2025`

- Repo: <https://github.com/adsblol/globe_history_2025>. Licence **ODbL 1.0** (GitHub API reports `odbl-1.0`; README says the same). Attribution and share-alike apply to derived databases. Verified.
- Download: each release is one UTC day, and the assets are plain GitHub release assets (no auth, no token). Verified (302 to `release-assets.githubusercontent.com`, Range requests work).
- Tag pattern: `v2025.09.22-planes-readsb-prod-0`. Variants: `-prod-0`, `-staging-0`, `-mlatonly-0` (mlat only, small). Both `prod` and `staging` exist for most days. The README says to ignore the smaller one. Verified.
  - Gotcha: `v2025.10.04-planes-readsb-staging-0` is a 98 MB stub. Use `prod` for that day. Verified.
  - Gotcha: the unauthenticated GitHub API allows 60 requests per hour. The releases listing needs about 10 pages (946 releases). Cache the listing. Verified (`rate_limit` showed 35 left after my run).
- Coverage: 2024-12-29 to 2025-12-30, 353 `prod` releases. Total about 1.07 TB across `prod`. A `globe_history_2026` repo also exists, with daily releases up to 2026-11-26. Verified. It is useful for a live baseline from the last weeks.
- Archive format: a tar split into 2 GB parts. Download `.tar.aa` and `.tar.ab`, then `cat aa ab | tar -xf -`. Days under 2 GB have a single `.tar`. Verified.
- Tar layout (verified by walking the tar headers with Range requests):
  1. `LICENSE-ODbL.txt`, `README.txt`, `acas/acas.csv.gz` (TCAS RA data, about 0.5 MB)
  2. `heatmap/NN.bin.ttf` for NN = 00..47 (half-hour slots, **in shuffled order, not sorted**), about 802 MB in total on 22 Sep, 829 MB on 15 Sep
  3. `traces/XX/trace_full_<icao24>.json` (XX = last two hex chars of the ICAO24). About 2.6 GB. Non-ICAO addresses look like `~281d8e`.

#### Daily sizes (prod, two parts) for the dates we need. Verified from the GitHub API.

| UTC date | GB | UTC date | GB |
|---|---|---|---|
| 2025-09-22 | 3.46 | 2025-10-24 | 3.73 |
| 2025-09-23 | 3.43 | 2025-10-25 | 3.14 |
| 2025-10-02 | 3.67 | 2025-10-26 | 3.06 |
| 2025-10-03 | 3.71 | 2025-10-27 | 3.30 |
| 2025-10-04 | 3.22 | 2025-10-30 | 3.47 |
| 2025-10-05 | 3.29 | 2025-10-31 | 3.49 |
| 2025-10-21 | 3.48 | 2025-11-04 | 3.39 |
| 2025-10-22 | 3.51 | 2025-11-05 | 3.35 |
|  |  | 2025-11-06 / 07 | 3.53 / 3.48 |

Mean prod day: 3.0 GB. All dates above have complete `prod` releases (2 assets each).

### 1.2 Heatmap files (recommended for the backtest)

Format, derived from readsb `globe_index.c` and confirmed by decoding `2025-09-22 heatmap/03.bin.ttf` (verified):

- The file is **gzip** (despite `.ttf`). Decompressed it is an array of 16-byte little-endian records `<I i i h h`: `hex`, `lat`, `lon`, `alt`, `gs`.
- The first 180 records are an index. After that, each 10 s slice starts with a marker record `hex == 0xe7f7c9d`. Its `lat<<32 | lon` is the slice start in ms since the epoch and `alt` is the interval (10000 ms).
- Position records: `lat` and `lon` in 1e-6 degrees, `alt` in 25 ft steps (`-123` = on ground, `-124` = unknown), `gs` in 0.1 kt (`-1` = invalid). The top 5 bits of `hex` are the address type, so `hex & 0xffffff` is the ICAO24.
- Info records are flagged by bit 30 of `lat` set. They carry the 4-digit squawk in the low bits of `lat` and the 8-byte callsign in `lon` plus `alt`. Verified (`N999HE`, `ENY418`).
- One 30-minute file is 10-25 MB (13 MB at 01:30 UTC, 22 MB at 19:00 UTC) and has about 700k position records for the whole world (about 9,300 aircraft at 01:30 UTC).
- **Not in the heatmap:** track/heading, vertical rate, NIC/NACp, registration, type. Holding patterns have to be derived from successive positions. Registration and type need a trace file or a hex database.
- Slot `NN` starts at `NN/2` hours UTC (slot 38 = 19:00-19:30 UTC).

How to fetch one slot without downloading the day (verified, scripts in the scratch dir `scripts/`):

1. HEAD the `.tar.aa` URL and take the `Location` redirect target (a signed URL, valid about 35 minutes).
2. Walk the tar headers with `Range: bytes=off-off+511`. Each header gives the size, and the next header is at `off + 512 + ceil(size/512)*512`. This takes about 57 requests to reach `traces/`.
3. Range-GET the file's data bytes, gunzip it and parse the records.

Spot check I ran: aircraft within 60 km of EKCH, Monday 22 Sep (event day) against Monday 15 Sep (baseline), one slot each:

| Slot (UTC) | 22 Sep | 15 Sep |
|---|---|---|
| 38 (19:00-19:30) | 25 aircraft, 1296 points | 38 aircraft, 1709 points |
| 40 (20:00-20:30) | 13 aircraft, 533 points | 41 aircraft, 1864 points |

The airport was closed from about 18:30 UTC, so the drop is visible even in this crude count. Transfer was about 5 s per 100 MB on this connection (about 20 MB/s). Each of these 4 slots cost 22-24 MB.

Gotchas:
- The heatmap is a decimated 10 s sample, so go-around and short holds are coarse but visible.
- Aircraft with non-ICAO addresses that are on the ground are dropped by readsb (see `globe_index.c`).
- Data comes from a volunteer feeder network. Coverage near an airport depends on feeders nearby. Compare against a baseline from the same receiver network, not against truth.

### 1.3 Trace JSON (for details, NIC/NACp, registration)

Source: `traces/XX/trace_full_<icao24>.json`, gzip-compressed JSON despite the `.json` name. Verified on `trace_full_ac7b8e.json` (a 33 KB file inflating to 200 KB, 1291 points).

```
{"icao":"ac7b8e","r":"N903NS","t":"C172","dbFlags":0,"desc":"CESSNA 172 Skyhawk",
 "ownOp":"AMERICAN PATROLS INC","year":"1976","timestamp":1758499200.0,
 "trace":[ [sec_after_timestamp, lat, lon, alt_ft|"ground"|null, gs_kt, track_deg, flags,
            vert_rate_fpm, {aircraft object}|null, source_type, geom_alt, geom_rate, ias, roll], ... ]}
```

- `timestamp` is the UTC day start for that file. For 22 Sep it is 1758499200 (2025-09-22T00:00:00Z). Point time = `timestamp + offset`.
- Flags: 1 stale position, 2 new leg start, 4 vertical rate is geometric, 8 altitude is geometric. Doc: readsb `README-json.md`. Verified.
- The aircraft object is **sparse** (present only on some points, roughly every few minutes). It includes `flight`, `squawk`, `category`, `nic`, `nac_p`, `nic_baro`, `sil`, `sil_type`, `rc`, `version`, `gva`, `sda`, `type`. Verified on the sample (`nic`, `nac_p`, `rc`, `sil`). So NIC/NACp per aircraft are available only from traces, and only at that sampling.
- The header gives `r` (registration), `t` (type code), `desc`, `ownOp` (operator), `year`. This is what the watchlist matching needs.
- Efficient extraction near one airport: **there is no spatial index.** Traces are keyed by ICAO24. The way to do it is the heatmap: find ICAO24s that were within X km of the airport during the window, then Range-GET only those trace files (tar offsets must be collected by walking all headers, which is about 200k+ headers, or by streaming the full day once). Realistic options:
  - Use the heatmap only for the backtest (recommended, simplest).
  - For the few days where we need NIC/NACp or registration, stream-download the full day once (about 3.4 GB) and filter, or skip registration and join the hex against a type/registration database (unverified: adsb.lol/tar1090 DB).
- `acas/acas.csv.gz` (TCAS RA events) exists per day. Not examined further.

### 1.4 Baseline window: how far back, and is it feasible

| Strategy | Download per event | Verdict |
|---|---|---|
| Full days, 28 days back | 28 x 3.4 = about 95 GB per event, about 0.5 TB for 5 events | Not feasible on a venue connection |
| Full days, event day only | 3.4 GB x 1-3 days | Possible but slow; at 100 Mbps about 5 min per day, at 20 Mbps about 25 min |
| **Heatmap slots only**: 8 slots (4 h window) on event day + the same 8 slots on 14 days earlier | 8 x 22 MB x 15 = about 2.6 GB | Feasible |
| Heatmap slots only, 28 days | about 5 GB per event | Feasible if downloaded now, before the hackathon venue |

Recommendation: baseline = the same UTC half-hour slots on the same weekday for the previous 4 weeks (4 samples), or the previous 14 days (matched on hour, pooling all weekdays). Pull it now at home, store as Parquet (a few MB per airport), and do not depend on the venue network. Use sparse airports only: reduce each slot to aircraft within about 100 km of each of the target airports and keep only that.

The slot files are global, so one downloaded slot serves every airport at once. Estimate for the full backtest: about 18 distinct event UTC dates x about 8 slots x about 22 MB = about 3 GB for event windows, plus about 4-14 reference days per date for baselines, so **about 10-30 GB total (unverified estimate)**. Run it overnight at home. Reduce each slot to the airports of interest right away and keep only Parquet.

### 1.5 Alternatives (mostly unverified)

| Source | Access | Licence | Notes |
|---|---|---|---|
| OpenSky Network REST | Anonymous works (verified: 200 and `X-Rate-Limit-Remaining: 399`) | Registration needed for more; terms say commercial or operational use needs a written licence (unverified in detail) | Credits per day: 400 anonymous, 4,000 account, 8,000 active feeder. Bbox states: 1-4 credits by area. `/flights/*` limited to 2-day intervals, batch updated nightly. `/tracks` only up to 30 days old. Not useful for a 2025 backtest. Verified from the docs page |
| OpenSky Trino / MinIO (historical state vectors) | Requires an approved account (research/academic, an application) | Non-commercial | Docs recommend it for history over 1 hour. I could not check access. Unverified. Do not plan on it for a weekend |
| airplanes.live | API returns 403 until you email contact@airplanes.live with a project description (verified); docs say 1 req/s, non-commercial | Personal non-commercial or internal business use | No bulk history confirmed |
| ADS-B Exchange | Community API on RapidAPI; history is Enterprise only (unverified, from a third-party comparison page) | Non-commercial for community | Free sample files exist on the site (unverified) |
| adsb.fi opendata | Live only | Non-commercial, cite adsb.fi | No history found |

---

## 2. Ground truth for the backtest

Times are the best reported values. Clock times are local and converted to UTC (CEST = UTC+2 until 26 Oct 2025, CET = UTC+1 after; Vilnius EEST = UTC+3 until 26 Oct 03:00, EET = UTC+2 after). **All of these come from news articles, not from the airports or Eurocontrol, and sources differ by 10-30 minutes.** Treat the start/end as +/- 30 min. I did not find an official Eurocontrol or airport NOTAM record. Unverified as official; "fetched" means I read the cited page or search extract.

| Airport | Start UTC | End UTC | Cause | Source and notes |
|---|---|---|---|---|
| EKCH Copenhagen | 2025-09-22 about 18:30 (20:30 CEST; Flightradar24 shows ops suspended 20:26 CEST) | 2025-09-22 about 22:20-22:30 (00:20-00:30 CEST on 23 Sep) | Several large drones, police: "capable operator", no suspects. About 100 cancellations, 31 diversions, 20,000 passengers | AFP via [Al Jazeera](https://www.aljazeera.com/news/2025/9/22/copenhagen-airport-shut-after-sighting-of-unidentified-drones), [Euromaidan Press](https://euromaidanpress.com/2025/09/23/drone-activity-halts-flights-in-denmark-and-norway-airports-in-copenhagen-and-oslo-were-temporarily-closed/), [Nordic Post](https://www.nordiskpost.com/2025/09/23/copenhagen-oslo-airport-closed-drone-security/). Al Jazeera: police still reported drones at 22:45 CEST (20:45 UTC). Reopening time is only in search extracts |
| ENGM Oslo | 2025-09-22 about 22:00-22:30 (00:00-00:30 CEST on 23 Sep; sources differ) | 2025-09-23 about 01:15-01:20 (about 03:15-03:22 CEST) | Drone sightings, closed airspace. Spokesperson: reopened "around 3.15am (0115 GMT)" | [Al Jazeera](https://www.aljazeera.com/news/2025/9/22/copenhagen-airport-shut-after-sighting-of-unidentified-drones) (fetched: closed "from midnight local (2200 GMT)"), [Euromaidan Press](https://euromaidanpress.com/2025/09/23/drone-activity-halts-flights-in-denmark-and-norway-airports-in-copenhagen-and-oslo-were-temporarily-closed/) (Avinor: open by 03:22), [RNZ/Reuters](https://www.rnz.co.nz/news/world/573883/drones-disrupt-flights-at-copenhagen-oslo-airports) |
| EDDM Munich, closure 1 | 2025-10-02 about 20:18 ops suspended, runways closed about 20:35 (22:18 / 22:35 CEST). First reports 18:30 UTC | 2025-10-03 about 03:00 (05:00 CEST) | Drones near the fence from 21:05 CEST and on the airport grounds from 22:10 CEST. 17 departures cancelled, 15 arrivals diverted, about 3,000 passengers | [Munich Airport press release](https://www.munich-airport.de/press-drone-sighting-at-munich-airport-35709068) (fetched, has the minute-level timeline), [Al Jazeera](https://www.aljazeera.com/news/2025/10/4/munich-airport-resumes-operations-after-more-drone-sightings-halted-flights) |
| EDDM Munich, closure 2 | 2025-10-03 about 19:30 (21:30 CEST, "restricted, then cancelled") | 2025-10-04 about 05:00 (07:00 CEST, gradual restart) | Drones again. 46 departures cancelled, 23 diverted, 12 inbound cancelled, about 6,500 passengers | Same Al Jazeera link, [Bloomberg](https://www.bloomberg.com/news/articles/2025-10-03/munich-airport-suspends-flights-again-on-fresh-drone-sightings). A second report says planes typically start at 05:00 local. Unclear. +/- 2 h |
| EBBR Brussels | 2025-11-04 19:00-20:30 (20:00-21:30 CET) and again 21:00-22:15 (22:00-23:15 CET) | 2025-11-04 about 22:00-22:15 | Drone sightings, 2 suspensions. Skeyes: no proven link between Brussels and Liège reports | [Brussels Times](https://www.brusselstimes.com/belgium/1825792/brussels-airport-shut-down-after-drone-sighting) (fetched, local times 20:00-21:30 and 22:00-23:15), [Euronews](https://www.euronews.com/2025/11/04/traffic-at-brussels-airport-temporarily-suspended-and-flights-diverted-due-to-drone-sighti), [Al Jazeera](https://www.aljazeera.com/news/2025/11/5/belgian-airports-disrupted-by-unidentified-drone-flights). One extract says both airports resumed at 23:00 CET |
| EBBR Brussels, 2nd night | 2025-11-06 about 20:20 (drone detected about 21:20 CET), brief | same night, brief | Brief disruption only. Single source | Search extract of Aviation24 / The National. Unverified. Weak as ground truth |
| EBLG Liège, 4-5 Nov | 2025-11-04 about 19:00 (about 20:00 CET) | 2025-11-04 about 20:30 reopened briefly, closed again, reopened about 2025-11-05 02:00 (03:00 CET) | Drone sightings. Cargo hub | [Brussels Times](https://www.brusselstimes.com/belgium/1825792/brussels-airport-shut-down-after-drone-sighting), [The Star/AP](https://www.thestar.com.my/news/world/2025/11/05/brussels-airport-closed-after-reported-sighting-of-drone). The 03:00 reopening is from one report only. Unverified |
| EBLG Liège, 6-7 Nov | 2025-11-06 about 20:00 (21:00 CET), several suspensions to about 00:00 UTC (01:00 CET); 2025-11-07 05:56 UTC (06:56 CET) | 2025-11-07 about 07:00 (about 08:00 CET) | Drone detected in a restricted area, 4 flights affected on the 6th; about 1 h on the 7th | [Al Jazeera](https://www.aljazeera.com/news/2025/11/7/belgiums-liege-airport-temporarily-halts-flights-after-new-drone-sighting), [Daily Maverick](https://www.dailymaverick.co.za/article/2025-11-07-belgiums-liege-airport-temporarily-halted-again-due-to-drone-sighting). 6 Nov times from one outlet. Unverified |
| EYVI Vilnius, 4-5 Oct | 2025-10-04 about 19:16 (22:16 EEST) | 2025-10-05 about 01:50 (04:50 EEST) | About 25 balloons from Belarus; traffic halted | [Espreso](https://global.espreso.tv/military-news-vilnius-airport-shuts-down-after-25-balloons-from-belarus-breach-airspace), [Bernama](https://www.bernama.com/tv/news.php?id=2474910) (airport site: until 04:30 GMT, which conflicts). Unclear end time |
| EYVI Vilnius, 21-22 Oct | 2025-10-21 evening (time not found) | 2025-10-22 morning, "over eight hours" | Balloons, about 30 flights, over 4,000 passengers | [LRT](https://www.lrt.lt/en/news-in-english/19/2727069/lithuanian-airports-shut-three-times-over-weekend-due-to-smugglers-balloons) (fetched), exact times not given |
| EYVI Vilnius, 24-25 Oct | 2025-10-24 about 17:30 (20:30 EEST, inferred date) | 2025-10-25 early morning | Balloons; Vilnius and Kaunas; 40 flights, over 6,000 passengers | LRT (fetched). Date is inferred by me; the article says "Friday" |
| EYVI Vilnius, 25-26 Oct | 2025-10-25 about 18:30 (21:30 EEST) | about 2025-10-26 00:30 UTC (about 6 h) | Balloons; about 25 flights, 3,500 passengers | LRT (fetched) |
| EYVI Vilnius, 26-27 Oct | 2025-10-26 evening (time not found) | 2025-10-27 early morning, "nearly seven hours" | Balloons; 47 flights, over 7,000 passengers | LRT (fetched) |
| EYVI Vilnius, 30 Oct | 2025-10-30 about 18:00 (shortly after 20:00 EET) | 2025-10-30 20:45 (flights resumed 22:45 EET; restrictions extended to 23:05 UTC / 01:05 EET) | Balloons; about 20 flights | [LRT](https://www.lrt.lt/en/news-in-english/19/2730510/vilnius-airport-temporarily-closes-again-over-threat-from-smuggler-balloons) (fetched). LRT says Vilnius halted 4 times in the preceding week and Kaunas once |

Gotchas:
- Closures span two UTC days. The tar day is the UTC day. Download both: e.g. Copenhagen = 2025-09-22 slots 37-47 plus 2025-09-23 slot 00-01.
- The heatmap shows traffic drops and diversions. Holding patterns happen only while the airport is still open and aircraft cannot land (the 30-60 min before the close, and on re-opening). For a closure the most visible signal is departures stopping and arrivals diverting away.
- Vilnius balloon closures are shorter and sparser. Vilnius also has a smaller traffic base (not measured), so the baseline is likely noisy. Prefer Copenhagen, Munich and Brussels as primary backtest cases.
- Nothing found from Eurocontrol for these dates. I did not look at NOTAM archives.

---

## 3. Live ADS-B (public APIs only; no RTL-SDR)

All three endpoints below return the same ADS-B Exchange v2-style JSON (`ac` list, `hex`, `r`, `t`, `alt_baro`, `lat`, `lon`, `gs`, `track`, `nic`, `nac_p`, `nic_baro`, `sil`, `rc`, `seen_pos`, `squawk`, `flight`, `dst`, `dir`, ...). Verified on adsb.lol and adsb.fi: a live query near EKCH returned 9-11 aircraft with `nic`, `nac_p`, `rc`, `sil`.

| API | Endpoint (point/radius) | Auth | Rate limit | Licence / terms | Status |
|---|---|---|---|---|---|
| **adsb.fi opendata** | `https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{nm}` (max 250 NM). `v2/lat/lon/dist` is deprecated. Also `/v2/hex/{hex}`, `/v2/registration/{reg}`, `/v2/callsign/{cs}`, `/v2/sqk/{sqk}`, `/v2/mil` | None | **1 req/s** public. 400/401/403/404/429 responses count toward the limit and can lead to a temporary IP block | **Personal, non-commercial use only; must cite adsb.fi with a link.** Contact them for commercial use or higher limits. No warranty | Verified. HTTP 200 in 37 ms. A 250 NM query over central Europe returned 192 aircraft in 116 KB at 23:05 UTC |
| **adsb.lol** | `https://api.adsb.lol/v2/point/{lat}/{lon}/{radius_nm}` (also `/v2/hex/`, `/v2/callsign/`, `/v2/reg/`, `/v2/type/`, `/v2/sqk/`, `/v2/mil`, `/v2/closest/...`). Docs: <https://api.adsb.lol/docs> | None now. The project says an API key (from feeding) is planned | Response headers show `x-ratelimit-limit: 500, 500;w=86400` and the remaining count dropped by about 1 per request, with `x-ratelimit-reset: 3342`. I read this as **about 500 requests per window per IP**. The window length is unclear (86400 s per the header, but reset counted down in about 1 h). README says limits are "dynamic based on load" | Data ODbL (same dataset as the history). API terms not found in the docs. The docs page did not render the endpoint list for my fetch tool, so endpoint names other than `point` are unverified | `point` verified: 200 in 140 ms, `cache-control: no-store`, fields include `nic`, `nac_p`, `rc`, `sil`, `rssi`. **Quota is the main risk for polling many airports** |
| **airplanes.live** | `https://api.airplanes.live/v2/point/{lat}/{lon}/{radius_nm}` (up to 250 NM) | Email contact@airplanes.live; the email must include links and a project description | 1 req/s (guide, via search extract) | Personal non-commercial or internal business use. No SLA | **Verified 403** with `{"error": "Please contact us at contact@airplanes.live..."}` for a plain curl, also with a browser User-Agent. Not usable until approved. Not recommended for a weekend |
| **OpenSky REST** | `https://opensky-network.org/api/states/all?lamin=&lomin=&lamax=&lomax=` | Anonymous works. OAuth2 client credentials for accounts (token valid 30 min) | Anonymous 400 credits per day, account 4,000, active feeder 8,000. An area up to 25 sq degrees costs 1 credit, 25-100 costs 2. Anonymous time resolution 10 s | Written licence needed for commercial or operational use (unverified in full text) | Verified: anonymous bbox query over Denmark returned 200 with `X-Rate-Limit-Remaining: 399`. The state vector has no nic/nac_p (only `position_source` and `category`). Docs verified at <https://openskynetwork.github.io/opensky-api/rest.html> |

Latency: all three serve from their own aggregators and show `seen_pos` in seconds (typically under 1-2 s for aircraft in coverage). adsb.fi and adsb.lol answered in 40-140 ms.

Polling budget: adsb.fi at 1 req/s allows about 60 airports per minute, which is plenty. An H3 or bbox query at 250 NM covers about 460 km radius, so one request can cover several airports (use `dist` 100-250 NM, filter locally).

The coordinator said there will be no RTL-SDR, so I skipped the `aircraft.json` field list. (The live APIs above already carry the same field names as readsb `aircraft.json`, because adsb.lol, adsb.fi and airplanes.live all run readsb/tar1090.)

---

## 4. OpenSanctions aircraft

- Dataset: `sanctions` ("Consolidated Sanctions"), plus `default` (everything), both on <https://data.opensanctions.org/>. Index: <https://data.opensanctions.org/datasets/latest/sanctions/index.json>. Version at my check: `20261127194704-myu` (updated 2026-11-27 19:47). Verified.
- Bulk files for `sanctions` (verified from the index): `entities.ftm.json` (FollowTheMoney entities, JSON lines, 384 MB), `targets.simple.csv` (83 MB), `targets.nested.json` (463 MB), `names.txt` (12 MB), `senzing.json` (72 MB). URL pattern: `https://data.opensanctions.org/artifacts/sanctions/<version>/entities.ftm.json`. No key needed.
- Fastest way to get aircraft: stream the 384 MB `entities.ftm.json` through `grep '"schema":"Airplane"'`. That ran in 6 s here and wrote 342 lines (about 250 KB). Verified. Do not store the 384 MB file. `default` has the same 342 Airplane entities.
- Licence: **CC BY-NC 4.0**. Commercial use needs a paid data licence. Source: <https://www.opensanctions.org/datasets/sanctions/> (fetched). Fine for a hackathon prototype. State it in the pitch.
- Updates: coverage field says four times a day (01:00, 07:00, 13:00, 19:00); the page text says "once a day". Unclear.

### Contents (verified, 342 entities)

- All 342 come from `us_ofac_sdn` (via `us_trade_csl`). **No EU, UK or Ukrainian aircraft entries are in this dataset.** The EU list in OpenSanctions has no Airplane entities.
- Programs: US-IRAN 111, **US-RUSHAR 90**, US-TERR 58, US-VEN 55, US-NK 16, US-BRUS 5, US-CYB 3, US-NON-PROLIF 2, US-NARCO 1, US-UKRRUS-REL 1.
- Property coverage: `name` 342 (always the tail number or a name), `model` 342, `programId` 342, `sourceUrl` 342 (OFAC detail page), `serialNumber` 326, `buildDate` 245, **`registrationNumber` 169**, `country` 5. No `icao24`, `icaoCode` (mode-S) or `callSign` property exists in these records.
- Usable for matching:
  - By registration: about 169 have `registrationNumber`; the `name` of nearly all 342 is a tail-like string (some are aircraft names such as "Bourkhan"; in that case the registration is in `registrationNumber`, e.g. M-IABU). Of the 90 Russia-programme entries, 88 have a registration. Prefixes: RA 75, RF 10 (RF-xxxxx is Russian state/military, unlikely to appear with a civil `r`).
  - By hex: only **8** entries have a value that looks like a 24-bit hex in `registrationNumber` (e.g. M-SAAN has 424B32, VP-CSP has 400065, RF-82041 has 154079). Verified. That is a lookup key in the ICAO24 field. I did not check they match the ICAO24 allocation.
  - So the primary join is **registration (from adsb.lol live `r` field or trace `r`) against `registrationNumber` or `name`**. To get ICAO24 from a registration you need an external DB (the tar1090 / adsb.lol aircraft DB, or ICAO24 derived from US N-number by algorithm; for other countries a lookup table). Unverified. This is the main watchlist gotcha.
- Other open aircraft lists (unverified, not checked): the EU Regulation 833/2014 annex of Russian-registered aircraft banned from EU airspace, and national airline bans.

OFAC's own SDN list (public domain) would be the primary source: `https://www.treasury.gov/ofac/downloads/sdn.xml` returned a 302 for me. Unverified beyond that.

---

## 5. Copernicus Data Space Ecosystem (CDSE)

### Access

- Account: free registration at <https://dataspace.copernicus.eu>. **The user must create it.**
- OAuth client (verified from docs, steps unverifiable without login): in the Dashboard (<https://shapps.dataspace.copernicus.eu/dashboard/>) go to User Settings, then OAuth clients, then Create. Copy client id and secret (the secret is shown once). Up to 10 active clients per account, optional expiry.
- Token endpoint: `https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token`, `grant_type=client_credentials`. Verified that the endpoint answers (HTTP 401 for fake credentials). Tokens are JWTs. Reuse until `exp`; the token endpoint is rate limited (429).
- Process API: `POST https://sh.dataspace.copernicus.eu/api/v1/process` with `Authorization: Bearer <token>`. Verified: returns 401 without a token.
  - Collections: `sentinel-2-l2a` (L2A, 10 m bands B02/B03/B04/B08, SCL cloud mask), `sentinel-1-grd` (needs `processing.orthorectify` and `backCoeff` options for GRD).
  - A request with `bounds.bbox`, `timeRange`, `width/height` in pixels and an evalscript returns a PNG/TIFF chip. Evalscript decides bands. Not executed (no credentials).
- Catalog search needs no credentials. Verified: `POST https://stac.dataspace.copernicus.eu/v1/search` with `collections`, `bbox`, `datetime`, `limit` returned 200.
  - Copenhagen bbox, 18-26 Sep 2025: 4 Sentinel-2 L2A scenes of tile T33UUB, cloud cover 88% (22 Sep, 10:17 UTC), 51% (20 Sep), 5% (24 Sep), 30% (25 Sep). Sentinel-1 GRD: 8 scenes, including 22 Sep 17:00 UTC (S1C, about 1.5 h before closure start) and 23 Sep 16:53 UTC.
  - So imagery near the event day can be cloudy and is acquired at about 10:20 UTC (S2) and 05:25 / 17:00 UTC (S1), not during the incident. This is a limit of the evidence, not a bug. Say so in the pitch.
- Python: `sentinelhub` 3.12.1 (PyPI, MIT; supports CDSE via `SHConfig` with `sh_base_url=https://sh.dataspace.copernicus.eu` and the CDSE token URL; config details unverified), or plain `requests` / `requests-oauthlib` (docs example verified in the page). `openeo` 0.54.0 on PyPI is the alternative (backend `https://openeo.dataspace.copernicus.eu`, OIDC, 10,000 credits per month, 12 requests/min, 2 concurrent jobs, per docs). Recommendation: plain `requests` + Process API; simplest and testable offline.

### Free quota (from <https://documentation.dataspace.copernicus.eu/Quotas.html>, fetched)

| Service | Limit for general users |
|---|---|
| Sentinel Hub APIs | 10,000 requests per month, 300 per minute, 10,000 processing units per month, 300 PU per minute, 10 OAuth clients |
| openEO | 10,000 credits per month (temporarily boosted), 12 requests per minute, 2 concurrent jobs |
| S3 / OData / STAC download | 12 TB per month; 4 concurrent connections; 20 MB/s per connection |
| Direct HTTP to COGs | 50,000 requests per month |

A 512x512 chip uses well under 1 PU per band-request, so the quota is not a concern for a demo.

---

## 6. Recommendation

| Need | Use | Why |
|---|---|---|
| **Backtest** | adsb.lol `globe_history_2025` **heatmap slots** via Range requests (Copenhagen first, then Munich, Brussels/Liège, Vilnius, Oslo) | 100-200 MB per event instead of 3.4 GB per day; verified to work |
| **Baseline window** | Same UTC slots on the 4 previous same weekdays (and optionally the previous 14 days pooled), per airport, reduced to aircraft within about 100 km of each airport and stored as Parquet | About 2.5 GB per event if downloaded naively; much less after dedup of slots shared by events. Must be pre-fetched before the venue |
| **Live feed** | adsb.fi opendata `v3` as primary (1 req/s), adsb.lol `v2/point` as fallback (about 500 requests per window), plus a short on-disk replay file from the 2026 history repo for the demo | No key, same JSON for both. No RTL-SDR needed. Keep a recorded fallback in case venue wifi fails |
| **Watchlist** | OpenSanctions `sanctions` stream-filtered to `schema == Airplane` (342, mostly OFAC) joined on registration. Add a hand-curated list of Russia-linked airframes if the pitch needs more than 90 | Small, CC BY-NC, trivial to ingest. Needs hex-by-registration join |
| **Imagery** | CDSE Sentinel Hub Process API for chips, STAC search for "what scenes exist" | Free quota is ample; STAC is open |

### Top risks

1. **Ground truth is soft.** Times come from news (+/- 30 min, a few are single-source). No Eurocontrol or airport NOTAM record was found. State this on the metrics slide.
2. **Heatmap has no track, NIC/NACp or registration.** Holding and go-around detection must be inferred from 10 s position steps. NIC/NACp (future GNSS detector) needs traces, which need a full-day (3.4 GB) download.
3. **Watchlist join is weak:** 342 aircraft, about 8 with a hex, about 169 with a registration; no EU/UK entries. The live APIs give `r` (registration) so the join works, but the list is small.
4. **Live API limits and terms:** adsb.fi and airplanes.live are non-commercial only. adsb.lol has a quota that may be only about 500 requests per window. airplanes.live is blocked until approved. The pitch cannot claim a commercial service on this data.
5. **Licences:** ODbL (share-alike on derived databases, attribution) for ADS-B history; CC BY-NC for OpenSanctions. Fine for a hackathon; flag in "honest limits".
6. **Venue network.** Pre-download all heatmap slots, the watchlist and the Sentinel chips before arriving. Signed GitHub asset URLs expire after about 35 minutes, so re-resolve the redirect for each run.
7. **Imagery rarely coincides with the incident** (cloud cover 88% on 22 Sep at Copenhagen; S2 pass at about 10:20 UTC, event in the evening). Image chips act as context, not as proof of a drone or balloon.
8. **Credentials the user must create:** a CDSE account plus an OAuth client (id and secret). Optionally an OpenSky account, and an email to contact@airplanes.live if they want that API. Nothing is needed for adsb.lol, adsb.fi, GitHub releases, OpenSanctions or the CDSE STAC search.
