// Flight Watch – the Flights page: add flights (image, PDF, text or by hand), choose who travels, see watched flights.
// All texts come from the integration (custom_components/flygbevakning/i18n.py) in Home Assistant's language.
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let LOC = "en";
const hm = (iso) => (iso ? new Date(iso).toLocaleTimeString(LOC, { hour: "2-digit", minute: "2-digit" }) : "");
const dag = (iso) => new Date(iso).toLocaleDateString(LOC, { weekday: "short", day: "numeric", month: "short" });
const fill = (s, kw) => String(s ?? "").replace(/\{(\w+)\}/g, (m, k) => (k in kw ? kw[k] : m));

class FlygbevakningPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._familj = [];
    this._vem = [];
    this._skjuts = []; // picks up / drops off (second tap on a name)
    this._ben = [];
    this._flyg = [];
    this._msg = null;
    this._busy = "";
    this._text = "";
    this._vald = null;
    this._detalj = null;
    this._T = {};
  }

  t(key, kw) {
    return fill(this._T[key] ?? key, kw || {});
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._startad) {
      this._startad = true;
      this._render();
      this._ladda().then(() => {
        const key = new URLSearchParams(location.search).get("f");
        if (key) this._oppna(key, true);
      });
      // The phone's back gesture / the browser's back button closes an open flight.
      this._pop = () => { if (this._vald && !new URLSearchParams(location.search).get("f")) this._stangNu(); };
      window.addEventListener("popstate", this._pop);
      this._timer = setInterval(() => this._ladda(), 60000);
    }
  }

  set narrow(n) {
    this._narrow = n;
    const b = this.shadowRoot.querySelector("#menu");
    if (b) b.style.display = n ? "inline-flex" : "none";
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    clearInterval(this._dtimer);
    if (this._pop) window.removeEventListener("popstate", this._pop);
    this._startad = false;
  }

  async _ladda() {
    try {
      const d = await this._hass.callApi("GET", "flygbevakning/list");
      this._T = d.texter || {};
      LOC = this._hass?.locale?.language || d.lang || "en";
      this._titelAvg = d.titel_avg || "";
      this._titelAnk = d.titel_ank || "";
      this._timmar = d.timmar ?? 2;
      this._ai = d.ai !== false;
      this._familj = d.familj || [];
      this._flyg = d.flyg || [];
      this._hem = d.flygplats || "";
      this._hemNamn = d.flygplats_namn || this._hem;
      this._kal = d.kalender;
      // While typing in a field: do not re-render (focus would be lost), the list updates next time.
      if (this.shadowRoot.activeElement?.matches?.("input, textarea") || this._inst) return;
    } catch (e) {
      this._msg = { typ: "fel", text: this.t("load_failed") + (e.body?.message || e.message || e) };
    }
    this._render();
  }

  async _tolka(fil, svar) {
    const fd = new FormData();
    if (svar) {
      // Answer to the AI's question: the same booking is read again with the question and the answer.
      fd.append("text", (svar.text ? svar.text + "\n\n" : "") + "Question: " + svar.fraga + "\nAnswer: " + svar.svar);
      if (svar.file) fd.append("fil", svar.file);
    } else if (fil) fd.append("file", fil, fil.name);
    else fd.append("text", this._text);
    fd.append("vem", this._vem.join(","));
    this._busy = this.t("reading");
    this._msg = null;
    this._render();
    try {
      const res = await this._hass.fetchWithAuth("/api/flygbevakning/parse", { method: "POST", body: fd });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.message || res.statusText);
      const ben = body.ben || [];
      const kalltext = svar ? svar.text : fil ? "" : this._text;
      this._fraga = null;
      if (body.fraga) {
        // Something is missing that neither the booking nor Flightradar24 had: ask, and hold the legs until answered.
        this._fraga = { fraga: body.fraga, file: body.file || "", text: kalltext, ben, note: body.note || "" };
        if (!fil && !svar) this._text = "";
        this._busy = "";
        return this._render();
      }
      ben.forEach((b) => {
        b._id = Math.random().toString(36).slice(2);
        b._file = body.file || ""; // the booking is kept with the flight (shown on its detail view)
        b._text = kalltext;
      });
      this._ben.push(...ben);
      // Passengers the AI saw are preselected if nobody is chosen.
      if (!this._vem.length) this._vem = [...new Set(ben.flatMap((b) => b.who || []))];
      if (!fil) this._text = "";
      if (body.parkering) {
        this._msg = { typ: "info", text: body.parkering };
        if (!fil) this._text = "";
        await this._ladda?.();
      } else this._msg = ben.length
        ? !fil
          ? { typ: "info", text: this.t("check_times") + (body.note || "") }
          : body.note ? { typ: "info", text: body.note } : null
        : { typ: "fel", text: this.t("nothing_found") + (body.note || this.t("fill_manually")) };
    } catch (e) {
      this._msg = { typ: "fel", text: e.message || String(e) };
    }
    this._busy = "";
    this._render();
  }

  _nyttBen() {
    this._ben.push({ _id: Math.random().toString(36).slice(2), number: "", from: "", to: this._hem, dep_date: "", dep_time: "", arr_date: "", arr_time: "" });
    this._render();
  }

  async _spara() {
    if (!this._vem.length) {
      this._msg = { typ: "fel", text: this.t("err_who") };
      return this._render();
    }
    this._busy = this.t("saving");
    this._render();
    try {
      const d = await this._hass.callApi("POST", "flygbevakning/save", { vem: this._vem, skjuts: this._skjuts, ben: this._ben });
      const ok = d.resultat.filter((r) => r.ok);
      const fel = d.resultat.filter((r) => !r.ok);
      this._msg = {
        typ: fel.length ? (ok.length ? "info" : "fel") : "ok",
        text: [
          ok.length ? this.t("saved", { list: ok.map((r) => r.titel).join(", ") }) : "",
          ...fel.map((r) => `${r.nummer} ${r.fran}→${r.till}: ${r.fel}`),
        ].filter(Boolean).join("\n"),
      };
      if (ok.length) {
        this._ben = this._ben.filter((b) => fel.some((r) => r.nummer === b.number));
        await this._ladda();
      }
    } catch (e) {
      this._msg = { typ: "fel", text: e.body?.message || e.message || String(e) };
    }
    this._busy = "";
    this._render();
  }

  _status(f) {
    const ank = f.typ === "arrivals";
    const tid = f.faktisk || f.beraknad;
    const delar = [];
    if (f.status) delar.push(f.status);
    if (tid && hm(tid) !== hm(f.planerad)) delar.push(`${this.t(f.faktisk ? (ank ? "landed" : "took_off") : "estimated")} ${hm(tid)}`);
    if (f.terminal) delar.push(f.terminal);
    if (f.gate) delar.push(this.t("gate_short", { x: f.gate }));
    if (f.bagageband) delar.push(this.t("belt_short", { x: f.bagageband }));
    return delar.join(" · ");
  }

  _benHtml(b) {
    const hem = this._hem;
    const bevakas = [b.from, b.to].includes(hem);
    const f = (k, typ, ph, w) =>
      `<label>${ph}<input data-id="${b._id}" data-k="${k}" type="${typ}" value="${esc(b[k] || "")}" ${w ? `style="text-transform:uppercase"` : ""}></label>`;
    return `<div class="ben">
      <div class="rad">${f("number", "text", this.t("number"), 1)}${f("from", "text", this.t("from"), 1)}${f("to", "text", this.t("to"), 1)}
        <button class="x" data-bort="${b._id}" title="${esc(this.t("remove"))}">✕</button></div>
      <div class="rad">${f("dep_date", "date", this.t("dep_date"))}${f("dep_time", "time", this.t("dep_time"))}${f("arr_date", "date", this.t("arr_date"))}${f("arr_time", "time", this.t("arr_time"))}</div>
      <div class="dim">${
        b.number && b.from && b.to
          ? bevakas
            ? b.from === hem
              ? esc(this.t("hint_dep", { title: fill(this._titelAvg, { airport: this._hemNamn, num: b.number, dest: b.to_name || b.to }), h: this._timmar }))
              : esc(this.t("hint_arr", { title: fill(this._titelAnk, { airport: this._hemNamn, num: b.number, origin: b.from_name || b.from }) }))
            : esc(this.t("hint_skip", { airport: this._hemNamn }))
          : esc(this.t("hint_local"))
      }</div>
    </div>`;
  }

  async _oppna(key, fromUrl = false) {
    if (!fromUrl) {
      history.pushState(history.state, "", location.pathname + "?f=" + encodeURIComponent(key));
      this._pushed = true;
    }
    this._vald = key;
    this._detalj = null;
    this._render();
    window.scrollTo?.(0, 0);
    await this._hamtaDetalj();
    clearInterval(this._dtimer);
    this._dtimer = setInterval(() => this._hamtaDetalj(), 30000);
  }

  _stang() {
    if (this._pushed) {
      this._pushed = false;
      history.back(); // popstate → _stangNu
      return;
    }
    history.replaceState(history.state, "", location.pathname);
    this._stangNu();
  }

  _stangNu() {
    this._pushed = false;
    this._vald = null;
    this._detalj = null;
    clearInterval(this._dtimer);
    this._render();
  }

  async _hamtaDetalj() {
    if (!this._vald) return;
    try {
      this._detalj = await this._hass.callApi("GET", "flygbevakning/flight/" + encodeURIComponent(this._vald));
      this._visaBokning();
    } catch (e) {
      this._detalj = { fel: e.body?.message || e.message || String(e) };
    }
    this._render();
  }

  _forareHtml(d) {
    const ombord = (d.vem || "").split(/\s*(?:,|&)\s*/).filter(Boolean);
    const namn = this._familj.filter((n) => !ombord.includes(n));
    if (!namn.length) return "";
    const valda = d.skjuts || [];
    return `<div class="card"><h3>🚗 ${esc(this.t(d.typ === "arrivals" ? "drv_pick" : "drv_drop"))}</h3>
      <div class="chips">${namn.map((n) => `<button class="chip ${valda.includes(n) ? "kor" : ""}" data-kor="${esc(n)}" ${this._busy ? "disabled" : ""}>${valda.includes(n) ? "🚗 " : ""}${esc(n)}</button>`).join("")}</div></div>`;
  }

  _parkHtml(d) {
    const p = d.parkering;
    const varde = p ? p.namn : d.senaste_parkering || "";
    const info = p && p.hemma ? "🏠" : p && p.eta ? `ETA ${hm(p.eta)}` : "";
    return `<div class="card"><h3>🅿️ ${esc(this.t("park_h"))}</h3>
      <p class="dim">${esc(this.t("park_hint"))}</p>
      <div class="knappar"><input id="parkplats" value="${esc(varde)}" placeholder="P1" style="width:8em">
        <button class="btn" id="parkspara" ${this._busy ? "disabled" : ""}>${esc(this.t("park_set"))}</button>
        ${p ? `<button class="btn sek" id="parkbort" ${this._busy ? "disabled" : ""}>${esc(this.t("park_remove"))}</button>` : ""}
        ${p ? `<span>✅ ${esc(p.namn)}${info ? " · " + esc(info) : ""}</span>` : ""}</div></div>`;
  }

  async _parkera(plats) {
    if (this._busy) return;
    this._busy = true;
    this._render();
    try {
      this._detalj = await this._hass.callApi("POST", "flygbevakning/parking", { key: this._vald, plats });
    } catch (e) {
      alert(e.body?.message || e.message || String(e));
    }
    this._busy = false;
    this._render();
  }

  async _bytForare(n) {
    const d = this._detalj;
    if (!d || this._busy) return;
    const valda = d.skjuts || [];
    const ny = valda.includes(n) ? valda.filter((x) => x !== n) : [...valda, n];
    this._busy = true;
    this._render();
    try {
      this._detalj = await this._hass.callApi("POST", "flygbevakning/driver", { key: this._vald, skjuts: ny });
    } catch (e) {
      this._detalj = d;
      alert(e.body?.message || e.message || String(e));
    }
    this._busy = false;
    this._render();
    this._ladda?.();
  }

  async _uppdateraNu() {
    this._busy = this.t("fetching");
    this._render();
    try {
      await this._hass.callService("flygbevakning", "refresh", {});
    } catch (e) { /* shown with the latest data anyway */ }
    this._busy = "";
    await this._hamtaDetalj();
  }

  async _visaBokning() {
    const d = this._detalj;
    if (!d?.bokning?.fil) return;
    if (this._blobKey !== d.key) {
      try {
        const res = await this._hass.fetchWithAuth("/api/flygbevakning/booking/" + encodeURIComponent(d.key));
        if (!res.ok) return;
        if (this._blobUrl) URL.revokeObjectURL(this._blobUrl);
        this._blobUrl = URL.createObjectURL(await res.blob());
        this._blobKey = d.key;
      } catch (e) {
        return;
      }
    }
    const el = this.shadowRoot.querySelector("#bokning");
    if (!el || el.firstChild) return;
    el.innerHTML = (d.bokning.typ || "").includes("pdf")
      ? `<iframe src="${this._blobUrl}"></iframe>`
      : `<a href="${this._blobUrl}" target="_blank" rel="noopener"><img src="${this._blobUrl}" alt=""></a>`;
  }

  _detaljHtml() {
    const d = this._detalj;
    const tb = `<button class="tillbaka" id="tillbaka">${esc(this.t("back"))}</button>`;
    if (!d) return `<div class="card">${tb}<p class="dim">${esc(this.t("loading"))}</p></div>`;
    if (d.fel) return `<div class="card">${tb}<p>${esc(d.fel)}</p></div>`;
    const ank = d.typ === "arrivals";
    const hem = d.flygplats_namn;
    const t = d.tider || {};
    const pl = t.planerad, be = t.beraknad, fa = t.faktisk;
    const diff = be && pl && !fa ? Math.round((new Date(be) - new Date(pl)) / 60000) : 0;
    const rad = (namn, varde, klass = "") =>
      `<div class="kv"><span>${esc(namn)}</span><b class="${klass}">${varde ? esc(varde) : '<span class="dim">–</span>'}</b></div>`;
    const a = d.hemma || {};
    const o = d.andra || {};
    const L = d.live;
    const ortFran = ank ? o.namn : hem;
    const ortTill = ank ? hem : o.namn;
    const tid = (x) => (x ? `${hm(x)}` : "");
    const forsta = a.forsta_vaskan ? tid(a.forsta_vaskan) : a.beraknad_forsta ? this.t("expected", { t: tid(a.beraknad_forsta) }) : "";
    const hand = (d.handelser || [])
      .map((h) => `<li class="h"><span class="dim">${dag(h.tid)} ${hm(h.tid)}</span><div>${(h.text || []).map(esc).join("<br>")}</div></li>`)
      .join("");
    return `
      <div class="card">
        <button class="tillbaka" id="tillbaka">${esc(this.t("back"))}</button>
        <h2>${ank ? "🛬" : "🛫"} ${esc(d.vem ? d.vem + " · " : "")}${esc(d.nummer)}</h2>
        <div class="dim">${esc(ortFran)} → ${esc(ortTill)} · ${dag(d.planerad_lokal)}${(d.skjuts || []).length ? ` · 🚗 ${esc(d.skjuts.join(", "))}` : ""}</div>
        <div class="stor">
          <div><span class="dim">${esc(this.t(ank ? "sched_arr" : "sched_dep"))}</span><b>${hm(pl)}</b></div>
          <div><span class="dim">${esc(this.t(fa ? (ank ? "landed_cap" : "took_off_cap") : "estimated_cap"))}</span>
            <b class="${diff >= 10 ? "sen" : diff <= -10 ? "tidig" : ""}">${fa ? hm(fa) : be ? hm(be) : "–"}</b>
            ${diff ? `<span class="${diff > 0 ? "sen" : "tidig"}">${diff > 0 ? "+" : "−"}${Math.abs(diff)} min</span>` : ""}</div>
        </div>
        ${d.status ? `<div class="status">${esc(d.status)}</div>` : ""}
        ${
          L && (L.avgick || L.beraknad_landning)
            ? `<div class="live">
                <div class="spar"><span>${esc(L.fran)}</span><div class="bana"><div class="fyll" style="width:${L.framsteg ?? (L.landade ? 100 : 0)}%"></div>
                  <div class="plan" style="left:${L.framsteg ?? (L.landade ? 100 : 0)}%">✈</div></div><span>${esc(L.till)}</span></div>
                <div class="dim">${[
                  L.avgick ? this.t("live_took_off", { t: hm(L.avgick) }) : L.planerad_avgang ? this.t("live_dep", { t: hm(L.planerad_avgang) }) : "",
                  L.landade ? this.t("live_landed", { t: hm(L.landade) }) : L.beraknad_landning ? this.t("live_lands", { t: hm(L.beraknad_landning) }) : "",
                  L.hojd_m ? `${L.hojd_m.toLocaleString(LOC)} m` : "",
                  L.fart_kmh ? `${L.fart_kmh} km/h` : "",
                  L.flygplan || "",
                ].filter(Boolean).map(esc).join(" · ")}</div>
              </div>`
            : ""
        }
      </div>
      ${this._forareHtml(d)}
      ${this._parkHtml(d)}
      <div class="card"><h3>${esc(this.t("at", { airport: hem }))}</h3>
        ${rad(this.t("terminal"), a.terminal)}
        ${rad(this.t("gate"), a.gate)}
        ${ank ? "" : rad(this.t("gate_status"), a.gate_status)}
        ${ank ? rad(this.t("belt"), a.bagageband) + rad(this.t("first_bag"), forsta) + rad(this.t("all_bags"), tid(a.sista_vaskan)) : ""}
      </div>
      <div class="card"><h3>${esc(this.t(ank ? "dep_from" : "arr_in", { x: o.namn }))}</h3>
        ${ank ? rad(this.t("checkin"), o.disk) : ""}
        ${rad(this.t("gate"), o.gate)}
        ${ank ? "" : rad(this.t("belt"), o.bagageband)}
        ${o.status ? rad(this.t("status"), o.status) : ""}
      </div>
      ${d.bokning ? `<div class="card"><h3>${esc(this.t("booking"))}</h3>
        ${d.bokning.kalla ? `<p class="dim">${esc(d.bokning.kalla)}</p>` : ""}
        ${d.bokning.fil ? `<div id="bokning" class="bokning"></div>` : ""}</div>` : ""}
      <div class="card"><h3>${esc(this.t("events"))}</h3>
        ${hand ? `<ul>${hand}</ul>` : `<p class="dim">${esc(this.t("none_yet"))}</p>`}
        <p class="dim">${
          d.bevakning_startar
            ? esc(this.t("watch_starts", { t: `${dag(d.bevakning_startar)} ${hm(d.bevakning_startar)}` }))
            : d.uppdaterad ? esc(this.t("updated", { t: hm(d.uppdaterad) })) : ""
        } ${esc(this.t("auto_refresh"))}</p>
        <div class="knappar"><button class="btn sek" id="nu" ${this._busy ? "disabled" : ""}>${this._busy ? esc(this._busy) : esc(this.t("refresh_now"))}</button>
          ${d.fr24_url ? `<a class="btn sek" href="${esc(d.fr24_url)}" target="_blank" rel="noopener">Flightradar24 ↗</a>` : ""}</div>
      </div>`;
  }

  // ---- Settings: the integration's own options, right here (admins only; the API refuses others)
  _loc(key, p) {
    return this._hass.localize(`component.flygbevakning.options.${key}`, p || {}) || "";
  }

  async _oppnaInst() {
    this._inst = { busy: true };
    this._render();
    const h = this._hass;
    try {
      if (!customElements.get("ha-form")) {
        // ha-form is loaded on demand by Home Assistant; an entities card editor pulls it in.
        try {
          const helpers = await window.loadCardHelpers();
          const card = await helpers.createCardElement({ type: "entities", entities: [] });
          await card.constructor.getConfigElement();
        } catch (e) { /* shown as an error below if it is still missing */ }
      }
      await Promise.all(["options", "selector"].map((c) => h.loadBackendTranslation?.(c, "flygbevakning")));
      const entries = await h.callWS({ type: "config_entries/get", domain: "flygbevakning" });
      this._instSteg(await h.callApi("POST", "config/config_entries/options/flow", { handler: entries[0].entry_id }));
    } catch (e) {
      this._inst = { fel: e.body?.message || e.message || String(e) };
      this._render();
    }
  }

  _instSteg(step) {
    if (step.type === "create_entry") {
      this._inst = null;
      this._msg = { typ: "ok", text: this.t("settings_saved") };
      this._render();
      setTimeout(() => this._ladda(), 1500);
      return;
    }
    if (step.type !== "form" && step.type !== "menu") {
      this._inst = { fel: step.reason || step.type };
      return this._render();
    }
    const data = {};
    for (const f of step.data_schema || []) {
      const v = f.description?.suggested_value ?? f.default;
      if (v !== undefined) data[f.name] = v;
    }
    this._inst = { step, data, errors: step.errors || {} };
    this._render();
  }

  async _instSkicka(body) {
    const id = this._inst.step.flow_id;
    this._inst.busy = true;
    this._render();
    try {
      this._instSteg(await this._hass.callApi("POST", `config/config_entries/options/flow/${id}`, body));
    } catch (e) {
      this._inst = { ...this._inst, busy: false, errors: { base: e.body?.message || e.message || String(e) } };
      this._render();
    }
  }

  _stangInst() {
    const id = this._inst?.step?.flow_id;
    if (id) this._hass.callApi("DELETE", `config/config_entries/options/flow/${id}`).catch(() => {});
    this._inst = null;
    this._render();
  }

  _instHtml() {
    const i = this._inst;
    const tillbaka = `<button class="btn sek" id="instavbryt">${esc(this.t("cancel"))}</button>`;
    if (i.fel) return `<div class="card"><h2>${esc(this.t("settings"))}</h2><div class="msg fel">${esc(i.fel)}</div><div class="knappar">${tillbaka}</div></div>`;
    if (!i.step) return `<div class="card"><h2>${esc(this.t("settings"))}</h2><p class="dim">…</p></div>`;
    const st = i.step;
    const ph = st.description_placeholders || {};
    const titel = this._loc(`step.${st.step_id}.title`, ph) || this.t("settings");
    const besk = this._loc(`step.${st.step_id}.description`, ph);
    const fel = Object.entries(i.errors || {})
      .map(([k, v]) => this._loc(`error.${v}`) || v)
      .join("\n");
    let kropp;
    if (st.type === "menu") {
      const val = Array.isArray(st.menu_options) ? st.menu_options : Object.keys(st.menu_options || {});
      kropp = `<div class="meny">${val
        .map((o) => `<button class="btn sek" data-steg="${esc(o)}">${esc(this._loc(`step.${st.step_id}.menu_options.${o}`) || o)}</button>`)
        .join("")}</div><div class="knappar">${tillbaka}</div>`;
    } else {
      kropp = `<div id="instform"></div><div class="knappar">${tillbaka}
        <button class="btn" id="instnasta" ${i.busy ? "disabled" : ""}>${esc(st.last_step === false ? this.t("next") : this.t("save"))}</button></div>`;
    }
    return `<div class="card"><h2>${esc(titel)}</h2>${besk ? `<p class="dim" style="white-space:pre-line">${esc(besk)}</p>` : ""}
      ${fel ? `<div class="msg fel">${esc(fel)}</div>` : ""}${kropp}</div>`;
  }

  _monteraInst() {
    const r = this.shadowRoot;
    const i = this._inst;
    const avb = r.querySelector("#instavbryt");
    if (avb) avb.onclick = () => this._stangInst();
    r.querySelectorAll("[data-steg]").forEach((b) => (b.onclick = () => this._instSkicka({ next_step_id: b.dataset.steg })));
    const plats = r.querySelector("#instform");
    if (!plats || !i?.step) return;
    if (!customElements.get("ha-form")) {
      plats.innerHTML = `<div class="msg fel">${esc(this.t("settings_unavailable"))}</div>`;
      return;
    }
    const st = i.step;
    const form = document.createElement("ha-form");
    form.hass = this._hass;
    form.schema = st.data_schema || [];
    form.data = i.data;
    form.computeLabel = (f) => this._loc(`step.${st.step_id}.data.${f.name}`) || f.name;
    form.computeHelper = (f) => this._loc(`step.${st.step_id}.data_description.${f.name}`);
    form.localizeValue = (k) => this._hass.localize(`component.flygbevakning.selector.${k}`);
    form.addEventListener("value-changed", (ev) => {
      i.data = ev.detail.value;
      form.data = i.data;
    });
    plats.appendChild(form);
    const nasta = r.querySelector("#instnasta");
    if (nasta) nasta.onclick = () => this._instSkicka(i.data);
  }

  _render() {
    const r = this.shadowRoot;
    const chips = this._familj
      .map((n) => {
        const st = this._vem.includes(n) ? "on" : this._skjuts.includes(n) ? "kor" : "";
        const ikon = st === "on" ? "✈️ " : st === "kor" ? "🚗 " : "";
        return `<button class="chip ${st}" data-vem="${esc(n)}">${ikon}${esc(n)}</button>`;
      })
      .join("");
    const lista = this._flyg.length
      ? this._flyg
          .map((f) => {
            const ank = f.typ === "arrivals";
            const st = this._status(f);
            return `<li class="flyg" data-key="${esc(f.key)}"><div class="ikon">${ank ? "🛬" : "🛫"}</div><div>
              <div><b>${esc(f.vem || "–")}</b> · ${esc(f.nummer)} ${esc(f.fran)}→${esc(f.till)}${(f.skjuts || []).length ? ` · 🚗 ${esc(f.skjuts.join(", "))}` : ""}</div>
              <div class="dim">${esc(this.t(ank ? "lands" : "departs"))} ${dag(f.planerad)} ${hm(f.planerad)}</div>
              ${st ? `<div class="st">${esc(st)}</div>` : ""}</div><div class="pil">›</div></li>`;
          })
          .join("")
      : `<p class="dim">${esc(this.t("no_upcoming"))}</p>`;

    r.innerHTML = `
      <style>
        :host { display:block; background: var(--primary-background-color); color: var(--primary-text-color); min-height:100vh; font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); }
        header { display:flex; align-items:center; gap:8px; height:56px; padding:0 16px; background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff); font-size:20px; }
        #hback { background:none; border:0; color:inherit; font-size:30px; line-height:1; padding:0 12px 4px 0; cursor:pointer; }
        #menu { display:${this._narrow ? "inline-flex" : "none"}; background:none; border:0; color:inherit; font-size:22px; cursor:pointer; }
        #installningar { margin-left:auto; background:none; border:0; color:inherit; cursor:pointer; padding:8px; border-radius:50%; display:inline-flex; }
        #installningar:hover { background: rgba(255,255,255,.12); }
        main { max-width: 760px; margin: 0 auto; padding: 16px; box-sizing: border-box; }
        .card { background: var(--card-background-color, #fff); border-radius: 12px; padding: 16px; margin-bottom: 16px; box-shadow: var(--ha-card-box-shadow, 0 1px 3px rgba(0,0,0,.15)); }
        h2 { margin: 0 0 8px; font-size: 18px; font-weight: 500; }
        .card > h3:first-child { margin-top: 0; }
        h3 { margin: 16px 0 8px; font-size: 15px; font-weight: 500; }
        .dim { color: var(--secondary-text-color); font-size: 13px; }
        .chips { display:flex; flex-wrap:wrap; gap:8px; }
        .chip, .btn { font: inherit; font-size: 15px; padding: 9px 16px; border-radius: 20px; border: 1px solid var(--primary-color); background: transparent; color: var(--primary-color); cursor: pointer; }
        .chip.kor { background: transparent; border-style: dashed; font-weight: 600; }
        .chip.on, .btn { background: var(--primary-color); color: var(--text-primary-color, #fff); }
        .btn.sek { background: transparent; color: var(--primary-color); }
        .btn:disabled { opacity: .5; cursor: default; }
        a.btn { text-decoration: none; display: inline-block; }
        .knappar { display:flex; flex-wrap:wrap; gap:8px; margin-top: 8px; }
        .meny { display:grid; gap:8px; margin-top:12px; }
        .meny .btn { text-align:left; border-radius:12px; padding:14px 16px; }
        #instform { display:block; margin-top:12px; }
        textarea { width:100%; box-sizing:border-box; min-height:60px; font: inherit; padding:8px; border-radius:8px; border:1px solid var(--divider-color,#ccc); background: var(--card-background-color); color: inherit; }
        .ben { position:relative; border:1px solid var(--divider-color,#ddd); border-radius:10px; padding:10px 34px 10px 10px; margin-top:10px; }
        .rad { display:grid; grid-template-columns: repeat(4, 1fr); gap:8px; margin-bottom:6px; align-items:end; }
        .rad:first-child { grid-template-columns: 1.2fr 1fr 1fr; }
        @media (max-width: 560px) { .rad, .rad:first-child { grid-template-columns: 1fr 1fr; } .rad:first-child label:first-child { grid-column: 1 / -1; } }
        label { display:flex; flex-direction:column; font-size:12px; color: var(--secondary-text-color); gap:2px; }
        input { width:100%; box-sizing:border-box; font: inherit; font-size: 15px; padding:7px; border-radius:6px; border:1px solid var(--divider-color,#ccc); background: var(--card-background-color); color: var(--primary-text-color); min-width:0; }
        .x { position:absolute; top:6px; right:6px; border:0; background:none; color: var(--secondary-text-color); font-size:18px; cursor:pointer; }
        .msg { padding:12px; border-radius:8px; margin-bottom:16px; white-space: pre-line; }
        .msg.ok { background: rgba(46,125,50,.15); } .msg.fel { background: rgba(198,40,40,.15); } .msg.info { background: rgba(249,168,37,.15); }
        ul { list-style:none; padding:0; margin:0; }
        li { display:flex; gap:12px; padding:10px 0; border-top:1px solid var(--divider-color,#eee); }
        li:first-child { border-top:0; }
        .ikon { font-size: 24px; }
        .st { font-size: 14px; color: var(--primary-color); margin-top:2px; }
        li.flyg { cursor:pointer; align-items:center; } li.flyg > div:nth-child(2) { flex:1; }
        .pil { font-size: 26px; color: var(--secondary-text-color); }
        .tillbaka { border:0; background:none; color: var(--primary-color); font: inherit; font-size:15px; padding:0 0 8px; cursor:pointer; }
        .stor { display:flex; gap:24px; margin-top:14px; flex-wrap:wrap; }
        .stor > div { display:flex; flex-direction:column; }
        .stor b { font-size: 30px; font-weight: 500; }
        .sen { color: var(--error-color, #c62828); } .tidig { color: var(--success-color, #2e7d32); }
        .status { margin-top:10px; font-size:16px; color: var(--primary-color); }
        .live { margin-top:16px; }
        .spar { display:flex; align-items:center; gap:8px; font-size:13px; margin-bottom:6px; }
        .bana { position:relative; flex:1; height:4px; border-radius:2px; background: var(--divider-color,#ddd); }
        .fyll { height:100%; border-radius:2px; background: var(--primary-color); }
        .plan { position:absolute; top:-11px; transform: translateX(-50%); font-size:18px; color: var(--primary-color); }
        .kv { display:flex; justify-content:space-between; padding:8px 0; border-top:1px solid var(--divider-color,#eee); font-size:15px; }
        .kv:first-of-type { border-top:0; }
        .kv b { font-weight:500; text-align:right; }
        li.h { display:block; font-size:14px; }
        .bokning img { max-width:100%; border-radius:8px; cursor:zoom-in; }
        .bokning iframe { width:100%; height:70vh; border:0; border-radius:8px; }
      </style>
      <header>${this._vald ? `<button id="hback" aria-label="${esc(this.t("back"))}">‹</button>` : '<button id="menu">☰</button>'}${esc(this._vald ? this.t("back").replace(/^‹\s*/, "") : this.t("panel_title_ui"))}${this._hass?.user?.is_admin ? `<button id="installningar" title="${esc(this.t("settings"))}" aria-label="${esc(this.t("settings"))}"><ha-icon icon="mdi:cog"></ha-icon></button>` : ""}</header>
      <main>${this._inst ? this._instHtml() : this._vald ? this._detaljHtml() : `
        ${this._msg ? `<div class="msg ${this._msg.typ}">${esc(this._msg.text)}</div>` : ""}
        <div class="card">
          ${this._fraga ? `<div class="msg info">❓ ${esc(this._fraga.fraga)}</div>
          <input id="fsvar" placeholder="${esc(this.t("q_ph"))}" style="width:100%;box-sizing:border-box;padding:8px;border-radius:8px;border:1px solid var(--divider-color,#ccc);background:var(--card-background-color);color:inherit;font:inherit">
          <div class="knappar"><button class="btn" id="fsvara" ${this._busy ? "disabled" : ""}>${esc(this.t("q_answer"))}</button>
            <button class="btn sek" id="fhoppa" ${this._busy ? "disabled" : ""}>${esc(this.t("q_skip"))}</button></div>` : ""}
          <h2>${esc(this.t("add_flight"))}</h2>
          ${this._familj.length ? `<h3>${esc(this.t("who"))}</h3><p class="dim">${esc(this.t("who_hint"))}</p>` : ""}
          <div class="chips">${chips}</div>
          <h3>${esc(this.t("flight"))}</h3>
          <p class="dim">${esc(this._ai ? this.t("hint_input") : this.t("no_ai"))}</p>
          <div class="knappar">
            ${this._ai ? `<button class="btn" id="bild" ${this._busy ? "disabled" : ""}>${esc(this.t("image"))}</button>` : ""}
            <button class="btn sek" id="hand" ${this._busy ? "disabled" : ""}>${esc(this.t("manual"))}</button>
            <input id="fil" type="file" accept="image/*,application/pdf" hidden>
          </div>
          ${this._ai ? `<textarea id="text" placeholder="${esc(this.t("text_ph"))}">${esc(this._text)}</textarea>` : ""}
          <div class="knappar">${this._ai ? `<button class="btn sek" id="las" ${this._busy ? "disabled" : ""}>${esc(this.t("read_text"))}</button>` : ""}
            ${this._busy ? `<span class="dim">${esc(this._busy)}</span>` : ""}</div>
          ${this._ben.map((b) => this._benHtml(b)).join("")}
          ${this._ben.length ? `<div class="knappar"><button class="btn" id="spara" ${this._busy ? "disabled" : ""}>${esc(this.t("save_in", { cal: this._hass?.states?.[this._kal]?.attributes?.friendly_name || this._kal || "" }))}</button></div>` : ""}
        </div>
        <div class="card"><h2>${esc(this.t("upcoming"))}</h2><ul>${lista}</ul>
          <p class="dim">${esc(this.t("footer"))}</p></div>`}
      </main>`;

    const menu = r.querySelector("#menu");
    if (menu) menu.onclick = () => this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true }));
    const inst = r.querySelector("#installningar");
    if (inst) inst.onclick = () => (this._inst ? this._stangInst() : this._oppnaInst());
    if (this._inst) this._monteraInst();
    if (this._vald) {
      this._visaBokning();
      const tb = r.querySelector("#tillbaka");
      if (tb) tb.onclick = () => this._stang();
      const hb = r.querySelector("#hback");
      if (hb) hb.onclick = () => this._stang();
      const nu = r.querySelector("#nu");
      if (nu) nu.onclick = () => this._uppdateraNu();
      const ps = r.querySelector("#parkspara");
      if (ps) ps.onclick = () => this._parkera(r.querySelector("#parkplats").value.trim());
      const pb = r.querySelector("#parkbort");
      if (pb) pb.onclick = () => this._parkera("");
      r.querySelectorAll("[data-kor]").forEach((b) => (b.onclick = () => this._bytForare(b.dataset.kor)));
      return;
    }
    r.querySelectorAll("li.flyg").forEach((li) => (li.onclick = () => this._oppna(li.dataset.key)));
    r.querySelectorAll("[data-vem]").forEach((b) => (b.onclick = () => {
      // off → travelling ✈️ → picks up / drops off 🚗 → off
      const n = b.dataset.vem;
      if (this._vem.includes(n)) {
        this._vem = this._vem.filter((x) => x !== n);
        this._skjuts = [...this._skjuts, n];
      } else if (this._skjuts.includes(n)) {
        this._skjuts = this._skjuts.filter((x) => x !== n);
      } else {
        this._vem = [...this._vem, n];
      }
      // Update the button in place (a full render would lose what is being typed in the flight fields).
      const st = this._vem.includes(n) ? "on" : this._skjuts.includes(n) ? "kor" : "";
      b.classList.toggle("on", st === "on");
      b.classList.toggle("kor", st === "kor");
      b.textContent = (st === "on" ? "✈️ " : st === "kor" ? "🚗 " : "") + n;
    }));
    const bild = r.querySelector("#bild");
    if (bild) bild.onclick = () => r.querySelector("#fil").click();
    r.querySelector("#fil").onchange = (e) => {
      const f = e.target.files[0];
      e.target.value = "";
      if (f) this._tolka(f);
    };
    r.querySelector("#hand").onclick = () => this._nyttBen();
    const txt = r.querySelector("#text");
    if (txt) txt.oninput = (e) => (this._text = e.target.value);
    const las = r.querySelector("#las");
    if (las) las.onclick = () => this._text.trim() && this._tolka(null);
    r.querySelectorAll("[data-k]").forEach((inp) => {
      const kod = ["number", "from", "to"].includes(inp.dataset.k);
      inp.oninput = () => {
        const b = this._ben.find((x) => x._id === inp.dataset.id);
        if (b) b[inp.dataset.k] = kod ? inp.value.toUpperCase().trim() : inp.value;
      };
      if (kod) inp.onchange = () => this._render();
    });
    r.querySelectorAll("[data-bort]").forEach((b) => (b.onclick = () => {
      this._ben = this._ben.filter((x) => x._id !== b.dataset.bort);
      this._render();
    }));
    const s = r.querySelector("#spara");
    if (s) s.onclick = () => this._spara();
    const fs = r.querySelector("#fsvar");
    const svara = () => {
      const v = fs.value.trim() || this._vem.join(", ");
      if (v) this._tolka(null, { ...this._fraga, svar: v });
    };
    if (fs) {
      fs.focus();
      fs.onkeydown = (e) => e.key === "Enter" && svara();
      r.querySelector("#fsvara").onclick = svara;
      r.querySelector("#fhoppa").onclick = () => {
        // Skip: the legs as read go to the form to fill in by hand.
        const f = this._fraga;
        this._fraga = null;
        this._ben.push(...f.ben);
        if (!this._vem.length) this._vem = [...new Set(f.ben.flatMap((b) => b.who || []))];
        this._msg = f.note ? { typ: "info", text: f.note } : null;
        this._render();
      };
    }
  }
}

if (!customElements.get("flygbevakning-panel")) customElements.define("flygbevakning-panel", FlygbevakningPanel);
