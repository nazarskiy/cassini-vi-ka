# Deck script: 3-minute CASSINI pitch (7 slides, English)

Format: 3:00 pitch + 5:00 Q&A (docs/pitch/JUDGING.md). PDF deck due on TAIKAI before 15:00 CET, 29 Nov 2026.
Jury: Silvia Jirásková (RIS3 manager, Prague Innovation Institute), Stefan Schneider (EUSPA), Patrik Žáček (IBM, software assessment), Adam Dvořák (Tech Horizons VC).
Sources: PITCH_NUMBERS.md (PN), PITCH.md (P), JUDGING.md (J), landing/aircraft.html (AC).
Image note: at the time of writing, only the two `docs/pitch/assets/*.png` charts exist on disk. The `docs/pitch/img/*.png` files must be created (screenshots) before export.

Rules baked in: never "detects drones"; never "67% accuracy"; the two false-alarm lines are never merged; anything simulated is said to be simulated; hypotheses are called hypotheses.

---

## A. Slides

### Slide 1: The nearest airport (0:00 to 0:32)
- **On-slide text (13 words):** "Nearest airport" crossed out. "Best airport" in its place. Small: "Which one is open? Which one can help?"
- **Visual:** full-bleed aircraft map from the simulation: aircraft, a red line to the nearest airport, a green line to a farther airport with a hospital pin. File: `docs/pitch/img/aircraft_sim.png`. Small corner tag: "Simulated scenario".
- **Speaker notes:** Start walking or speaking before the slide is read. Pause after "Nearest is not best." Say "zero movements an hour" slowly, it is the bridge to slide 2.
- **Covers:** Customer problem identification; Pitch quality.

### Slide 2: A drop in the ocean (0:32 to 0:53)
- **On-slide text (21 words):** "0 vs 43" in huge type. "Copenhagen, 22 Sep 2025, 20:00 UTC: movements per hour, observed vs expected." Small: "9 closures, 6 airports, autumn 2025".
- **Visual:** chart `docs/pitch/assets/ekch-2025-09-22_movements_per_hour.png`, with the big number overlaid. Footnote: "Source: adsb.lol ADS-B, our backtest. Expected = same weekday and hour, prior 2 weeks (1 week available)."
- **Speaker notes:** The chart is the one proof from open data. Do not say it shows a drone: it shows the effect on traffic. If asked about the baseline, only 1 of 2 prior weeks had data (confidence 0.40), say so.
- **Covers:** Customer problem identification; Technical inventiveness (proof it works on real data).

### Slide 3: One data layer (0:53 to 1:28)
- **On-slide text (24 words):** "One data layer. Three challenges." Three chips: "Copernicus: Sentinel-2, EMS, EFFIS" / "ADS-B and AIS positions" / "Evidence-backed events". Footer: "1 Cybersecurity, 2 Crisis response and 2.1 hospital access, 3 Crime and terrorism".
- **Visual:** data-flow diagram `docs/pitch/img/data_layer.png` (sources on the left, events with evidence in the middle, consumers on the right). Small inset: `docs/pitch/img/lifeguard_hazards.png` labelled "Hazard zones: EFFIS, GDACS, scenario fire illustrative".
- **Speaker notes:** This is the slide for EUSPA. Say "Copernicus" and "Galileo" clearly, and be exact: ADS-B positions come from the aircraft's own satellite navigation, which can include Galileo; we do not process Galileo signals. Do not claim EGNOS. The "three challenges" line is one sentence, not a tour.
- **Covers:** Relevance (link to challenges; use of EU space data); Technical inventiveness.

### Slide 4: Integrate, don't replace (1:28 to 2:01)
- **On-slide text (24 words):** "Plugs into tools people already use." Icons: flight bag, airline ops, hospital pre-alert, security desk, AI agent. Under: "REST, signed webhooks, MCP". Tag: "Demo data simulated. IRIS² link simulated (service planned ~2030)."
- **Visual:** screenshot `docs/pitch/img/lifeguard_main.png` (LifeGuard on a flight bag), with a small inset `docs/pitch/img/lifeguard_iris2.png` showing the violet simulated IRIS² link.
- **Speaker notes:** Say "simulated" out loud, twice (scenario, IRIS²). Airport positions are real; flight, patient, hospital names and capabilities are illustrative (AC). The integrations are the design target; do not say customers use it.
- **Covers:** Value creation; Technical inventiveness (open API, MCP); Relevance (IRIS² as roadmap channel).

### Slide 5: Who pays (2:01 to 2:22)
- **On-slide text (25 words):** "Hypotheses, not yet tested with customers." Four rows: "Airlines and airports (ops, security)" / "Insurers and risk analysts" / "Agencies with watch desks" / "AI-agent builders". Bottom: "Usage-based API + seats. Licensed feeds for production."
- **Visual:** clean four-row table, no chart. Stamp: "HYPOTHESIS".
- **Speaker notes:** Say plainly that no user interviews were done and no prices are set. Do not invent a market size. Licences (ODbL, non-commercial adsb.fi, CC BY-NC OpenSanctions) are the known gap; a licensed-data path is the answer.
- **Covers:** Business viability; Business expertise (honest, partial).

### Slide 6: Team and commitment (2:22 to 2:40)
- **On-slide text (about 25 words):** four cards "[NAME — ROLE — 1-line background]". Bottom line: "After this weekend: [COMMITMENT, e.g. first pilot user by DATE]."
- **Visual:** four portrait placeholders in a row, one line each. No logos.
- **Speaker notes:** To be filled by the team. At least one line must state business or aviation/health domain expertise, and one line must state a concrete next step with a date. Do not invent people or experience.
- **Covers:** Technical expertise; Business expertise; Commitment beyond the hackathon.

### Slide 7: Back to the captain (2:40 to 2:57)
- **On-slide text (14 words):** "Land here. It is open. The hospital is ready." Below: "Looking for: pilot users, a licensed-data partner."
- **Visual:** same image as slide 1 with the green line now chosen and a check mark; small corner tag "Simulated scenario". File: `docs/pitch/img/aircraft_sim.png`.
- **Speaker notes:** Land on the last line and stop; do not say "thank you, that is all". Hold eye contact with Dvořák (VC) on the ask, then with Schneider on "EU space data".
- **Covers:** Pitch quality; Commitment beyond the hackathon.

---

## B. Spoken script (about 395 words including placeholders, calm pace about 130 words/min)

### Slide 1 (0:00 to 0:32), 70 words
You are the captain of a Boeing over Europe. A passenger has a heart attack. You declare an emergency, and air traffic control sends you to the nearest airport. Nearest is not best. The best one has a 24/7 cath lab and an air ambulance minutes away. And in autumn 2025, drones kept closing airports. Copenhagen fell to zero movements an hour. So which airport is open, and which one can actually help?

### Slide 2 (0:32 to 0:53), 45 words
This is a drop in the ocean. In autumn 2025 we count nine closures at six airports, from drones and smuggler balloons. In Copenhagen at 20:00 UTC the norm is 43 movements an hour. That night: zero. Each time, analysts pieced it together by hand.

### Slide 3 (0:53 to 1:28), 76 words
We are building one data layer. From Copernicus: Sentinel-2 imagery, and hazard zones from the Emergency Management Service and EFFIS. Aircraft positions come from ADS-B, which aircraft take from their own satellite navigation, which can include Galileo. We do not process those signals ourselves. Ships come from AIS. We turn all of it into evidence-backed events: what happened, where, how unusual, with evidence and a source. One layer, three CASSINI challenges: security, crisis response, hospital access.

### Slide 4 (1:28 to 2:01), 85 words
We do not replace anything. The layer plugs into tools people already use: the pilot's flight bag, airline operations, hospital pre-alerts, security desks, AI assistants. Through a REST API, signed webhooks and MCP, the open standard for AI assistants. This is LifeGuard, our demo on a flight bag. It ranks diversion airports by hospital capability, air-ambulance range, airport holding and hazard zones. A simulated IRIS² satellite link delivers the answer; that EU service is planned for around 2030. The scenario and hospital data are simulated.

### Slide 5 (2:01 to 2:22), 42 words
Who pays? Our hypotheses, not yet tested with customers: airlines and airports for operations and security, insurers, agencies running watch desks, and teams building AI agents. Model: usage-based API plus seats. Today we run on open data; a product needs licensed feeds.

### Slide 6 (2:22 to 2:40), about 30 words plus names
We are [N] people. [NAME, ROLE], [NAME, ROLE], [NAME, ROLE], [NAME, ROLE]. Between us: [DOMAIN AND BUSINESS EXPERIENCE]. We built this this weekend, and we will continue: [COMMITMENT AND DATE].

### Slide 7 (2:40 to 2:57), 37 words
Back to the captain. Next time, she hears: land at this airport, it is open, the hospital is ready. One data layer, built on EU space data. We are looking for pilot users and a licensed-data partner.

**Total:** 70 + 45 + 76 + 85 + 42 + 30 + 37 = 385 words; with real names read aloud about 400. At 130 words/min that is about 3:00 with the pauses marked in the notes. If the timer is tight, cut in this order: the "Ships come from AIS" line, the MCP gloss, "Each time, analysts pieced it together by hand".

---

## C. Q&A prep (5 minutes), answers 1 to 3 sentences

**EUSPA**

1. **Which EU space assets do you actually use, and what about Galileo and EGNOS?**
   Copernicus: Sentinel-2 chips from the Copernicus Data Space Ecosystem as event evidence, and EMS/EFFIS hazard zones in LifeGuard (plus GDACS). Galileo only indirectly: ADS-B positions come from aircraft GNSS, which can include Galileo; we process no Galileo signals and use no EGNOS today. A GNSS-interference detector is a planned step, not built (P §4, §13).

2. **IRIS² does not exist yet, so why show it?**
   Correct, services are expected around 2030 and the link in LifeGuard is a drawing and a text card, labelled simulated; nothing is sent over any satellite. Airliners can use satcom or ACARS today for the same message. IRIS² is the sovereign, resilient option on the roadmap, not a claimed partnership (P §13.3).

**VC (Tech Horizons)**

3. **Who pays, and how big is the market?**
   Our hypotheses are airlines and airports, insurers, agencies with watch desks and AI-agent builders. We did not interview users this weekend and we have no market-size number we can source, so we will not quote one. Pricing idea: usage-based API plus seats, no figures yet (P §8, §10).

4. **What stops a bigger vendor with better data from copying this?**
   Nothing structural today; a larger vendor with licensed feeds would have better coverage. Our bet is an open event schema, evidence with hashes and provenance, and API/MCP-first design that lets others build on it. The alerts app is built only on the public API as proof (P §10).

**IBM (software assessment)**

5. **How is it built, and how do you secure it?**
   Python and FastAPI, events as Parquet with one process owning all writes, API-key REST, five read-only MCP tools, webhooks signed with HMAC-SHA256 with retries; 1,750 automated tests pass (29 Nov, CLAUDE.md §3). We do not claim encryption at rest or a full audit log; for the hospital challenge that is a gap we would close next (P §4, §6.2; J, Sub-Challenge 2.1).

6. **Why should anyone trust an event your system produces?**
   Each event carries a score (how unusual) and a separate confidence (how sure), the baseline it was compared with, a sha256 hash per evidence file, and its data sources. The explain output states what the evidence does not show. Results are leads for a human, not proof (P §4, §7).

**RIS3 (Prague Innovation Institute)**

7. **What is the value for Europe and for regional innovation?**
   It is built only on open EU and public data, so small teams and SMEs can build on the same API without a satellite or radar budget. Airports can be added at runtime from a catalog of 754 European airports (cap 25); we used Prague (LKPR) for live test runs. We have no regional partner yet and will not claim one (P §10 Q11, §12.1).

8. **What happens after the hackathon?**
   [TEAM TO FILL: who continues, from when, first concrete step.] Technically, the next steps are licensed ADS-B and sanctions data, official closure records from Eurocontrol or airports to validate, and confirmation of hospital capabilities with hospitals before any real use (P §8; AC limits).

**General**

9. **So it detects drones?**
   No. It detects the operational effect on an airport: movements, holds, diversions. It cannot tell a drone from a balloon, weather or an ATC decision (PN §A, §E).

10. **What about false alarms and your hit rate?**
    Two of three evaluable closures were hit (Copenhagen +30 min, Brussels 0 min); we missed Vilnius, where traffic is too low for a drop test. Six of nine closures could not be scored because of archive gaps. On the 4 fully covered Copenhagen days there was 1 false alarm, caused by the clock change; the other 20 airfield-days were too patchy to count as a test. Small sample, descriptive only (PN §A, B, C.1, D.3).

11. **Can you actually sell this? Data licences?**
    Not on today's feeds: ADS-B history is ODbL, adsb.fi live data is non-commercial, OpenSanctions is CC BY-NC. A product needs licensed ADS-B and sanctions data; this is a hackathon prototype on open data (P §7.10, §10 Q6).

12. **Why you?**
    [TEAM TO FILL: domain and business background.] What we can show: a working layer end to end, a backtest on 9 real closures with limits stated, and a separate alerts app and demo that use only the public API (P §4, §6).

If Q&A time is left (closing thoughts): the same layer already runs a second domain, ships near the Baltic (sanctioned tankers in a 30 nm zone, real AIS, real signed webhooks, the zone chosen by us, not a detection rate) (P §12.2).

---

## D. Criteria coverage

| Criterion (J) | Where covered | Status |
|---|---|---|
| Relevance: link to a challenge | Slide 3 (one line, three challenges), slide 1/4 (2.1 hospital access), slide 2 (challenge 3) | Covered |
| Relevance: EU space data (Copernicus, Galileo, EGNOS) | Slide 3 (Copernicus S2, EMS, EFFIS; Galileo indirect), slide 4 (IRIS² simulated), Q1 | Covered for Copernicus. Galileo only indirect; EGNOS not used (say so) |
| Innovativeness: customer problem | Slides 1, 2 | Covered, but persona unvalidated (no interviews) |
| Innovativeness: value creation | Slide 4 (LifeGuard ranking), slide 2 chart | Partly: LifeGuard ranking uses simulated data; no measured minutes saved or outcome benefit |
| Innovativeness: technical inventiveness vs market | Slides 3, 4 (events with evidence, MCP/API-first), Q4, Q6 | Covered; no side-by-side market comparison on slide (Flightradar answer in P §10 Q1) |
| Innovativeness: business viability | Slide 5, Q3, Q11 | Weak by design: hypotheses only, no prices, no market size, licences block commercial use today |
| Team: technical expertise | Slide 6, Q12 | GAP until team fills placeholders |
| Team: business expertise | Slide 6, Q3, Q12 | GAP: no business or customer-discovery evidence in the repo; P §9 table is empty |
| Team: commitment beyond the hackathon | Slide 6, slide 7 ask, Q8 | GAP until team provides a concrete commitment and date |
| Team: pitch quality | Whole script; callback to the captain | Covered |
| Sub-challenge 2.1 security requirements (encryption at rest/transit, access control, audit logs) | Q5 | Partial: API key, signed webhooks; encryption at rest and audit logs not claimed |

---

## E. Numbers checklist

| Number or claim | Where used | Source |
|---|---|---|
| Nine closures at six airports, autumn 2025 | Slide 2, Q10 | P §3 (GT: 9 labelled closures, 6 airports); PN §B |
| 0 movements/h observed vs 43 expected, Copenhagen, 22 Sep 2025, 20:00 UTC | Slides 1, 2 | PN §D.1 (hourly: 20:00 0/43) |
| Expected = mean of same weekday and hour in 2 prior weeks; 1 of 2 weeks available for EKCH | Slide 2 footnote, notes | PN §A.3, §D.1 |
| 2 of 3 evaluable closures hit; 6 not scored | Q10 | PN §A.1, §B |
| Onsets +30 min (Copenhagen) and 0 min (Brussels) | Q10 | PN §A.2 |
| Miss at Vilnius, expected rate below 6 movements/h | Q10 | PN §D.3 |
| 1 false alarm on 4 adequately covered Copenhagen days; clock-change cause | Q10 | PN §A.4, §C.1, §D.4 |
| 20 other airfield-days too patchy, no rate claimed | Q10 | PN §A.4, §C.1 |
| 1,750 automated tests pass (29 Nov, CLAUDE.md §3) | Q5 | CLAUDE.md §3 (29 Nov 10:20) |
| 5 read-only MCP tools; HMAC-SHA256 signed webhooks, retries | Q5 | CLAUDE.md §3 (29 Nov 10:20) |
| 754 European airports in catalog; cap 25 airfields; LKPR live smoke runs | Q7 | P §12.1, §10 Q11 |
| IRIS² services expected around 2030; link simulated | Slide 4, Q2 | P §13.1, §13.3; AC (landing/aircraft.html, notes) |
| Sanctioned tankers in a 30 nm zone, real AIS, zone chosen by us | Closing thoughts | P §12.2 |
| ODbL, adsb.fi non-commercial, OpenSanctions CC BY-NC | Q11 | P §7.10; PN §E |
| Score and confidence separate; sha256 per evidence file | Q6 | P §4 |
| Galileo: not processed directly; ADS-B from aircraft GNSS | Slide 3, Q1 | P §13.1, §13.3 |
| LifeGuard data (flight, patient, hospital capabilities, timings) illustrative; airport positions real | Slide 4 | AC (landing/aircraft.html) |

**Wanted but not sourced (do not say):** market size or willingness to pay; any price; minutes saved by a better diversion choice or any patient outcome; how many medical diversions happen per year in Europe; the number of airlines or airports interviewed (zero); team size, names and experience; hospital data verified by a real hospital; any encryption-at-rest or audit-log claim.
