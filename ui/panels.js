(() => {
  const $ = (id) => document.getElementById(id);
  const gauge = (id, name) => `<div class="glass" id="${id}"><div class="split"><span class="label">${name}</span><span class="mid">–</span></div><div class="gauge"><i></i></div></div>`;
  const row = (id, name) => `<div class="row" id="${id}"><b style="font-weight:300">${name}</b><u></u><span>Off</span></div>`;
  document.body.insertAdjacentHTML("beforeend", `<div class="haze"></div>
  <div class="col l">
    <div class="glass"><div class="big" id="clock"></div><div class="label" id="date" style="margin-top:10px"></div></div>
    ${gauge("vol", "Volume")}${gauge("bri", "Brightness")}
    <div class="glass" id="music"><div class="label">Now playing</div><div class="track" id="song">Silence</div><div class="label" id="artist"></div>
      <svg class="wave" viewBox="0 0 200 30" preserveAspectRatio="none"><path id="wave" d="M0 15H200"/></svg></div>
  </div>
  <div class="col r">
    <div class="glass">${row("wifi", "Wi-Fi")}${row("bluetooth", "Bluetooth")}${row("hotspot", "Hotspot")}${row("power", "Power")}</div>
    <div class="glass" id="bat"><div class="split"><span class="label">Battery</span><span class="label" id="source"></span></div>
      <div class="big" id="pct" style="margin-top:14px">–</div><div class="gauge"><i></i></div></div>
  </div>`);

  const fit = () => document.documentElement.style.setProperty("--z", Math.min(1, innerHeight / 720, innerWidth / 1200).toFixed(3));
  fit(); addEventListener("resize", fit);
  addEventListener("pointermove", (e) => document.querySelectorAll(".col .glass").forEach((g) => {
    const r = g.getBoundingClientRect();
    g.style.setProperty("--mx", `${e.clientX - r.left}px`); g.style.setProperty("--my", `${e.clientY - r.top}px`);
  }));
  const tick = () => {
    const d = new Date();
    $("clock").textContent = `${d.getHours() % 12 || 12}:${String(d.getMinutes()).padStart(2, "0")}`;
    $("date").textContent = d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
  };
  tick(); setInterval(tick, 1000);

  let playing = false, amp = 0;                       // one thin line that moves when music plays
  setInterval(() => {
    amp += ((playing ? 1 : 0) - amp) * 0.08;
    const t = performance.now() / 1000;
    let d = "M0 15";
    for (let x = 0; x <= 200; x += 4) {
      const edge = Math.sin((x / 200) * Math.PI);
      d += `L${x} ${15 + amp * edge * (7 * Math.sin(x / 9 + t * 5) + 5 * Math.sin(x / 4.500 - t * 8))}`;
    }
    $("wave").setAttribute("d", d);
  }, 42);

  const last = {};
  const changed = (key, value, el) => {
    if (key in last && last[key] !== value) {
      const panel = el.closest(".glass");
      panel.classList.add("lit"); setTimeout(() => panel.classList.remove("lit"), 1500);
    }
    last[key] = value;
  };
  const span = (s) => (s >= 3600 ? `${Math.floor(s / 3600)} h ` : "") + `${Math.floor(s / 60) % 60} min`;

  window.candyStatus = (s) => {
    for (const [id, v] of [["vol", s.volume], ["bri", s.brightness]]) {
      $(id).querySelector(".mid").textContent = v == null ? "–" : v;
      $(id).querySelector(".gauge").style.setProperty("--w", (v || 0) + "%");
      changed(id, v, $(id));
    }
    for (const [id, on, text] of [["wifi", s.wifi, s.wifi ? s.ssid || "On" : "Off"], ["bluetooth", s.bluetooth, s.bluetooth ? "On" : "Off"],
        ["hotspot", s.hotspot, s.hotspot ? `${s.clients} joined` : "Off"], ["power", s.plugged, s.plugged ? "Mains" : "Battery"]]) {
      $(id).classList.toggle("on", !!on);
      $(id).querySelector("span").textContent = text;
      changed(id, !!on, $(id));
    }
    playing = !!s.playing;
    $("song").textContent = s.title || "Silence";
    $("artist").textContent = s.title ? s.artist || "" : "";
    changed("song", s.title, $("music"));

    const has = s.battery != null, p = has ? s.battery : 100, g = $("bat").querySelector(".gauge");
    $("pct").textContent = has ? `${p}%` : "Mains";
    $("source").textContent = !has ? "" : s.plugged ? (p >= 100 ? "Full" : s.eta ? `${span(s.eta)} to full` : "Charging") : s.eta ? `${span(s.eta)} left` : "Calculating";
    g.style.setProperty("--w", p + "%");
    g.classList.toggle("low", p <= 20 && !s.plugged);
    g.classList.toggle("charging", !!s.plugged && p < 100);
    changed("charge", s.plugged, $("bat"));
  };

  (function connect() {
    const ws = new WebSocket(`ws://${location.host}/ws`);
    ws.onmessage = (e) => { const ev = JSON.parse(e.data); if (ev.type === "status") window.candyStatus(ev); };
    ws.onclose = () => setTimeout(connect, 1000);
  })();
})();