# Prompt for Claude Design: LifeGuard / SECLAYER pitch deck

Paste everything below the line into Claude Design. Attach the files listed in "Attachments".

---

## Role and goal

You are a senior presentation designer. Design a **7-slide, 16:9 (1920×1080) pitch deck** for a **3-minute live pitch** at the **CASSINI Hackathon Prague 2026** ("Space for Peace and Resilience"). The deck must **sell the solution to investors and business people** and must also **satisfy the EU Space Programme Agency (EUSPA)**. Export: **PDF** (mandatory, uploaded before 15:00 CET today). Work in English.

The speaker talks; the slides do not repeat the speech. **Each slide carries one idea.** Someone glancing at it for 3 seconds must get the point from the headline alone.

## Audience (the jury)

- **Adam Dvořák, Tech Horizons VC:** cares about the business case, the customer and what makes this defensible.
- **Stefan Schneider, EUSPA:** cares about real use of EU space data (Copernicus, Galileo, EGNOS, IRIS²).
- **Patrik Žáček, IBM:** assesses the software; looks for solid engineering, not hype.
- **Silvia Jirásková, Prague Innovation Institute (RIS3):** cares about value for Europe and the region.

## Judging criteria (equal weights)

1. **Relevance:** the link to the challenges, plus use of EU space data.
2. **Innovativeness:** a clear customer problem, real value, technical inventiveness, business viability.
3. **Team:** technical and business expertise, commitment beyond the hackathon, pitch quality.

## The product in one paragraph

**SECLAYER** is a data layer. It fuses:
- **Copernicus:** Sentinel-2 imagery, plus hazard zones from Copernicus EMS / EFFIS and GDACS (fires, floods).
- **Live positions:** aircraft (ADS-B, satellite-navigation positions that can include Galileo) and ships (AIS).
- **Weather:** METAR, plus ERA5 history from Copernicus C3S.
- **Hospital and responder facilities:** from OpenStreetMap.

It turns these inputs into **evidence-backed events**: what happened, where, how unusual, with proof and sources.

Other tools consume those events through a **REST API, signed webhooks, MCP and A2A** (the open standards AI assistants use).

**LifeGuard** is the flagship demo built on the layer. It is a pilot's flight-bag (EFB) screen. When a passenger has a heart attack in flight, it ranks diversion airports by four factors:
- hospital capability: a 24/7 cath lab;
- air-ambulance range;
- airport status: open, holding or closed;
- hazard zones.

LifeGuard picks the **best** airport, not the **nearest**. The layer covers all three CASSINI challenges:
- Challenge 3: crime and terrorism (airport disruption, sanctioned aircraft and ships);
- Challenge 2 / 2.1: crisis response and hospital access;
- Challenge 1: cyber and resilience.

## Hard rules for the copy (do not break)

- Use only the numbers given in this prompt. Never write "detects drones" (we detect the *effect on traffic*), "67% accuracy", or any market-size figure.
- Label everything simulated as **"Simulated scenario"**: the LifeGuard flight, the patient, the hospital capabilities and the IRIS² link. IRIS² is the EU secure-satellite constellation, planned for about 2030.
- The business slide is titled **"hypotheses"**, not facts.
- Galileo is indirect: say "GNSS positions (incl. Galileo)". Do not claim EGNOS.

## Design system

- **Readability first.** Each headline states the point as a short sentence (≤ 7 words), set at 80–110 px. Supporting text is ≥ 32 px. Footnotes and sources are ≥ 18 px. **No more than ~20 words on a slide**, excluding footnotes. No bullet lists longer than 4 items.
- **Palette:**
  - Base: deep night-navy, a cockpit at night (#0B1220).
  - Light slides: warm off-white (#F6F4EF).
  - One accent, International Klein Blue (#002FA7), or its brighter form on dark (#3D6BFF).
  - Signal colours, used only with meaning: **green #1FA463 = "best / open"**, **red #E5484D = "closed / nearest / danger"**, **amber #F5A524 = "holding / hazard"**, **violet #8B5CF6 = IRIS² satellite link**. Contrast must reach at least WCAG AA.
- **Type:** one grotesk family (Inter, Helvetica Neue or Söhne), two weights only (Bold for headlines, Regular for text). Use tabular numerals for big numbers.
- **Grid:** 120 px outer margins and a 12-column grid. Put a footer on every slide except slide 1, 18 px, low contrast: "CASSINI Hackathon Prague 2026 · SECLAYER / LifeGuard". Number the slides.
- **Visual variety:** every slide has a **different** main visual. Do not reuse the same screenshot across slides. Mix our product screenshots, real satellite imagery, photography, one chart and one diagram.
- **Motion:** the PDF is static, so design every slide as a strong still frame. If you also produce an HTML version, you may add *one* subtle loop per slide, such as a pulsing aircraft dot, a drawing route line or a fading-in hazard polygon. The final frame must equal the PDF frame.

## Imagery: where to get it (licence-safe)

Use these sources, in this order of preference. Put a small credit line on the slide where required.
1. **Attached product screenshots and charts** (ours, free to use).
2. **Copernicus Sentinel imagery** (free; credit "Contains modified Copernicus Sentinel data 2025") and **ESA images** (credit "ESA", CC BY-SA 3.0 IGO). Examples: Sentinel-2 true-colour over Copenhagen airport, or a Sentinel-2 view of a burn scar in the Algarve or Monchique (Portugal).
3. **Unsplash or Pexels photos** (free licence). Search terms:
   - "airliner cockpit night"
   - "pilot hands throttle"
   - "air ambulance helicopter hospital helipad"
   - "cardiac cath lab"
   - "airport departures board cancelled"
   - "air traffic control tower night"
4. **Generated imagery** where nothing fits. Keep it photographic and restrained. No sci-fi, no glowing-brain AI clichés, no fake UI.

Do not use images taken from Pinterest or other aggregators. Their licences are unknown.

## Slide-by-slide

**Slide 1: Hook (0:00–0:32)**
- Headline: ~~Nearest airport~~ → **Best airport.** "Nearest" is in red with a strikethrough; "Best" is in green.
- Sub (small): "Which one is open? Which one can help?"
- Visual: a full-bleed, dark photo of an **airliner cockpit at night**. Over it, a thin map overlay: an aircraft icon, a red line to the nearest airport and a green line to a farther airport with a hospital cross. Tag in the corner: "Simulated scenario".
- Speaker line (for the notes): "You are the captain of a Boeing over Europe. A passenger has a heart attack. ATC sends you to the nearest airport. Nearest is not best."

**Slide 2: One drop in the ocean (0:32–0:53)**
- Headline: **"This is one drop in the ocean."**
- Sub (large, accent colour): **"We build the data layer that answers all of them."**
- Visual concept: **ripples on water.**
  - Background: a dark night view of Europe from space (ESA/Copernicus imagery or a dark basemap).
  - The hook's case is one bright drop in the centre, with the label "Medical diversion: which airport can help?"
  - Concentric ripples spread from it and touch 4 more "drops" across the map. Each drop is a small card of ≤ 8 words in its signal colour:
    - red: "Copenhagen: 0 flights/h vs 43 expected" (22 Sep 2025, drones);
    - red: "9 airport closures · 6 airports · autumn 2025";
    - amber: "Floods and fires near airports and hospitals" (Copernicus EMS / EFFIS / GDACS);
    - violet-grey: "Sanctioned tankers approaching EU ports" (AIS + sanctions lists).
- Bottom line (small): "Every time the same question: what is happening, where, and can I trust it?"
- If the HTML version has motion, the ripples expand once and the cards fade in one by one. The PDF shows the final frame.
- Footnote: "Copenhagen: open ADS-B archive (adsb.lol), our backtest; expected = same weekday and hour, prior weeks."
- Speaker line: "This is one drop in the ocean. The same night, Copenhagen fell to zero flights an hour, against 43 expected. Last autumn, drones and balloons closed nine airports. Floods, fires, sanctioned tankers at our ports. Every time, someone pieces it together by hand. We build the data layer that answers all of these."
- Do **not** put the movements chart on this slide. This slide is about scale, not proof.

**Slide 3: One data layer (0:53–1:28)**
- Headline: **"One data layer. Evidence, not guesses."**
- Visual: a clean architecture diagram flowing left to right.
  - **Inputs:** Copernicus (Sentinel-2, EMS, EFFIS) · GNSS positions incl. Galileo (ADS-B aircraft, AIS ships) · Weather (METAR, ERA5) · Hospitals and responders (OSM).
  - **Core:** **SECLAYER**, i.e. detect, compare to baseline, attach evidence (sha256 hashes) and sources.
  - **Output:** "Evidence-backed events", consumed by REST · Webhooks · MCP · A2A.
- Below: three challenge chips, "Ch. 3 Crime & terrorism", "Ch. 2.1 Hospital access" and "Ch. 1 Resilience".
- Small proof inset in the bottom-right, labelled **"Works on real data"**: the attached chart `ekch-2025-09-22_movements_per_hour.png`, restyled to the palette, with the collapse to 0 highlighted in red. Under it, one line: "Weather was benign at the onset of all 9 closures."
- If a teammate's architecture file arrives, follow its boxes and names instead of the ones above.

**Slide 4: Integrate, don't replace (1:28–2:01)**
- Headline: **"Plugs into tools people already use."**
- Visual: the attached `lifeguard_main.png` shown **inside a tablet or EFB mockup**, as a pilot would hold it. Around it, a row of 5 simple line icons with labels: Pilot flight bag · Airline ops · Hospital pre-alert · Security desk · AI agent.
- Small violet inset: `lifeguard_iris2.png`, captioned "IRIS² secure link, simulated (EU service ~2030)".
- Tag: "Simulated scenario".

**Slide 5: Who pays (2:01–2:22)**
- Headline: **"Who pays: our hypotheses."** Add a small "HYPOTHESIS" stamp.
- Four rows, each with an icon and a short phrase:
  - Airlines & airports: ops and security.
  - Insurers & risk analysts.
  - Agencies with watch desks.
  - AI-agent builders.
- Bottom line: "Usage-based API + seats. Licensed data feeds for production."
- Visual: a quiet photo strip, e.g. an airline ops room or control tower, with ≤ 30% visual weight. This slide is about the words.

**Slide 6: Team (2:22–2:40)**
- Headline: **"Builders who ship. 6 hackathon awards in 2026."**
- Three cards: a circle photo placeholder (we will drop in our photos), then name, role and two short lines.
  1. **Davyd Kurbanov**, Product & AI architecture (team coordinator).
     - AI Solution Engineer at **PwC Czech Republic**.
     - Built multi-agent systems (20+ agents) and AI extraction of **aircraft-leasing contracts**. ETHPrague 2026: 2 awards; ETHSilesia 2026 winner.
  2. **Nazar Systrenskyi**, Data science & detection.
     - Data Scientist at **ČSOB**. AI degree from **CTU Prague**; next, an NLP master's at Charles University.
     - Winner, Apify × AI Tinkerers hackathon (best self-improving AI). Forecasting + RL for Prague's grid operator PRE at EuroTeQaThon.
  3. **Roman Vozivoda**, Platform, APIs & MCP.
     - AI Developer at **Trask**; previously Victoria VR.
     - Ran a production AI platform on Kubernetes/Azure and cut inference cost to ~⅓. **3rd at UnIT 2026 (ESA BIC) with a Copernicus Earth-observation AI dashboard.**
- Bottom line: "Next: [COMMITMENT + DATE, e.g. a pilot conversation with an airline ops team and VFN Prague by Jan 2027]".

**Slide 7: Back to the captain (2:40–2:57)**
- Headline: **"Land here. It's open. The hospital is ready."**
- Visual: a new photo, an **air-ambulance helicopter on a hospital helipad, or an ambulance at an apron at dusk**. Over it, a small LifeGuard card: "LPFR Faro · 65 min to cath lab · OPEN", with a green outline. Tag: "Simulated scenario".
- Ask (large, at the bottom): **"Looking for: pilot users · a licensed-data partner."**

## Deliverables

1. The 7-slide deck. Put speaker notes on each slide, taken from the speaker lines above or written briefly in the same tone.
2. A PDF export at 1920×1080.
3. Before you finish, check each slide:
   - The headline makes sense alone.
   - There are ≤ ~20 words.
   - All text is ≥ 18 px.
   - Every number matches this prompt.
   - Every simulated element is labelled.
   - No two slides share the same main image.

## Attachments (from the repo)

- `docs/pitch/assets/ekch-2025-09-22_movements_per_hour.png` (+ `.csv` if you want to redraw the chart)
- `docs/pitch/assets/ebbr-2025-11-04_movements_per_hour.png` (backup, Brussels 0 vs 27.5)
- `docs/pitch/img/lifeguard_main.png`
- `docs/pitch/img/lifeguard_hazards.png`
- `docs/pitch/img/lifeguard_iris2.png`
- `docs/pitch/img/aircraft_sim.png`
- Team photos (to add)
