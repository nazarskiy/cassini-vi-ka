# T38 LifeGuard "IRIS² link" chip (simulated secure delivery) and pitch section 13
Status: approved
Brief: LifeGuard gains an "IRIS² link" chip (default off) that draws a labelled SIMULATED satellite link from the aircraft to the winning hospital and airport and shows who receives the answer; the ranking never changes; PITCH.md gains section 13. IRIS² is not in service (services expected around 2030) and has no API, so nothing is fetched. No Contract change.

## Goal
- **Landing (`landing/index.html`):** one more chip in the existing chips group, a satellite glyph and dashed violet link lines on the SVG map, a "Delivery" card in the side panel listing the recipients of the current answer, a source note, a legend item, one more box in "How it works", one more limit, one more sentence in the note under the demo. Static, self-contained, no network calls, no new external resource.
- **Honest framing:** IRIS² is the delivery channel, not a data source. The recommendation is identical with the chip on or off. Today the same message can already travel over aircraft satcom or ACARS; the value of IRIS² would be a sovereign, encrypted, resilient EU link that does not depend on ground networks. Everything the chip shows is labelled "simulated".
- **Pitch (`docs/pitch/PITCH.md`):** new "## 13. IRIS² secure delivery (roadmap; simulated in LifeGuard)" with story, what the demo shows, honest limits, Q&A.

## Files
- modify: `landing/index.html`, `docs/pitch/PITCH.md`
- create: `tests/test_landing_iris2.py`
- Not touched: `tests/test_landing_hazards.py` (must keep passing unchanged), `src/*`, `CLAUDE.md`, `pyproject.toml`.
- Test commands: `pytest tests/test_landing_hazards.py tests/test_landing_iris2.py`; plus the headless check below.

## Interfaces
No API. The page gains DOM ids, one state key and one function. All other functions keep their signatures.

New DOM (exact ids):
| Element | Id / attribute | Default |
|---|---|---|
| chip button | `data-src="iris"`, `aria-pressed="false"` | off |
| side card | `id="irisCard"`, class `card`, attribute `hidden` | hidden |
| card list | `id="irisList"` (`<ul class="dlv">`) | empty |
| source note | `id="irisSrc"`, attribute `hidden` | hidden |
| legend item | `id="irisLeg"`, attribute `hidden` | hidden |

State: `st` becomes `{cond:'stemi',status:true,caps:true,hems:true,haz:false,iris:false,t:1}`.

New function (pure DOM update, defined after `renderOpts`, before `const svg=`):
```js
function renderIris(win)   // win = the winning evaluate() row or null (as returned by renderOpts)
```
`evaluate()` and `renderOpts()` must not read `st.iris` (static test checks the source text of both). `window.LG={st,evaluate,HAZ}` stays exactly as is (the hazards test asserts it); the headless check reads `LG.st.iris` and clicks the chip.

## Behaviour

### 1. Chip
1. In the chips group change `aria-label="Data sources"` to `aria-label="Data sources and links"`.
2. Add after the "Hazards" chip:
   `<button class="chip" type="button" data-src="iris" aria-pressed="false"><i></i>IRIS² link</button>`
3. No new handler: the generic `.chip` click handler does `st.iris=!st.iris`, sets `aria-pressed`, calls `draw()`.

### 2. Ranking unchanged
`evaluate()` and `renderOpts()` are not edited at all. With the chip on or off, `evaluate()` totals, `best` rows, the `#opts` markup and the `#why` text are identical.

### 3. Map (inside `draw()`)
Insert one block immediately after the HEMS ring line (`if(st.hems)for(const b of HEMS)o+=…circle…`) and before `const route=…`, so lines sit below the track, route, hospital and airport markers and the aircraft glyph. `P`, `narrow`, `W`, `X`, `Y` already exist at that point. Only when `st.iris`:
```js
if(st.iris){
  const px=X(P[1]),py=Y(P[0]),sx=Math.max(56,Math.min(W-56,px)),sy=26;
  const ln=(x2,y2)=>`<line x1="${sx.toFixed(1)}" y1="${sy}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="#b69cff" stroke-width="1.6" stroke-dasharray="4 5" stroke-opacity=".9"/>`;
  o+=ln(px,py);                                                   // aircraft -> satellite (always)
  if(win){const hp=win.best.h.at||[win.best.h.lat,win.best.h.lon];  // same point as the existing transfer line
    o+=ln(X(hp[1]),Y(hp[0]))+ln(X(win.a.lon),Y(win.a.lat))}        // satellite -> winning hospital, -> winning airport
  o+=`<g transform="translate(${sx.toFixed(1)},${sy})"><rect x="-19" y="-3" width="12" height="6" rx="1" fill="#8f73e6" stroke="#0b1620" stroke-width="1.2"/><rect x="7" y="-3" width="12" height="6" rx="1" fill="#8f73e6" stroke="#0b1620" stroke-width="1.2"/><rect x="-5" y="-5" width="10" height="10" rx="2" fill="#b69cff" stroke="#0b1620" stroke-width="1.4"/></g>`;
  if(!narrow){const right=sx<W-170;o+=`<text x="${(right?sx+24:sx-24).toFixed(1)}" y="${sy+4}" fill="#cbb8ff" font-size="12" font-weight="600" text-anchor="${right?'start':'end'}" paint-order="stroke" stroke="#0f2a3f" stroke-width="4">IRIS² · simulated</text>`}
}
```
- Satellite position is schematic: x follows the aircraft's x clamped to `[56, W-56]`, y is fixed 26 px from the top. No orbit is modelled; it is a stand-in for "the satellite in view". It therefore moves with the aircraft during the replay; that is accepted.
- With no winner (tie, or no capable hospital): glyph, label and the aircraft-to-satellite line only.
- The label is hidden when `narrow` (`W<520`), like the other labels. The glyph and lines stay.
- Colours: line and body `#b69cff`, panels `#8f73e6`, label `#cbb8ff`. No existing colour is changed.

### 4. Delivery card (`renderIris(win)`)
Call `renderIris(win)` in `draw()` on the line right after `const {R,win}=renderOpts();` (before the `if(!W||!H)return;` guard, so it also runs at zero size). `renderIris`:
1. `on=st.iris`; set `irisCard.hidden`, `irisSrc.hidden`, `irisLeg.hidden` to `!on`. If not on: return (leave `irisList` as is).
2. Build rows as `[title, detail]`:
   - (a) `Cockpit EFB` / `Ranked airports + evidence`
   - (b) `Airline operations` / `Same view: ranked airports + evidence`
   - only when `win` (`b=win.best`, `id=win.a.id`):
     - (c) `Receiving hospital ${b.h.n}` / `Pre-alert for ${NAMES[st.cond]}, ETA about ${win.total} min`
     - (d) title `Air ambulance at ${id}` if `b.mode==='helicopter'` else `Ambulance at ${id}`; detail `Meet on arrival; helicopter transfer to ${b.h.n}` or `Meet on arrival; ground transfer to ${b.h.n}`.
3. `irisList.innerHTML` = rows mapped to `<li><b>${esc(title)}</b>${esc(detail)} · <span>delivered · end-to-end encrypted</span></li>`, plus, when `!win`, a final `<li class="none">No receiving hospital selected yet</li>`. Every interpolated string goes through `esc()`. ETA is the winner's `total` (same number shown on the "Recommended" row).
4. Card markup (static, after `<p class="why" id="why"></p>`):
```html
<div class="card" id="irisCard" hidden><div class="v" style="font-weight:600">Delivery · IRIS² secure link (simulated)</div><ul class="dlv" id="irisList"></ul><p class="dlvnote">Does not depend on ground networks.</p></div>
```
5. CSS (append to the `<style>` block, before the media queries): 
`.dlv{list-style:none;margin:10px 0 8px;padding:0;display:grid;gap:8px}.dlv li{font-size:13px;color:#c9d6df}.dlv li b{display:block;font-size:14px;color:#e4edf3}.dlv li span{color:#b69cff}.dlv li.none{color:#9fb3c2}.dlvnote{font-size:13px;color:#9fb3c2;margin:0}`
6. `.card` has no `display` rule, so the `hidden` attribute works. The card must not widen the layout at 400 px (text wraps; `*{min-width:0}` already applies).

### 5. Source note and legend
- After `<p id="hazSrc" …>` add, same style as `hazSrc`:
  `<p id="irisSrc" hidden style="font-size:13px;color:#9fb3c2;margin:0">IRIS²: the EU's planned secure satellite constellation, services expected around 2030. This link is simulated; today the same message would go over existing aircraft satcom or ACARS.</p>`
- Legend: after the `hazLeg` span add `<span id="irisLeg" hidden><i style="background:#b69cff"></i>IRIS² link</span>`.
- Visibility of both is toggled by `renderIris` (step 4.1).

### 6. Static text changes
- "How it works": in the OUTPUTS column (third `.col`, after "Agents and tools") add
  `<div class="src"><b>Secure delivery</b><span>EU IRIS² satellite link (planned; simulated in this demo)</span></div>`.
  The h2 stays exactly `Five data sources, one ranked answer` (the hazards test asserts "Five data sources"; the new box is an output, not a source).
- Limits list: append `<li>IRIS² is not in service yet (expected around 2030); the delivery link in the demo is simulated.</li>` after the hazard-zones item.
- Note under the iPad (`<p class="note">`): append the sentence ` Switch IRIS² link on to see who receives the answer over a simulated EU secure satellite link.` at the end.

### 7. Pitch section (`docs/pitch/PITCH.md`)
Append after section 12.5 (file ends there), same style as §12, headings exactly:
```markdown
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
```
Implementer may fix typos but keeps the headings, the programme name expansion and the "2030" and "simulated" wording.

## Data examples
STEMI, plane at t=1, defaults (Hazards off, all other chips on), IRIS² link on:
- Winner LPFR 65 min (flight 23 + hold 0 + 5 + helicopter 37 to Algarve Heart Centre). The implementer recomputes with the real script; a mismatch is a Deviation.
- Map: satellite at the top edge above the aircraft with the label "IRIS² · simulated"; three dashed violet lines (aircraft; Algarve Heart Centre marker point `at=[37.55,-8.45]`; LPFR).
- Card rows:
  - `Cockpit EFB` Ranked airports + evidence · delivered · end-to-end encrypted
  - `Airline operations` Same view: ranked airports + evidence · delivered · end-to-end encrypted
  - `Receiving hospital Algarve Heart Centre` Pre-alert for heart attack, ETA about 65 min · delivered · end-to-end encrypted
  - `Air ambulance at LPFR` Meet on arrival; helicopter transfer to Algarve Heart Centre · delivered · end-to-end encrypted
  - "Does not depend on ground networks."
- Same state with Hazards on: winner LPPT 71, card names `Receiving hospital Lisbon University Hospital` and `Ambulance at LPPT`.
- Tie or no capable hospital (e.g. Capabilities on, a condition with no hospital in reach at both airports, or both totals equal): rows (a), (b) and "No receiving hospital selected yet".

## Errors and edge cases
- Chip off: nothing from this task is visible; `#opts`, `#why` and the map markup equal today's (the new SVG block is skipped). `irisCard`, `irisSrc`, `irisLeg` keep `hidden`.
- Replay (t from .15 to 1) with the chip on: lines and glyph recompute each frame, the card is rewritten each frame; no JS error. Reduced-motion path unchanged.
- 400 px: label hidden, glyph and lines drawn, card wraps, chips wrap, no horizontal scroll.
- Hospital names are data constants but still pass through `esc()` (names contain non-ASCII such as "Setúbal").
- Satellite near the right edge: label flips to the left of the glyph (`sx>=W-170`).
- Satellite and the "Scenario wildfire" label or the plane label may overlap at some t; accepted (label has a halo, glyph is under the aircraft).
- No network call anywhere; the existing Google Fonts links are the only external hosts and stay the only ones.

## Tests
### `tests/test_landing_iris2.py` (static, same style as `test_landing_hazards.py`; read `landing/index.html` and `docs/pitch/PITCH.md` as UTF-8)
- `test_iris_chip_default_off`: regex finds `<button …data-src="iris"…>` containing `aria-pressed="false"` and text `IRIS² link`; `iris:false` in the source.
- `test_group_label_updated`: `aria-label="Data sources and links"` present; `aria-label="Data sources"` absent.
- `test_iris_elements_present_and_hidden`: `id="irisCard"`, `id="irisList"`, `id="irisSrc"`, `id="irisLeg"` present; the tags of `irisCard`, `irisSrc`, `irisLeg` each contain `hidden`.
- `test_iris_labelled_simulated`: strings `Delivery · IRIS² secure link (simulated)`, `IRIS² · simulated`, `Does not depend on ground networks.`, `delivered · end-to-end encrypted`, `No receiving hospital selected yet`, `expected around 2030`, `This link is simulated`, `Switch IRIS² link on`, `the delivery link in the demo is simulated` all in the source.
- `test_secure_delivery_box`: `<b>Secure delivery</b>` and `EU IRIS² satellite link (planned; simulated in this demo)` present; `Five data sources, one ranked answer` still present.
- `test_ranking_does_not_read_iris`: slice the source from `function evaluate(){` to `const esc=` and from `function renderOpts(){` to `const svg=`; `iris` (case-insensitive) is in neither slice; also `st.iris` appears in the `draw` block and in `renderIris`.
- `test_hazard_hooks_kept`: `window.LG={st,evaluate,HAZ}`, `haz:false`, the `HAZ_RULES={buffer:12,site:5,approach:10,airport:20,hospital:15,ground:10}` line still present (guards against collateral edits).
- `test_no_network_calls`: no `fetch(`, no `XMLHttpRequest`; every `https?://` host in the file is in `{fonts.googleapis.com, fonts.gstatic.com}`.
- `test_pitch_section_13`: PITCH.md contains `## 13. IRIS² secure delivery (roadmap; simulated in LifeGuard)`, `### 13.1`, `### 13.2`, `### 13.3`, `### 13.4`, `Infrastructure for Resilience, Interconnectivity and Security by Satellite`, `around 2030`, `simulated`; sections 12.5 and earlier unchanged (spot check `## 12. Live sites and the maritime domain`).

### Headless check (implementer; Playwright with the system Chrome, `channel='chrome'`, as T37a; load `landing/index.html` via `file://`)
At 1280 px and 400 px:
1. Opening state: IRIS² chip `aria-pressed="false"`, `#irisCard` hidden, `#irisSrc` hidden, `#irisLeg` hidden, no violet `#b69cff` stroke in `#map` innerHTML.
2. For each condition `stemi`, `stroke`, `trauma` (select `#cond`): record `JSON.stringify(LG.evaluate().map(r=>[r.a.id,r.total,r.haz,r.best&&r.best.h.n,r.best&&r.best.mode]))`, `#opts` innerHTML and `#why` text with the chip off; click the chip; record again; they are identical. Click again; identical to the first. Repeat once with the Hazards chip on (stemi: totals LPPT 71 / LPFR 75).
3. Chip on: `#irisCard` visible, `#irisSrc` visible, `#irisLeg` visible, `#map` contains `IRIS² · simulated` at 1280 px and not at 400 px, 3 violet `<line>` elements with a winner and 1 without (force a tie or no-winner state by setting `LG.st.cond` and chips if reachable; otherwise only assert the winner case and say so).
4. STEMI, Hazards off, t=1 (set `LG.st.t=1`): card text contains `Receiving hospital Algarve Heart Centre`, `ETA about 65 min`, `Air ambulance at LPFR`. STEMI with Hazards on: `Receiving hospital Lisbon University Hospital`, `Ambulance at LPPT`, `ETA about 71 min`. Stroke: card names `Lisbon University Hospital` and `LPPT`.
5. Replay button with the chip on runs to the end (about 6 s) with no JS error.
6. 400 px: `document.documentElement.scrollWidth <= window.innerWidth`.
7. 0 console errors and page errors; no request other than the file and Google Fonts.

## Out of scope
- Any real IRIS² data or API (none exists), any network call, any claim of partnership or access.
- Changing the ranking, `evaluate()`, `renderOpts()`, the hazards rules, the Contract, the layer, the alerts app.
- Orbit or pass modelling, latency or bandwidth numbers, per-recipient delivery state beyond the static "delivered" text.
- A delivery adapter in `src/` (13.4 only describes how it would plug into the webhook and A2A push).

## Review
APPROVE (orchestrator review, 29 Nov 11:15; no separate reviewer agent, deadline pressure).
1. Galileo caveat wording in 13.1/13.3 accepted as written.
2. No-winner browser case: assert only if reachable through `LG.st`/chips; otherwise note it in Deviations.
3. STEMI figures must be recomputed in the browser; mismatch goes to Deviations, not into the spec text.

## Deviations
- Headless numbers confirmed with the real script (Chrome, 1280 and 400 px): STEMI Hazards off LPPT 71 / LPFR 65 (winner LPFR, Algarve Heart Centre, helicopter); Hazards on LPPT 71 / LPFR 75 (LPPT, Lisbon University Hospital, ambulance); stroke LPPT 71. No mismatch with the spec.
- The no-winner state is reachable: Capabilities/Status/Hems on, Hazards off, STEMI at t=0.85 is a tie (LPPT = LPFR). Verified at both widths: 1 violet line, card shows rows (a), (b) and "No receiving hospital selected yet".
- `test_ranking_does_not_read_iris`: the spec slice from `function renderOpts(){` to `const svg=` would include `renderIris` (defined between them), so the test cuts the slice at `function renderIris(` before checking for "iris". `evaluate()` and `renderOpts()` are untouched.
- Playwright was not installed anywhere; installed into a scratchpad venv (`pip`), browser is the system Chrome (`channel='chrome'`). Check script: scratchpad `t38check.py` (36 checks, all pass).
- `CLAUDE.md` shows as modified in `git diff` (1 line); not touched by this task.
