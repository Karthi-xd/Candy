(() => {
  const $ = (id) => document.getElementById(id);
  const tube = (id, name, c) => `<div class="glass tube" id="${id}" style="--c:${c}"><div class="liquid"></div><b>–</b><span>${name}</span></div>`;
  const row = (id, name, c) => `<div class="row" id="${id}" style="--c:${c}"><i class="drop"></i><div>${name}<div class="dim">Off</div></div></div>`;
  document.body.insertAdjacentHTML("beforeend", `<div class="aurora"></div>
  <div class="col l">
    <div class="glass"><div class="big" id="clock"></div><div class="dim" id="date"></div></div>
    <div class="tubes">${tube("vol", "Volume", "#8f7bff")}${tube("bri", "Brightness", "#ffb84d")}</div>
    <div class="glass" id="music"><div class="song"><i class="disc"></i><div><p id="title2">Nothing playing</p><p class="dim" id="artist"></p></div></div><div class="eq">${"<i></i>".repeat(14)}</div></div>
  </div>
  <div class="col r">
    <div class="glass">${row("wifi", "Wi-Fi", "#4db8ff")}${row("bluetooth", "Bluetooth", "#7a8cff")}${row("hotspot", "Hotspot", "#4dffa0")}</div>
    <div class="glass tube" id="bat" style="--c:#38d977"><div class="liquid"></div><b class="big">–</b><span>Battery</span></div>
    <div class="glass" id="power"><div>Power</div><div class="dim" id="source"></div><div class="dim" id="up"></div></div>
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
    el.querySelector(".liquid").style.height = (v || 0) + "%";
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
