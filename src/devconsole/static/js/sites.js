// Pure helpers for the Sites tab and the customer monitoring panel. No DOM access.
export const AIRFIELD_ID = /^[A-Z]{4}$/;
export const LOCODE = /^[A-Z]{2}[A-Z0-9]{3}$/;
const STALE_FEED_MS = 5 * 60 * 1000;

export function subjectLabel(s) {
  s = s || {};
  const parts = [s.airfield, s.port, s.name, s.mmsi, s.imo && "IMO " + s.imo, s.icao24, s.registration, s.callsign].filter(Boolean);
  return parts.length ? parts.join(" · ") : s.kind || "";
}

// "down" | "unknown" | "alert" | "no_baseline" | "ok". `site.status_error` is set by mergeSites when the
// status call itself failed (so there is no status for any site); that gives "unknown", never "down".
export function siteState(site, kind, feeds, nowMs) {
  const domain = kind === "ports" ? "maritime" : "air";
  const feed = (feeds || []).find((f) => f && f.domain === domain);
  if (feed && feed.last_error) {
    const ok = feed.last_ok_at ? Date.parse(feed.last_ok_at) : NaN;
    if (!Number.isFinite(ok) || nowMs - ok > STALE_FEED_MS) return "down";
  }
  const st = site && site.status;
  if (!st) return site && site.status_error ? "unknown" : "no_baseline";
  if (st.events_24h > 0) return "alert";
  if (kind === "ports" && Array.isArray(st.watchlisted_now) && st.watchlisted_now.length > 0) return "alert";
  if (kind !== "ports" && st.baseline_status === "no_baseline") return "no_baseline";
  return "ok";
}

const STATE_RANK = { alert: 0, down: 1, unknown: 2 };

// items: [{kind, id, state}]. Alert first, then down, then unknown, then the rest; ties by id. Returns a new array, no cap.
export function orderSites(items) {
  const rank = (s) => (s in STATE_RANK ? STATE_RANK[s] : 3);
  return [...(items || [])].sort((a, b) => rank(a.state) - rank(b.state) || String(a.id).localeCompare(String(b.id)));
}

export const STATE_LABEL = { ok: "OK", no_baseline: "No baseline", alert: "Alert", down: "Feed down", unknown: "Status unavailable" };

export function mergeSites(airfields, ports, status) {
  const failed = !status || typeof status !== "object";
  const join = (sites, statuses, key) => {
    const by = new Map((failed ? [] : statuses || []).map((s) => [s[key], s]));
    return (sites || []).map((s) => ({ ...s, status: by.get(s[key]) || null, status_error: failed }))
      .sort((a, b) => String(a[key]).localeCompare(String(b[key])));
  };
  return { airfields: join(airfields, status && status.airfields, "icao"), ports: join(ports, status && status.ports, "locode") };
}

export function buildSiteBody(kind, f) {
  f = f || {};
  const air = kind === "airfields";
  const id = String(f.id ?? "").trim().toUpperCase();
  if (air ? !AIRFIELD_ID.test(id) : !LOCODE.test(id)) return { ok: false, error: air ? "ICAO must be 4 letters" : "LOCODE must be 5 characters, e.g. FIHEL" };
  const body = air ? { icao: id } : { locode: id };
  const name = String(f.name ?? "").trim(), lon = String(f.lon ?? "").trim(), lat = String(f.lat ?? "").trim();
  if (name || lon || lat) {
    if (!name || !lon || !lat) return { ok: false, error: "name, lon and lat go together" };
    const x = Number(lon), y = Number(lat);
    if (!Number.isFinite(x) || x < -180 || x > 180) return { ok: false, error: "lon must be between -180 and 180" };
    if (!Number.isFinite(y) || y < -90 || y > 90) return { ok: false, error: "lat must be between -90 and 90" };
    body.name = name; body.point = [x, y];
  }
  const r = String(f.radius_nm ?? "").trim();
  if (r) {
    const n = Number(r);
    if (!Number.isFinite(n) || n <= 0 || n > 250) return { ok: false, error: "radius_nm must be above 0 and at most 250" };
    body.radius_nm = n;
  }
  return { ok: true, body };
}

export function statusSummary(status, nowMs) {
  const st = status && typeof status === "object" ? status : {};
  const feeds = st.feeds || [];
  const count = (items, kind) => {
    const c = { total: 0, ok: 0, noBaseline: 0, alert: 0, down: 0, unknown: 0 };
    for (const it of items || []) {
      c.total++;
      const s = siteState({ status: it }, kind, feeds, nowMs);
      if (s === "ok") c.ok++; else if (s === "no_baseline") c.noBaseline++; else c[s]++;
    }
    return c;
  };
  const airfields = count(st.airfields, "airfields"), ports = count(st.ports, "ports");
  const vessels_now = (st.ports || []).reduce((n, p) => n + (Number(p.vessels_now) || 0), 0);
  const watchlisted = [];
  for (const p of st.ports || []) for (const w of p.watchlisted_now || []) watchlisted.push({ locode: p.locode, name: w.name || w.mmsi || "", risk: w.risk || "" });
  const part = (n, c) => {
    const bits = [[c.ok, "ok"], [c.noBaseline, "no baseline"], [c.alert, "alert"], [c.down, "feed down"], [c.unknown, "status unavailable"]]
      .filter(([k]) => k > 0).map(([k, l]) => `${k} ${l}`);
    return `${c.total} ${n}` + (c.total && !(c.ok === c.total && n === "ports") ? ` (${bits.join(", ")})` : "");
  };
  const out = [part("airfields", airfields), part("ports", ports)];
  if (vessels_now > 0) out.push(`${vessels_now} vessels in view`);
  if (watchlisted.length) out.push(`${watchlisted.length} watchlisted now`);
  return { airfields, ports, vessels_now, watchlisted, text: out.join(" · ") };
}
