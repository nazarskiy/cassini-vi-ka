/* Monitoring board: map + per-site status + add/remove sites. Classic script; uses window.BoardHelpers. */
(function () {
  'use strict';
  var H = window.BoardHelpers;
  var $ = function (s, root) { return (root || document).querySelector(s); };
  var REFRESH_MS = 15000;
  var st = {
    built: false, visible: false, overview: null, loadedAt: null, staleSince: null, inflight: false, timer: null,
    fitPending: true, selected: null, addKind: 'airfields', pendingRemove: null, pendingTimer: null, rowErrors: new Map(),
    fac: { on: false, pref: false, layerGroup: null, markers: new Map(), inflight: null, seq: 0, timer: null, lastKey: null, lastOk: false, lastTruncated: false, items: [], kinds: { hospital: true, police: true, fire_station: true }, truncated: false, complete: false },
    pendingFocus: null, pendingView: null,
    live: null, haz: null,
    L: null, mode: null, map: null, layers: new Map(), canvas: null, hits: [], searchTimer: null, searchSeq: 0, results: []
  };
  var pane = $('#boardPane'), main = $('#main');
  var LIVE_PREF_KEYS = { air: 'seclayer.board.flights', ship: 'seclayer.board.ships' };
  function mkLive(on) {
    return { on: !!on, layerGroup: null, markers: new Map(), inflight: null, seq: 0, timer: null, lastOk: null, count: null, watch: 0,
      truncated: false, clamped: false, error: null, zoomHint: false, circles: false, popup: null, popupKey: null, renderer: null, updatedAt: null };
  }
  function readLivePref(layer) {
    var v = null;
    try { v = window.localStorage.getItem(LIVE_PREF_KEYS[layer]); } catch (e) { v = null; }
    return H.liveInitialOn(v, layer);
  }
  st.live = { air: mkLive(readLivePref('air')), ship: mkLive(readLivePref('ship')) };
  var HAZ_PREF_KEY = 'seclayer.board.hazards';
  function mkHaz(on) {
    return { on: !!on, group: null, popup: null, inflight: null, seq: 0, timer: null, lastOk: null, updatedAt: null,
      count: null, byKind: null, truncated: false, error: null };
  }
  function readHazPref() {
    var v = null;
    try { v = window.localStorage.getItem(HAZ_PREF_KEY); } catch (e) { v = null; }
    return H.hazardsInitialOn(v);
  }
  st.haz = mkHaz(readHazPref());

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function toast(msg) {
    var t = $('#toast'); if (!t) return;
    t.textContent = msg; t.classList.add('show');
    setTimeout(function () { t.classList.remove('show'); }, 3600);
  }
  async function api(path, options) {
    var opts = options || {};
    var res = await fetch(path, Object.assign({}, opts, { headers: Object.assign({}, opts.body ? { 'Content-Type': 'application/json' } : {}, opts.headers || {}) }));
    if (!res.ok) {
      var msg = 'Request failed (' + res.status + ')';
      try {
        var body = await res.json(); var d = body.detail;
        if (d && typeof d === 'object' && !Array.isArray(d) && d.message) msg = d.message;
        else if (Array.isArray(d) && d[0] && d[0].msg) msg = d[0].msg;
        else if (typeof d === 'string') msg = d;
      } catch (e) { /* keep default */ }
      var err = new Error(String(msg).slice(0, 200)); err.status = res.status; throw err;
    }
    if (res.status === 204) return null;
    return res.json();
  }

  // ---- Leaflet loader -------------------------------------------------------------------
  var leafletPromise = null;
  function loadLeaflet() {
    if (window.L) return Promise.resolve(window.L);
    if (leafletPromise) return leafletPromise;
    leafletPromise = new Promise(function (resolve) {
      var done = false, timer = null;
      function finish(v) {
        if (done) return; done = true; clearTimeout(timer);
        if (!v) leafletPromise = null;
        resolve(v);
      }
      var link = document.querySelector('link[href*="leaflet@1.9.4"]');
      if (!link) {
        link = document.createElement('link'); link.rel = 'stylesheet'; link.crossOrigin = '';
        link.href = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.css'; document.head.appendChild(link);
      }
      var script = document.querySelector('script[src*="leaflet@1.9.4"]');
      if (!script) {
        script = document.createElement('script'); script.crossOrigin = '';
        script.src = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js'; document.head.appendChild(script);
      }
      script.addEventListener('load', function () { finish(window.L || null); });
      script.addEventListener('error', function () { script.remove(); finish(null); });
      timer = setTimeout(function () { finish(window.L || null); }, 5000);
    });
    return leafletPromise;
  }

  // ---- DOM skeleton -----------------------------------------------------------------------
  function build() {
    st.built = true;
    var head = el('div', 'board-head');
    head.append(el('div', 'eyebrow', 'LIVE MONITORING'));
    var h1 = el('h1', null, 'Monitoring board'); h1.id = 'boardTitle'; head.append(h1);

    var grid = el('div', 'board-grid');
    var left = el('div', 'board-left board-map-col'), right = el('div', 'board-right board-list-col');

    var bar = el('div', 'board-toolbar');
    var refresh = el('button', 'button', 'Refresh'); refresh.type = 'button'; refresh.id = 'boardRefresh';
    refresh.addEventListener('click', function () { load(); });
    var fit = el('button', 'button', 'Fit all'); fit.type = 'button';
    fit.addEventListener('click', function () { fitAll(); });
    var updated = el('span', 'board-updated', 'Not loaded'); updated.id = 'boardUpdated';
    var feeds = el('span', 'board-feeds'); feeds.id = 'boardFeeds';
    var facBtn = el('button', 'button fac-toggle', 'Facilities'); facBtn.type = 'button'; facBtn.id = 'boardFacilities';
    facBtn.setAttribute('aria-pressed', 'false'); facBtn.disabled = true; facBtn.title = 'Needs the map basemap';
    facBtn.addEventListener('click', function () { setFacilities(!st.fac.on, true); });
    var prague = el('button', 'button quiet', 'Zoom to Prague'); prague.type = 'button'; prague.id = 'boardPrague';
    prague.addEventListener('click', function () { zoomToPrague(); });
    var facStatus = el('span', 'fac-status', ''); facStatus.id = 'boardFacilityStatus'; facStatus.setAttribute('role', 'status');
    var flightsBtn = el('button', 'button fac-toggle live-toggle', 'Flights'); flightsBtn.type = 'button'; flightsBtn.id = 'boardFlights';
    flightsBtn.addEventListener('click', function () { setLive('air', !st.live.air.on, true); });
    var shipsBtn = el('button', 'button fac-toggle live-toggle', 'Ships'); shipsBtn.type = 'button'; shipsBtn.id = 'boardShips';
    shipsBtn.addEventListener('click', function () { setLive('ship', !st.live.ship.on, true); });
    var hazBtn = el('button', 'button fac-toggle live-toggle', 'Hazards'); hazBtn.type = 'button'; hazBtn.id = 'boardHazards';
    hazBtn.setAttribute('aria-pressed', 'false'); hazBtn.disabled = true; hazBtn.title = 'Needs the map basemap';
    hazBtn.addEventListener('click', function () { setHazards(!st.haz.on, true); });
    var portugal = el('button', 'button quiet', 'Zoom to Portugal'); portugal.type = 'button'; portugal.id = 'boardPortugal';
    portugal.addEventListener('click', function () { zoomToPortugal(); });
    var liveStatus = el('span', 'fac-status live-status', ''); liveStatus.id = 'boardLiveStatus'; liveStatus.setAttribute('role', 'status');
    var hazStatusEl = el('span', 'fac-status live-status', ''); hazStatusEl.id = 'boardHazardStatus'; hazStatusEl.setAttribute('role', 'status');
    bar.append(refresh, fit, facBtn, flightsBtn, shipsBtn, hazBtn, prague, portugal, facStatus, liveStatus, hazStatusEl, updated, feeds);
    liveSyncButtons(); hazSyncButton();
    try { st.fac.pref = window.localStorage.getItem('seclayer.board.facilities') === '1'; } catch (e) { st.fac.pref = false; }
    var legend = el('div', 'fac-legend'); legend.id = 'boardFacilityLegend'; legend.hidden = true;
    var hazLegend = el('div', 'fac-legend haz-legend'); hazLegend.id = 'boardHazardLegend'; hazLegend.hidden = true;

    var notice = el('div', 'notice'); notice.id = 'boardNotice'; notice.setAttribute('role', 'status'); notice.setAttribute('aria-live', 'polite');
    var mapHost = el('div', 'board-map-host'); mapHost.id = 'boardMapHost';
    var empty = el('p', 'board-empty', 'No monitored sites. Search the catalog to add one.'); empty.id = 'boardEmpty'; empty.hidden = true;
    left.append(bar, legend, hazLegend, notice, mapHost, empty);

    right.append(buildAddPanel());
    var list = el('div', 'site-list'); list.id = 'siteList'; list.setAttribute('aria-label', 'Monitored sites');
    right.append(list);

    grid.append(left, right);
    pane.append(head, grid);
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && st.visible) clearSelection();
    });
    window.addEventListener('resize', function () {
      if (st.visible && st.mode === 'canvas') drawCanvas();
      if (st.visible && st.mode === 'leaflet' && st.map) st.map.invalidateSize();
    });
  }

  function buildAddPanel() {
    var box = el('section', 'add-panel'); box.setAttribute('aria-label', 'Add site');
    box.append(el('h2', null, 'Add site'));
    var tabs = el('div', 'add-tabs'); tabs.setAttribute('role', 'group'); tabs.setAttribute('aria-label', 'Site type');
    [['airfields', 'Airfield'], ['ports', 'Port']].forEach(function (pair) {
      var b = el('button', 'view-tab' + (pair[0] === st.addKind ? ' active' : ''), pair[1]); b.type = 'button'; b.dataset.kind = pair[0];
      b.setAttribute('aria-pressed', pair[0] === st.addKind ? 'true' : 'false');
      b.addEventListener('click', function () {
        st.addKind = pair[0];
        tabs.querySelectorAll('button').forEach(function (x) { var on = x === b; x.classList.toggle('active', on); x.setAttribute('aria-pressed', on ? 'true' : 'false'); });
        updateCustomLabels(); search();
      });
      tabs.append(b);
    });
    var input = el('input'); input.type = 'search'; input.id = 'siteSearch'; input.placeholder = 'Search the catalog (name or code)';
    input.setAttribute('aria-label', 'Search the catalog'); input.autocomplete = 'off';
    input.addEventListener('input', function () { clearTimeout(st.searchTimer); st.searchTimer = setTimeout(search, 250); });
    var results = el('div', 'catalog-results'); results.id = 'catalogResults'; results.setAttribute('role', 'listbox'); results.setAttribute('aria-label', 'Catalog results');
    var addMsg = el('p', 'error'); addMsg.id = 'addMessage'; addMsg.setAttribute('role', 'alert');

    var details = el('details', 'custom-site'); details.append(el('summary', null, 'Add a custom site'));
    var form = el('form'); form.id = 'customSiteForm'; form.noValidate = true;
    function field(name, label, attrs) {
      var l = el('label'); l.append(document.createTextNode(label));
      var i = el('input'); i.name = name; Object.keys(attrs || {}).forEach(function (k) { i.setAttribute(k, attrs[k]); }); l.append(i); form.append(l); return i;
    }
    field('id', 'ID', { maxlength: '5', autocomplete: 'off' });
    field('name', 'Name', { maxlength: '100' });
    field('lon', 'Longitude', { inputmode: 'decimal' });
    field('lat', 'Latitude', { inputmode: 'decimal' });
    field('radius_nm', 'Radius (nm, optional)', { inputmode: 'decimal' });
    var cerr = el('p', 'error'); cerr.id = 'customError'; cerr.setAttribute('role', 'alert');
    var submit = el('button', 'button primary', 'Add custom site');
    form.append(cerr, submit);
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var f = form.elements;
      var v = H.validateCustomSite(st.addKind, { id: f.id.value, name: f.name.value, lon: f.lon.value, lat: f.lat.value, radius_nm: f.radius_nm.value });
      if (!v.ok) { cerr.textContent = v.error; return; }
      cerr.textContent = '';
      addSite(st.addKind, v.body, cerr).then(function (ok) { if (ok) form.reset(); });
    });
    details.append(form);
    box.append(tabs, input, results, addMsg, details);
    setTimeout(updateCustomLabels, 0);
    return box;
  }
  function updateCustomLabels() {
    var form = $('#customSiteForm'); if (!form) return;
    var air = st.addKind === 'airfields';
    form.elements.id.placeholder = air ? 'EFHK' : 'FIKTK';
    form.elements.id.maxLength = air ? 4 : 5;
    form.elements.radius_nm.placeholder = air ? '40' : '12';
  }

  // ---- Catalog search + add --------------------------------------------------------------
  function monitoredIds(kind) {
    var o = st.overview; if (!o) return new Set();
    return new Set((kind === 'airfields' ? o.airfields : o.ports).map(H.siteId));
  }
  async function search() {
    var q = $('#siteSearch').value.trim(), host = $('#catalogResults'), kind = st.addKind;
    var seq = ++st.searchSeq;
    $('#addMessage').textContent = '';
    if (q.length < 2) { host.replaceChildren(); return; }
    try {
      var items = await api('/api/sites/catalog/' + kind + '?q=' + encodeURIComponent(q) + '&limit=8');
      if (seq !== st.searchSeq) return;
      var mon = monitoredIds(kind);
      host.replaceChildren();
      if (!items.length) host.append(el('p', 'subtle', 'No catalog matches.'));
      items.forEach(function (it) {
        var id = it.icao || it.locode, row = el('div', 'catalog-row'); row.setAttribute('role', 'option');
        row.append(el('span', 'mono', id), el('span', 'catalog-name', ' ' + (it.name || '') + (it.country ? ' (' + it.country + ')' : '')));
        var b = el('button', 'button', mon.has(id) ? 'Monitored' : 'Add'); b.type = 'button'; b.disabled = mon.has(id);
        b.setAttribute('aria-label', (mon.has(id) ? 'Already monitored ' : 'Add ') + id);
        b.addEventListener('click', function () {
          b.disabled = true;
          addSite(kind, kind === 'airfields' ? { icao: id } : { locode: id }, $('#addMessage')).then(function (ok) { if (ok) search(); else b.disabled = false; });
        });
        row.append(b); host.append(row);
      });
    } catch (e) { if (seq === st.searchSeq) $('#addMessage').textContent = e.message; }
  }
  async function addSite(kind, body, errHost) {
    var id = body.icao || body.locode;
    errHost.textContent = '';
    try {
      await api('/api/sites/' + kind, { method: 'POST', body: JSON.stringify(body) });
    } catch (e) { errHost.textContent = e.message; return false; }
    toast(kind === 'airfields' ? 'Added ' + id + '. It shows no baseline until history builds up.' : 'Added ' + id + '.');
    st.fitPending = true;
    st.selected = kind + ':' + id;
    await load();
    select(st.selected, true);
    return true;
  }

  // ---- Data loading ------------------------------------------------------------------------
  async function load() {
    if (st.inflight) return;
    st.inflight = true;
    try {
      var data = await api('/api/sites/overview');
      st.overview = data; st.loadedAt = Date.now(); st.staleSince = null;
      $('#boardNotice').textContent = data.status_error ? 'Live status unavailable; showing registered sites only.' : '';
      render();
    } catch (e) {
      if (!st.staleSince) st.staleSince = st.loadedAt || Date.now();
      $('#boardNotice').textContent = 'Layer unavailable: ' + e.message;
      renderUpdated();
    } finally { st.inflight = false; }
  }
  function renderUpdated() {
    var u = $('#boardUpdated'); if (!u) return;
    var fmt = function (ms) { return new Date(ms).toISOString().slice(11, 19) + ' UTC'; };
    if (st.staleSince) { u.textContent = 'stale since ' + fmt(st.staleSince); u.classList.add('stale'); }
    else { u.classList.remove('stale'); u.textContent = st.loadedAt ? 'Updated ' + fmt(st.loadedAt) : 'Not loaded'; }
  }

  function allSites() {
    var o = st.overview; if (!o) return [];
    return o.airfields.map(function (s) { return { kind: 'airfields', site: s }; }).concat(o.ports.map(function (s) { return { kind: 'ports', site: s }; }));
  }
  function stateOf(kind, site) { return H.siteState(site, kind, st.overview.feeds, Date.now(), st.overview.status_error); }
  function keyOf(kind, site) { return kind + ':' + H.siteId(site); }

  function render() {
    renderUpdated();
    var o = st.overview, sites = allSites();
    var feedsHost = $('#boardFeeds'); feedsHost.replaceChildren();
    o.feeds.forEach(function (f) {
      var p = el('span', 'feed-pill' + (f.last_error ? ' bad' : ''), f.name + (f.last_error ? ': error' : ': ok'));
      p.title = f.last_error ? String(f.last_error).slice(0, 200) : 'Last ok ' + H.fmtAge(f.last_ok_at);
      feedsHost.append(p);
    });
    $('#boardEmpty').hidden = sites.length > 0;
    $('#boardMapHost').hidden = sites.length === 0;
    if (st.selected && !sites.some(function (x) { return keyOf(x.kind, x.site) === st.selected; })) st.selected = null;
    renderList();
    if (!sites.length) return;
    ensureView().then(function () {
      if (st.mode === 'leaflet') renderLeaflet(); else drawCanvas();
      if (st.fitPending) { st.fitPending = false; fitAll(); }
    });
  }

  // ---- Side list ---------------------------------------------------------------------------
  function popupLines(kind, site) {
    var s = site.status, lines = [];
    if (!s) lines.push(st.overview.status_error ? 'Live status unavailable' : 'Waiting for first poll');
    else if (kind === 'airfields') lines.push(H.formatAirfieldLine(s));
    else { lines.push(H.formatPortLine(s)); var w = H.formatWatchlisted(s.watchlisted_now); if (w) lines.push(w); }
    return lines;
  }
  function renderList() {
    var host = $('#siteList'), active = document.activeElement, focusKey = null, focusRole = null;
    if (active && host.contains(active) && active.dataset) { focusKey = active.dataset.key; focusRole = active.dataset.role; }
    host.replaceChildren();
    allSites().forEach(function (x) {
      var kind = x.kind, site = x.site, id = H.siteId(site), key = keyOf(kind, site), state = stateOf(kind, site), s = site.status;
      var item = el('div', 'site-item');
      var btn = el('button', 'site-row'); btn.type = 'button'; btn.dataset.kind = kind; btn.dataset.id = id; btn.dataset.key = key; btn.dataset.role = 'row';
      if (st.selected === key) btn.setAttribute('aria-current', 'true');
      var l1 = el('div', 'site-line1');
      var dot = el('span', 'site-dot ' + state); dot.style.background = H.STATE_COLORS[state]; dot.setAttribute('aria-hidden', 'true');
      l1.append(dot, el('span', 'site-state', H.STATE_LABELS[state]), el('span', 'mono site-id', id), el('span', 'site-name', site.name || ''), el('span', 'site-source', site.source || ''));
      btn.append(l1);
      var rm = el('button', 'button quiet remove-site', st.pendingRemove === key ? 'Confirm remove' : 'Remove'); rm.type = 'button';
      rm.dataset.key = key; rm.dataset.role = 'remove';
      rm.setAttribute('aria-label', st.pendingRemove === key ? 'Confirm: stop monitoring ' + id : 'Stop monitoring ' + id);
      rm.addEventListener('click', function () { removeClick(kind, id, key); });
      var line2 = el('div', 'site-line2');
      if (!s) line2.textContent = st.overview.status_error ? 'Live status unavailable' : 'Waiting for first poll';
      else line2.textContent = kind === 'airfields' ? H.formatAirfieldLine(s) : H.formatPortLine(s);
      btn.append(line2);
      var wxm = s ? H.weatherChipModel(s.weather, Date.now()) : null;
      if (wxm) {
        var wxc = el('span', 'wx-chip wx-' + wxm.tone, wxm.text); wxc.title = wxm.title;
        var wxd = el('div', 'site-wx'); wxd.append(wxc); btn.append(wxd);
      }
      if (kind === 'ports' && s) {
        var w = H.formatWatchlisted(s.watchlisted_now);
        if (w) btn.append(el('div', 'site-watch', w));
      }
      var line4 = el('div', 'site-line4 subtle');
      line4.textContent = s ? 'last poll ' + H.fmtAge(s.last_poll_at) + ' · ' + (Number.isFinite(s.events_24h) ? s.events_24h : '-') + ' events in 24 h' : '';
      btn.append(line4);
      btn.addEventListener('click', function () { select(key, true); });
      var tools = el('div', 'site-tools');
      if (s && s.events_24h > 0) {
        var open = el('button', 'link-button', 'Open alerts'); open.type = 'button';
        open.addEventListener('click', function () { window.Board.hide(); if (window.AlertsFeed) window.AlertsFeed.setSiteFilter(id); });
        tools.append(open);
      }
      var head = el('div', 'site-head'); head.append(btn, rm);
      item.append(head);
      if (tools.children.length) item.append(tools);
      var err = st.rowErrors.get(key);
      if (err) { var p = el('p', 'error', err); p.setAttribute('role', 'alert'); item.append(p); }
      host.append(item);
    });
    if (focusKey) {
      var again = host.querySelector('[data-key="' + focusKey + '"][data-role="' + focusRole + '"]');
      if (again) again.focus();
    }
  }
  function removeClick(kind, id, key) {
    if (st.pendingRemove !== key) {
      st.pendingRemove = key; st.rowErrors.delete(key);
      clearTimeout(st.pendingTimer);
      st.pendingTimer = setTimeout(function () { st.pendingRemove = null; if (st.overview) renderList(); }, 4000);
      renderList(); return;
    }
    clearTimeout(st.pendingTimer); st.pendingRemove = null;
    api('/api/sites/' + kind + '/' + encodeURIComponent(id), { method: 'DELETE' }).then(function () {
      if (st.selected === key) st.selected = null;
      st.fitPending = true; load();
    }).catch(function (e) { st.rowErrors.set(key, e.message); renderList(); });
  }

  // ---- Selection ---------------------------------------------------------------------------
  function select(key, pan) {
    st.selected = key;
    renderList();
    var row = $('#siteList [data-key="' + key + '"][data-role="row"]');
    if (row && row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
    if (st.mode === 'leaflet') {
      var l = st.layers.get(key);
      if (l) {
        if (pan) {
          if (st.map.getZoom() < 6) st.map.fitBounds(l.circle.getBounds(), { padding: [30, 30] });
          else st.map.flyTo(l.marker.getLatLng(), st.map.getZoom());
        }
        l.marker.openPopup();
      }
    } else if (st.mode === 'canvas') drawCanvas();
  }
  function clearSelection() {
    st.selected = null;
    if (st.mode === 'leaflet' && st.map) st.map.closePopup();
    if (st.overview) { renderList(); if (st.mode === 'canvas') drawCanvas(); }
  }

  // ---- Map view (Leaflet or schematic canvas) ------------------------------------------------
  function ensureView() {
    if (st.mode) return Promise.resolve();
    if (st.viewPromise) return st.viewPromise;
    st.viewPromise = loadLeaflet().then(function (L) {
      st.viewPromise = null;
      if (L) startLeaflet(L); else startCanvas();
    });
    return st.viewPromise;
  }
  function notice(text, retry) {
    var host = $('#boardMapHost'), old = $('#basemapNotice'); if (old) old.remove();
    if (!text) return;
    var n = el('div', 'basemap-notice'); n.id = 'basemapNotice'; n.append(document.createTextNode(text + ' '));
    if (retry) {
      var b = el('button', 'button quiet', 'Retry basemap'); b.type = 'button';
      b.addEventListener('click', function () {
        b.disabled = true;
        loadLeaflet().then(function (L) {
          if (!L) { b.disabled = false; toast('Basemap still unavailable'); return; }
          stopView(); startLeaflet(L); st.fitPending = true; render();
        });
      });
      n.append(b);
    }
    host.prepend(n);
  }
  function stopView() {
    facTeardown(); liveTeardown(); hazTeardown();
    if (st.map) { st.map.remove(); st.map = null; }
    st.layers = new Map(); st.canvas = null; st.mode = null;
    var host = $('#boardMapHost'); Array.from(host.children).forEach(function (c) { c.remove(); });
  }
  function startLeaflet(L) {
    st.L = L; st.mode = 'leaflet';
    var host = $('#boardMapHost'); host.replaceChildren();
    var div = el('div', 'board-map'); div.id = 'boardMap'; div.setAttribute('role', 'region'); div.setAttribute('aria-label', 'Map of monitored airfields and ports');
    host.append(div);
    st.map = L.map(div, { worldCopyJump: true }).setView([55, 15], 4);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 18, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(st.map);
    st.map.on('popupclose', function () { /* selection stays until Escape or another pick */ });
    setTimeout(function () { if (st.map) st.map.invalidateSize(); }, 0);
    facStart(); liveStart(); hazStart();
    if (st.pendingFocus) { var pf = st.pendingFocus; st.pendingFocus = null; focusFacility(pf); }
    if (st.pendingView) { st.pendingView = null; zoomToPortugal(); }
  }

  // ---- Facilities layer (T30) --------------------------------------------------------------
  function facEls() { return { btn: $('#boardFacilities'), status: $('#boardFacilityStatus'), legend: $('#boardFacilityLegend') }; }
  function facSetStatus(text, retry) {
    var e = facEls(); if (!e.status) return;
    e.status.replaceChildren(document.createTextNode(text || ''));
    if (retry) {
      var b = el('button', 'link-button', 'Retry'); b.type = 'button';
      b.addEventListener('click', function () { st.fac.lastOk = false; facFetch(); });
      e.status.append(' ', b);
    }
  }
  function facSyncButton() {
    var e = facEls(); if (!e.btn) return;
    var ready = st.mode === 'leaflet' && !!st.map;
    e.btn.disabled = !ready;
    e.btn.title = ready ? 'Show hospitals, police and fire stations (OpenStreetMap)' : 'Needs the map basemap';
    var pressed = ready && st.fac.on;
    e.btn.setAttribute('aria-pressed', pressed ? 'true' : 'false'); e.btn.classList.toggle('active', pressed);
    if (!ready) facSetStatus(st.mode === 'canvas' ? 'Map unavailable' : '');
    renderFacLegend();
  }
  function renderFacLegend() {
    var e = facEls(); if (!e.legend) return;
    e.legend.replaceChildren();
    var show = st.mode === 'leaflet' && st.fac.on;
    e.legend.hidden = !show; if (!show) return;
    var counts = H.countByKind(st.fac.items);
    H.FACILITY_KINDS.forEach(function (k) {
      var meta = H.facilityKindMeta(k), on = st.fac.kinds[k];
      var chip = el('button', 'fac-chip' + (on ? ' active' : ''), ''); chip.type = 'button'; chip.setAttribute('aria-pressed', on ? 'true' : 'false');
      var dot = el('span', 'fac-chip-dot fac-' + k, meta.glyph); chip.append(dot, document.createTextNode(' ' + meta.plural + ' ' + counts[k]));
      chip.addEventListener('click', function () {
        st.fac.kinds[k] = !st.fac.kinds[k];
        if (!H.FACILITY_KINDS.some(function (x) { return st.fac.kinds[x]; })) st.fac.kinds[k] = true;
        if (st.fac.complete) facDraw(); else { st.fac.lastKey = null; facFetch(); }
        renderFacLegend();
      });
      e.legend.append(chip);
    });
  }
  function facAbort() {
    clearTimeout(st.fac.timer); st.fac.timer = null;
    if (st.fac.inflight) { try { st.fac.inflight.abort(); } catch (e) { /* ignore */ } st.fac.inflight = null; }
  }
  function facClear() {
    if (st.fac.layerGroup) st.fac.layerGroup.clearLayers();
    st.fac.markers = new Map(); st.fac.items = []; st.fac.complete = false;
  }
  function facTeardown() {
    facAbort();
    st.fac.layerGroup = null; st.fac.markers = new Map(); st.fac.items = [];
    st.fac.lastKey = null; st.fac.lastOk = false; st.fac.lastTruncated = false; st.fac.complete = false;
  }
  function facStart() {
    var map = st.map, L = st.L;
    if (!map) return;
    if (!map.getPane('facPane')) { var p = map.createPane('facPane'); p.style.zIndex = 450; }
    st.fac.layerGroup = L.layerGroup();
    map.on('moveend', function () { if (st.fac.on) facSchedule(400); });
    if (st.fac.pref) st.fac.on = true;
    if (st.fac.on) { st.fac.layerGroup.addTo(map); map.attributionControl.addAttribution(H.FACILITY_ATTRIBUTION); }
    facSyncButton();
    if (st.fac.on) facFetch();
  }
  function setFacilities(on, byUser) {
    if (st.mode !== 'leaflet' || !st.map || !st.fac.layerGroup) return;
    var map = st.map;
    st.fac.on = !!on;
    if (byUser) {
      st.fac.pref = st.fac.on;
      try { if (st.fac.on) window.localStorage.setItem('seclayer.board.facilities', '1'); else window.localStorage.removeItem('seclayer.board.facilities'); } catch (e) { /* storage blocked */ }
    }
    if (st.fac.on) {
      st.fac.layerGroup.addTo(map); map.attributionControl.addAttribution(H.FACILITY_ATTRIBUTION);
      st.fac.lastKey = null; facFetch();
    } else {
      facAbort(); map.removeLayer(st.fac.layerGroup); map.attributionControl.removeAttribution(H.FACILITY_ATTRIBUTION);
      facClear(); st.fac.lastKey = null; st.fac.lastOk = false; facSetStatus('');
    }
    facSyncButton();
  }
  function facSchedule(ms) { clearTimeout(st.fac.timer); st.fac.timer = setTimeout(facFetch, ms); }
  function activeKinds() { return H.FACILITY_KINDS.filter(function (k) { return st.fac.kinds[k]; }); }
  function facFetch() {
    var f = st.fac, map = st.map;
    clearTimeout(f.timer); f.timer = null;
    if (!map || !f.on || st.mode !== 'leaflet') return;
    if (!H.facilityZoomOk(map.getZoom())) {
      facAbort(); facClear(); f.lastKey = null; f.lastOk = false; renderFacLegend();
      facSetStatus('Zoom in to see facilities (zoom 9+)'); return;
    }
    var b = map.getBounds(), clamp = H.facilityClampBounds({ west: b.getWest(), south: b.getSouth(), east: b.getEast(), north: b.getNorth() });
    var kinds = activeKinds(), url = clamp ? H.facilityQuery(clamp, kinds, H.FACILITY_LIMIT) : null;
    if (!url) { facAbort(); facSetStatus('Zoom in to see facilities (zoom 9+)'); return; }
    var key = url;
    if (H.facilityRequestGate({ lastKey: f.lastKey, lastOk: f.lastOk, latestSeq: f.seq, on: f.on }, key) === 'skip') return;
    if (f.inflight) { try { f.inflight.abort(); } catch (e) { /* ignore */ } }
    var seq = ++f.seq, ctl = new AbortController(); f.inflight = ctl;
    facSetStatus('Loading facilities\u2026');
    api(url, { signal: ctl.signal }).then(function (body) {
      if (H.facilityRequestGate({ lastKey: null, lastOk: false, latestSeq: f.seq, on: f.on }, key, seq) === 'drop' || st.fac !== f) return;
      f.inflight = null; f.lastKey = key; f.lastOk = true;
      f.items = H.mergeFacilityItems(body && body.items);
      f.truncated = !!(body && body.next_cursor); f.lastTruncated = f.truncated;
      f.complete = !f.truncated && kinds.length === 3;
      facDraw(clamp.clamped);
    }).catch(function (e) {
      if (e && e.name === 'AbortError') return;
      if (seq !== f.seq || !f.on) return;
      f.inflight = null; f.lastOk = false;
      facSetStatus('Facilities unavailable (' + (e && e.message ? e.message : 'error') + ')', true);
    });
  }
  function facDraw(clamped) {
    var f = st.fac, L = st.L; if (!f.layerGroup || !st.map) return;
    f.layerGroup.clearLayers(); f.markers = new Map();
    var shown = f.items.filter(function (x) { return f.kinds[x.kind] !== false; });
    var z = { hospital: 200, police: 100, fire_station: 0 };
    shown.forEach(function (x) {
      var meta = H.facilityKindMeta(x.kind);
      var cls = 'fac-marker fac-' + x.kind + (x.kind === 'hospital' && x.emergency === true ? ' fac-emergency' : '');
      var icon = L.divIcon({ className: cls, iconSize: [22, 22], iconAnchor: [11, 11], html: meta.glyph });
      var m = L.marker([x.point[1], x.point[0]], { icon: icon, pane: 'facPane', keyboard: false, title: H.facilityTitle(x), zIndexOffset: z[x.kind] || 0 });
      m.bindPopup(function () { return facPopupNode(x); });
      f.layerGroup.addLayer(m); if (x.id !== undefined) f.markers.set(String(x.id), m);
    });
    var c = H.countByKind(shown);
    var text = shown.length === 0 ? '0 facilities in view' : shown.length + ' facilities (' + c.hospital + ' hospitals, ' + c.police + ' police, ' + c.fire_station + ' fire)';
    if (f.truncated) text += ' \u00b7 showing first ' + H.FACILITY_LIMIT + ', zoom in for more';
    if (clamped) text += ' \u00b7 centre of view only';
    facSetStatus(text); renderFacLegend();
  }
  function facPopupNode(f) {
    var m = H.facilityPopupModel(f), n = el('div', 'site-popup fac-popup');
    n.append(el('strong', null, m.title));
    n.append(el('div', 'subtle', m.kindLabel + (m.subtype ? ' \u00b7 ' + m.subtype : '')));
    var pills = el('div', 'fac-pills');
    if (m.emergency === true) pills.append(el('span', 'pill emergency', 'Emergency'));
    if (m.helipad) pills.append(el('span', 'pill', 'Helipad'));
    if (m.beds !== null) pills.append(el('span', 'pill', m.beds + ' beds'));
    if (pills.children.length) n.append(pills);
    if (m.speciality.text) {
      var sp = el('div', null, m.speciality.text);
      if (m.speciality.inferred) { var inf = el('span', 'inferred', ' inferred from name'); inf.title = 'Specialities guessed from the facility name; OSM does not tag them'; sp.append(inf); }
      n.append(sp);
    }
    if (m.description) n.append(el('div', 'subtle', m.description));
    if (m.address) n.append(el('div', null, m.address));
    if (m.phone) {
      if (m.phone.href) { var a = el('a', null, m.phone.text); a.href = m.phone.href; var d = el('div'); d.append(a); n.append(d); } else n.append(el('div', null, m.phone.text));
    }
    if (m.website) { var w = el('a', null, m.website.text); w.href = m.website.href; w.target = '_blank'; w.rel = 'noopener noreferrer'; var wd = el('div'); wd.append(w); n.append(wd); }
    if (m.email) n.append(el('div', null, m.email));
    if (m.openingHours) n.append(el('div', null, 'Hours: ' + m.openingHours));
    if (m.operator) n.append(el('div', null, 'Operator: ' + m.operator));
    n.append(el('div', 'subtle', 'Source: ' + m.source));
    return n;
  }
  function focusFacility(point) {
    if (!Array.isArray(point) || !isFinite(point[0]) || !isFinite(point[1])) return;
    if (st.mode !== 'leaflet' || !st.map) {
      if (st.mode === 'canvas') { toast('Basemap unavailable, facilities need the map'); return; }
      st.pendingFocus = point; return;
    }
    setFacilities(true, true);
    st.map.setView([point[1], point[0]], 14);
  }
  function zoomToPrague() {
    var pt = [14.26, 50.1008];
    if (st.overview) {
      var lk = st.overview.airfields.filter(function (a) { return H.siteId(a) === 'LKPR' && Array.isArray(a.point); })[0];
      if (lk) pt = lk.point;
    }
    if (st.mode === 'canvas') { toast('Basemap unavailable, facilities need the map'); return; }
    if (st.mode !== 'leaflet' || !st.map) { st.pendingFocus = pt; ensureView(); return; }
    setFacilities(true, true);
    st.map.setView([pt[1], pt[0]], 11);
  }
  function startCanvas() {
    st.mode = 'canvas'; facSyncButton(); liveSyncButtons(); hazSyncButton();
    var host = $('#boardMapHost'); host.replaceChildren();
    st.canvas = el('canvas', 'board-canvas'); st.canvas.height = 420;
    st.canvas.addEventListener('click', canvasClick);
    host.append(st.canvas);
    notice('Basemap unavailable, showing a schematic.', true);
  }
  function stateStyle(state) {
    var c = H.STATE_COLORS[state];
    return { color: c, fillColor: c, dashArray: state === 'unknown' ? '6 4' : null };
  }
  function popupNode(kind, site, state) {
    var n = el('div', 'site-popup');
    var t = el('strong', null, H.siteId(site) + (site.name ? ' · ' + site.name : '')); n.append(t);
    n.append(el('div', null, H.STATE_LABELS[state]));
    popupLines(kind, site).forEach(function (line) { n.append(el('div', null, line)); });
    return n;
  }
  function renderLeaflet() {
    var L = st.L, seen = new Set();
    allSites().forEach(function (x) {
      var kind = x.kind, site = x.site, key = keyOf(kind, site), state = stateOf(kind, site), style = stateStyle(state);
      if (!Array.isArray(site.point)) return;
      seen.add(key);
      var ll = [site.point[1], site.point[0]], radiusM = (site.radius_nm || 0) * 1852;
      var circleStyle = { color: style.color, weight: 2, fillColor: style.fillColor, fillOpacity: 0.12, dashArray: style.dashArray };
      var markerStyle = { color: style.color, weight: 2, fillColor: style.fillColor, fillOpacity: 0.9, dashArray: kind === 'airfields' ? '3 3' : null };
      var entry = st.layers.get(key);
      if (!entry) {
        var circle = L.circle(ll, Object.assign({ radius: radiusM }, circleStyle)).addTo(st.map);
        var marker = L.circleMarker(ll, Object.assign({ radius: 7, className: kind === 'airfields' ? 'marker-airfield' : 'marker-port' }, markerStyle)).addTo(st.map);
        marker.bindPopup(popupNode(kind, site, state));
        var tip = document.createElement('span'); tip.textContent = H.siteId(site);
        marker.bindTooltip(tip, { permanent: false });
        marker.on('click', function () { st.selected = key; renderList(); var row = $('#siteList [data-key="' + key + '"][data-role="row"]'); if (row && row.scrollIntoView) row.scrollIntoView({ block: 'nearest' }); });
        entry = { circle: circle, marker: marker };
        st.layers.set(key, entry);
      } else {
        entry.circle.setLatLng(ll); entry.circle.setRadius(radiusM); entry.circle.setStyle(circleStyle);
        entry.marker.setLatLng(ll); entry.marker.setStyle(markerStyle);
        entry.marker.setPopupContent(popupNode(kind, site, state));
      }
    });
    st.layers.forEach(function (entry, key) {
      if (!seen.has(key)) { entry.circle.remove(); entry.marker.remove(); st.layers.delete(key); }
    });
  }
  function fitAll() {
    if (!st.overview || !allSites().length) return;
    if (st.mode === 'leaflet' && st.map) {
      var group = []; st.layers.forEach(function (e) { group.push(e.circle); });
      if (group.length) st.map.fitBounds(st.L.featureGroup(group).getBounds(), { padding: [30, 30] });
    } else if (st.mode === 'canvas') drawCanvas();
  }

  // ---- Canvas schematic ----------------------------------------------------------------------
  function drawCanvas() {
    var c = st.canvas; if (!c || !st.overview) return;
    var sites = allSites(), airs = sites.filter(function (x) { return x.kind === 'airfields'; }).length;
    c.width = Math.max(320, c.parentElement ? c.parentElement.clientWidth : 640);
    c.height = Math.max(240, c.clientHeight || 420);
    c.setAttribute('role', 'img'); c.setAttribute('aria-label', 'Schematic map of ' + airs + ' airfields and ' + (sites.length - airs) + ' ports');
    var ctx = c.getContext('2d'), W = c.width, Hh = c.height;
    ctx.clearRect(0, 0, W, Hh);
    var proj = H.projectSites(sites.map(function (x) { return x.site; }), W, Hh);
    var b = proj.bbox; if (!b) return;
    // lon/lat grid
    var spanLat = (b.maxY - b.minY), step = H.gridStep(spanLat);
    ctx.strokeStyle = '#dce3e8'; ctx.lineWidth = 1; ctx.fillStyle = '#8a8f98'; ctx.font = '10px sans-serif';
    for (var lat = Math.ceil((b.minY) / step) * step; lat <= b.maxY; lat += step) {
      var y = proj.project(b.lon0, lat)[1]; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke(); ctx.fillText(lat.toFixed(2) + '°', 4, y - 2);
    }
    var minLon = b.lon0 + b.minX / b.k, maxLon = b.lon0 + b.maxX / b.k, lstep = H.gridStep(maxLon - minLon);
    for (var lon = Math.ceil(minLon / lstep) * lstep; lon <= maxLon; lon += lstep) {
      var px = proj.project(lon, b.minY)[0]; ctx.beginPath(); ctx.moveTo(px, 0); ctx.lineTo(px, Hh); ctx.stroke(); ctx.fillText(lon.toFixed(2) + '°', px + 2, Hh - 4);
    }
    st.hits = [];
    sites.forEach(function (x, i) {
      var pt = proj.points[i], key = keyOf(x.kind, x.site), state = stateOf(x.kind, x.site), color = H.STATE_COLORS[state];
      ctx.save();
      ctx.fillStyle = color; ctx.strokeStyle = color; ctx.globalAlpha = 0.12;
      ctx.beginPath(); ctx.arc(pt.x, pt.y, Math.max(pt.rPx, 1), 0, Math.PI * 2); ctx.fill();
      ctx.globalAlpha = 1; ctx.lineWidth = st.selected === key ? 3 : 1.5; if (state === 'unknown') ctx.setLineDash([6, 4]);
      ctx.beginPath(); ctx.arc(pt.x, pt.y, Math.max(pt.rPx, 1), 0, Math.PI * 2); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = color;
      if (x.kind === 'airfields') { ctx.beginPath(); ctx.moveTo(pt.x, pt.y - 9); ctx.lineTo(pt.x + 9, pt.y); ctx.lineTo(pt.x, pt.y + 9); ctx.lineTo(pt.x - 9, pt.y); ctx.closePath(); ctx.fill(); }
      else { ctx.beginPath(); ctx.arc(pt.x, pt.y, 7, 0, Math.PI * 2); ctx.fill(); ctx.strokeStyle = '#fff'; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(pt.x, pt.y, 3, 0, Math.PI * 2); ctx.stroke(); }
      ctx.fillStyle = '#26323a'; ctx.font = '11px sans-serif'; ctx.fillText(pt.id, pt.x + 12, pt.y + 4);
      ctx.restore();
      st.hits.push({ key: key, x: pt.x, y: pt.y });
    });
  }
  function canvasClick(ev) {
    var r = st.canvas.getBoundingClientRect(), x = (ev.clientX - r.left) * (st.canvas.width / r.width), y = (ev.clientY - r.top) * (st.canvas.height / r.height);
    var best = null, bd = 12;
    st.hits.forEach(function (h) { var d = Math.hypot(h.x - x, h.y - y); if (d <= bd) { bd = d; best = h; } });
    if (best) select(best.key, false);
  }


  // ---- Live positions: Flights + Ships layers (T32) ---------------------------------------------
  var LIVE_NAMES = { air: 'Flights', ship: 'Ships' };
  var LIVE_COLORS = { 'live-watch': '#c4452d', 'live-low': '#d98a00', 'live-ground': '#8aa0b0', 'live-neutral-air': '#1f6fb2', 'live-neutral-ship': '#1b8a8a' };
  var LIVE_SVG = {
    air: '<svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path class="live-shape" d="M12 1.5l1.8 7.2 8.2 5v2.3l-8.2-2.4-.5 6 2.2 1.7V23L12 21.8 8.5 23v-1.7l2.2-1.7-.5-6L2 16v-2.3l8.2-5z"/><circle class="live-dotshape" cx="12" cy="12" r="5"/></svg>',
    ship: '<svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path class="live-shape" d="M12 2l5.5 8.5-1 11.5h-9l-1-11.5z"/><circle class="live-dotshape" cx="12" cy="12" r="5"/></svg>'
  };
  function liveEls() { return { air: $('#boardFlights'), ship: $('#boardShips'), status: $('#boardLiveStatus') }; }
  function liveKeyFn(layer) { return layer === 'air' ? H.aircraftKey : H.vesselKey; }
  function liveReady() { return st.mode === 'leaflet' && !!st.map; }
  function liveSyncButtons() {
    var e = liveEls(), ready = liveReady();
    ['air', 'ship'].forEach(function (layer) {
      var b = e[layer]; if (!b) return;
      b.disabled = !ready;
      b.title = ready ? (layer === 'air' ? 'Show live aircraft (ADS-B)' : 'Show live ships (AIS)') : 'Needs the map basemap';
      var pressed = ready && st.live[layer].on;
      b.setAttribute('aria-pressed', pressed ? 'true' : 'false'); b.classList.toggle('active', pressed);
    });
    liveStatus();
  }
  function liveStatus() {
    var host = liveEls().status; if (!host) return;
    host.replaceChildren();
    if (st.mode !== 'leaflet') { if (st.mode === 'canvas') host.append(document.createTextNode('Map unavailable')); return; }
    var lv = st.live, view = function (f) {
      return { on: f.on, zoomHint: f.zoomHint, count: f.count, watch: f.watch, truncated: f.truncated, error: f.error, clamped: f.clamped };
    };
    var t = H.liveStatusText({ air: view(lv.air), ship: view(lv.ship) }), latest = 0;
    t.parts.forEach(function (p, i) {
      if (i) host.append(document.createTextNode(' · '));
      host.append(document.createTextNode(p.text));
      if (p.error) {
        var b = el('button', 'link-button', 'Retry'); b.type = 'button';
        b.addEventListener('click', function () { liveFetch(p.layer); });
        host.append(' ', b);
      } else if (lv[p.layer].updatedAt) latest = Math.max(latest, lv[p.layer].updatedAt);
    });
    if (latest) host.append(document.createTextNode(' · updated ' + new Date(latest).toISOString().slice(11, 19) + ' UTC'));
  }
  function liveAbort(f) {
    clearTimeout(f.timer); f.timer = null;
    if (f.inflight) { try { f.inflight.abort(); } catch (e) { /* ignore */ } f.inflight = null; }
  }
  function liveClearMarkers(f) {
    if (f.layerGroup) f.layerGroup.clearLayers();
    f.markers = new Map(); f.circles = false; f.count = null; f.watch = 0;
    if (f.popupKey !== null && f.popup && st.map) st.map.closePopup(f.popup);
    f.popupKey = null;
  }
  function liveStop() { ['air', 'ship'].forEach(function (l) { liveAbort(st.live[l]); }); }
  function liveResume() {
    if (!liveReady()) return;
    ['air', 'ship'].forEach(function (l) { if (st.live[l].on) liveFetch(l); });
  }
  function liveTeardown() {
    ['air', 'ship'].forEach(function (l) {
      var f = st.live[l]; liveAbort(f); f.seq++;
      st.live[l] = mkLive(f.on);
    });
  }
  function liveSchedule(layer, ms) {
    var f = st.live[layer];
    clearTimeout(f.timer);
    f.timer = setTimeout(function () {
      if (st.live[layer] !== f || !st.map || !f.layerGroup || st.mode !== 'leaflet') return;
      liveFetch(layer);
    }, ms);
  }
  function liveStart() {
    var map = st.map, L = st.L; if (!map) return;
    if (!map.getPane('shipPane')) map.createPane('shipPane').style.zIndex = 440;
    if (!map.getPane('airPane')) map.createPane('airPane').style.zIndex = 460;
    ['air', 'ship'].forEach(function (layer) {
      var f = st.live[layer];
      f.layerGroup = L.featureGroup();   // FeatureGroup bubbles marker clicks (LayerGroup does not)
      f.popup = L.popup();
      f.renderer = L.canvas({ padding: 0.5, pane: layer === 'air' ? 'airPane' : 'shipPane' });
      f.layerGroup.on('click', function (e) {
        var m = e.layer; if (!m || !m._live || st.live[layer] !== f || !st.map) return;
        f.popupKey = liveKeyFn(layer)(m._live);
        f.popup.setLatLng(m.getLatLng()).setContent(livePopupNode(layer, m._live)).openOn(st.map);
      });
    });
    map.on('popupclose', function (e) {
      ['air', 'ship'].forEach(function (l) { var f = st.live[l]; if (e.popup === f.popup) f.popupKey = null; });
    });
    map.on('moveend', function () {
      if (!st.map) return;
      ['air', 'ship'].forEach(function (l) { if (st.live[l].on) liveSchedule(l, 400); });
    });
    ['air', 'ship'].forEach(function (layer) {
      var f = st.live[layer];
      if (!f.on) return;
      f.layerGroup.addTo(map); map.attributionControl.addAttribution(liveAttribution(layer));
    });
    liveSyncButtons();
    if (st.visible) liveResume();
  }
  function liveAttribution(layer) { return layer === 'air' ? H.LIVE_AIRCRAFT_ATTRIBUTION : H.LIVE_SHIP_ATTRIBUTION; }
  function setLive(layer, on, byUser) {
    var f = st.live[layer];
    if (!liveReady() || !f.layerGroup) return;
    on = !!on;
    if (byUser) { try { window.localStorage.setItem(LIVE_PREF_KEYS[layer], on ? '1' : '0'); } catch (e) { /* storage blocked */ } }
    var map = st.map;
    if (on === f.on && map.hasLayer(f.layerGroup) === on) { liveSyncButtons(); return; }
    f.on = on;
    if (on) {
      f.layerGroup.addTo(map); map.attributionControl.addAttribution(liveAttribution(layer));
      f.zoomHint = false; f.error = null; liveFetch(layer);
    } else {
      f.seq++; liveAbort(f);
      map.removeLayer(f.layerGroup); map.attributionControl.removeAttribution(liveAttribution(layer));
      liveClearMarkers(f);
      f.error = null; f.zoomHint = false; f.lastOk = null; f.truncated = false; f.clamped = false; f.updatedAt = null;
    }
    liveSyncButtons();
  }
  function liveFetch(layer) {
    var f = st.live[layer], map = st.map;
    if (!map || !f.layerGroup || st.mode !== 'leaflet') return;
    clearTimeout(f.timer); f.timer = null;
    if (!H.liveShouldRun({ on: f.on, boardVisible: st.visible, docHidden: document.hidden, mode: st.mode })) return;
    var b = map.getBounds(), clamp = H.facilityClampBounds({ west: b.getWest(), south: b.getSouth(), east: b.getEast(), north: b.getNorth() });
    if (layer === 'ship' && !H.liveShipZoomOk(map.getZoom())) {
      f.seq++; liveAbort(f); liveClearMarkers(f); f.zoomHint = true; f.error = null; liveStatus(); return;
    }
    f.zoomHint = false;
    var url = clamp ? (layer === 'air' ? H.liveAircraftQuery(clamp, H.LIVE_AIRCRAFT_MAX_AGE_S) : H.liveVesselQuery(clamp, H.LIVE_VESSEL_MAX_AGE_S)) : null;
    if (!url) { f.seq++; liveAbort(f); liveStatus(); return; }
    f.clamped = clamp.clamped;
    if (f.inflight) { try { f.inflight.abort(); } catch (e) { /* ignore */ } }
    var seq = ++f.seq, ctl = new AbortController(); f.inflight = ctl;
    liveStatus();
    api(url, { signal: ctl.signal }).then(function (body) {
      if (st.live[layer] !== f || H.liveRequestGate({ on: f.on, latestSeq: f.seq }, seq) === 'drop') return;
      f.inflight = null; f.lastOk = Date.now(); f.error = null;
      var gen = body && typeof body.generated_at === 'string' ? Date.parse(body.generated_at) : NaN;
      f.updatedAt = isNaN(gen) ? Date.now() : gen;
      liveApply(layer, body && body.items);
      liveStatus();
      liveSchedule(layer, H.LIVE_REFRESH_MS);
    }).catch(function (e) {
      if (e && e.name === 'AbortError') return;
      if (st.live[layer] !== f || seq !== f.seq || !f.on) return;
      f.inflight = null; f.error = e && e.message ? e.message : 'error';
      if (H.liveIsStale(f.lastOk, Date.now())) liveClearMarkers(f);
      liveStatus();
      liveSchedule(layer, H.LIVE_REFRESH_MS);
    });
  }
  function liveMarkerColor(layer, cls) { return cls === 'live-neutral' ? LIVE_COLORS['live-neutral-' + layer] : LIVE_COLORS[cls]; }
  function liveApplyMarker(layer, m) {
    var item = m._live; if (!item) return;
    var cls = layer === 'air' ? H.aircraftClass(item) : H.shipClass(item);
    var rot = layer === 'air' ? H.aircraftRotation(item) : H.shipRotation(item);
    if (m._circle) { m.setStyle({ color: liveMarkerColor(layer, cls), fillColor: liveMarkerColor(layer, cls) }); return; }
    var node = m.getElement && m.getElement(); if (!node) return;
    var g = node.firstChild; if (!g) return;
    g.className = 'live-glyph ' + (layer === 'air' ? 'live-ac ' : 'live-ship ') + cls + (rot === null ? ' live-dot' : '');
    g.style.transform = rot === null ? '' : 'rotate(' + rot + 'deg)';
    node.title = liveTitle(layer, item);
  }
  function liveTitle(layer, it) {
    if (layer === 'air') return H.aircraftPopupModel(it).title;
    return H.vesselPopupModel(it).title;
  }
  function liveSetItem(layer, m, item) {
    var wasWatch = m._watch;
    m._live = item; m._watch = item.watchlisted === true;
    if (!m._circle && wasWatch !== m._watch) m.setZIndexOffset(m._watch ? 1000 : 0);
    liveApplyMarker(layer, m);
  }
  function liveMakeMarker(layer, item, circle) {
    var L = st.L, f = st.live[layer], ll = [item.point[1], item.point[0]], m;
    if (circle) {
      m = L.circleMarker(ll, { radius: 4, weight: 1, fillOpacity: 0.85, renderer: f.renderer, pane: layer === 'air' ? 'airPane' : 'shipPane' });
      m._circle = true;
    } else {
      var icon = L.divIcon({ className: 'live-marker', iconSize: [24, 24], iconAnchor: [12, 12], html: '<span class="live-glyph">' + LIVE_SVG[layer] + '</span>' });
      m = L.marker(ll, { icon: icon, pane: layer === 'air' ? 'airPane' : 'shipPane', keyboard: false, title: liveTitle(layer, item), zIndexOffset: item.watchlisted === true ? 1000 : 0 });
      m.on('add', function () { liveApplyMarker(layer, m); });
    }
    m._watch = item.watchlisted === true; m._live = item;
    return m;
  }
  function liveApply(layer, rawItems) {
    var f = st.live[layer], map = st.map, keyFn = liveKeyFn(layer);
    if (!f.layerGroup || !map) return;
    var items = H.mergeLive(rawItems, keyFn);
    f.truncated = items.length >= H.LIVE_LIMIT;
    var circles = H.liveUseCircles(items.length);
    if (circles !== f.circles) { f.layerGroup.clearLayers(); f.markers = new Map(); f.circles = circles; }
    var d = H.diffLive(Array.from(f.markers.keys()), items, keyFn);
    d.remove.forEach(function (k) {
      var m = f.markers.get(k);
      if (m) f.layerGroup.removeLayer(m);
      f.markers.delete(k);
      if (f.popupKey === k) map.closePopup(f.popup);
    });
    d.update.forEach(function (it) {
      var k = keyFn(it), m = f.markers.get(k); if (!m) return;
      m.setLatLng([it.point[1], it.point[0]]);
      liveSetItem(layer, m, it);
      if (f.popupKey === k && f.popup && f.popup.isOpen && f.popup.isOpen()) f.popup.setContent(livePopupNode(layer, it));
    });
    d.add.forEach(function (it) {
      var m = liveMakeMarker(layer, it, circles);
      f.markers.set(keyFn(it), m); f.layerGroup.addLayer(m); liveApplyMarker(layer, m);
    });
    f.count = items.length;
    f.watch = items.filter(function (i) { return i.watchlisted === true; }).length;
  }
  function livePopupNode(layer, item) {
    var m = layer === 'air' ? H.aircraftPopupModel(item) : H.vesselPopupModel(item);
    var n = el('div', 'site-popup live-popup');
    n.append(el('strong', null, m.title));
    if (m.subtitle) n.append(el('div', 'subtle', m.subtitle));
    var pillText = layer === 'air' ? (m.watchlisted ? 'Watchlist' : '') : (m.watchlisted ? (m.risk || 'Watchlist') : '');
    if (pillText) { var pills = el('div', 'fac-pills'); pills.append(el('span', 'pill live-pill-watch', pillText)); n.append(pills); }
    m.rows.forEach(function (r) {
      var row = el('div', 'live-row'); row.append(el('span', 'live-label', r[0]), el('span', null, r[1])); n.append(row);
    });
    if (m.source) n.append(el('div', 'subtle', 'Source: ' + m.source));
    return n;
  }
  function zoomToPortugal() {
    var v = H.livePortugalView();
    if (st.mode === 'canvas') { toast('Basemap unavailable, live layers need the map'); return; }
    if (!liveReady() || !st.live.air.layerGroup) { st.pendingView = v; ensureView(); return; }
    setLive('air', true, false); setLive('ship', true, false);
    st.map.setView(v.center, v.zoom);
  }

  // ---- Hazards layer (T37b) ---------------------------------------------------------------------
  function hazEls() { return { btn: $('#boardHazards'), status: $('#boardHazardStatus'), legend: $('#boardHazardLegend') }; }
  function hazReady() { return st.mode === 'leaflet' && !!st.map; }
  function hazSyncButton() {
    var b = hazEls().btn; if (!b) return;
    var ready = hazReady(), h = st.haz;
    b.disabled = !ready;
    b.title = ready ? 'Show fire and flood hazard zones (EFFIS, GDACS)' : 'Needs the map basemap';
    var pressed = ready && h.on;
    b.setAttribute('aria-pressed', pressed ? 'true' : 'false'); b.classList.toggle('active', pressed);
    hazStatus();
  }
  function hazStatus() {
    var e = hazEls(), host = e.status; if (!host) return;
    var h = st.haz;
    host.replaceChildren();
    if (e.legend) { e.legend.replaceChildren(); e.legend.hidden = true; }
    if (st.mode !== 'leaflet') { if (st.mode === 'canvas' && h.on) host.append(document.createTextNode('Map unavailable')); return; }
    var text = H.hazardsStatusText({ on: h.on, count: h.count, byKind: h.byKind, error: h.error, truncated: h.truncated });
    if (!text) return;
    host.append(document.createTextNode(text));
    if (h.error) {
      var b = el('button', 'link-button', 'Retry'); b.type = 'button';
      b.addEventListener('click', function () { hazFetch(); });
      host.append(' ', b);
    } else if (h.updatedAt && typeof h.count === 'number') {
      host.append(document.createTextNode(' · updated ' + new Date(h.updatedAt).toISOString().slice(11, 19) + ' UTC'));
    }
    if (e.legend && h.count > 0 && h.byKind) {
      H.HAZARD_KINDS.forEach(function (k) {
        var n = h.byKind[k]; if (!(n > 0)) return;
        var meta = H.hazardKindMeta(k), chip = el('span', 'haz-chip');
        var dot = el('span', 'haz-dot'); dot.style.background = meta.color;
        chip.append(dot, document.createTextNode(meta.label + ' ' + n));
        e.legend.append(chip);
      });
      e.legend.hidden = e.legend.childNodes.length === 0;
    }
  }
  function hazAbort(h) {
    clearTimeout(h.timer); h.timer = null;
    if (h.inflight) { try { h.inflight.abort(); } catch (e) { /* ignore */ } h.inflight = null; }
  }
  function hazStop() { hazAbort(st.haz); }
  function hazResume() { if (hazReady() && st.haz.on) hazFetch(); }
  function hazTeardown() {
    var h = st.haz; hazAbort(h); h.seq++;
    st.haz = mkHaz(h.on);
  }
  function hazRemoveGroup(h) {
    if (h.group && st.map) st.map.removeLayer(h.group);
    h.group = null;
    if (h.popup && st.map) st.map.closePopup(h.popup);
  }
  function hazStart() {
    var map = st.map, L = st.L, h = st.haz; if (!map) return;
    if (!map.getPane('hazPane')) map.createPane('hazPane').style.zIndex = 420;
    h.popup = L.popup();
    if (h.on) map.attributionControl.addAttribution(H.HAZARD_ATTRIBUTION);
    hazSyncButton();
    if (h.on && st.visible) hazFetch();
  }
  function setHazards(on, byUser) {
    var h = st.haz, map = st.map;
    if (!hazReady()) return;
    on = !!on;
    if (byUser) { try { window.localStorage.setItem(HAZ_PREF_KEY, on ? '1' : '0'); } catch (e) { /* storage blocked */ } }
    if (on === h.on) { hazSyncButton(); return; }
    h.on = on;
    if (on) {
      map.attributionControl.addAttribution(H.HAZARD_ATTRIBUTION);
      h.error = null; hazSyncButton(); hazFetch();
    } else {
      h.seq++; hazAbort(h);
      hazRemoveGroup(h);
      map.attributionControl.removeAttribution(H.HAZARD_ATTRIBUTION);
      h.count = null; h.byKind = null; h.truncated = false; h.error = null; h.lastOk = null; h.updatedAt = null;
      hazSyncButton();
    }
  }
  function hazSchedule(h) {
    clearTimeout(h.timer);
    h.timer = setTimeout(function () {
      if (st.haz !== h || !st.map || st.mode !== 'leaflet') return;
      hazFetch();
    }, H.HAZARD_REFRESH_MS);
  }
  function hazFetch() {
    var h = st.haz;
    if (!hazReady()) return;
    clearTimeout(h.timer); h.timer = null;
    if (!H.hazardsShouldRun({ on: h.on, boardVisible: st.visible, docHidden: document.hidden, mode: st.mode })) return;
    if (h.inflight) { try { h.inflight.abort(); } catch (e) { /* ignore */ } }
    var seq = ++h.seq, ctl = new AbortController(); h.inflight = ctl;
    hazStatus();
    api(H.hazardsQuery(), { signal: ctl.signal }).then(function (body) {
      if (st.haz !== h || !st.map || st.mode !== 'leaflet' || H.liveRequestGate({ on: h.on, latestSeq: h.seq }, seq) === 'drop') return;
      h.inflight = null; h.error = null; h.lastOk = Date.now(); h.updatedAt = h.lastOk;
      h.truncated = !!body && body.truncated === true;
      hazDraw(body);
      hazSyncButton();
      hazSchedule(h);
    }).catch(function (e) {
      if (e && e.name === 'AbortError') return;
      if (st.haz !== h || !st.map || st.mode !== 'leaflet' || seq !== h.seq || !h.on) return;
      h.inflight = null; h.error = e && e.message ? e.message : 'error';
      hazStatus();
      hazSchedule(h);
    });
  }
  function hazDraw(body) {
    var h = st.haz, map = st.map, L = st.L;
    var features = H.mergeHazards(body);
    h.count = features.length; h.byKind = H.countHazardsByKind(features);
    var renderer = L.canvas({ padding: 0.5, pane: 'hazPane' });
    var group = L.geoJSON(features, {
      pane: 'hazPane', renderer: renderer,
      style: function (f) { return H.hazardStyle(f && f.properties); },
      pointToLayer: function (f, ll) {
        var s = H.hazardStyle(f.properties);
        return L.circleMarker(ll, { pane: 'hazPane', renderer: renderer, radius: H.hazardPointRadius(f.properties),
          color: s.color, weight: s.weight, fillColor: s.fillColor, fillOpacity: s.fillOpacity, dashArray: s.dashArray });
      },
      onEachFeature: function (f, layer) {
        layer.on('click', function (e) {
          if (st.haz !== h || !st.map) return;
          h.popup.setLatLng(e.latlng).setContent(hazPopupNode(f.properties)).openOn(st.map);
        });
      }
    });
    var old = h.group;
    group.addTo(map); h.group = group;
    if (old) map.removeLayer(old);
  }
  function hazPopupNode(props) {
    var m = H.hazardPopupModel(props, Date.now()), n = el('div', 'site-popup live-popup haz-popup');
    n.append(el('strong', null, m.title));
    if (m.subtitle) n.append(el('div', 'subtle', m.subtitle));
    m.rows.forEach(function (r) {
      var row = el('div', 'live-row'); row.append(el('span', 'live-label', r[0]), el('span', null, r[1])); n.append(row);
    });
    if (m.source) n.append(el('div', 'subtle', 'Source: ' + m.source + (m.license ? ' (' + m.license + ')' : '')));
    if (m.url) {
      var a = el('a', null, 'Source page'); a.href = m.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
      n.append(a);
    }
    return n;
  }

  // ---- Show / hide ---------------------------------------------------------------------------
  function startTimer() {
    stopTimer();
    st.timer = setInterval(function () { if (st.visible && !document.hidden && !st.inflight) load(); }, REFRESH_MS);
  }
  function stopTimer() { if (st.timer) { clearInterval(st.timer); st.timer = null; } }
  function setButtons(board) {
    var f = $('#viewFeed'), b = $('#viewBoard');
    f.classList.toggle('active', !board); b.classList.toggle('active', board);
    f.setAttribute('aria-pressed', board ? 'false' : 'true'); b.setAttribute('aria-pressed', board ? 'true' : 'false');
  }
  function show() {
    if (!st.built) build();
    st.visible = true; main.hidden = true; pane.hidden = false; setButtons(true);
    if (location.hash !== '#monitoring') history.replaceState(null, '', '#monitoring');
    if (st.map) setTimeout(function () { if (st.map) st.map.invalidateSize(); liveResume(); hazResume(); }, 0);
    load(); startTimer();
  }
  function hide() {
    st.visible = false; pane.hidden = true; main.hidden = false; setButtons(false); stopTimer(); liveStop(); hazStop();
    if (location.hash === '#monitoring') history.replaceState(null, '', location.pathname + location.search);
  }
  function showFacility(point) {
    show();
    if (st.mode === 'leaflet' && st.map) focusFacility(point);
    else if (st.mode === 'canvas') toast('Basemap unavailable, facilities need the map');
    else { st.pendingFocus = point; ensureView(); }
  }
  window.Board = { show: show, hide: hide, showFacility: showFacility };
  $('#viewBoard').addEventListener('click', show);
  $('#viewFeed').addEventListener('click', hide);
  document.addEventListener('visibilitychange', function () {
    if (st.visible && !document.hidden) load();
    if (document.hidden) { liveStop(); hazStop(); } else if (st.visible) { liveResume(); hazResume(); }
  });
  window.addEventListener('hashchange', function () {
    if (location.hash === '#monitoring' && !st.visible) show();
    else if (location.hash !== '#monitoring' && st.visible) hide();
  });
  if (location.hash === '#monitoring') show();
})();
