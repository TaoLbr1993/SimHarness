// The portable report and the live lab share one clock. State never advances a simulation.
const $ = (id) => document.getElementById(id);
const embedded = JSON.parse($("reportJSON").textContent);
const defaults = JSON.parse($("defaultsJSON").textContent);
const state = {
  report: null,
  driver: null,
  road: null,
  ms: 0,
  camera: "follow",
  metric: "speed_mps",
  rate: 1,
  zoom: 1,
  sense: true,
  playing: false,
  frame: 0,
  active: null,
  busy: false,
  timer: null,
};
const scenes = ["lab-brake-wave", "lab-merge", "lab-signal"];
const selected = () => state.report.episodes.find((e) => e.driver === state.driver);
const sampleAt = (ep, ms = state.ms) =>
  ep.samples[clamp(Math.round(ms / state.report.step_ms) - 1, 0, ep.samples.length - 1)];
const seconds = (ms) => fmt(ms / 1000, 2) + "s";
const escapeText = (value) =>
  String(value).replace(
    /[&<>"']/g,
    (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch],
  );
const colorFor = (driver) => "--accent:" + palette[driver];
const dot = (driver) =>
  '<span class="driver" style="' + colorFor(driver) + '"><i class="dot"></i>' + t(driver) + "</span>";
const classToggle = (el, active) => el.setAttribute("aria-pressed", String(active));

function csvValue(value) {
  if (typeof value !== "string") return value ?? "";
  const safe = /^[=+@\-\t\r]/.test(value) ? "'" + value : value;
  return /[",\r\n]/.test(safe) ? '"' + safe.replaceAll('"', '""') + '"' : safe;
}

function localize(root = document) {
  root.querySelectorAll("[data-t],[data-icon]").forEach((el) => {
    el.textContent = el.dataset.t ? t(el.dataset.t) : "";
    if (el.dataset.icon) el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon));
  });
}

function syncLanguage() {
  document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
  document.title = "SimHarness · " + t("lab");
  localize();
  $("language").textContent = lang === "en" ? "中文" : "EN";
  for (const key of ["next", "back"]) $("" + key).setAttribute("aria-label", t(key));
  $("seek").setAttribute("aria-label", t("time"));
  $("road").setAttribute("aria-label", t("scene"));
  $("chart").setAttribute("aria-label", t("traces"));
  if (state.report) populate();
  else welcome();
  if (state.active) showJob(state.active);
}

function showError(message) {
  $("alert").hidden = !message;
  $("errorText").textContent = message || "";
}

function welcome() {
  $("presets").replaceChildren();
  const drawings = [
    '<path d="M8 16h31l11 12 23 40 14-1 35-51h56 M8 32h20l15 16 22 33h26l38-48h49 M8 48h11l34 45h42l42-46h41"/>',
    '<path d="M8 20h170M8 47h170M8 81h37c39 0 46-34 95-34M8 96h33c44 0 62-34 100-34h37"/><path stroke-dasharray="8 8" d="M8 33h170"/>',
    '<path d="M8 32h52V3M8 69h52v29M178 32h-54V3M178 69h-54v29"/><circle fill="#fa8b84" stroke="none" cx="73" cy="50" r="7"/><circle fill="#fac770" stroke="none" cx="92" cy="50" r="7"/><circle fill="#60e5bc" stroke="none" cx="111" cy="50" r="7"/>',
  ];
  scenes.forEach((key, i) => {
    const card = document.createElement("button");
    card.className = "preset";
    card.style.setProperty("--accent", ["#62deba", "#a9acff", "#efbd77"][i]);
    card.innerHTML =
      '<svg viewBox="0 0 185 102" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      drawings[i] +
      "</svg><strong>" +
      t(key) +
      "</strong><small>" +
      t(key + "_note") +
      "</small><span>" +
      t("configure") +
      " &nbsp; →</span>";
    card.onclick = () => configuration(preset(key));
    $("presets").append(card);
  });
}

function showReport(report) {
  if (!report.episodes?.length || report.episodes.some((e) => !e.samples.length))
    throw Error("Invalid report");
  pause();
  state.report = report;
  state.road = prepareRoad(report.network);
  state.driver = report.episodes[1]?.driver || "native";
  const focusKey =
    report.spec.scene === "lab-merge"
      ? "merged"
      : report.spec.scene === "lab-signal"
        ? "green"
        : "min_ttc";
  const anchor = selected().events.find((e) => e.kind === focusKey);
  state.ms =
    anchor?.time_ms ?? Math.round(report.spec.duration_ms / (2 * report.step_ms)) * report.step_ms;
  state.zoom = 1;
  $("lab").hidden = false;
  $("empty").hidden = true;
  document.body.classList.remove("empty");
  $("seek").min = String(report.step_ms);
  $("seek").max = String(report.spec.duration_ms);
  $("seek").step = String(report.step_ms);
  $("endTime").textContent = "/ " + fmt(report.spec.duration_ms / 1000) + "s";
  populate();
}

function populate() {
  const { spec, step_ms, prefix_matches: match } = state.report;
  $("scene").textContent = t(spec.scene);
  const parts = [
    spec.origin
      ? t("forkLabel", { driver: t(spec.origin.driver), t: fmt(spec.branch_ms / 1000, 2) })
      : t("takeover", { t: fmt(spec.branch_ms / 1000, 2) }),
  ];
  if (spec.pulse)
    parts.push(
      t("leadRequest", {
        a: spec.pulse.start_ms / 1000,
        b: spec.pulse.end_ms / 1000,
        v: spec.pulse.speed_mps,
      }),
    );
  parts.push(t("steps", { t: step_ms }));
  $("subtitle").textContent = parts.join("   ·   ");
  $("engine").textContent = spec.engine === "highway" ? "HighwayEnv" : "SUMO";
  $("sensing").textContent = t("sensing") + " " + spec.radius_m + " m";
  $("cadence").textContent = t("cadence") + " " + spec.decision_ms + " ms";
  $("prefix").textContent = (match ? "✓ " : "! ") + t(match ? "matched" : "mismatch");
  $("prefix").classList.toggle("bad", !match);
  playButton();
  buildComparison();
  buildLegend();
  choose(state.driver);
}

function buildComparison() {
  const table = $("leaderboard");
  table.innerHTML =
    '<div class="metricRow labels"><span>' +
    t("policy") +
    "</span><span>" +
    t("distance") +
    " · m</span><span>" +
    t("minGap") +
    " · m</span><span>" +
    t("minTtc") +
    " · s</span></div>";
  for (const ep of state.report.episodes) {
    const row = document.createElement("button"),
      m = ep.metrics;
    row.className = "metricRow";
    row.style.cssText = colorFor(ep.driver);
    row.dataset.driver = ep.driver;
    row.innerHTML =
      dot(ep.driver) +
      [fmt(m.distance_m), fmt(m.min_gap_m), fmt(m.min_ttc_s, 2)]
        .map((v) => "<span>" + v + "</span>")
        .join("");
    row.onclick = () => choose(ep.driver);
    table.append(row);
  }
}

function buildLegend() {
  $("legend").replaceChildren();
  for (const ep of state.report.episodes) {
    const button = document.createElement("button");
    button.className = "legendBtn";
    button.dataset.driver = ep.driver;
    button.style.cssText = colorFor(ep.driver);
    button.innerHTML = "<i></i>" + t(ep.driver) + ' <b id="legend_' + ep.driver + '"></b>';
    button.onclick = () => choose(ep.driver);
    $("legend").append(button);
  }
  for (let i = 0; i < 2; ++i) {
    const node = document.createElement("span");
    node.className = "legendBtn traceKey";
    node.hidden = true;
    node.innerHTML = "<i></i><span></span><b></b>";
    $("legend").append(node);
  }
}

function resultNote(ep) {
  if (ep.driver === "yield_merge" && ep.metrics.controls <= ep.metrics.rejected) {
    return t("noYield");
  }
  if (ep.driver === "agent" && ep.metrics.controls <= ep.metrics.rejected) {
    return t("noAgent");
  }
  const ref = state.report.episodes[0],
    a = ep.metrics,
    b = ref.metrics;
  const eventTime = (episode, kind, id) =>
    episode.events.find((e) => e.kind === kind && e.vehicle_id === id)?.time_ms;
  const timing = (kind, id) => {
    const v = eventTime(ep, kind, id),
      u = eventTime(ref, kind, id);
    if (v == null || u == null) return null;
    return v === u
      ? t("mergeSame")
      : t(v < u ? "earlier" : "later", { v: fmt(Math.abs(v - u) / 1000, 2) });
  };
  const green = eventTime(ep, "green", "ego"),
    crossed = eventTime(ep, "crossed", "ego");
  if (green != null && crossed != null && crossed >= green) {
    const delay = timing("crossed", "ego");
    const note = t("signalTiming", { green: seconds(green), lag: fmt((crossed - green) / 1000, 2) });
    return ep.driver !== "native" && delay ? note + " " + t("signalDelta", { delay }) : note;
  }
  if (ep.driver === "native") {
    const start = eventTime(ref, "wave_min", "lead"),
      end = eventTime(ref, "wave_min", "tail");
    return end > start ? t("waveDelta", { t: fmt((end - start) / 1000, 2) }) : t("baseline");
  }
  const ramp = timing("merged", "ramp"),
    ego = timing("merged", "ego");
  if (ramp && ego && [ramp, ego].some((v) => v !== t("mergeSame")))
    return t("mergeDelta", { ramp, ego });
  const distance = a.distance_m - b.distance_m;
  const gap = a.min_gap_m == null || b.min_gap_m == null ? null : a.min_gap_m - b.min_gap_m;
  if (Math.abs(distance) < 0.05 && Math.abs(gap || 0) < 0.05) return t("same");
  return t(gap == null || Math.abs(gap) < 0.05 ? "distanceOnly" : "fastest", {
    name: t(ep.driver),
    dist: t(distance < 0 ? "shorter" : "longer", { v: fmt(Math.abs(distance)) }),
    gap: t(gap < 0 ? "closer" : "farther", { v: fmt(Math.abs(gap)) }),
  });
}

function choose(driver) {
  state.driver = driver;
  document.documentElement.style.setProperty("--accent", palette[driver]);
  for (const el of document.querySelectorAll("[data-driver]"))
    classToggle(el, el.dataset.driver === driver);
  $("activeName").textContent = t(driver);
  $("takeaway").textContent = resultNote(selected());
  buildJumps();
  render();
}

function buildJumps() {
  const ep = selected();
  const preferred =
    state.report.spec.scene === "lab-merge"
      ? ["handoff", "merged", "merged", "closest"]
      : state.report.spec.scene === "lab-signal"
        ? ["slowest", "green", "crossed", "closest"]
        : ["pulse_start", "min_ttc", "slowest", "closest"];
  const distinctive = ep.events.filter((e) => policyHints[e.kind]);
  if (distinctive.length) {
    // Keep the most useful markers visible and leave every event in the full list.
    preferred.splice(-1, 1, ...distinctive.map((e) => e.kind));
  }
  $("jumps").replaceChildren();
  const used = new Set();
  for (const kind of preferred) {
    const e = ep.events.find(
      (v) =>
        v.kind === kind &&
        !used.has(v) &&
        (kind !== "merged" || ["ego", "ramp"].includes(v.vehicle_id)) &&
        (kind !== "crossed" || v.vehicle_id === "ego"),
    );
    if (!e) continue;
    used.add(e);
  }
  for (const e of [...used].sort((a, b) => a.time_ms - b.time_ms)) {
    const kind = e.kind;
    const btn = document.createElement("button");
    btn.dataset.reason = kind;
    const label = kind === "merged" ? escapeText(e.vehicle_id) + " " + t(kind) : t(kind);
    btn.innerHTML = '<span class="time">' + seconds(e.time_ms) + "</span>" + label;
    btn.onclick = () => jump(e.time_ms);
    $("jumps").append(btn);
  }
}

function updateInspector(s) {
  const d = s.decision;
  const reason = d.rejected
    ? "rejected"
    : { native: "nativeReason", agent: "agentReason", brake: "brakeReason" }[d.reason] || d.reason;
  const replayed = state.report.spec.origin && s.time_ms <= state.report.spec.branch_ms;
  $("sequence").textContent =
    t(replayed ? "replayed" : "current") + " #" + String(s.sequence).padStart(3, "0");
  $("decision").querySelector("span").textContent = s.opposite_acceleration
    ? t(d.acceleration_mps2 > 0 ? "requestedUp" : "requestedDown")
    : t(reason);
  $("decision").classList.toggle("opposed", Boolean(s.opposite_acceleration));
  $("decisionTime").textContent = seconds(d.observed_ms) + " → " + seconds(s.time_ms);
  const hints = {
    native: state.driver !== "native" && !replayed ? "preHint" : "nativeHint",
    waiting: "waitingHint",
    yield_engine: "deferHint",
    agent: "agentHint",
    yield_merge: "yieldHint",
    ...policyHints,
  };
  const hint = hints[d.reason] || (d.leader_id ? "frontHint" : "freeHint");
  $("explain").textContent =
    s.speed_mps === null
      ? t("missing")
      : t(hint, {
          id: d.leader_id,
          source: d.influence_id,
          gap: fmt(d.observed_gap_m),
          desired: fmt(d.desired_gap_m),
          target: fmt(d.target_speed_mps * 3.6),
        });
  const speed = d.speed_mps != null;
  const command = speed
    ? ["cmdSpeed", fmt(d.speed_mps, 2), "m/s"]
    : d.lane_change
      ? ["lane", d.lane_change, ""]
      : ["cmdAccel", fmt(d.acceleration_mps2, 2), "m/s²"];
  const actual = speed
    ? ["actualSpeed", fmt(s.speed_mps, 2), "m/s"]
    : ["actualAccel", fmt(s.acceleration_mps2, 2), "m/s²"];
  const cells = [command, actual, ["nowGap", fmt(s.gap_m, 2), "m"], ["nowTtc", fmt(s.ttc_s, 2), "s"]];
  $("details").innerHTML = cells
    .map(
      ([label, value, unit]) =>
        "<div><dt>" +
        t(label) +
        "</dt><dd>" +
        escapeText(value) +
        " <small>" +
        unit +
        "</small></dd></div>",
    )
    .join("");
  $("neighbors").innerHTML =
    t("nearby") +
    " · " +
    s.observed_ids.length +
    s.observed_ids
      .map(
        (id) =>
          '<code class="' +
          (id === (d.influence_id || s.leader_id) ? "leader" : "") +
          '">' + escapeText(id) + "</code>",
      )
      .join("");
}

function updateOverlays() {
  const traces = overlays();
  document.querySelectorAll(".traceKey").forEach((el, i) => {
    const layer = traces[i];
    el.hidden = !layer;
    if (!layer) return;
    el.style.setProperty("--accent", layer.color);
    el.querySelector("span").textContent = layer.label;
    el.querySelector("b").textContent = fmt(
      layer.current,
      state.metric === "speed_mps" || state.metric === "gap_m" ? 1 : 2,
    );
  });
}

function render() {
  if (!state.report) return;
  const s = sampleAt(selected());
  $("sensing").textContent = t("sensing") + " " + (s.radius_m || state.report.spec.radius_m) + " m";
  $("time").textContent = seconds(state.ms);
  $("seek").value = String(state.ms);
  $("seek").style.setProperty(
    "--p",
    (100 * (state.ms - state.report.step_ms)) / (state.report.spec.duration_ms - state.report.step_ms) +
      "%",
  );
  $("speed").textContent = fmt(s.speed_mps == null ? null : s.speed_mps * 3.6);
  $("gap").textContent = fmt(s.gap_m);
  $("accel").textContent = fmt(s.acceleration_mps2, 2);
  $("hud").hidden = state.camera === "compare";
  $("mapOptions").hidden = state.camera === "compare";
  $("zoomIn").disabled = state.camera === "all" || state.zoom >= 2;
  $("zoomOut").disabled = state.camera === "all" || state.zoom <= 0.4;
  $("fork").disabled =
    state.ms > state.report.spec.duration_ms - 100 || s.speed_mps == null || state.busy;
  for (const ep of state.report.episodes) {
    const v = metricValue(sampleAt(ep), state.metric);
    $("legend_" + ep.driver).textContent = fmt(
      v,
      state.metric === "speed_mps" || state.metric === "gap_m" ? 1 : 2,
    );
  }
  document
    .querySelectorAll("[data-camera]")
    .forEach((b) => classToggle(b, b.dataset.camera === state.camera));
  document
    .querySelectorAll("[data-metric]")
    .forEach((b) => classToggle(b, b.dataset.metric === state.metric));
  updateOverlays();
  updateInspector(s);
  drawWorld();
  drawChart();
}

function seek(ms) {
  const report = state.report,
    step = report.step_ms;
  const next = clamp(Math.round(ms / step) * step, step, report.spec.duration_ms);
  if (next !== state.ms) {
    state.ms = next;
    render();
  }
}
function jump(ms) {
  pause();
  seek(ms);
}
function playButton() {
  const key = state.playing ? "pause" : "play";
  $("play").innerHTML = icon(key);
  $("play").setAttribute("aria-label", t(key));
  $("play").title = t(key);
}
function pause() {
  state.playing = false;
  cancelAnimationFrame(state.frame);
  playButton();
}
function togglePlay() {
  if (state.playing) {
    pause();
    return;
  }
  if (state.ms >= state.report.spec.duration_ms) seek(0);
  state.playing = true;
  playButton();
  let elapsed = state.ms,
    last = performance.now();
  function animate(now) {
    if (!state.playing) return;
    elapsed += Math.max(0, now - last) * state.rate;
    last = now;
    seek(elapsed);
    if (elapsed >= state.report.spec.duration_ms) pause();
    else state.frame = requestAnimationFrame(animate);
  }
  state.frame = requestAnimationFrame(animate);
}

function modal(title, content, wide = false) {
  pause();
  $("modalTitle").textContent = title;
  $("dialog").classList.toggle("wide", wide);
  if (typeof content === "string") $("modalBody").innerHTML = content;
  else $("modalBody").replaceChildren(content);
  if (!$("dialog").open) $("dialog").showModal();
  $("dialog").scrollTop = 0;
}

function allMetrics() {
  const cols = [
    ["distance", "distance_m", "m", 1],
    ["avg", "mean_speed_mps", "km/h", 1],
    ["minGap", "min_gap_m", "m", 2],
    ["minTtc", "min_ttc_s", "s", 2],
    ["peak", "peak_braking_mps2", "m/s²", 2],
    ["jerk", "rms_jerk_mps3", "m/s³", 2],
    ["hard", "hard_brakes", "", 0],
    ["stopped", "stopped_ms", "s", 2],
    ["risk", "risk_ms", "s", 2],
    ["collisions", "collisions", "", 0],
    ["observed", "observed_ms", "s", 2],
    ["decisions", "decisions", "", 0],
    ["controls", "controls", "", 0],
    ["reject", "rejected", "", 0],
  ];
  const head =
    "<tr><th>" +
    t("policy") +
    "</th>" +
    state.report.episodes.map((ep) => "<th>" + dot(ep.driver) + "</th>").join("") +
    "</tr>";
  const rows = cols
    .map(([name, key, units, precision]) => {
      const cells = state.report.episodes
        .map((ep) => {
          const v = ep.metrics[key],
            value = key === "mean_speed_mps" ? v * 3.6 : key.endsWith("_ms") ? v / 1000 : v;
          return "<td>" + fmt(value, precision) + "</td>";
        })
        .join("");
      return "<tr><td>" + t(name) + (units ? " · " + units : "") + "</td>" + cells + "</tr>";
    })
    .join("");
  modal(
    t("allMetrics"),
    '<div class="tableWrap"><table>' +
      head +
      rows +
      '</table></div><p class="fine">' +
      (lang === "en" ? words.definitionsEn : words.definitions)[4][1] +
      "</p>",
    true,
  );
}

function allEvents() {
  const ep = selected();
  const items = ep.events.map(
    (e) =>
      '<button class="eventRow" data-ms="' +
      e.time_ms +
      '"><span class="time">' +
      seconds(e.time_ms) +
      "</span><span>" +
      t(e.kind) +
      "</span><code>" +
      escapeText(e.vehicle_id || "") +
      (e.speed_mps != null ? " · " + fmt(e.speed_mps * 3.6) + " km/h" : "") +
      "</code></button>",
  );
  modal(t("events") + " · " + t(ep.driver), items.join("") || t("noEvents"));
  document.querySelectorAll("[data-ms]").forEach(
    (el) =>
      (el.onclick = () => {
        $("dialog").close();
        jump(Number(el.dataset.ms));
      }),
  );
}

function preset(scene) {
  const spec = {
    ...defaults,
    scene,
    drivers: defaults.drivers.filter((d) => d !== "agent" && d !== "yield_merge"),
  };
  if (scene !== defaults.scene) {
    spec.branch_ms = 0;
    spec.pulse = null;
  }
  if (scene === "lab-merge" && spec.drivers.length < policies.limit)
    spec.drivers.splice(1, 0, "yield_merge");
  return spec;
}

function configuration(spec, origin = null) {
  if (state.busy || embedded) return;
  modal(t(origin ? "fork" : "new"), $("configTemplate").content.cloneNode(true));
  const form = $("config"),
    field = (name) => form.elements.namedItem(name);
  localize(form);
  field("scene").innerHTML = scenes
    .map((id) => '<option value="' + id + '">' + t(id) + "</option>")
    .join("");
  function apply(settings) {
    const pulse = settings.pulse || defaults.pulse;
    const values = {
      scene: settings.scene,
      engine: settings.engine,
      radius: settings.radius_m,
      interval: settings.decision_ms,
      duration: settings.duration_ms / 1000,
      branch: settings.branch_ms / 1000,
      start: pulse ? pulse.start_ms / 1000 : "",
      end: pulse ? pulse.end_ms / 1000 : "",
      target: pulse ? pulse.speed_mps : "",
    };
    for (const [key, value] of Object.entries(values)) field(key).value = value;
    field("pulse").checked = Boolean(settings.pulse);
    $("disturbance").disabled = Boolean(origin) || !field("pulse").checked;
    for (const id of ["engine", "scene", "branch", "duration", "pulse"])
      field(id).disabled = Boolean(origin);
    $("defaults").hidden = Boolean(origin);
    policyPicker(settings);
    $("configNote").textContent = [
      origin
        ? t("forkHint", { driver: t(origin.driver), t: fmt(spec.branch_ms / 1000, 2) })
        : t("settingsHint"),
      settings.drivers.includes("agent") ? t("customHint") : "",
    ].join(" ");
    $("invalid").textContent = "";
  }
  apply(spec);
  field("scene").onchange = () => {
    const replacement = preset(field("scene").value);
    replacement.engine = field("engine").value;
    apply(replacement);
  };
  field("pulse").onchange = () => ($("disturbance").disabled = !field("pulse").checked);
  $("defaults").onclick = () => apply(preset(field("scene").value));
  form.onsubmit = (event) => {
    event.preventDefault();
    const ms = (name) => Math.round(Number(field(name).value) * 1000);
    const pulse = field("pulse").checked
      ? { start_ms: ms("start"), end_ms: ms("end"), speed_mps: Number(field("target").value) }
      : null;
    const drivers = [...form.querySelectorAll('input[name="driver"]:checked')].map((e) => e.value);
    const duration = ms("duration");
    let error = null;
    if (drivers.length < 2) error = "invalidDrivers";
    else if (drivers.length > policies.limit) error = "atLimit";
    else if (ms("branch") > duration - 100) error = "invalidBranch";
    else if (pulse && (pulse.end_ms > duration || pulse.start_ms >= pulse.end_ms)) error = "invalidPulse";
    if (error) {
      $("invalid").textContent = t(error, { n: policies.limit });
      return;
    }
    const settings = {
      schema_version: defaults.schema_version,
      scene: field("scene").value,
      engine: field("engine").value,
      drivers,
      duration_ms: duration,
      branch_ms: ms("branch"),
      radius_m: Number(field("radius").value),
      decision_ms: Number(field("interval").value),
      pulse,
      origin,
    };
    $("dialog").close();
    startJob(settings);
  };
}

const base = "/api/v1/lab";
async function request(path = "", method = "GET", body = null) {
  if (embedded) throw Error("Offline");
  const options = { method, cache: "no-store" };
  if (body) {
    options.body = JSON.stringify(body);
    options.headers = { "Content-Type": "application/json" };
  }
  const response = await fetch(base + path, options);
  if (!response.ok) {
    const err = Error("HTTP " + response.status);
    err.status = response.status;
    throw err;
  }
  return response.json();
}

function setBusy(value) {
  state.busy = value;
  $("new").disabled = value;
  $("status").hidden = !value;
  if (!value) $("armProgress").hidden = true;
  document.querySelectorAll(".preset").forEach((e) => (e.disabled = value));
  if (state.report)
    $("fork").disabled =
      value || state.ms > state.report.spec.duration_ms - 100 || sampleAt(selected()).speed_mps == null;
  if (!value) state.active = null;
}

function showJob(job) {
  state.active = job;
  setBusy(true);
  $("stage").textContent = [
    job.spec ? t(job.spec.scene) : null,
    t(job.state),
    job.driver ? t(job.driver) : null,
  ]
    .filter(Boolean)
    .join(" · ");
  $("percent").textContent = Math.floor(job.progress * 100) + "%";
  $("progress").value = job.progress;
  $("cancel").disabled = job.state !== "running" || !job.report_id;
  const cards = $("armProgress");
  cards.hidden = !job.spec;
  if (!job.spec) return;
  const drivers = job.spec.drivers;
  cards.innerHTML = drivers
    .map((driver, index) => {
      const result = job.completed_metrics?.[driver];
      const running = !result && driver === job.driver;
      const position = running ? clamp(job.progress * drivers.length - index, 0, 1) : 0;
      const body = result
        ? "<b>" +
          fmt(result.distance_m) +
          " m</b><span>" +
          t("minGap") +
          " " +
          fmt(result.min_gap_m) +
          " m</span>"
        : running
          ? '<progress max="1" value="' +
            position +
            '"></progress><b>' +
            seconds(position * job.spec.duration_ms) +
            "</b>"
          : "<span>" + t("queued") + "</span>";
      return (
        '<div class="arm ' +
        (running ? "now" : result ? "done" : "pending") +
        '">' +
        dot(driver) +
        body +
        "</div>"
      );
    })
    .join("");
  if (state.report) cards.insertAdjacentHTML("beforeend", "<small>" + t("previousReport") + "</small>");
}

async function fetchReport(id) {
  const report = await request("/reports/" + id);
  showReport(report);
}

async function poll(job) {
  clearTimeout(state.timer);
  try {
    if (job.state === "completed") {
      setBusy(false);
      showError(null);
      await fetchReport(job.report_id);
    } else if (job.state === "failed" || job.state === "cancelled") {
      setBusy(false);
      showError(
        job.state === "cancelled" ? t("cancelled") : t("runError") + " " + (job.error_code || ""),
      );
      if (!state.report) $("empty").hidden = false;
    } else {
      showJob(job);
      state.timer = setTimeout(async () => {
        try {
          const status = await request("/reports/" + job.report_id + "/status");
          if (state.active?.report_id === job.report_id) await poll(status);
        } catch {
          setBusy(false);
          showError(t("loadError"));
        }
      }, 450);
    }
  } catch {
    setBusy(false);
    showError(t("loadError"));
  }
}

async function startJob(spec) {
  if (state.busy) return;
  showError(null);
  pause();
  showJob({ state: "running", progress: 0 });
  try {
    await poll(await request("/reports", "POST", spec));
  } catch (error) {
    setBusy(false);
    if (error.status === 409) {
      await initialize();
      return;
    }
    showError(t("runError"));
  }
}

async function historyView() {
  try {
    const { recent } = await request();
    const items = recent.map((job) => {
      const date = new Date(job.created_at).toLocaleString(lang === "en" ? "en-GB" : "zh-CN", {
        hour12: false,
      });
      const meta = [
        job.spec.engine === "highway" ? "HighwayEnv" : "SUMO",
        fmt(job.spec.duration_ms / 1000) + "s",
        ...job.spec.drivers.map((d) => t(d)),
      ];
      return (
        '<button class="historyItem" data-id="' +
        escapeText(job.report_id) +
        '"><span><strong>' +
        t(job.spec.scene) +
        '</strong><br><span class="dim">' +
        meta.join(" · ") +
        '</span></span><span class="mono">' +
        date +
        "</span></button>"
      );
    });
    modal(t("history"), "<p>" + t(items.length ? "latest" : "noHistory") + "</p>" + items.join(""));
    for (const b of document.querySelectorAll("[data-id]"))
      b.onclick = async () => {
        $("dialog").close();
        try {
          await fetchReport(b.dataset.id);
          showError(null);
        } catch {
          showError(t("loadError"));
        }
      };
  } catch {
    showError(t("loadError"));
  }
}

function download(name, content, type) {
  const href = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement("a");
  link.download = name;
  link.href = href;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(href), 30000);
}

// A portable copy opens on the selected frame. A fragment can override the saved
// view, so two links can point to different moments of the same offline file.
function currentView() {
  const { ms, driver, camera, metric, zoom, sense } = state;
  return encodeURIComponent(JSON.stringify({ ms, driver, camera, metric, zoom, sense }));
}

function restoreView() {
  if (!embedded) return;
  let saved = {};
  if (document.body.dataset.view) {
    try {
      saved = JSON.parse(decodeURIComponent(document.body.dataset.view)) || {};
    } catch {
      saved = {};
    }
  }
  const overrides = new URLSearchParams(location.hash.slice(1));
  const read = (k) => overrides.get(k) ?? saved[k];
  if (embedded.episodes.some((ep) => ep.driver === read("driver"))) state.driver = read("driver");
  if (["speed_mps", "gap_m", "acceleration_mps2", "ttc_s"].includes(read("metric")))
    state.metric = read("metric");
  if (["all", "follow", "compare"].includes(read("camera"))) state.camera = read("camera");
  const zoom = Number(read("zoom"));
  if (Number.isFinite(zoom)) state.zoom = clamp(zoom, 0.4, 2);
  state.sense = ![false, "false", "0"].includes(read("sense"));
  classToggle($("sense"), state.sense);
  const ms = Number(read("ms"));
  if (Number.isFinite(ms)) jump(ms);
  choose(state.driver);
}

function exportView() {
  const report = state.report,
    suffix = report.spec.scene + "-" + report.report_id.slice(0, 8);
  const view = currentView();
  const items = [
    ["metrics", "metrics.csv"],
    ["samples", "telemetry.csv"],
    ["raw", "report.json"],
    ["settings", "config.json"],
  ];
  if (!embedded) items.unshift(["portable", "report.html"]);
  modal(
    t("export"),
    items
      .map(
        ([id, label]) =>
          '<button class="saveItem" data-export="' +
          id +
          '">' +
          t(id) +
          '<span class="mono">' +
          label +
          "</span>" +
          icon("download") +
          "</button>",
      )
      .join(""),
  );
  for (const btn of document.querySelectorAll("[data-export]"))
    btn.onclick = async () => {
      $("dialog").close();
      const key = btn.dataset.export;
      if (key === "portable") {
        try {
          const response = await fetch("/lab/reports/" + report.report_id + "?lang=" + lang);
          if (!response.ok) throw Error("Report unavailable");
          const html = (await response.text()).replace('data-view=""', 'data-view="' + view + '"');
          download(suffix + ".html", html, "text/html;charset=utf-8");
        } catch {
          showError(t("loadError"));
        }
      } else if (key === "raw" || key === "settings") {
        download(
          suffix + (key === "raw" ? ".json" : "-config.json"),
          JSON.stringify(key === "raw" ? report : report.spec, null, 2),
          "application/json",
        );
      } else {
        const rowKey = [
          "time_ms",
          "sequence",
          "speed_mps",
          "acceleration_mps2",
          "distance_m",
          "gap_m",
          "ttc_s",
          "collision",
        ];
        const labels =
          key === "metrics"
            ? Object.keys(report.episodes[0].metrics)
            : [
                ...rowKey, "reason", "requested_acceleration_mps2", "requested_speed_mps", "rejected",
                "target_speed_mps", "observed_gap_m", "desired_gap_m", "influence_id",
              ];
        const lines = [["driver", ...labels]];
        for (const ep of report.episodes) {
          if (key === "metrics") lines.push([ep.driver, ...labels.map((name) => ep.metrics[name])]);
          else
            for (const s of ep.samples)
              lines.push([
                ep.driver,
                ...rowKey.map((name) => s[name]),
                s.decision.reason,
                s.decision.acceleration_mps2,
                s.decision.speed_mps,
                s.decision.rejected,
                s.decision.target_speed_mps,
                s.decision.observed_gap_m,
                s.decision.desired_gap_m,
                s.decision.influence_id,
              ]);
        }
        download(
          suffix + "-" + key + ".csv",
          "\uFEFF" + lines.map((row) => row.map(csvValue).join(",")).join("\r\n"),
          "text/csv;charset=utf-8",
        );
      }
    };
}

async function initialize() {
  clearTimeout(state.timer);
  document.body.classList.toggle("offline", Boolean(embedded));
  document.body.classList.toggle("empty", !state.report);
  syncLanguage();
  showError(null);
  if (embedded) {
    showReport(embedded);
    restoreView();
    return;
  }
  try {
    const index = await request();
    if (index.active) await poll(index.active);
    if (!state.report && index.recent.length) await fetchReport(index.recent[0].report_id);
  } catch {
    showError(t("loadError"));
  }
  if (!state.report) $("empty").hidden = false;
}

window.addEventListener("hashchange", () => {
  if (embedded) {
    pause();
    restoreView();
  }
});
$("language").onclick = () => {
  lang = lang === "en" ? "zh" : "en";
  syncLanguage();
};
$("methods").onclick = () =>
  modal(
    t("methods"),
    (lang === "en" ? words.definitionsEn : words.definitions)
      .map(([k, v]) => "<p><strong>" + k + "</strong><br>" + v + "</p>")
      .join(""),
  );
$("close").onclick = () => $("dialog").close();
$("retry").onclick = () => location.reload();
$("play").onclick = togglePlay;
$("back").onclick = () => jump(state.ms - state.report.step_ms);
$("next").onclick = () => jump(state.ms + state.report.step_ms);
$("seek").oninput = (e) => jump(Number(e.target.value));
$("rate").onclick = () => {
  const rates = [0.25, 0.5, 1, 1.5, 2, 4];
  state.rate = rates[(rates.indexOf(state.rate) + 1) % rates.length];
  $("rate").textContent = state.rate + "×";
};
$("new").onclick = () => configuration(state.report?.spec || defaults);
$("history").onclick = historyView;
$("export").onclick = exportView;
$("fullMetrics").onclick = allMetrics;
$("insights").onclick = insightView;
$("showEvents").onclick = allEvents;
$("fork").onclick = () =>
  configuration(
    { ...state.report.spec, branch_ms: state.ms },
    { report_id: state.report.report_id, driver: state.driver },
  );
$("cancel").onclick = async () => {
  const id = state.active?.report_id;
  if (!id) return;
  $("cancel").disabled = true;
  try {
    const job = await request("/reports/" + id + "/cancel", "POST");
    if (state.active?.report_id === id) await poll(job);
  } catch {
    showError(t("loadError"));
  }
};
for (const el of document.querySelectorAll("[data-camera]"))
  el.onclick = () => {
    state.camera = el.dataset.camera;
    render();
  };
for (const el of document.querySelectorAll("[data-metric]"))
  el.onclick = () => {
    state.metric = el.dataset.metric;
    render();
  };
$("sense").onclick = () => {
  state.sense = !state.sense;
  classToggle($("sense"), state.sense);
  drawWorld();
};
$("zoomIn").onclick = () => {
  state.zoom = Math.min(2, state.zoom * 1.25);
  render();
};
$("zoomOut").onclick = () => {
  state.zoom = Math.max(0.4, state.zoom / 1.25);
  render();
};
$("road").onclick = (event) => {
  if (state.camera !== "compare") return;
  const episodes = state.report.episodes,
    height = event.currentTarget.clientHeight;
  const index = Math.floor(((event.offsetY - 56) * episodes.length) / (height - 62));
  if (episodes[index]) choose(episodes[index].driver);
};
function scrub(event) {
  const box = $("chart").getBoundingClientRect();
  jump(chartGeometry(box.width, box.height).ms(event.clientX - box.left));
}
$("chart").onpointerdown = (e) => {
  $("chart").setPointerCapture(e.pointerId);
  scrub(e);
};
$("chart").onpointermove = (e) => {
  if ($("chart").hasPointerCapture(e.pointerId)) scrub(e);
};
document.addEventListener("keydown", (event) => {
  if (
    !state.report ||
    $("dialog").open ||
    event.target.matches("input,select,textarea") ||
    event.altKey ||
    event.metaKey ||
    event.ctrlKey
  )
    return;
  if (event.code === "Space" && !event.target.matches("button")) {
    event.preventDefault();
    if (!event.repeat) togglePlay();
  } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    jump(
      state.ms + (event.key === "ArrowLeft" ? -1 : 1) * (event.shiftKey ? 1000 : state.report.step_ms),
    );
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) pause();
});
const resize = new ResizeObserver(() => {
  drawWorld();
  drawChart();
});
resize.observe($("road"));
resize.observe($("chart"));
initialize().catch(() => showError(t("loadError")));
