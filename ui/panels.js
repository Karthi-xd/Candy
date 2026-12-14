(() => {
  const $ = (id) => document.getElementById(id);
  const icon = {
    wifi: "M3 9a14 14 0 0 1 18 0M6.5 12.800a9 9 0 0 1 11 0M10 16.500a4 4 0 0 1 4 0M12 19.500h0",
    bluetooth: "M7 7l10 10-5 4V3l5 4L7 17",
    hotspot: "M12 12h0M8.500 15.500a5 5 0 1 1 7 0M5.500 18.500a9 9 0 1 1 13 0"
  };
  const tube = (id, name) => `<div class="glass tube" id="${id}"><div class="liquid"></div><b>–</b><span>${name}</span></div>`;
  const row = (id, name, c) => `<div class="row" id="${id}" style="--c:${c}"><i class="orb"><svg viewBox="0 0 24 24"><path d="${icon[id]}"/></svg></i><div>${name}<div class="dim">Off</div></div></div>`;
  document.body.insertAdjacentHTML("beforeend", `<div class="aurora"></div>
  <div class="col l">
    <div class="glass center"><div class="big" id="clock"></div><div class="dim" id="date"></div></div>
    <div class="tubes">${tube("vol", "Volume")}${tube("bri", "Bright")}</div>
    <div class="glass" id="music"><div class="song"><i class="art"></i><div><p id="title2">Nothing playing</p><p class="dim" id="artist"></p></div></div><div class="eq">${"<i></i>".repeat(16)}</div></div>
  </div>
  <div class="col r">
    <div class="glass">${row("wifi", "Wi-Fi", "#2f9bff")}${row("bluetooth", "Bluetooth", "#6f6cff")}${row("hotspot", "Hotspot", "#2fd17a")}</div>
    <div class="glass center" id="power"><div class="ring" id="bat"><b>–</b></div><div id="source">Power</div><div class="dim" id="up"></div></div>
  </div>`);

  const tick = () => {
    const d = new Date();
    $("clock").textContent = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }).replace(/\s?[ap]\.?m\.?/i, "");
    $("date").textContent = d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
  };
  tick(); setInterval(tick, 1000);

  const last = {};
  const changed = (key, value, el) => {          // the panel swells and glows when its value changes
    if (key in last && last[key] !== value) {
      const panel = el.closest(".glass");
      panel.classList.add("lit");
      setTimeout(() => panel.classList.remove("lit"), 1400);
    }
    last[key] = value;
  };
  const level = (id, v) => {
    const el = $(id);
    el.querySelector("b").textContent = v == null ? "–" : v + "%";
    const fill = el.querySelector(".liquid");
    if (fill) fill.style.height = (v || 0) + "%";
    else el.style.setProperty("--p", v || 0);
    changed(id, v, el);
  };
  const span = (s) => `${Math.floor(s / 3600)} h ${Math.floor(s / 60) % 60} min`;

  window.candyStatus = (s) => {
    level("vol", s.volume); level("bri", s.brightness); level("bat", s.battery);
    for (const id of ["wifi", "bluetooth", "hotspot"]) {
      const el = $(id), on = !!s[id];
      el.classList.toggle("on", on);
      el.querySelector(".dim").textContent = !on ? "Off" : id === "wifi" && s.ssid ? s.ssid : id === "hotspot" ? `${s.clients} connected` : "On";
      changed(id, on, el);
    }
    $("title2").textContent = s.title || "Nothing playing";
    $("artist").textContent = s.artist || "";
    $("music").classList.toggle("playing", !!s.playing);
    changed("song", s.title + s.playing, $("music"));
    $("source").textContent = s.plugged ? "Charging from the wall" : s.left ? `${span(s.left)} remaining` : s.battery == null ? "Mains power" : "On battery";
    $("up").textContent = `Awake for ${span(s.uptime || 0)}`;
    changed("plug", s.plugged, $("power"));
  };

  (function connect() {
    const ws = new WebSocket(`ws://${location.host}/ws`);
    ws.onmessage = (e) => { const ev = JSON.parse(e.data); if (ev.type === "status") window.candyStatus(ev); };
    ws.onclose = () => setTimeout(connect, 1000);
  })();
})();
