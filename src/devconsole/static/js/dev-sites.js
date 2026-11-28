import { registerTab, api, h, store, navigate, renderJson, poll, fmtAge, pill } from "./core.js";
import { mergeSites, siteState, buildSiteBody, STATE_LABEL } from "./sites.js";

const dash = (v) => (v === null || v === undefined || v === "" || (typeof v === "number" && !Number.isFinite(v)) ? "-" : String(v));
const one = (v) => (typeof v === "number" && Number.isFinite(v) ? String(Math.round(v * 10) / 10) : "-");
const failText = (r) => `Failed: ${r.status || r.error}${r.status === 401 ? " Set the layer API key in Settings." : ""}`;

function liveText(kind, st) {
  if (!st) return "-";
  if (kind === "airfields") return `${dash(st.aircraft_now)} ac · ${one(st.movements_last_hour)}/${one(st.expected_movements)}`;
  return `${dash(st.vessels_now)} vessels · ${dash(st.at_anchor)} anch · ${dash(st.moored)} moored`;
}

registerTab({
  id: "sites", title: "Sites", group: "dev", order: 40,
  mount(root) {
    let alive = true, feeds = [], pendingRemove = null, pendingTimer = null, lastAirfields = [], lastPorts = [];
    const msg = h("div", { "aria-live": "polite" });
    const airBody = h("tbody"), portBody = h("tbody");
    const statusBox = h("div", { class: "stack" }), statusAge = h("span", { class: "muted small" });
    const resultBox = h("div", { class: "stack", "aria-live": "polite" });
    const cols = ["state", "id", "name", "lon", "lat", "radius nm", "source", "live", ""];
    const table = (title, body) => h("section", { class: "panel table-wrap" }, h("h2", { text: title }),
      h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: title }),
        h("thead", {}, h("tr", {}, cols.map((t) => h("th", { scope: "col", text: t })))), body));

    const showResult = (r) => {
      resultBox.replaceChildren(h("div", { class: "toolbar" }, pill(r.ok ? "ok" : "bad", `HTTP ${r.status || "network error"}`), h("span", { class: "muted small", text: `${r.ms} ms` })),
        r.data !== null && r.data !== undefined ? renderJson(r.data, { collapsed: false }) : h("p", { class: "muted small", text: r.error || "(empty body)" }));
    };

    const clearPending = () => { pendingRemove = null; if (pendingTimer) clearTimeout(pendingTimer); pendingTimer = null; };
    const remove = async (kind, id) => {
      const r = await api("layer", `/v1/${kind}/${encodeURIComponent(id)}`, { method: "DELETE" });
      showResult(r);
      clearPending();
      await refresh();
    };

    const rowFor = (kind, s) => {
      const id = kind === "airfields" ? s.icao : s.locode, key = `${kind}:${id}`;
      const state = siteState(s, kind, feeds, Date.now());
      const rm = h("button", { class: "btn small", type: "button", "aria-label": `Stop monitoring ${id}`, text: pendingRemove === key ? "Confirm remove" : "Remove" });
      rm.addEventListener("click", () => {
        if (pendingRemove === key) { rm.disabled = true; remove(kind, id); return; }
        clearPending(); pendingRemove = key; rm.textContent = "Confirm remove";
        pendingTimer = setTimeout(() => { pendingRemove = null; if (alive) rm.textContent = "Remove"; }, 4000);
      });
      const events = h("button", { class: "btn small", type: "button", text: "Events", onClick: () => {
        const f = store.getJson("events.filter", {}) || {};
        f[kind === "airfields" ? "airfield" : "port"] = id; store.setJson("events.filter", f); navigate("#dev/events");
      } });
      const acts = [events];
      if (kind === "airfields") acts.push(h("button", { class: "btn small", type: "button", text: "Baselines", onClick: () => navigate("#dev/baselines", { airfield: id }) }));
      acts.push(rm);
      const pt = s.point || [];
      return h("tr", {}, h("td", { class: "nowrap" }, h("span", { class: "site-dot " + state }), STATE_LABEL[state]),
        h("td", { class: "mono", text: id }), h("td", { text: s.name || "-" }),
        h("td", { class: "mono", text: typeof pt[0] === "number" ? pt[0].toFixed(4) : "-" }), h("td", { class: "mono", text: typeof pt[1] === "number" ? pt[1].toFixed(4) : "-" }),
        h("td", { class: "mono", text: dash(s.radius_nm) }), h("td", { text: dash(s.source) }),
        h("td", { class: "mono small", text: liveText(kind, s.status) }), h("td", {}, h("div", { class: "toolbar" }, acts)));
    };
    const empty = (t) => h("tr", {}, h("td", { colspan: cols.length, class: "muted", text: t }));

    async function refresh() {
      const [af, pt, st] = await Promise.all([api("layer", "/v1/airfields"), api("layer", "/v1/ports"), api("layer", "/v1/status")]);
      if (!alive) return;
      const bad = [af, pt].find((r) => !r.ok);
      if (bad) { msg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: failText(bad) })); return; }
      msg.replaceChildren();
      const statusData = st.ok && st.data && typeof st.data === "object" ? st.data : null;
      feeds = statusData && Array.isArray(statusData.feeds) ? statusData.feeds : [];
      lastAirfields = af.data || []; lastPorts = pt.data || [];
      const m = mergeSites(lastAirfields, lastPorts, statusData);
      airBody.replaceChildren(...(m.airfields.length ? m.airfields.map((s) => rowFor("airfields", s)) : [empty("No airfields monitored.")]));
      portBody.replaceChildren(...(m.ports.length ? m.ports.map((s) => rowFor("ports", s)) : [empty("No ports monitored.")]));
      if (!statusData) {
        statusAge.textContent = "";
        statusBox.replaceChildren(h("div", { class: "notice warn", role: "status", text: "Status unavailable" + (st.status ? ` (HTTP ${st.status})` : st.error ? ` (${st.error})` : "") }));
      } else {
        statusAge.textContent = statusData.generated_at ? `generated ${fmtAge(statusData.generated_at)} ago` : "";
        statusBox.replaceChildren(h("div", { class: "chips" }, feeds.map((f) => pill(f.last_error ? "bad" : "ok", `${f.name} (${f.domain}): ${f.last_error ? "error: " + f.last_error : "ok"}`))), renderJson(statusData, { collapsed: false }));
      }
    }

    // Add site
    let kind = "airfields";
    const kindSel = h("select", { id: "site-kind" }, h("option", { value: "airfields", text: "Airfield" }), h("option", { value: "ports", text: "Port" }));
    const q = h("input", { id: "site-q", type: "text", placeholder: "search name or code (2+ chars)" }), country = h("input", { id: "site-country", type: "text", maxlength: 2, placeholder: "FI", style: "width:4em" });
    const results = h("div", { class: "stack" });
    const add = async (body) => {
      const r = await api("layer", `/v1/${kind}`, { method: "POST", json: body });
      showResult(r);
      if (r.ok) await refresh();
    };
    const search = async () => {
      if (q.value.trim().length < 2) { results.replaceChildren(h("p", { class: "muted small", text: "Type at least 2 characters." })); return; }
      const r = await api("layer", `/v1/${kind}/catalog`, { query: { q: q.value.trim(), country: country.value.trim().toUpperCase() || null, limit: 10 } });
      if (!alive) return;
      if (!r.ok) { results.replaceChildren(h("div", { class: "notice bad", role: "alert", text: failText(r) })); return; }
      const have = new Set((kind === "airfields" ? lastAirfields.map((a) => a.icao) : lastPorts.map((p) => p.locode)));
      const rows = (r.data || []).map((c) => {
        const id = kind === "airfields" ? c.icao : c.locode;
        const b = h("button", { class: "btn small", type: "button", text: have.has(id) ? "Monitored" : "Add", disabled: have.has(id) });
        b.addEventListener("click", () => { b.disabled = true; add(kind === "airfields" ? { icao: id } : { locode: id }).then(search); });
        return h("tr", {}, h("td", { class: "mono", text: id }), h("td", { text: c.name }), h("td", { text: c.country || "" }),
          h("td", { class: "mono", text: c.point ? c.point.map((x) => x.toFixed(3)).join(", ") : "-" }), h("td", {}, b));
      });
      results.replaceChildren(rows.length ? h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Catalog results" }),
        h("thead", {}, h("tr", {}, ["id", "name", "country", "lon, lat", ""].map((t) => h("th", { scope: "col", text: t })))), h("tbody", {}, rows)) : h("p", { class: "muted", text: "No catalog matches." }));
    };
    kindSel.addEventListener("change", () => { kind = kindSel.value; results.replaceChildren(); idIn.placeholder = kind === "airfields" ? "EFHK" : "FIHEL"; });
    const searchForm = h("form", { class: "toolbar" }, h("label", { class: "field", for: "site-kind" }, "kind", kindSel), h("label", { class: "field", for: "site-q" }, "search", q),
      h("label", { class: "field", for: "site-country" }, "country", country), h("button", { class: "btn", type: "submit", text: "Search catalog" }));
    searchForm.addEventListener("submit", (e) => { e.preventDefault(); search(); });

    const f = {};
    const field = (name, label, ph) => { const i = h("input", { id: "cs-" + name, type: "text", placeholder: ph || "" }); f[name] = i; return h("label", { class: "field", for: "cs-" + name }, label, i); };
    const idIn = field("id", "id (ICAO or LOCODE)", "EFHK");
    const customForm = h("form", { class: "toolbar" }, idIn, field("name", "name"), field("lon", "lon"), field("lat", "lat"), field("radius_nm", "radius_nm", "optional"),
      h("button", { class: "btn primary", type: "submit", text: "Add site" }));
    const customErr = h("div", { "aria-live": "polite" });
    customForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const v = buildSiteBody(kind, { id: f.id.value, name: f.name.value, lon: f.lon.value, lat: f.lat.value, radius_nm: f.radius_nm.value });
      if (!v.ok) { customErr.replaceChildren(h("div", { class: "notice bad", role: "alert", text: v.error })); return; }
      customErr.replaceChildren(); add(v.body);
    });

    root.append(h("div", { class: "view-head" }, h("h1", { text: "Sites" }), h("div", { class: "toolbar" },
        h("button", { class: "btn", type: "button", text: "Refresh", onClick: () => refresh() }), h("span", { class: "muted small", text: "auto-refresh 15 s" }))),
      msg, table("Airfields", airBody), table("Ports", portBody),
      h("section", { class: "panel stack" }, h("h2", { text: "Add site" }), searchForm, results,
        h("h3", { text: "Custom site" }), h("p", { class: "muted small", text: "Uses the kind selected above. Leave name, lon and lat empty to add a catalog entry by id." }), customForm, customErr,
        h("h3", { text: "Last response" }), resultBox),
      h("section", { class: "panel stack" }, h("h2", { text: "Raw /v1/status" }), statusAge, statusBox));
    const stop = poll(refresh, 15000);
    return () => { alive = false; stop(); clearPending(); };
  },
});
