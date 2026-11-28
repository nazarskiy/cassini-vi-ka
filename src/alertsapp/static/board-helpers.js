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

  var api = {
    AIRFIELD_ID: AIRFIELD_ID, LOCODE: LOCODE, STATE_COLORS: STATE_COLORS, STATE_LABELS: STATE_LABELS,
    fmtNum: fmtNum, fmtAge: fmtAge, siteState: siteState, formatAirfieldLine: formatAirfieldLine,
    formatPortLine: formatPortLine, formatWatchlisted: formatWatchlisted, validateCustomSite: validateCustomSite,
    projectSites: projectSites, nmToPixels: nmToPixels, gridStep: gridStep, describeWatchlistHit: describeWatchlistHit,
    alertMatchesSite: alertMatchesSite, siteId: siteId, groupAlertsByEvent: groupAlertsByEvent
  };
  root.BoardHelpers = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
