const MODE_INFO = {
  net: { label: "1. Net & Speed", hint: "3-layer Net Checker + Cloudflare Speed Test. Solid RED on DOWN. GIO: Speed Test / Re-check." },
  pomodoro: { label: "2. Pomodoro", hint: "Focus timer with OLED bar & phase RGB. GIO button starts/pauses." },
  env: { label: "3. Env Monitor", hint: "Live Temp/Light/IR/ADC on OLED. GIO button toggles Temp-mapped RGB." },
  alarm: { label: "4. IR Alarm", hint: "Monitors IR proximity when armed. GIO button toggles Arm/Disarm." },
  nightlight: { label: "5. Nightlight", hint: "Auto-lights RGB when ambient Light drops below threshold. GIO cycles color." },
  mood: { label: "6. RGB Mood", hint: "Smooth LED animations or static color picker. GIO cycles effects." },
  actuators: { label: "7. Servo & GPO", hint: "Control Servo A1 (0–180°, Auto-Sweep) and X1–X3. GIO steps Servo A1." },
  studio: { label: "8. OLED Studio", hint: "Show custom OLED message or Pi System Info. GIO flips message vs sysinfo." },
};

const DISPLAY_INFO = [
  { id: "follow", label: "Follow Mode" },
  { id: "cycle", label: "Auto-Cycle" },
  { id: "net", label: "Net & Speed" },
  { id: "net_detail", label: "Net Details" },
  { id: "watchdog", label: "Watchdog" },
  { id: "weather", label: "Weather" },
  { id: "pomodoro", label: "Pomodoro" },
  { id: "env", label: "Environment" },
  { id: "clock", label: "Clock & Info" },
  { id: "actuators", label: "Actuators" },
  { id: "custom", label: "Custom Msg" },
];

const $ = (id) => document.getElementById(id);
const toastEl = $("toast");
let busy = false;
let lastRgb = [0, 0, 0];

function announce(msg) {
  toastEl.textContent = msg;
}

async function postJson(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!data.ok) throw new Error(data.error || "Request failed");
  renderState(data.state);
  return data.state;
}

function rgbToHex(r, g, b) {
  return "#" + [r, g, b].map((v) => Math.max(0, Math.min(255, v)).toString(16).padStart(2, "0")).join("");
}

function hexToRgb(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex);
  if (!m) return [0, 0, 0];
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function drawSpark(svgEl, values, minV, maxV) {
  if (!values || values.length < 2) {
    svgEl.innerHTML = "";
    return;
  }
  const lo = minV ?? Math.min(...values);
  const hi = maxV ?? Math.max(...values);
  const span = Math.max(1e-6, hi - lo);
  const pts = values.map((v, i) => {
    const x = (i / (values.length - 1)) * 120;
    const y = 29 - ((v - lo) / span) * 26;
    return `${x.toFixed(1)},${Math.max(2, Math.min(30, y)).toFixed(1)}`;
  });
  svgEl.innerHTML = `<polyline points="${pts.join(" ")}" />`;
}

function renderModeTabs(state) {
  const tabs = $("mode-tabs");
  if (!tabs.children.length) {
    for (const id of state.modes) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mode-tab";
      btn.role = "tab";
      btn.dataset.mode = id;
      btn.textContent = MODE_INFO[id]?.label || id;
      btn.addEventListener("click", () => {
        postJson("/api/mode", { mode: id }).then(() => announce(`Mode switched to ${id}`));
      });
      tabs.appendChild(btn);
    }
  }
  for (const btn of tabs.children) {
    btn.setAttribute("aria-selected", String(btn.dataset.mode === state.mode));
  }
  $("mode-hint").textContent = MODE_INFO[state.mode]?.hint || "";
}

function renderState(s) {
  renderModeTabs(s);

  const t = s.telemetry;
  const h = s.host;
  $("host-meta").textContent = `${h.ip} • CPU ${h.cpu_temp_c ?? "?"}°C`;
  $("fw-pill").textContent = `FW: ${s.firmware}`;
  $("sw-pill").textContent = `SW: ${t.sw ? "PRESSED" : "idle"}`;
  $("sw-pill").classList.toggle("active", t.sw);
  $("gio-pill").textContent = `GIO: ${t.gio ? "PRESSED" : "idle"}`;
  $("gio-pill").classList.toggle("active", t.gio);

  $("val-temp").textContent = `${t.temp_c.toFixed(1)} °C`;
  $("val-light").textContent = `${t.light}`;
  $("val-ir").textContent = `${t.ir}`;
  $("val-s1").textContent = t.s1;
  $("val-s2").textContent = t.s2;
  $("val-s3").textContent = t.s3;
  $("prog-s1").value = t.s1;
  $("prog-s2").value = t.s2;
  $("prog-s3").value = t.s3;

  const alertBadge = $("alert-badge");
  if (s.alarm_triggered) {
    alertBadge.textContent = "IR ALERT";
    alertBadge.classList.add("hot");
  } else if (s.mode === "alarm" && s.config.alarm_armed) {
    alertBadge.textContent = "ARMED";
    alertBadge.classList.remove("hot");
  } else {
    alertBadge.textContent = "NORMAL";
    alertBadge.classList.remove("hot");
  }

  drawSpark($("spark-temp"), s.history.map((r) => r.temp_c));
  drawSpark($("spark-light"), s.history.map((r) => r.light), 0, 1023);
  drawSpark($("spark-ir"), s.history.map((r) => r.ir), 0, 1023);

  lastRgb = s.rgb;
  $("rgb-swatch").style.backgroundColor = `rgb(${s.rgb.join(",")})`;
  if (document.activeElement?.id !== "mood-effect") $("mood-effect").value = s.mood_effect;
  if (document.activeElement?.id !== "rgb-picker") $("rgb-picker").value = rgbToHex(...s.rgb);
  if (!["rng-r", "rng-g", "rng-b"].includes(document.activeElement?.id)) {
    $("rng-r").value = s.rgb[0];
    $("rng-g").value = s.rgb[1];
    $("rng-b").value = s.rgb[2];
    $("out-r").textContent = s.rgb[0];
    $("out-g").textContent = s.rgb[1];
    $("out-b").textContent = s.rgb[2];
  }

  $("servo-badge").textContent = s.servo.enabled ? `${s.servo.angle}°${s.servo.sweep ? " SWEEP" : ""}` : "DETACHED";
  if (document.activeElement?.id !== "rng-servo") {
    $("rng-servo").value = s.servo.angle;
    $("out-servo").textContent = `${s.servo.angle}°`;
  }
  $("sw-sweep").checked = s.servo.sweep;
  $("gpo-1").checked = s.gpo[0];
  $("gpo-2").checked = s.gpo[1];
  $("gpo-3").checked = s.gpo[2];

  $("oled-preview").textContent = (s.oled_rendered || []).join("\n");
  $("sw-sysinfo").checked = s.oled_show_sysinfo;
  renderDisplay(s.display);

  const cfg = s.config;
  renderNet(s.net, cfg);
  renderWatchdog(s.watchdog, cfg);
  renderCompanion(s.weather, s.pomodoro, cfg, s.night_active);
  $("cfg-env-rgb").checked = cfg.env_rgb;
  $("cfg-alarm-armed").checked = cfg.alarm_armed;
  $("cfg-alarm-sound").checked = cfg.alarm_sound;
  $("cfg-alarm-gpo1").checked = cfg.alarm_gpo1;
  if (document.activeElement?.id !== "cfg-alarm-th") {
    $("cfg-alarm-th").value = cfg.alarm_threshold;
    $("out-alarm-th").textContent = cfg.alarm_threshold;
  }
  if (document.activeElement?.id !== "cfg-nl-th") {
    $("cfg-nl-th").value = cfg.nightlight_threshold;
    $("out-nl-th").textContent = cfg.nightlight_threshold;
  }
  if (document.activeElement?.id !== "cfg-nl-preset") {
    $("cfg-nl-preset").value = cfg.nightlight_preset;
  }

  const rule = (cfg.rules && cfg.rules[0]) || {};
  $("rule-enabled").checked = !!rule.enabled;
  if (!["rule-sensor", "rule-op", "rule-th", "rule-action"].includes(document.activeElement?.id)) {
    if (rule.sensor) $("rule-sensor").value = rule.sensor;
    if (rule.op) $("rule-op").value = rule.op;
    if (rule.threshold !== undefined) $("rule-th").value = rule.threshold;
    if (rule.action) $("rule-action").value = rule.action;
  }
}

function renderNet(net, cfg) {
  if (!net) return;
  const p = net.probe || {};
  const sp = net.last_speedtest;
  const badge = $("net-badge");
  if (net.testing) {
    badge.textContent = `TESTING: ${net.test_phase}`;
    badge.classList.remove("hot");
  } else {
    badge.textContent = net.status === "DOWN" ? `DOWN (${net.down_duration_s}s)` : net.status;
    badge.classList.toggle("hot", net.status === "DOWN" || net.status === "DEGRADED");
  }

  $("net-dl").textContent = sp ? `${sp.dl_mbps.toFixed(1)} Mbps` : "— Mbps";
  $("net-ul").textContent = sp ? `${sp.ul_mbps.toFixed(1)} Mbps` : "— Mbps";
  $("net-test-age").textContent = sp ? `Last: ${sp.time}${sp.error ? " (" + sp.error + ")" : ""}` : (net.testing ? `Running ${net.test_phase}…` : "Starting…");
  drawSpark($("spark-dl"), (net.speed_history || []).map((r) => r.dl_mbps));

  const pingVal = p.wan_ms ?? (sp && sp.ping_ms);
  const jitVal = p.jitter_ms ?? (sp && sp.jitter_ms);
  $("net-ping").textContent = pingVal != null ? `${pingVal} ms${jitVal != null ? ` (±${jitVal})` : ""}` : "— ms";
  $("net-loss").textContent = `Loss: ${p.loss_pct != null ? p.loss_pct + "%" : "—"}`;
  $("net-cause").textContent = net.cause || net.status;
  $("net-link").textContent = p.ssid ? `${p.ssid} (${p.signal ?? "?"}%) • ${p.ip || "?"}` : `${p.iface || "no link"} • ${p.ip || "no IP"}`;

  const setPill = (id, label, ok, ms) => {
    const el = $(id);
    el.textContent = `${label}: ${ok ? (ms != null ? ms + "ms" : "OK") : "FAIL"}`;
    el.classList.toggle("ok", !!ok);
    el.classList.toggle("active", !ok);
  };
  setPill("net-gw", "GW", p.gw_ok, p.gw_ms);
  setPill("net-wan", "WAN", p.wan_ok, p.wan_ms);
  setPill("net-dns", "DNS", p.dns_ok, p.dns_ms);

  $("cfg-net-override").checked = !!cfg.net_alert_override;
  if (document.activeElement?.id !== "cfg-net-probe") $("cfg-net-probe").value = cfg.net_probe_interval_s;
  if (document.activeElement?.id !== "cfg-net-speed") $("cfg-net-speed").value = cfg.net_speedtest_interval_m;

  const outages = net.outages || [];
  $("net-outages").textContent = outages.length
    ? "Outages: " + outages.slice(0, 3).map((o) => `${o.started} (${o.cause}${o.ended ? `, ${o.duration_s}s` : ", ongoing"})`).join("  |  ")
    : "No outages recorded.";
}

function renderWatchdog(wd, cfg) {
  if (!wd) return;
  const badge = $("wd-badge");
  if (wd.any_down) {
    badge.textContent = `${wd.down_count}/${wd.enabled_count} DOWN`;
    badge.classList.add("hot");
  } else {
    badge.textContent = `${wd.ok_count}/${wd.enabled_count} OK`;
    badge.classList.remove("hot");
  }
  $("cfg-wd-override").checked = !!cfg.watchdog_alert_override;
  if (document.activeElement?.id !== "cfg-wd-interval") $("cfg-wd-interval").value = wd.interval_s;

  const list = $("wd-list");
  list.replaceChildren();
  for (const r of wd.results || []) {
    const card = document.createElement("div");
    card.className = "wd-item" + (r.status === "DOWN" ? " down" : "");
    const meta = document.createElement("div");
    meta.className = "wd-meta";
    const title = document.createElement("strong");
    const lat = r.latency_ms != null ? `${r.latency_ms}ms` : r.detail;
    title.textContent = `${r.name} • ${r.status}${r.enabled ? ` (${lat})` : ""}`;
    const sub = document.createElement("small");
    sub.textContent = `${r.kind.toUpperCase()} ${r.target}${r.port ? ":" + r.port : ""}`;
    meta.append(title, sub);

    const acts = document.createElement("div");
    acts.className = "wd-actions";
    const tog = document.createElement("input");
    tog.type = "checkbox";
    tog.setAttribute("switch", "");
    tog.checked = !!r.enabled;
    tog.title = "Enable target";
    tog.addEventListener("change", () => postJson("/api/watchdog/toggle", { id: r.id, enabled: tog.checked }));
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn secondary tiny";
    del.textContent = "×";
    del.title = `Remove ${r.name}`;
    del.addEventListener("click", () => postJson("/api/watchdog/remove", { id: r.id }));
    acts.append(tog, del);

    card.append(meta, acts);
    list.appendChild(card);
  }
  const evs = wd.events || [];
  $("wd-events").textContent = evs.length
    ? "Events: " + evs.slice(0, 3).map((e) => `${e.time} ${e.target}: ${e.event}`).join("  |  ")
    : "No service events recorded.";
}

function renderCompanion(weather, pomo, cfg, nightActive) {
  if (weather) {
    const c = weather.current;
    if (c) {
      $("weather-main").textContent = `${weather.city}: ${c.temp_c.toFixed(1)}°C • ${c.condition}`;
      $("weather-detail").textContent = `Feels ${c.feels_c.toFixed(1)}°C • Hum ${c.humidity}% • Wind ${c.wind_kmh} km/h • Rain ${c.rain_pct ?? "?"}%`;
    } else {
      $("weather-main").textContent = `${weather.city}: ${weather.error || "Fetching…"}`;
    }
    if (document.activeElement?.id !== "weather-city") $("weather-city").placeholder = `City (${weather.city})`;
  }
  if (pomo) {
    const rem = Math.max(0, pomo.remaining_s || 0);
    const mm = String(Math.floor(rem / 60)).padStart(2, "0");
    const ss = String(rem % 60).padStart(2, "0");
    const total = Math.max(1, (pomo.phase === "WORK" ? pomo.work_min : pomo.break_min) * 60);
    $("pomo-clock").textContent = `${mm}:${ss} • ${pomo.phase} (${pomo.state}) • #${pomo.sessions}`;
    $("pomo-prog").max = total;
    $("pomo-prog").value = Math.max(0, total - rem);
    if (document.activeElement?.id !== "pomo-work") $("pomo-work").value = pomo.work_min;
    if (document.activeElement?.id !== "pomo-break") $("pomo-break").value = pomo.break_min;
    $("pomo-beep").checked = !!pomo.beep;
  }
  $("cfg-ir-wave").checked = !!cfg.ir_wave_enabled;
  if (document.activeElement?.id !== "cfg-ir-action") $("cfg-ir-action").value = cfg.ir_wave_action;
  if (document.activeElement?.id !== "cfg-ir-th") {
    $("cfg-ir-th").value = cfg.ir_wave_threshold;
    $("out-ir-th").textContent = cfg.ir_wave_threshold;
  }
  $("cfg-night-en").checked = !!cfg.night_mode_enabled;
  if (document.activeElement?.id !== "cfg-night-start") $("cfg-night-start").value = cfg.night_start;
  if (document.activeElement?.id !== "cfg-night-end") $("cfg-night-end").value = cfg.night_end;
  if (document.activeElement?.id !== "cfg-night-act") $("cfg-night-act").value = cfg.night_action;
  const nb = $("night-badge");
  nb.textContent = nightActive ? `NIGHT (${cfg.night_action.toUpperCase()})` : "OLED AWAKE";
  nb.classList.toggle("hot", !!nightActive);
}

function renderDisplay(disp) {
  if (!disp) return;
  $("disp-active-badge").textContent = `SCREEN: ${(disp.active_screen || disp.mode || "?").toUpperCase()}`;
  const container = $("display-tabs");
  if (!container.children.length) {
    for (const item of DISPLAY_INFO) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "disp-tab";
      btn.dataset.disp = item.id;
      btn.textContent = item.label;
      btn.addEventListener("click", () => {
        postJson("/api/display", { mode: item.id }).then(() => announce(`OLED display: ${item.label}`));
      });
      container.appendChild(btn);
    }
  }
  for (const btn of container.children) {
    btn.setAttribute("aria-pressed", String(btn.dataset.disp === disp.mode));
  }
  if (document.activeElement?.id !== "disp-cycle-s") $("disp-cycle-s").value = disp.cycle_s;
  const set = new Set(disp.cycle_screens || []);
  for (const chk of document.querySelectorAll(".cycle-chk")) {
    chk.checked = set.has(chk.value);
  }
}

async function poll() {
  if (busy) return;
  try {
    busy = true;
    const res = await fetch("/api/state", { cache: "no-store" });
    if (res.ok) renderState(await res.json());
  } catch (_) {
    $("host-meta").textContent = "Reconnecting…";
  } finally {
    busy = false;
  }
}

// Event bindings
$("mood-effect").addEventListener("change", async (e) => {
  await postJson("/api/mode", { mode: "mood" });
  await postJson("/api/rgb", { effect: e.target.value });
});

$("rgb-picker").addEventListener("input", async (e) => {
  const [r, g, b] = hexToRgb(e.target.value);
  await postJson("/api/mode", { mode: "mood" });
  await postJson("/api/rgb", { r, g, b, effect: "static" });
});

for (const ch of ["r", "g", "b"]) {
  $(`rng-${ch}`).addEventListener("input", () => {
    $(`out-${ch}`).textContent = $(`rng-${ch}`).value;
  });
  $(`rng-${ch}`).addEventListener("change", async () => {
    await postJson("/api/mode", { mode: "mood" });
    await postJson("/api/rgb", {
      r: Number($("rng-r").value),
      g: Number($("rng-g").value),
      b: Number($("rng-b").value),
      effect: "static",
    });
  });
}

$("rgb-off").addEventListener("click", async () => {
  await postJson("/api/mode", { mode: "mood" });
  await postJson("/api/rgb", { r: 0, g: 0, b: 0, effect: "static" });
});

$("rng-servo").addEventListener("input", () => {
  $("out-servo").textContent = `${$("rng-servo").value}°`;
});
$("rng-servo").addEventListener("change", async () => {
  await postJson("/api/mode", { mode: "actuators" });
  await postJson("/api/servo", { angle: Number($("rng-servo").value) });
});
$("sw-sweep").addEventListener("change", (e) => {
  postJson("/api/servo", { sweep: e.target.checked });
});
$("btn-servo-detach").addEventListener("click", () => {
  postJson("/api/servo", { detach: true });
});

for (const ch of [1, 2, 3]) {
  $(`gpo-${ch}`).addEventListener("change", (e) => {
    postJson("/api/gpo", { channel: ch, value: e.target.checked ? 1 : 0 });
  });
}

$("oled-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const lines = $("oled-input").value.split(/\r?\n/);
  await postJson("/api/oled", { lines, show_sysinfo: false });
  await postJson("/api/display", { mode: "custom" });
  announce("OLED custom message displayed");
});

$("sw-sysinfo").addEventListener("change", async (e) => {
  await postJson("/api/display", { mode: e.target.checked ? "clock" : "follow" });
});

$("btn-disp-prev").addEventListener("click", () => postJson("/api/display", { step: -1 }));
$("btn-disp-next").addEventListener("click", () => postJson("/api/display", { step: 1 }));
$("disp-cycle-s").addEventListener("change", (e) => {
  postJson("/api/display", { mode: "cycle", cycle_s: Number(e.target.value) });
});
for (const chk of document.querySelectorAll(".cycle-chk")) {
  chk.addEventListener("change", () => {
    const selected = [...document.querySelectorAll(".cycle-chk:checked")].map((el) => el.value);
    if (selected.length) postJson("/api/display", { mode: "cycle", cycle_screens: selected });
  });
}

for (const btn of document.querySelectorAll("[data-beep]")) {
  btn.addEventListener("click", () => {
    postJson("/api/buzzer", { pattern: btn.dataset.beep });
  });
}

$("cfg-env-rgb").addEventListener("change", (e) => postJson("/api/config", { env_rgb: e.target.checked }));
$("cfg-alarm-armed").addEventListener("change", (e) => postJson("/api/config", { alarm_armed: e.target.checked }));
$("cfg-alarm-sound").addEventListener("change", (e) => postJson("/api/config", { alarm_sound: e.target.checked }));
$("cfg-alarm-gpo1").addEventListener("change", (e) => postJson("/api/config", { alarm_gpo1: e.target.checked }));
$("cfg-alarm-th").addEventListener("input", () => { $("out-alarm-th").textContent = $("cfg-alarm-th").value; });
$("cfg-alarm-th").addEventListener("change", () => postJson("/api/config", { alarm_threshold: Number($("cfg-alarm-th").value) }));
$("cfg-nl-th").addEventListener("input", () => { $("out-nl-th").textContent = $("cfg-nl-th").value; });
$("cfg-nl-th").addEventListener("change", () => postJson("/api/config", { nightlight_threshold: Number($("cfg-nl-th").value) }));
$("cfg-nl-preset").addEventListener("change", (e) => postJson("/api/config", { nightlight_preset: e.target.value }));

function buildRulePayload() {
  return {
    rules: [{
      enabled: $("rule-enabled").checked,
      sensor: $("rule-sensor").value,
      op: $("rule-op").value,
      threshold: Number($("rule-th").value),
      action: $("rule-action").value,
    }],
  };
}

$("rule-enabled").addEventListener("change", () => postJson("/api/config", buildRulePayload()));
$("rule-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await postJson("/api/config", buildRulePayload());
  announce("Automation rule saved");
});

$("btn-net-speedtest").addEventListener("click", async () => {
  await fetch("/api/net/speedtest", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  announce("Speed test started");
  poll();
});
$("btn-net-probe").addEventListener("click", async () => {
  await fetch("/api/net/probe", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  announce("Network check triggered");
  poll();
});
$("cfg-net-override").addEventListener("change", (e) => postJson("/api/config", { net_alert_override: e.target.checked }));
$("cfg-net-probe").addEventListener("change", (e) => postJson("/api/config", { net_probe_interval_s: Number(e.target.value) }));
$("cfg-net-speed").addEventListener("change", (e) => postJson("/api/config", { net_speedtest_interval_m: Number(e.target.value) }));

$("btn-wd-check").addEventListener("click", () => postJson("/api/watchdog/check", {}).then(() => announce("Watchdog check triggered")));
$("cfg-wd-override").addEventListener("change", (e) => postJson("/api/config", { watchdog_alert_override: e.target.checked }));
$("cfg-wd-interval").addEventListener("change", (e) => postJson("/api/config", { watchdog_interval_s: Number(e.target.value) }));
$("wd-add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await postJson("/api/watchdog/add", {
    name: $("wd-name").value.trim(),
    kind: $("wd-kind").value,
    target: $("wd-target").value.trim(),
    port: $("wd-port").value ? Number($("wd-port").value) : null,
  });
  $("wd-add-form").reset();
  announce("Watchdog target added");
});

$("weather-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const city = $("weather-city").value.trim();
  if (!city) return;
  await postJson("/api/weather", { city });
  $("weather-city").value = "";
  announce(`Weather set to ${city}`);
});
$("btn-weather-refresh").addEventListener("click", () => postJson("/api/weather", { refresh: true }));

for (const [id, act] of [["btn-pomo-start", "start"], ["btn-pomo-pause", "pause"], ["btn-pomo-reset", "reset"], ["btn-pomo-skip", "skip"]]) {
  $(id).addEventListener("click", async () => {
    await postJson("/api/mode", { mode: "pomodoro" });
    await postJson("/api/pomodoro", {
      action: act,
      work_min: Number($("pomo-work").value),
      break_min: Number($("pomo-break").value),
      beep: $("pomo-beep").checked,
    });
  });
}
$("pomo-work").addEventListener("change", () => postJson("/api/pomodoro", { action: "reset", work_min: Number($("pomo-work").value) }));
$("pomo-break").addEventListener("change", () => postJson("/api/pomodoro", { action: "reset", break_min: Number($("pomo-break").value) }));
$("pomo-beep").addEventListener("change", (e) => postJson("/api/pomodoro", { action: "pause", beep: e.target.checked }));

$("cfg-ir-wave").addEventListener("change", (e) => postJson("/api/config", { ir_wave_enabled: e.target.checked }));
$("cfg-ir-action").addEventListener("change", (e) => postJson("/api/config", { ir_wave_action: e.target.value }));
$("cfg-ir-th").addEventListener("input", () => { $("out-ir-th").textContent = $("cfg-ir-th").value; });
$("cfg-ir-th").addEventListener("change", () => postJson("/api/config", { ir_wave_threshold: Number($("cfg-ir-th").value) }));
$("cfg-night-en").addEventListener("change", (e) => postJson("/api/config", { night_mode_enabled: e.target.checked }));
$("cfg-night-start").addEventListener("change", (e) => postJson("/api/config", { night_start: e.target.value }));
$("cfg-night-end").addEventListener("change", (e) => postJson("/api/config", { night_end: e.target.value }));
$("cfg-night-act").addEventListener("change", (e) => postJson("/api/config", { night_action: e.target.value }));
$("btn-oled-wake").addEventListener("click", () => postJson("/api/wake", { seconds: 30 }).then(() => announce("OLED woken for 30s")));

poll();
setInterval(poll, 750);
