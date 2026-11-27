# Security event layer (main build)

**Pitch:** "Copernicus gives you images; we give agents and analysts verified security events, with evidence."

**Problem:** air cargo carries arms and sanctioned goods. Documented cases include UAE→Chad Il-76 flights supplying Sudan's RSF, Wagner / Africa Corps flights to Libya, Mali and the CAR, and Iranian cargo flights to Russia. Investigators reconstruct these by hand from ADS-B data and satellite images, which takes months.

## Pipeline
1. **Ingest:** ADS-B (adsb.lol history and API, airplanes.live, our own RTL-SDR receiver), Sentinel-1/2 from the Copernicus Data Space Ecosystem, OSM airfields, OpenSanctions / OFAC / EU lists.
2. **Detect** (pick 2–3):
   - **Watchlist flights:** a sanctioned or suspect operator or aircraft type flying into an embargoed or conflict region.
   - **Transponder gaps:** the aircraft goes dark in a cell that normally has good coverage. Estimate where it may have landed.
   - **Odd patterns:** loops and holding patterns, short hops to strips missing from OSM, one transponder ID under different registrations.
   - **GNSS interference per cell:** from the NIC/NACp position-quality fields aircraft broadcast (gpsjam method). This is the Galileo/GNSS role.
3. **Statistics:** events stored on an H3 grid, with traffic and coverage baselines per cell. This answers "is this unusual?" and "is the aircraft dark, or is there just no receiver?"
4. **Verify:** Sentinel-2 or Sentinel-1 before/after images of the destination airfield (an Il-76 is about 47 m long, so it's visible at 10 m).
5. **Trust:** each event carries a track, the watchlist hit, image chips, GNSS quality and provenance.
6. **Access:** MCP tools (`query_events`, `explain_event`, `compare_to_baseline`, `get_evidence`), a REST API and webhooks.

## Demo
Backtest on eastern Chad in 2024, plus a live RTL-SDR feed in the room.

## Limits (ethics slide)
- Coverage is thin in the Sahel.
- Military and state aircraft switch transponders off.
- Some aircraft are hidden from public feeds by LADD/PIA privacy blocking.
- Results are leads, not proof; a human decides.

## Open questions
- Who on the team has or can borrow an RTL-SDR?
- Check that the adsb.lol daily dumps go back to 2024 and cover the region.
