/* Pure helpers for the monitoring board. Classic script: sets window.BoardHelpers; exports under CommonJS for node tests. */
(function (root) {
  'use strict';
  var AIRFIELD_ID = /^[A-Z]{4}$/;
  var LOCODE = /^[A-Z]{2}[A-Z0-9]{3}$/;
  var STALE_FEED_MS = 5 * 60 * 1000;
  var STATE_COLORS = { ok: '#3f7d4e', no_baseline: '#8a8f98', unknown: '#b9bec6', alert: '#c4452d', down: '#b58105' };
  var STATE_LABELS = { ok: 'OK', no_baseline: 'No baseline', unknown: 'Status unavailable', alert: 'Alert', down: 'Feed down' };

  function isNum(v) { return typeof v === 'number' && isFinite(v); }
  // At most `digits` decimals, no trailing zeros; "-" for missing values.
  function fmtNum(v, digits) {
    if (!isNum(v)) return '-';
    return String(Number(v.toFixed(digits === undefined ? 1 : digits)));
  }
  function fmtFixed(v, digits) { return isNum(v) ? v.toFixed(digits) : '-'; }
  function fmtCount(v) { return isNum(v) ? String(v) : '-'; }

  function fmtAge(iso, nowMs) {
    if (!iso) return 'never';
    var t = Date.parse(iso);
    if (isNaN(t)) return 'never';
    var s = Math.max(0, Math.round(((nowMs === undefined ? Date.now() : nowMs) - t) / 1000));
    if (s < 60) return s + ' s ago';
    if (s < 3600) return Math.round(s / 60) + ' min ago';
    if (s < 86400) return Math.round(s / 3600) + ' h ago';
    return Math.round(s / 86400) + ' d ago';
  }

  function feedFor(kind, feeds) {
    var domain = kind === 'airfields' || kind === 'airfield' ? 'air' : 'maritime';
    var list = Array.isArray(feeds) ? feeds : [];
    for (var i = 0; i < list.length; i++) if (list[i] && list[i].domain === domain) return list[i];
    return null;
  }

  // statusError: truthy when the overview's status call failed (no status data exists for any site).
  function siteState(site, kind, feeds, nowMs, statusError) {
    var now = nowMs === undefined ? Date.now() : nowMs;
    var feed = feedFor(kind, feeds);
    if (feed && feed.last_error) {
      var ok = feed.last_ok_at ? Date.parse(feed.last_ok_at) : NaN;
      if (isNaN(ok) || now - ok > STALE_FEED_MS) return 'down';
    }
    var status = site && site.status ? site.status : null;
    if (!status) return statusError ? 'unknown' : 'no_baseline';
    if (isNum(status.events_24h) && status.events_24h > 0) return 'alert';
    if ((kind === 'ports' || kind === 'port') && Array.isArray(status.watchlisted_now) && status.watchlisted_now.length) return 'alert';
    if ((kind === 'airfields' || kind === 'airfield') && status.baseline_status === 'no_baseline') return 'no_baseline';
    return 'ok';
  }

  function formatAirfieldLine(status) {
    var s = status || {};
    var head = fmtCount(s.aircraft_now) + ' aircraft now · ' + fmtNum(s.movements_last_hour, 1) + ' movements last hour';
    if (s.baseline_status === 'no_baseline') return head + ' · no baseline yet';
    return head + ' vs ' + fmtNum(s.expected_movements, 1) + ' expected (×' + fmtFixed(s.ratio, 2) + ')';
  }
  function formatPortLine(status) {
    var s = status || {};
    return fmtCount(s.vessels_now) + ' vessels · ' + fmtCount(s.underway) + ' underway · ' +
      fmtCount(s.at_anchor) + ' at anchor · ' + fmtCount(s.moored) + ' moored';
  }
  function formatWatchlisted(list) {
    if (!Array.isArray(list) || !list.length) return '';
    var names = list.slice(0, 3).map(function (v) {
      var name = (v && (v.name || v.mmsi)) || '-';
      return v && v.risk ? name + ' (' + v.risk + ')' : String(name);
    });
    if (list.length > 3) names.push('+' + (list.length - 3) + ' more');
    return 'Watchlisted now: ' + names.join(', ');
  }

  function parseNumber(text) {
    if (text === null || text === undefined) return NaN;
    var t = String(text).trim();
    return t === '' ? NaN : Number(t);
  }
  function validateCustomSite(kind, fields) {
    var f = fields || {};
    var air = kind === 'airfields';
    var id = String(f.id || '').trim().toUpperCase();
    if (air ? !AIRFIELD_ID.test(id) : !LOCODE.test(id)) {
      return { ok: false, error: air ? 'ICAO must be 4 letters' : 'LOCODE must be 5 characters, e.g. FIHEL' };
    }
    var body = air ? { icao: id } : { locode: id };
    var name = String(f.name || '').trim();
    var lonText = String(f.lon === undefined || f.lon === null ? '' : f.lon).trim();
    var latText = String(f.lat === undefined || f.lat === null ? '' : f.lat).trim();
    var present = [name !== '', lonText !== '', latText !== ''].filter(Boolean).length;
    if (present && present < 3) return { ok: false, error: 'name, lon and lat go together' };
    if (present) {
      var lon = parseNumber(lonText), lat = parseNumber(latText);
      if (!isNum(lon) || lon < -180 || lon > 180) return { ok: false, error: 'lon must be between -180 and 180' };
      if (!isNum(lat) || lat < -90 || lat > 90) return { ok: false, error: 'lat must be between -90 and 90' };
      if (name.length > 100) return { ok: false, error: 'name must be at most 100 characters' };
      body.name = name;
      body.point = [lon, lat];
    }
    var radiusText = String(f.radius_nm === undefined || f.radius_nm === null ? '' : f.radius_nm).trim();
    if (radiusText !== '') {
      var r = parseNumber(radiusText);
      if (!isNum(r) || r <= 0 || r > 250) return { ok: false, error: 'radius must be above 0 and at most 250 nm' };
      body.radius_nm = r;
    }
    return { ok: true, body: body };
  }

  // Equirectangular projection for the offline schematic: x = (lon - lon0) * cos(lat_mid), y = lat.
  function siteId(site) { return site.icao || site.locode || ''; }
  function projectSites(sites, width, height) {
    var list = (sites || []).filter(function (s) { return s && Array.isArray(s.point); });
    if (!list.length) return { project: function () { return [width / 2, height / 2]; }, scale: 1, points: [], bbox: null };
    var lats = list.map(function (s) { return s.point[1]; });
    var latMid = (Math.min.apply(null, lats) + Math.max.apply(null, lats)) / 2;
    var k = Math.cos(latMid * Math.PI / 180) || 1e-6;
    var lon0 = list[0].point[0];
    var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    list.forEach(function (s) {
      var x = (s.point[0] - lon0) * k, y = s.point[1], r = (s.radius_nm || 0) / 60;
      minX = Math.min(minX, x - r); maxX = Math.max(maxX, x + r);
      minY = Math.min(minY, y - r); maxY = Math.max(maxY, y + r);
    });
    var spanX = Math.max(maxX - minX, 0.02), spanY = Math.max(maxY - minY, 0.02);
    var padX = spanX * 0.1, padY = spanY * 0.1;
    minX -= padX; maxX += padX; minY -= padY; maxY += padY;
    var scale = Math.min(width / (maxX - minX), height / (maxY - minY));
    var offX = (width - (maxX - minX) * scale) / 2, offY = (height - (maxY - minY) * scale) / 2;
    function project(lon, lat) {
      return [offX + ((lon - lon0) * k - minX) * scale, offY + (maxY - lat) * scale];
    }
    var points = list.map(function (s) {
      var p = project(s.point[0], s.point[1]);
      return { id: siteId(s), x: p[0], y: p[1], rPx: nmToPixels(s.radius_nm || 0, scale) };
    });
    return { project: project, scale: scale, points: points, bbox: { minX: minX, maxX: maxX, minY: minY, maxY: maxY, lon0: lon0, k: k } };
  }
  // pixels per degree of latitude is `scale`; 60 nm is one degree.
  function nmToPixels(nm, scale) { return nm / 60 * scale; }

  var STEPS = [0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100];
  function gridStep(spanDegrees) {
    for (var i = 0; i < STEPS.length; i++) if (spanDegrees / STEPS[i] <= 8) return STEPS[i];
    return STEPS[STEPS.length - 1];
  }

  var RISK_LABELS = { sanction: 'Sanctioned', shadow_fleet: 'Shadow fleet' };
  function describeWatchlistHit(obj) {
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null;
    var facts = [];
    function fact(label, value) { if (value !== undefined && value !== null && value !== '') facts.push([label, String(value)]); }
    fact('MMSI', obj.mmsi);
    fact('IMO (AIS static)', obj.static_imo === undefined ? undefined : (obj.static_imo === null ? '-' : obj.static_imo));
    fact('Port', obj.port);
    if (obj.first_seen || obj.last_seen || obj.samples !== undefined) {
      var seen = [obj.first_seen, obj.last_seen].filter(Boolean).join(' to ');
      if (obj.samples !== undefined && obj.samples !== null) seen += (seen ? ', ' : '') + obj.samples + ' positions';
      fact('Seen', seen);
    }
    var matches = (Array.isArray(obj.matches) ? obj.matches : []).filter(function (m) { return m && typeof m === 'object'; });
    var out = matches.slice(0, 5).map(function (m) {
      var url = typeof m.source_url === 'string' && m.source_url.indexOf('https://') === 0 ? m.source_url : null;
      return {
        name: m.name || m.entity_id || '-',
        flag: m.flag || null,
        riskLabel: RISK_LABELS[m.risk_class] || (m.risk_class ? String(m.risk_class) : null),
        tags: Array.isArray(m.risk_tags) ? m.risk_tags.map(String) : [],
        datasets: Array.isArray(m.datasets) ? m.datasets.map(String) : [],
        sourceUrl: url,
        imoConflict: m.imo_conflict === true
      };
    });
    var w = obj.watchlist && typeof obj.watchlist === 'object' ? obj.watchlist : null;
    var prov = w ? [w.dataset_version, w.retrieved_at, w.license].filter(Boolean).join(' · ') : '';
    return {
      title: 'Watchlist match' + (obj.match_kind ? ' (' + obj.match_kind + ')' : ''),
      synthetic: obj.synthetic === true,
      facts: facts,
      matches: out,
      moreMatches: Math.max(0, matches.length - 5),
      provenance: prov || null
    };
  }

  function alertMatchesSite(alert, id) {
    var s = alert && alert.event && alert.event.subject;
    if (!s || !id) return false;
    return s.airfield === id || s.port === id;
  }

  // Group alerts sharing an event id into one feed row. Pure, no DOM.
  function groupAlertsByEvent(alerts) {
    var groups = [], byKey = {};
    (Array.isArray(alerts) ? alerts : []).forEach(function (a) {
      if (!a) return;
      var key = a.event_id || (a.event && a.event.id) || ('alert:' + a.id);
      var g = byKey[key];
      if (!g) { g = byKey[key] = { event_id: key, alerts: [] }; groups.push(g); }
      g.alerts.push(a);
    });
    groups.forEach(function (g) {
      g.alerts.sort(function (x, y) { return String(x.id) < String(y.id) ? -1 : String(x.id) > String(y.id) ? 1 : 0; });
      g.primary = g.alerts[0];
      g.new_ids = g.alerts.filter(function (a) { return a.status === 'new'; }).map(function (a) { return a.id; });
      g.status = g.new_ids.length ? 'new' : 'ack';
      g.rule_names = [];
      g.alerts.forEach(function (a) { if (a.rule_name && g.rule_names.indexOf(a.rule_name) < 0) g.rule_names.push(a.rule_name); });
      var ev = g.primary.event || {}, t = Date.parse((ev.time && ev.time.detected_at) || g.primary.created_at);
      g.sort_key = isNaN(t) ? 0 : t;
    });
    groups.sort(function (x, y) { return y.sort_key - x.sort_key; });
    return groups;
  }

  // ---- Facilities (T30) ------------------------------------------------------------------
  var FACILITY_KINDS = ['hospital', 'police', 'fire_station'];
  var FACILITY_MIN_ZOOM = 9, FACILITY_LIMIT = 500;
  var FACILITY_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors, ODbL';
  var KIND_META = {
    hospital: { label: 'Hospital', plural: 'Hospitals', glyph: 'H', color: '#c0392b' },
    police: { label: 'Police', plural: 'Police', glyph: 'P', color: '#1f4e9c' },
    fire_station: { label: 'Fire station', plural: 'Fire stations', glyph: 'F', color: '#d35400' }
  };
  function str(v) { return typeof v === 'string' ? v.trim() : ''; }
  function isObj(v) { return v !== null && typeof v === 'object' && !Array.isArray(v); }
  function facilityKindMeta(kind) {
    if (typeof kind === 'string' && Object.prototype.hasOwnProperty.call(KIND_META, kind)) return KIND_META[kind];
    var k = typeof kind === 'string' && kind ? kind : '';
    return { label: k || 'Facility', plural: k || 'Facilities', glyph: '•', color: '#6b7280' };
  }
  function facilityClampBounds(b) {
    if (!isObj(b) || !isNum(b.west) || !isNum(b.south) || !isNum(b.east) || !isNum(b.north)) return null;
    var maxLon = 6.0, maxLat = 4.0, w = b.west, e = b.east, s = b.south, n = b.north, clamped = false;
    if (e - w > maxLon) { var cx = (w + e) / 2; w = cx - maxLon / 2; e = cx + maxLon / 2; clamped = true; }
    if (n - s > maxLat) { var cy = (s + n) / 2; s = cy - maxLat / 2; n = cy + maxLat / 2; clamped = true; }
    return { west: w, south: s, east: e, north: n, clamped: clamped };
  }
  function facilityRequestGate(state, key, seq) {
    var s = isObj(state) ? state : {};
    if (!s.on) return 'drop';
    if (seq !== undefined && seq !== null && seq !== s.latestSeq) return 'drop';
    return (key === s.lastKey && s.lastOk) ? 'skip' : 'fetch';
  }
  function facilityBboxParam(b) {
    if (!isObj(b) || !isNum(b.west) || !isNum(b.south) || !isNum(b.east) || !isNum(b.north)) return null;
    var w = Math.max(-180, Math.min(180, b.west)), e = Math.max(-180, Math.min(180, b.east));
    var s = Math.max(-90, Math.min(90, b.south)), n = Math.max(-90, Math.min(90, b.north));
    if (w >= e || s >= n) return null;
    return [w, s, e, n].map(function (v) { return v.toFixed(5); }).join(',');
  }
  function facilityZoomOk(zoom) { return isNum(zoom) && zoom >= FACILITY_MIN_ZOOM; }
  function facilityQuery(bounds, kinds, limit) {
    var bbox = facilityBboxParam(bounds);
    if (!bbox || !Array.isArray(kinds)) return null;
    var ks = [];
    kinds.forEach(function (k) { if (FACILITY_KINDS.indexOf(k) >= 0 && ks.indexOf(k) < 0) ks.push(k); });
    if (!ks.length) return null;
    var lim = isNum(limit) ? Math.max(1, Math.min(FACILITY_LIMIT, Math.floor(limit))) : FACILITY_LIMIT;
    return '/api/facilities?bbox=' + bbox + ks.map(function (k) { return '&kind=' + k; }).join('') + '&limit=' + lim;
  }
  function formatDistance(km) {
    if (!isNum(km)) return '-';
    if (km < 1) return (Math.round(km * 100) * 10) + ' m';
    if (km < 10) return km.toFixed(1) + ' km';
    return Math.round(km) + ' km';
  }
  function specialityLabel(f) {
    var list = isObj(f) && Array.isArray(f.specialities) ? f.specialities.filter(function (x) { return typeof x === 'string' && x.trim(); }) : [];
    if (!list.length) return { text: '', inferred: false };
    var shown = list.slice(0, 4).map(function (x, i) {
      var t = x.trim().replace(/_/g, ' ');
      return i === 0 ? t.charAt(0).toUpperCase() + t.slice(1) : t;
    }).join(', ');
    if (list.length > 4) shown += ' +' + (list.length - 4);
    return { text: shown, inferred: f.speciality_source === 'inferred_from_name' };
  }
  function formatAddress(a) {
    if (!isObj(a)) return '';
    var line1 = [str(a.street), str(a.housenumber)].filter(Boolean).join(' ');
    var line2 = [str(a.postcode), str(a.city)].filter(Boolean).join(' ');
    return [line1, line2].filter(Boolean).join(', ');
  }
  function telHref(phone) {
    if (typeof phone !== 'string') return null;
    var t = phone.trim(), plus = t.charAt(0) === '+', digits = t.replace(/\D/g, '');
    if (digits.length < 6) return null;
    return 'tel:' + (plus ? '+' : '') + digits;
  }
  function safeUrl(url) {
    if (typeof url !== 'string') return null;
    var t = url.trim();
    return /^https?:\/\//i.test(t) ? t : null;
  }
  function hostOf(url) { var m = /^https?:\/\/([^\/?#]+)/i.exec(url || ''); return m ? m[1] : String(url || ''); }
  function facilityTitle(f) {
    var meta = facilityKindMeta(isObj(f) ? f.kind : null);
    return (isObj(f) && (str(f.name) || str(f.name_en))) || 'Unnamed ' + meta.label.toLowerCase();
  }
  function facilityPopupModel(f) {
    f = isObj(f) ? f : {};
    var meta = facilityKindMeta(f.kind), href = safeUrl(f.website), tel = telHref(f.phone);
    return {
      title: facilityTitle(f), kindLabel: meta.label, subtype: str(f.subtype) || null, speciality: specialityLabel(f),
      emergency: typeof f.emergency === 'boolean' ? f.emergency : null,
      helipad: f.helipad === true, beds: isNum(f.beds) ? f.beds : null, description: str(f.description) || null,
      address: formatAddress(f.address),
      phone: str(f.phone) ? { text: str(f.phone), href: tel } : null,
      website: href ? { text: hostOf(href), href: href } : null,
      email: str(f.email) || null, openingHours: str(f.opening_hours) || null, operator: str(f.operator) || null,
      source: 'OpenStreetMap (ODbL)'
    };
  }
  function validPoint(p) { return Array.isArray(p) && p.length >= 2 && isNum(p[0]) && isNum(p[1]); }
  function mergeFacilityItems(items) {
    var seen = {}, out = [];
    (Array.isArray(items) ? items : []).forEach(function (f) {
      if (!isObj(f) || !validPoint(f.point)) return;
      var id = f.id === undefined || f.id === null ? null : String(f.id);
      if (id !== null) { if (Object.prototype.hasOwnProperty.call(seen, id)) return; seen[id] = true; }
      out.push(f);
    });
    return out;
  }
  function countByKind(items) {
    var c = { hospital: 0, police: 0, fire_station: 0 };
    (Array.isArray(items) ? items : []).forEach(function (f) { if (isObj(f) && Object.prototype.hasOwnProperty.call(c, f.kind)) c[f.kind]++; });
    return c;
  }
  function sortResponders(list) {
    var arr = Array.isArray(list) ? list.slice() : [];
    var d = function (f) { return isObj(f) && isNum(f.distance_km) ? f.distance_km : Infinity; };
    var em = function (f) { return isObj(f) && f.kind === 'hospital' && f.emergency === true ? 0 : 1; };
    return arr.map(function (f, i) { return { f: f, i: i }; }).sort(function (a, b) {
      return (em(a.f) - em(b.f)) || (d(a.f) === d(b.f) ? 0 : d(a.f) < d(b.f) ? -1 : 1) || (a.i - b.i);
    }).map(function (x) { return x.f; });
  }
  function respondersEmpty(ctx) {
    if (!isObj(ctx) || !isObj(ctx.responders)) return true;
    return FACILITY_KINDS.every(function (k) { return !Array.isArray(ctx.responders[k]) || !ctx.responders[k].length; });
  }

  // ---- Live positions (T32) ------------------------------------------------------------------
  var LIVE_REFRESH_MS = 15000, LIVE_LIMIT = 2000, LIVE_SHIP_MIN_ZOOM = 8, LIVE_CIRCLE_THRESHOLD = 600;
  var LIVE_AIRCRAFT_MAX_AGE_S = 120, LIVE_VESSEL_MAX_AGE_S = 600, LIVE_LOW_ALT_FT = 8000, LIVE_STALE_MS = 60000;
  var LIVE_SHIP_ATTRIBUTION = 'AIS: Fintraffic Digitraffic (CC BY 4.0) · AISStream.io';
  var LIVE_AIRCRAFT_ATTRIBUTION = 'ADS-B: adsb.fi';
  var NAV_LABELS = ['under_way_engine', 'at_anchor', 'not_under_command', 'restricted_maneuverability', 'constrained_by_draught',
    'moored', 'aground', 'fishing', 'under_way_sailing', 'reserved', 'reserved', 'towing_astern', 'pushing_or_towing_alongside', 'reserved', 'ais_sart', 'undefined'];

  function liveQuery(path, bounds, maxAgeS, dflt) {
    var bbox = facilityBboxParam(bounds);
    if (!bbox) return null;
    var age = isNum(maxAgeS) ? Math.max(1, Math.min(3600, Math.floor(maxAgeS))) : dflt;
    return path + '?bbox=' + bbox + '&max_age_s=' + age;
  }
  function liveAircraftQuery(bounds, maxAgeS) { return liveQuery('/api/live/aircraft', bounds, maxAgeS, LIVE_AIRCRAFT_MAX_AGE_S); }
  function liveVesselQuery(bounds, maxAgeS) { return liveQuery('/api/live/vessels', bounds, maxAgeS, LIVE_VESSEL_MAX_AGE_S); }
  function liveShipZoomOk(zoom) { return isNum(zoom) && zoom >= LIVE_SHIP_MIN_ZOOM; }
  function liveUseCircles(count) { return isNum(count) && count > LIVE_CIRCLE_THRESHOLD; }
  function livePortugalView() { return { center: [38.72, -9.14], zoom: 9 }; }
  function aircraftKey(it) {
    if (!isObj(it) || typeof it.icao24 !== 'string') return null;
    var k = it.icao24.trim().toLowerCase();
    return /^~?[0-9a-f]{6}$/.test(k) ? k : null;
  }
  function vesselKey(it) {
    if (!isObj(it)) return null;
    var k = typeof it.mmsi === 'number' ? String(it.mmsi) : (typeof it.mmsi === 'string' ? it.mmsi.trim() : '');
    return /^\d{9}$/.test(k) ? k : null;
  }
  function livePoint(p) { return validPoint(p) && p[0] >= -180 && p[0] <= 180 && p[1] >= -90 && p[1] <= 90; }
  function mergeLive(items, keyFn) {
    var byKey = {}, order = [];
    (Array.isArray(items) ? items : []).forEach(function (it) {
      if (!isObj(it) || !livePoint(it.point)) return;
      var k = keyFn(it); if (k === null || k === undefined) return;
      if (!Object.prototype.hasOwnProperty.call(byKey, k)) order.push(k);
      byKey[k] = it;
    });
    return order.map(function (k) { return byKey[k]; });
  }
  function diffLive(existingKeys, items, keyFn) {
    var have = {}, now = {}, out = { add: [], update: [], remove: [] };
    (Array.isArray(existingKeys) ? existingKeys : []).forEach(function (k) { have[k] = true; });
    (Array.isArray(items) ? items : []).forEach(function (it) {
      var k = keyFn(it); now[k] = true;
      (Object.prototype.hasOwnProperty.call(have, k) ? out.update : out.add).push(it);
    });
    Object.keys(have).forEach(function (k) { if (!now[k]) out.remove.push(k); });
    return out;
  }
  function aircraftClass(it) {
    if (!isObj(it)) return 'live-neutral';
    if (it.watchlisted === true) return 'live-watch';
    if (it.on_ground === true) return 'live-ground';
    if (isNum(it.alt_ft) && it.alt_ft < LIVE_LOW_ALT_FT) return 'live-low';
    return 'live-neutral';
  }
  function shipClass(it) { return isObj(it) && it.watchlisted === true ? 'live-watch' : 'live-neutral'; }
  function aircraftRotation(it) {
    if (!isObj(it) || !isNum(it.track_deg)) return null;
    return ((it.track_deg % 360) + 360) % 360;
  }
  function shipRotation(it) {
    if (!isObj(it)) return null;
    if (isNum(it.heading) && it.heading >= 0 && it.heading <= 359) return it.heading;
    if (isNum(it.cog_deg) && it.cog_deg >= 0 && it.cog_deg < 360) return it.cog_deg;
    return null;
  }
  function groupInt(n) { return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }
  function formatAlt(altFt, onGround) {
    if (onGround === true) return 'on ground';
    if (!isNum(altFt)) return '-';
    if (altFt >= 18000) return 'FL' + ('000' + Math.round(altFt / 100)).slice(-3);
    return groupInt(altFt) + ' ft';
  }
  function formatSpeed(v, unit) {
    if (!isNum(v)) return '-';
    var u = unit === 'kn' ? 'kn' : 'kt';
    return (u === 'kn' && v < 100 ? v.toFixed(1) : String(Math.round(v))) + ' ' + u;
  }
  function humanize(v) {
    if (typeof v !== 'string' || !v.trim()) return '';
    var t = v.trim().replace(/_/g, ' ');
    return t.charAt(0).toUpperCase() + t.slice(1);
  }
  function navStatusLabel(v) {
    if (v === null || v === undefined) return '-';
    if (typeof v === 'number') return isNum(v) && v >= 0 && v <= 15 && Math.floor(v) === v ? humanize(NAV_LABELS[v]) : '-';
    return humanize(v) || '-';
  }
  function riskLabel(risk) { return risk === 'sanction' ? 'Sanctioned' : risk === 'shadow_fleet' ? 'Shadow fleet' : ''; }
  function ageLabel(seenAt, nowMs) {
    var t = typeof seenAt === 'string' ? Date.parse(seenAt) : NaN;
    if (isNaN(t)) return '';
    var s = Math.max(0, Math.round(((nowMs === undefined ? Date.now() : nowMs) - t) / 1000));
    if (s < 60) return s + ' s ago';
    if (s < 3600) return Math.round(s / 60) + ' min ago';
    if (s < 86400) return Math.round(s / 3600) + ' h ago';
    return Math.round(s / 86400) + ' d ago';
  }
  function addRow(rows, label, value) {
    if (value === null || value === undefined || value === '' || value === '-') return;
    rows.push([label, String(value)]);
  }
  function deg(v) { return isNum(v) ? Math.round(v) + '°' : null; }
  function sourceOf(it) { return str(it.source) || null; }
  function aircraftPopupModel(it, nowMs) {
    it = isObj(it) ? it : {};
    var rows = [], sub = [str(it.registration), str(it.type_code)].filter(Boolean).join(' · ');
    addRow(rows, 'Altitude', formatAlt(it.alt_ft, it.on_ground === true));
    addRow(rows, 'Speed', formatSpeed(it.gs_kt, 'kt'));
    if (isNum(it.vrate_fpm)) addRow(rows, 'Vertical rate', (it.vrate_fpm > 0 ? '+' : '') + groupInt(it.vrate_fpm) + ' fpm');
    addRow(rows, 'Track', deg(it.track_deg));
    addRow(rows, 'Squawk', str(it.squawk));
    addRow(rows, 'Near', str(it.airfield));
    addRow(rows, 'icao24', str(it.icao24));
    addRow(rows, 'Seen', ageLabel(it.seen_at, nowMs));
    return { title: str(it.callsign) || str(it.registration) || str(it.icao24) || 'Aircraft', subtitle: sub, rows: rows,
      watchlisted: it.watchlisted === true, source: sourceOf(it) };
  }
  function vesselPopupModel(it, nowMs) {
    it = isObj(it) ? it : {};
    var rows = [], mmsi = vesselKey(it);
    addRow(rows, 'MMSI', mmsi);
    addRow(rows, 'IMO', str(it.imo));
    addRow(rows, 'Speed', formatSpeed(it.sog_kn, 'kn'));
    addRow(rows, 'Course', deg(it.cog_deg));
    addRow(rows, 'Heading', deg(it.heading));
    addRow(rows, 'Status', it.nav_status === null || it.nav_status === undefined ? null : navStatusLabel(it.nav_status));
    addRow(rows, 'Destination', str(it.destination));
    addRow(rows, 'In port zone', str(it.port));
    addRow(rows, 'Seen', ageLabel(it.seen_at, nowMs));
    return { title: str(it.name) || (mmsi ? 'MMSI ' + mmsi : 'Vessel'), subtitle: humanize(it.ship_type), rows: rows,
      watchlisted: it.watchlisted === true, risk: riskLabel(it.risk), source: sourceOf(it) };
  }
  // Per layer {on, zoomHint, count, watch, truncated, error, clamped}. Returns {parts:[{layer,text,error}], text}.
  function liveStatusText(layers) {
    var defs = [['air', 'Flights', 'aircraft'], ['ship', 'Ships', 'ships']], parts = [];
    var src = isObj(layers) ? layers : {};
    defs.forEach(function (d) {
      var l = src[d[0]];
      if (!isObj(l) || !l.on) return;
      if (l.error) { parts.push({ layer: d[0], error: true, text: d[1] + ' unavailable (' + String(l.error) + ')' }); return; }
      if (l.zoomHint) { parts.push({ layer: d[0], error: false, text: 'Zoom in to see ships (zoom ' + LIVE_SHIP_MIN_ZOOM + '+)' }); return; }
      var text;
      if (!isNum(l.count)) text = d[1] + ': loading…';
      else if (l.count === 0) text = 'No live ' + d[2] + ' in view';
      else text = d[1] + ': ' + l.count + (isNum(l.watch) && l.watch > 0 ? ' (' + l.watch + ' watchlisted)' : '');
      if (isNum(l.count) && l.count > 0 && l.truncated) text += ' · showing first ' + LIVE_LIMIT + ', zoom in for more';
      if (isNum(l.count) && l.clamped) text += ' · centre of view only';
      parts.push({ layer: d[0], error: false, text: text });
    });
    return { parts: parts, text: parts.map(function (p) { return p.text; }).join(' · ') };
  }
  function liveRequestGate(state, seq) {
    var s = isObj(state) ? state : {};
    return (!s.on || seq !== s.latestSeq) ? 'drop' : 'apply';
  }
  function liveShouldRun(s) { s = isObj(s) ? s : {}; return !!s.on && !!s.boardVisible && !s.docHidden && s.mode === 'leaflet'; }
  function liveIsStale(lastOkMs, nowMs) { return !isNum(lastOkMs) || nowMs - lastOkMs > LIVE_STALE_MS; }
  function liveInitialOn(stored, layer) {
    if (stored === '1') return true;
    if (stored === '0') return false;
    return layer === 'air';
  }

  // ---- Hazards layer (T37b) -----------------------------------------------------------------
  var HAZARD_REFRESH_MS = 300000, HAZARD_LIMIT = 500;
  var HAZARD_KINDS = ['wildfire', 'burnt_area', 'flood', 'other'];
  var HAZARD_ATTRIBUTION = 'Hazards: EFFIS (Copernicus EMS) · GDACS (EC JRC / UN)';
  var HAZARD_META = {
    wildfire: { label: 'Wildfire', color: '#d9480f' },
    burnt_area: { label: 'Burnt area', color: '#6b3e26' },
    flood: { label: 'Flood', color: '#1c7ed6' },
    other: { label: 'Other hazard', color: '#7950f2' }
  };
  var HAZARD_STATUS_RANK = { active: 0, recent: 1, past: 2 };
  var SEVERITY_RANK = { high: 0, medium: 1, low: 2 };
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  function hazardsQuery() { return '/api/hazards/geojson?status=active&status=recent&limit=' + HAZARD_LIMIT; }
  function hazardKindMeta(kind) { return HAZARD_META[kind] || HAZARD_META.other; }
  function hazardKindKey(kind) { return HAZARD_META.hasOwnProperty(kind) ? kind : 'other'; }
  function hazardStyle(props) {
    var p = isObj(props) ? props : {}, color = hazardKindMeta(p.kind).color;
    var sev = p.severity === 'high' ? [3, 0.45] : p.severity === 'medium' ? [2, 0.30] : [1.5, 0.20];
    var past = p.status === 'past';
    return { color: color, weight: sev[0], fillColor: color, fillOpacity: past ? sev[1] / 2 : sev[1], dashArray: past ? '4 4' : null };
  }
  function hazardPointRadius(props) {
    var s = isObj(props) ? props.severity : null;
    return s === 'high' ? 10 : s === 'medium' ? 8 : 6;
  }
  function validPos(p) {
    return Array.isArray(p) && p.length >= 2 && isNum(p[0]) && isNum(p[1]) && p[0] >= -180 && p[0] <= 180 && p[1] >= -90 && p[1] <= 90;
  }
  function validRing(r) { return Array.isArray(r) && r.length >= 3 && r.every(validPos); }
  function validPolygon(rings) { return Array.isArray(rings) && rings.length > 0 && rings.every(validRing); }
  function validGeometry(g) {
    if (!isObj(g)) return false;
    if (g.type === 'Point') return validPos(g.coordinates);
    if (g.type === 'Polygon') return validPolygon(g.coordinates);
    if (g.type === 'MultiPolygon') return Array.isArray(g.coordinates) && g.coordinates.length > 0 && g.coordinates.every(validPolygon);
    return false;
  }
  function mergeHazards(fc) {
    if (!isObj(fc) || fc.type !== 'FeatureCollection' || !Array.isArray(fc.features)) return [];
    var byId = new Map();
    fc.features.forEach(function (f) {
      if (!isObj(f)) return;
      var props = isObj(f.properties) ? f.properties : {};
      var id = str(props.id) || str(f.id);
      if (!id) return;
      var geom = f.geometry;
      if (geom === null || geom === undefined) {
        if (!validPos(props.point)) return;
        geom = { type: 'Point', coordinates: [props.point[0], props.point[1]] };
      } else if (!validGeometry(geom)) return;
      byId.set(id, { type: 'Feature', id: id, geometry: geom, properties: Object.assign({}, props, { id: id }) });
    });
    return Array.from(byId.values()).slice(0, HAZARD_LIMIT);
  }
  function countHazardsByKind(features) {
    var out = { wildfire: 0, burnt_area: 0, flood: 0, other: 0 };
    (Array.isArray(features) ? features : []).forEach(function (f) {
      var props = isObj(f) ? (isObj(f.properties) ? f.properties : f) : {};
      out[hazardKindKey(props.kind)]++;
    });
    return out;
  }
  function formatArea(ha) {
    if (!isNum(ha) || ha < 0) return '-';
    return ha < 100 ? fmtNum(ha, 1) + ' ha' : groupInt(ha) + ' ha';
  }
  function formatHazardDistance(km) {
    if (!isNum(km) || km < 0) return '-';
    if (km === 0) return 'inside the zone';
    if (km < 0.05) return '<0.1 km';
    return km < 10 ? fmtNum(km, 1) + ' km' : Math.round(km) + ' km';
  }
  function hazardSafeUrl(url) { return safeUrl(url); }
  function utcStamp(iso) {
    var t = typeof iso === 'string' ? Date.parse(iso) : NaN;
    if (isNaN(t)) return '';
    var d = new Date(t);
    return d.getUTCDate() + ' ' + MONTHS[d.getUTCMonth()] + ' ' + ('0' + d.getUTCHours()).slice(-2) + ':' + ('0' + d.getUTCMinutes()).slice(-2) + ' UTC';
  }
  function stampWithAge(iso, nowMs) {
    var s = utcStamp(iso);
    if (!s) return null;
    var age = ageLabel(iso, nowMs);
    return age ? s + ' (' + age + ')' : s;
  }
  function hazardPopupModel(props, nowMs) {
    var p = isObj(props) ? props : {}, meta = hazardKindMeta(p.kind), rows = [];
    var src = isObj(p.source) ? p.source : {};
    addRow(rows, 'Country', str(p.country));
    addRow(rows, 'Severity', humanize(p.severity));
    addRow(rows, 'Area', formatArea(p.area_ha));
    addRow(rows, 'Observed', stampWithAge(p.observed_at, nowMs));
    addRow(rows, 'Updated', stampWithAge(p.updated_at, nowMs));
    var status = humanize(p.status);
    return { title: str(p.name) || meta.label, subtitle: status ? meta.label + ' · ' + status : meta.label, rows: rows,
      source: str(src.name) || null, license: str(src.license) || null, url: hazardSafeUrl(src.url) };
  }
  function rankOf(table, v) { return table.hasOwnProperty(v) ? table[v] : 99; }
  function sortHazards(list) {
    if (!Array.isArray(list)) return [];
    return list.filter(isObj).slice().sort(function (a, b) {
      var d = rankOf(HAZARD_STATUS_RANK, a.status) - rankOf(HAZARD_STATUS_RANK, b.status);
      if (d) return d;
      var da = isNum(a.distance_km) ? a.distance_km : Infinity, db = isNum(b.distance_km) ? b.distance_km : Infinity;
      if (da !== db) return da < db ? -1 : 1;
      d = rankOf(SEVERITY_RANK, a.severity) - rankOf(SEVERITY_RANK, b.severity);
      if (d) return d;
      var ia = String(a.id === undefined || a.id === null ? '' : a.id), ib = String(b.id === undefined || b.id === null ? '' : b.id);
      return ia < ib ? -1 : ia > ib ? 1 : 0;
    });
  }
  function hazardsStatusText(s) {
    s = isObj(s) ? s : {};
    if (!s.on) return '';
    if (s.error) return 'Hazards unavailable (' + String(s.error) + ')';
    if (!isNum(s.count)) return 'Hazards: loading…';
    if (s.count === 0) return 'No active or recent hazards in Europe';
    var by = isObj(s.byKind) ? s.byKind : {};
    var parts = HAZARD_KINDS.filter(function (k) { return isNum(by[k]) && by[k] > 0; })
      .map(function (k) { return by[k] + ' ' + HAZARD_META[k].label.toLowerCase(); });
    return 'Hazards: ' + s.count + (parts.length ? ' (' + parts.join(', ') + ')' : '') + (s.truncated ? ' (first ' + HAZARD_LIMIT + ')' : '');
  }
  function hazardsShouldRun(s) { return liveShouldRun(s); }
  function hazardsInitialOn(stored) { return stored === '1'; }

  // ---- Weather chip and event line (T41) ----------------------------------------------------
  var WEATHER_STALE_MS = 3 * 3600 * 1000;
  var WEATHER_GLYPHS = { benign: '●', marginal: '▲', severe: '■' };
  var WEATHER_VERDICTS = {
    benign: 'benign: weather unlikely to explain the disruption',
    marginal: 'marginal: weather may have contributed, not conclusive',
    severe: 'severe: weather may explain it'
  };
  var WEATHER_ERA5_CAVEAT = 'ERA5 is ~31 km reanalysis without visibility or ceiling, so fog cannot be ruled out';
  function validAssessment(a) { return typeof a === 'string' && WEATHER_GLYPHS.hasOwnProperty(a); }
  function formatVisibility(m) {
    if (!isNum(m) || m < 0) return null;
    if (m >= 10000) return '10 km+';
    if (m < 1000) return Math.round(m) + ' m';
    return fmtNum(m / 1000, 1) + ' km';
  }
  function hhmmZ(ms) {
    if (!isNum(ms)) return '';
    var d = new Date(ms);
    return ('0' + d.getUTCHours()).slice(-2) + ':' + ('0' + d.getUTCMinutes()).slice(-2) + 'Z';
  }
  function weatherChipModel(w, nowMs) {
    if (!isObj(w) || !validAssessment(w.assessment)) return null;
    var now = isNum(nowMs) ? nowMs : Date.now();
    var parts = [], cat = str(w.flight_category), vis = formatVisibility(w.visibility_m);
    if (cat) parts.push(cat);
    if (isNum(w.wind_kt)) parts.push(Math.round(w.wind_kt) + ' kt');
    if (vis) parts.push(vis);
    var t = typeof w.observed_at === 'string' ? Date.parse(w.observed_at) : NaN;
    var stale = isNaN(t) || now - t > WEATHER_STALE_MS;
    var text = WEATHER_GLYPHS[w.assessment] + ' ' + (parts.length ? parts.join(' · ') : w.assessment) + (stale ? ' (old)' : '');
    var title = humanize(w.assessment) + ' weather, observed ' + (isNaN(t) ? 'at an unknown time' : hhmmZ(t)) +
      '. METAR/Open-Meteo; not an aviation briefing.';
    return { text: text, tone: stale ? 'stale' : w.assessment, title: title };
  }
  function weatherEventModel(w, eventStartMs) {
    if (!isObj(w) || !validAssessment(w.assessment)) return null;
    var src = isObj(w.source) ? w.source : {}, name = str(src.name), lower = name.toLowerCase();
    var era5 = w.kind === 'reanalysis' || lower.indexOf('era5') >= 0;
    var label = era5 ? 'ERA5 reanalysis' : lower.indexOf('metar') >= 0 ? 'METAR' : lower.indexOf('open-meteo') >= 0 ? 'Open-Meteo' : 'Observation';
    var obs = typeof w.observed_at === 'string' ? Date.parse(w.observed_at) : NaN;
    var head = label + (str(w.site) ? ' ' + str(w.site) : '') + (isNaN(obs) ? '' : ', ' + hhmmZ(obs));
    if (!isNaN(obs) && isNum(eventStartMs)) {
      var diff = Math.round((obs - eventStartMs) / 60000);
      head += ', ' + Math.abs(diff) + ' min ' + (diff < 0 ? 'before' : 'after') + ' event start';
    }
    var d = [];
    if (isNum(w.wind_kt)) {
      d.push('wind ' + (isNum(w.wind_dir_deg) ? Math.round(w.wind_dir_deg) + '° ' : '') + Math.round(w.wind_kt) + ' kt' +
        (isNum(w.gust_kt) ? ' gusting ' + Math.round(w.gust_kt) : ''));
    }
    var vis = formatVisibility(w.visibility_m);
    if (vis) d.push('visibility ' + vis);
    if (isNum(w.ceiling_ft)) d.push('ceiling ' + Math.round(w.ceiling_ft) + ' ft');
    if (str(w.flight_category)) d.push(str(w.flight_category));
    var attribution = era5 ? 'ERA5 via Open-Meteo, Copernicus C3S, CC BY 4.0'
      : lower.indexOf('metar') >= 0 ? 'NOAA AWC METAR, public domain'
      : lower.indexOf('open-meteo') >= 0 ? 'Weather data by Open-Meteo.com, CC BY 4.0' : null;
    return { headline: head, detail: d.join(' · '), assessment: w.assessment,
      reasons: Array.isArray(w.assessment_reasons) ? w.assessment_reasons.filter(function (r) { return typeof r === 'string' && r.trim(); }) : [],
      verdict: WEATHER_VERDICTS[w.assessment], caveat: era5 ? WEATHER_ERA5_CAVEAT : null, attribution: attribution };
  }

  var api = {
    AIRFIELD_ID: AIRFIELD_ID, LOCODE: LOCODE, STATE_COLORS: STATE_COLORS, STATE_LABELS: STATE_LABELS,
    fmtNum: fmtNum, fmtAge: fmtAge, siteState: siteState, formatAirfieldLine: formatAirfieldLine,
    formatPortLine: formatPortLine, formatWatchlisted: formatWatchlisted, validateCustomSite: validateCustomSite,
    projectSites: projectSites, nmToPixels: nmToPixels, gridStep: gridStep, describeWatchlistHit: describeWatchlistHit,
    alertMatchesSite: alertMatchesSite, siteId: siteId, groupAlertsByEvent: groupAlertsByEvent,
    FACILITY_KINDS: FACILITY_KINDS, FACILITY_MIN_ZOOM: FACILITY_MIN_ZOOM, FACILITY_LIMIT: FACILITY_LIMIT,
    FACILITY_ATTRIBUTION: FACILITY_ATTRIBUTION, facilityKindMeta: facilityKindMeta, facilityClampBounds: facilityClampBounds,
    facilityRequestGate: facilityRequestGate, facilityBboxParam: facilityBboxParam, facilityZoomOk: facilityZoomOk,
    facilityQuery: facilityQuery, formatDistance: formatDistance, specialityLabel: specialityLabel,
    formatAddress: formatAddress, telHref: telHref, safeUrl: safeUrl, facilityTitle: facilityTitle,
    facilityPopupModel: facilityPopupModel, mergeFacilityItems: mergeFacilityItems, countByKind: countByKind,
    sortResponders: sortResponders, respondersEmpty: respondersEmpty,
    LIVE_REFRESH_MS: LIVE_REFRESH_MS, LIVE_LIMIT: LIVE_LIMIT, LIVE_SHIP_MIN_ZOOM: LIVE_SHIP_MIN_ZOOM,
    LIVE_CIRCLE_THRESHOLD: LIVE_CIRCLE_THRESHOLD, LIVE_AIRCRAFT_MAX_AGE_S: LIVE_AIRCRAFT_MAX_AGE_S,
    LIVE_VESSEL_MAX_AGE_S: LIVE_VESSEL_MAX_AGE_S, LIVE_LOW_ALT_FT: LIVE_LOW_ALT_FT, LIVE_STALE_MS: LIVE_STALE_MS,
    LIVE_SHIP_ATTRIBUTION: LIVE_SHIP_ATTRIBUTION, LIVE_AIRCRAFT_ATTRIBUTION: LIVE_AIRCRAFT_ATTRIBUTION,
    liveAircraftQuery: liveAircraftQuery, liveVesselQuery: liveVesselQuery, liveShipZoomOk: liveShipZoomOk,
    liveUseCircles: liveUseCircles, livePortugalView: livePortugalView, aircraftKey: aircraftKey, vesselKey: vesselKey,
    mergeLive: mergeLive, diffLive: diffLive, aircraftClass: aircraftClass, shipClass: shipClass,
    aircraftRotation: aircraftRotation, shipRotation: shipRotation, formatAlt: formatAlt, formatSpeed: formatSpeed,
    navStatusLabel: navStatusLabel, humanize: humanize, riskLabel: riskLabel, ageLabel: ageLabel,
    aircraftPopupModel: aircraftPopupModel, vesselPopupModel: vesselPopupModel, liveStatusText: liveStatusText,
    liveRequestGate: liveRequestGate, liveShouldRun: liveShouldRun, liveIsStale: liveIsStale, liveInitialOn: liveInitialOn,
    HAZARD_REFRESH_MS: HAZARD_REFRESH_MS, HAZARD_LIMIT: HAZARD_LIMIT, HAZARD_KINDS: HAZARD_KINDS,
    HAZARD_ATTRIBUTION: HAZARD_ATTRIBUTION, hazardsQuery: hazardsQuery, hazardKindMeta: hazardKindMeta,
    hazardStyle: hazardStyle, hazardPointRadius: hazardPointRadius, mergeHazards: mergeHazards,
    countHazardsByKind: countHazardsByKind, formatArea: formatArea, formatHazardDistance: formatHazardDistance,
    hazardSafeUrl: hazardSafeUrl, hazardPopupModel: hazardPopupModel, sortHazards: sortHazards,
    hazardsStatusText: hazardsStatusText, hazardsShouldRun: hazardsShouldRun, hazardsInitialOn: hazardsInitialOn,
    WEATHER_STALE_MS: WEATHER_STALE_MS, WEATHER_GLYPHS: WEATHER_GLYPHS, WEATHER_VERDICTS: WEATHER_VERDICTS,
    weatherChipModel: weatherChipModel, weatherEventModel: weatherEventModel, formatVisibility: formatVisibility
  };
  root.BoardHelpers = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
