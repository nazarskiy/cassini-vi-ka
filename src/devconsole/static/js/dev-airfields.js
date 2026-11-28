import { registerTab, api, h, store, navigate } from "./core.js";

registerTab({
  id: "airfields", title: "Airfields", group: "dev", order: 40,
  mount(root) {
    const body = h("tbody");
    root.append(h("div", { class: "view-head" }, h("h1", { text: "Airfields" })),
      h("section", { class: "panel table-wrap" }, h("table", { class: "data" }, h("caption", { class: "visually-hidden", text: "Monitored airfields" }),
        h("thead", {}, h("tr", {}, ["icao", "name", "lon", "lat", "h3", ""].map((t) => h("th", { scope: "col", text: t })))), body)));
    api("layer", "/v1/airfields").then((r) => {
      if (!r.ok) return body.replaceChildren(h("tr", {}, h("td", { colspan: 6 }, h("div", { class: "notice bad", role: "alert", text: `Failed: ${r.status || r.error}${r.status === 401 ? " Set the layer API key in Settings." : ""}` }))));
      body.replaceChildren(...(r.data || []).map((a) => h("tr", {}, h("td", { class: "mono", text: a.icao }), h("td", { text: a.name }),
        h("td", { class: "mono", text: a.point ? a.point[0].toFixed(4) : "-" }), h("td", { class: "mono", text: a.point ? a.point[1].toFixed(4) : "-" }), h("td", { class: "mono", text: a.h3 || "-" }),
        h("td", {}, h("div", { class: "toolbar" },
          h("button", { class: "btn small", type: "button", text: "Events", onClick: () => { const f = store.getJson("events.filter", {}) || {}; f.airfield = a.icao; store.setJson("events.filter", f); navigate("#dev/events"); } }),
          h("button", { class: "btn small", type: "button", text: "Baselines", onClick: () => navigate("#dev/baselines", { airfield: a.icao }) }))))));
    });
  },
});
