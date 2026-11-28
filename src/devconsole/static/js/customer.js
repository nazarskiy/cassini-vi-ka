import { statusSummary, mergeSites, siteState, orderSites, STATE_LABEL } from "./sites.js";
import { registerTab, api, h, proxyUrl, sseConnect, getConfig, fmtTime, fmtNum, announce, poll } from "./core.js";

const EXAMPLES = ["events at EKCH last 24h", "events at EBBR last 24h", "events last 24h"];

registerTab({
  id: "customer", title: "Alerts", group: "customer", order: 1,
  mount(root) {
    let alive = true, filter = "new", cursor = null, newTotal = 0;
    const alerts = new Map();
    const feed = h("div", { "aria-live": "polite", "aria-label": "Alert feed" }), feedMsg = h("div", { "aria-live": "polite" });
    const more = h("button", { class: "btn", type: "button", text: "Load older alerts", hidden: true });
    const live = h("span", { class: "pill muted", text: "Connecting" });
    const count = h("span", { class: "badge", text: "0 new" });

    const who = (e) => { const s = e.subject || {}; return s.registration || s.name || s.airfield || s.port || s.callsign || s.icao24 || s.mmsi || s.operator || ""; };
    const card = (a) => {
      const e = a.event || {};
      const ack = h("button", { class: "btn small", type: "button", text: "Acknowledge", hidden: a.status !== "new" });
      ack.addEventListener("click", async () => {
        ack.disabled = true;
        const r = await api("alerts", `/api/alerts/${encodeURIComponent(a.id)}/ack`, { method: "POST" });
        if (r.ok && r.data) { alerts.set(a.id, r.data); await refresh(); } else { ack.disabled = false; feedMsg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: `Could not acknowledge (${r.status || r.error})` })); }
      });
      return h("article", { class: "alert-card " + a.status },
        h("div", { class: "toolbar" }, h("b", { text: a.rule_name || "Alert" }), h("span", { class: "badge " + (a.status === "new" ? "warn" : ""), text: a.status === "new" ? "New" : "Seen" }), h("span", { class: "muted small", text: fmtTime(e.time && (e.time.detected_at || e.time.start) || a.created_at) })),
        h("p", { text: `${who(e) ? who(e) + " · " : ""}${e.summary || "Event details are available"}` }),
        h("div", { class: "muted small", text: `Score ${fmtNum(e.score)} · Confidence ${fmtNum(e.confidence)}` }), ack,
        h("details", {}, h("summary", { class: "small", text: "Details" }), h("div", { class: "mono small", text: `alert ${a.id} · event ${a.event_id}` })));
    };
    const render = () => {
      const rows = [...alerts.values()].filter((a) => filter === "all" || a.status === "new").sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));
      feed.replaceChildren(...(rows.length ? rows.map(card) : [h("p", { class: "muted", text: filter === "new" ? "No new alerts." : "No alerts yet." })]));
      more.hidden = !cursor; count.textContent = `${newTotal} new`;
    };
    const merge = (a, fromStream) => { const prev = alerts.get(a.id); alerts.set(a.id, fromStream && prev && prev.status === "ack" ? { ...a, status: "ack", acked_at: prev.acked_at } : { ...prev, ...a }); };
    async function refresh() {
      const r = await api("alerts", "/api/alerts", { query: { limit: 50, status: filter === "new" ? "new" : null } });
      if (!alive) return;
      if (!r.ok) { feedMsg.replaceChildren(h("div", { class: "notice bad", role: "alert", text: `Alerts are unavailable right now (${r.status || r.error}).` })); return; }
      feedMsg.replaceChildren(); cursor = r.data.next_cursor; newTotal = r.data.new_total ?? 0;
      for (const a of r.data.items || []) merge(a, false);
      render();
    }
    more.addEventListener("click", async () => {
      const r = await api("alerts", "/api/alerts", { query: { limit: 50, status: filter === "new" ? "new" : null, cursor } });
      if (!r.ok) return; cursor = r.data.next_cursor; newTotal = r.data.new_total ?? newTotal; (r.data.items || []).forEach((a) => merge(a, false)); render();
    });
    const tab = (id, label) => { const b = h("button", { class: "btn small", type: "button", "aria-pressed": String(filter === id), text: label }); b.addEventListener("click", () => { filter = id; cursor = null; tabs.forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.f === filter))); refresh(); }); b.dataset.f = id; return b; };
    const tabs = [tab("new", "New"), tab("all", "All")];

    const es = sseConnect(proxyUrl("alerts", "/api/stream"), {
      onOpen: () => { live.className = "pill ok"; live.textContent = "Live"; refresh(); },
      onError: () => { live.className = "pill warn"; live.textContent = "Reconnecting"; },
      onEvent: (name, data) => { if (name === "alert" && data && data.id) { const isNew = !alerts.has(data.id); merge(data, true); if (data.status === "new") newTotal += isNew ? 1 : 0; render(); if (isNew) announce(`New alert: ${(data.event && data.event.summary) || data.rule_name || ""}`); } },
    }, { events: ["alert"] });
    const stopPoll = poll(refresh, 30000, { immediate: true });

    // monitoring summary (read-only, no status codes shown to customers)
    const monText = h("p", { "aria-live": "polite", text: "Loading monitoring status..." }), monChips = h("div", { class: "stack" }), monWatch = h("div", { class: "stack" });
    const monLink = h("a", { href: "#", target: "_blank", rel: "noopener", text: "Open the monitoring board" });
    getConfig().then((c) => { monLink.href = String(c.alerts_url || "").replace(/\/+$/, "") + "/#monitoring"; }).catch(() => { monLink.hidden = true; });
    const monitor = async () => {
      const st = await api("layer", "/v1/status");
      if (!alive) return;
      if (!st.ok || !st.data || typeof st.data !== "object") { monText.textContent = "Monitoring status is unavailable right now."; monChips.replaceChildren(); monWatch.replaceChildren(); return; }
      const [af, pt] = await Promise.all([api("layer", "/v1/airfields"), api("layer", "/v1/ports")]);
      if (!alive) return;
      const now = Date.now(), sum = statusSummary(st.data, now);
      monText.textContent = sum.text;
      const m = mergeSites(af.ok && Array.isArray(af.data) ? af.data : [], pt.ok && Array.isArray(pt.data) ? pt.data : [], st.data);
      const group = (label, kind, sites, idKey) => {
        if (!sites.length) return null;
        const items = orderSites(sites.map((s) => ({ kind, id: s[idKey], state: siteState(s, kind, st.data.feeds, now) })));
        return h("div", { class: "stack" }, h("div", { class: "muted small", text: `${label} (${items.length})` }),
          h("div", { class: "chips" }, items.map((it) => h("span", { class: "chip" }, h("span", { class: "site-dot " + it.state }), `${it.id} ${STATE_LABEL[it.state].toLowerCase()}`))));
      };
      const chips = [group("Airfields", "airfields", m.airfields, "icao"), group("Ports", "ports", m.ports, "locode")].filter(Boolean);
      monChips.replaceChildren(...chips);
      monWatch.replaceChildren(...sum.watchlisted.map((w) => h("div", { class: "notice bad", text: `${w.name} at ${w.locode}${w.risk ? ` (${w.risk})` : ""}` })));
    };
    const stopMon = poll(monitor, 15000, { immediate: true });

    // rules
    const rulesBody = h("div", { class: "stack" });
    api("alerts", "/api/rules").then((r) => {
      if (!r.ok) return rulesBody.replaceChildren(h("p", { class: "muted", text: "Rules are unavailable right now." }));
      const rs = Array.isArray(r.data) ? r.data : r.data.items || [];
      rulesBody.replaceChildren(...(rs.length ? rs.map((x) => h("div", { class: "alert-card" }, h("b", { text: x.name }), h("div", { class: "muted small", text:
        `Watches ${x.target && x.target.value ? `${x.target.kind} ${x.target.value}` : "everything"} · types: ${(x.event_types || []).join(", ") || "any"} · min score ${x.min_score ?? 0} · min confidence ${x.min_confidence ?? 0} · ${x.enabled === false ? "off" : "on"}` }))) : [h("p", { class: "muted", text: "No rules yet." })]));
    });

    // ask
    const q = h("input", { id: "ask-q", type: "text", placeholder: "events at EKCH last 24h" }), answer = h("div", { "aria-live": "polite", class: "stack" });
    const ask = async (text) => {
      if (!text.trim()) return;
      answer.replaceChildren(h("span", { class: "muted", text: "Asking…" }));
      let m; try { m = await import("./jsonrpc.js"); } catch { return answer.replaceChildren(h("div", { class: "notice", text: "Ask is unavailable" })); }
      let r; try { r = await m.askLayer(text); } catch (e) { r = { ok: false, error: String(e && e.message || e) }; }
      if (!alive) return;
      if (!r.ok) answer.replaceChildren(h("div", { class: "notice bad", role: "alert", text: r.error || "The layer could not answer." }));
      else answer.replaceChildren(h("div", { class: "notice" + (r.state === "input-required" ? " warn" : "") }, h("div", { class: "pre", text: r.text || "(no answer)" })));
    };
    const askForm = h("form", { class: "stack" }, h("label", { class: "field", for: "ask-q" }, "Your question", q),
      h("div", { class: "chips" }, EXAMPLES.map((x) => h("button", { class: "chip", type: "button", text: x, onClick: () => { q.value = x; } }))),
      h("div", {}, h("button", { class: "btn primary", type: "submit", text: "Ask" })));
    askForm.addEventListener("submit", (e) => { e.preventDefault(); ask(q.value); });
    const link = h("a", { href: "#", target: "_blank", rel: "noopener", text: "Open the full alerts app" });
    getConfig().then((c) => { link.href = c.alerts_url; }).catch(() => { link.hidden = true; });

    root.append(h("div", { class: "cust stack" },
      h("div", { class: "view-head" }, h("h1", { text: "Alerts" }), h("div", { class: "toolbar" }, count, live)),
      h("section", { class: "panel stack" }, h("div", { class: "toolbar", role: "group", "aria-label": "Show" }, ...tabs), feedMsg, feed, more),
      h("section", { class: "panel stack" }, h("h2", { text: "Monitoring" }), monText, monChips, monWatch, h("p", {}, monLink)),
      h("section", { class: "panel stack" }, h("h2", { text: "Rules" }), h("p", { class: "muted small", text: "These rules decide which events become alerts. They are read-only here." }), rulesBody),
      h("section", { class: "panel stack" }, h("h2", { text: "Ask the layer" }), askForm, answer),
      h("p", {}, link)));
    return () => { alive = false; es.close(); stopPoll(); stopMon(); };
  },
});
