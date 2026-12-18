(() => {
  "use strict";

  const API = (window.FOGETA_CONFIG && window.FOGETA_CONFIG.apiBase) || "/api";
  const TZ = "Asia/Kolkata";
  const app = document.getElementById("app");
  const boardContent = document.getElementById("board-content");
  let trainsCache = null;

  // ---------- helpers ----------

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  async function api(path, params = {}) {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== ""));
    let res;
    try {
      res = await fetch(`${API}${path}${qs.toString() ? `?${qs}` : ""}`);
    } catch {
      throw new Error("Couldn't reach the FogETA service. Check your connection and try again.");
    }
    let body = {};
    try { body = await res.json(); } catch { /* non-JSON error page */ }
    if (!res.ok) throw new Error(body.error || `The FogETA service returned an error (${res.status}).`);
    return body;
  }

  // All times are IST. API timestamps are "YYYY-MM-DDTHH:MM" in IST.
  const parseIST = (iso) => new Date(`${iso.length === 16 ? `${iso}:00` : iso}+05:30`);

  const fmt = (date, opts) => new Intl.DateTimeFormat("en-IN", { timeZone: TZ, ...opts }).format(date);
  const fmtTime = (d) => fmt(d, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const fmtDay = (d) => fmt(d, { weekday: "short", day: "numeric", month: "short" });
  const dayKey = (d) => fmt(d, { year: "numeric", month: "2-digit", day: "2-digit" });

  function istDate(offsetDays = 0) {
    const d = new Date(Date.now() + offsetDays * 86400000);
    const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" })
      .formatToParts(d).map((x) => [x.type, x.value]));
    return `${p.year}-${p.month}-${p.day}`;
  }

  function fmtDelay(min) {
    const m = Math.round(min);
    if (Math.abs(m) < 5) return "On time";
    if (m < 0) return `${-m} min early`;
    const h = Math.floor(m / 60);
    const r = m % 60;
    if (!h) return `${r} min late`;
    return r ? `${h} h ${r} min late` : `${h} h late`;
  }

  const delayClass = (min) => (Math.abs(min) < 5 ? "delay on-time" : "delay");

  function fmtDuration(min) {
    const m = Math.round(min);
    const h = Math.floor(m / 60);
    const r = m % 60;
    if (!h) return `${r} min`;
    return r ? `${h} h ${r} min` : `${h} h`;
  }

  async function getTrains() {
    if (!trainsCache) trainsCache = (await api("/trains")).trains;
    return trainsCache;
  }

  function parseHash() {
    const [path, query = ""] = location.hash.replace(/^#/, "").split("?");
    return { parts: path.split("/").filter(Boolean), params: Object.fromEntries(new URLSearchParams(query)) };
  }

  function go(hash) {
    if (location.hash === hash) route();
    else location.hash = hash;
  }

  function focusMain() {
    app.focus({ preventScroll: true });
    window.scrollTo({ top: 0 });
  }

  // ---------- search view ----------

  async function renderSearch() {
    document.title = "FogETA: fog delay forecasts for trains";
    boardContent.innerHTML = `
      <h1 class="board-title">How late will the fog make your train?</h1>
      <p class="board-sub">Stop-by-stop delay forecasts for trains through the north Indian fog belt, from the timetable and tonight's weather forecast.</p>`;
    app.innerHTML = `<p class="loading">Loading trains…</p>`;

    let trains;
    try {
      trains = await getTrains();
    } catch (e) {
      app.innerHTML = `<div class="error" role="alert">${esc(e.message)}</div>`;
      return;
    }

    app.innerHTML = `
      <div class="search">
        <label for="q">Find your train</label>
        <input id="q" type="search" autocomplete="off" placeholder="Number, name or station, e.g. 12301, Rajdhani, Kanpur">
      </div>
      <p class="sr-only" id="count" aria-live="polite"></p>
      <ul class="train-list" id="list"></ul>`;

    const q = document.getElementById("q");
    const list = document.getElementById("list");
    const count = document.getElementById("count");

    const draw = () => {
      const term = q.value.trim().toLowerCase();
      const hits = trains.filter((t) => !term || [t.number, t.name, ...t.stops.flatMap((s) => [s.code, s.name])]
        .join(" ").toLowerCase().includes(term));
      count.textContent = `${hits.length} train${hits.length === 1 ? "" : "s"} found`;
      list.innerHTML = hits.length ? hits.map((t) => `
        <li><a href="#/train/${esc(t.number)}">
          <span class="tl-number">${esc(t.number)}</span>
          <span class="tl-name">${esc(t.name)}</span>
          <span class="tl-route">${esc(t.from.name)} to ${esc(t.to.name)}</span>
          <span class="tl-time">${esc(t.departs)}<small>departs</small></span>
        </a></li>`).join("")
        : "";
      document.getElementById("none")?.remove();
      if (!hits.length) {
        list.insertAdjacentHTML("afterend", `<p class="empty" id="none">No covered train matches “${esc(q.value)}”. FogETA covers ${trains.length} trains on fog-belt routes so far; try a number like 12301 or a station like Kanpur.</p>`);
      }
    };
    q.addEventListener("input", draw);
    draw();
    focusMain();
  }

  // ---------- train view ----------

  // Which run of a train matters right now? If yesterday's run is still on the
  // way (allowing for heavy delays), that one; otherwise today's.
  function defaultRunDate(train) {
    const y = istDate(-1);
    const end = parseIST(`${y}T${train.departs}`).getTime() + (train.duration_min + 8 * 60) * 60000;
    return Date.now() < end ? y : istDate(0);
  }

  function runLabel(train, date) {
    const dep = parseIST(`${date}T${train.departs}`);
    const verb = dep.getTime() < Date.now() ? "Left" : "Leaves";
    const when = date === istDate(0) ? "today" : date === istDate(-1) ? "yesterday" : "tomorrow";
    return `${verb} ${when}, ${fmtDay(dep)} ${train.departs}`;
  }

  function whereNow(stops) {
    const now = Date.now();
    const t = stops.map((s) => parseIST(s.likely).getTime());
    if (now < t[0]) return { state: "before", i: -1 };
    if (now >= t[t.length - 1]) return { state: "after", i: t.length - 1 };
    let i = 0;
    while (i < t.length - 1 && t[i + 1] <= now) i++;
    return { state: "between", i };
  }

  async function renderTrain(number, params) {
    app.innerHTML = `<p class="loading">Working out the fog forecast…</p>`;
    let trains;
    try {
      trains = await getTrains();
    } catch (e) {
      app.innerHTML = `<div class="error" role="alert">${esc(e.message)}</div>`;
      return;
    }
    const train = trains.find((t) => t.number === number);
    if (!train) {
      boardContent.innerHTML = `<h1 class="board-title">Train ${esc(number)}</h1>`;
      app.innerHTML = `<a class="back" href="#/">All trains</a><div class="error" role="alert">FogETA doesn't cover train ${esc(number)} yet. Pick one from the list of covered trains.</div>`;
      return;
    }

    const date = params.date || defaultRunDate(train);
    const at = params.at || "";
    const late = params.late || "";

    boardContent.innerHTML = `
      <span class="board-number">${esc(train.number)}</span>
      <h1 class="board-train">${esc(train.name)}</h1>
      <p class="board-eta" aria-live="polite">Forecasting…</p>`;
    document.title = `${train.number} ${train.name}: FogETA`;

    let pred;
    try {
      pred = await api("/predict", { train: number, date, at, late });
    } catch (e) {
      app.innerHTML = `<a class="back" href="#/">All trains</a>${runPicker(train, date)}<div class="error" role="alert">${esc(e.message)}</div>`;
      boardContent.querySelector(".board-eta").textContent = "No forecast right now";
      wireRunPicker(train);
      return;
    }

    const stops = pred.stops;
    const last = stops[stops.length - 1];
    const d = last.delay_min;
    boardContent.querySelector(".board-eta").textContent =
      Math.abs(d.likely) < 5 ? `Likely on time into ${last.name}` : `About ${fmtDelay(d.likely).replace(" late", "")} late into ${last.name}`;
    boardContent.insertAdjacentHTML("beforeend", `
      <p class="board-range">Arriving ${fmtTime(parseIST(last.likely))} on ${fmtDay(parseIST(last.likely))} is most likely. It could be anywhere from ${fmtTime(parseIST(last.earliest))} to ${fmtTime(parseIST(last.latest))}.</p>`);

    const sections = Object.fromEntries((pred.sections || []).map((s) => [`${s.from}>${s.to}`, s]));
    const pos = whereNow(stops);

    let nowHtml = "";
    if (pos.state === "before") {
      nowHtml = `<strong>Not left ${esc(stops[0].name)} yet</strong><p>Expected to leave at ${fmtTime(parseIST(stops[0].likely))}, ${fmtDay(parseIST(stops[0].likely))}.</p>`;
    } else if (pos.state === "between") {
      const a = stops[pos.i];
      const b = stops[pos.i + 1];
      nowHtml = `<strong>Probably between ${esc(a.name)} and ${esc(b.name)}</strong><p>Estimated from the timetable and fog forecast, not live tracking. If you know where it is, update the forecast below.</p>`;
    } else {
      nowHtml = `<strong>Probably arrived at ${esc(last.name)}</strong><p>Expected around ${fmtTime(parseIST(last.likely))}, ${fmtDay(parseIST(last.likely))}.</p>`;
    }

    const rows = [];
    let prevDay = dayKey(parseIST(stops[0].scheduled));
    stops.forEach((s, i) => {
      const likely = parseIST(s.likely);
      const sched = parseIST(s.scheduled);
      const showDay = dayKey(likely) !== prevDay || i === 0;
      prevDay = dayKey(likely);
      const passed = pos.state !== "before" && (i < pos.i || (pos.state === "after") || (pos.state === "between" && i <= pos.i));
      const rangeText = s.earliest === s.latest ? "" : `, could be ${fmtTime(parseIST(s.earliest))} to ${fmtTime(parseIST(s.latest))}`;
      const what = i === 0 ? "Departs" : "Arrives";
      rows.push(`
        <li class="stop${passed ? " passed" : ""}">
          <div class="stop-time">
            ${showDay ? `<span class="day">${fmtDay(likely)}</span>` : ""}
            <span class="pred">${fmtTime(likely)}</span>
            <span class="sched">Sched ${fmtTime(sched)}</span>
          </div>
          <div class="stop-rail"><span class="stop-dot" aria-hidden="true"></span></div>
          <div class="stop-body">
            <h3 class="stop-name">${esc(s.name)}</h3>
            <p class="stop-meta">${what}: <span class="${delayClass(s.delay_min.likely)}">${fmtDelay(s.delay_min.likely)}</span>${rangeText}</p>
          </div>
        </li>`);

      if (pos.state === "between" && pos.i === i) {
        rows.push(`
          <li class="here" aria-label="Estimated position of the train">
            <span></span><span class="here-mark" aria-hidden="true"></span>
            <span class="here-label">Train is probably here</span>
          </li>`);
      }

      const next = stops[i + 1];
      const sec = next && sections[`${s.code}>${next.code}`];
      if (sec && sec.added_min >= 5 && sec.fog_start) {
        const minor = sec.added_min < 20;
        rows.push(`
          <li class="fog${minor ? " minor" : ""}">
            <span></span>
            <span class="fog-rail" aria-hidden="true"></span>
            <div class="fog-body">
              <strong>Fog adds ${fmtDuration(sec.added_min)} here</strong>
              <p>About ${sec.fog_km} km in fog between ${fmtTime(parseIST(sec.fog_start))} and ${fmtTime(parseIST(sec.fog_end))}, with visibility down to ${sec.worst_visibility_m} m.</p>
            </div>
          </li>`);
      }
    });

    const stopOptions = train.stops.map((s) => {
      const sel = (at ? s.code === at : pos.state === "between" ? s.code === stops[pos.i].code : false);
      return `<option value="${esc(s.code)}"${sel ? " selected" : ""}>${esc(s.name)} (${esc(s.code)})</option>`;
    }).join("");

    const liveBanner = pred.mode === "live" ? `
      <div class="live-banner" role="status">
        <span>Updated from ${esc(stops[0].name)}, ${fmtDelay(Number(late)).toLowerCase()}</span>
        <button type="button" id="clear-live">Back to the full forecast</button>
      </div>` : "";

    const scenarioNote = pred.source === "scenario"
      ? `<div class="error" role="note">Test mode: this uses a made-up dense-fog night, not the real forecast.</div>` : "";

    app.innerHTML = `
      <a class="back" href="#/">All trains</a>
      ${scenarioNote}
      ${runPicker(train, date)}
      ${liveBanner}
      <div class="now" aria-live="polite">${nowHtml}</div>
      <h2 class="sr-only">Stops</h2>
      <ol class="timeline">${rows.join("")}</ol>
      <section class="update" aria-labelledby="upd-h">
        <h2 id="upd-h">Know where the train is?</h2>
        <p>Check NTES or Where is my Train, then enter the last station it passed and how late it was. The forecast for the rest of the trip gets sharper.</p>
        <form id="live-form">
          <div>
            <label for="at">Station</label>
            <select id="at" required>${stopOptions}</select>
          </div>
          <div>
            <label for="late">Minutes late</label>
            <input id="late" type="number" inputmode="numeric" min="0" max="1440" step="1" required value="${esc(late || "")}">
          </div>
          <button class="btn" type="submit">Update forecast</button>
        </form>
      </section>`;

    wireRunPicker(train);
    document.getElementById("live-form").addEventListener("submit", (ev) => {
      ev.preventDefault();
      const station = document.getElementById("at").value;
      const mins = document.getElementById("late").value;
      go(`#/train/${number}?date=${date}&at=${encodeURIComponent(station)}&late=${encodeURIComponent(mins)}`);
    });
    document.getElementById("clear-live")?.addEventListener("click", () => go(`#/train/${number}?date=${date}`));
    focusMain();
  }

  function runPicker(train, date) {
    const dates = [istDate(-1), istDate(0), istDate(1)];
    return `
      <fieldset class="runs">
        <legend>Which run?</legend>
        ${dates.map((d) => `<button type="button" data-date="${d}" aria-pressed="${d === date}">${esc(runLabel(train, d))}</button>`).join("")}
      </fieldset>`;
  }

  function wireRunPicker(train) {
    app.querySelectorAll(".runs button").forEach((b) => b.addEventListener("click", () => {
      go(`#/train/${train.number}?date=${b.dataset.date}`);
    }));
  }

  // ---------- router ----------

  function route() {
    const { parts, params } = parseHash();
    if (parts[0] === "train" && parts[1]) renderTrain(parts[1], params);
    else renderSearch();
  }

  window.addEventListener("hashchange", route);
  route();
})();
