// The server supplies event times and extrema. This view renders only observed samples.
function referenceTable(report, episode) {
  const { reference, spec } = report;
  if (!reference) return "";
  const compatible = report.prefix_matches && reference.duration_ms === spec.duration_ms;
  const description = compatible
    ? t("referenceNote", {
        policy: t(reference.driver),
        r: reference.radius_m,
        ms: reference.decision_ms,
      })
    : t("noMatchedBranch");
  const header = ["policy", "distance", "minGap", "minTtc", "hard"];
  const row = (name, arm) => {
    const m = arm.metrics;
    return (
      "<tr><td>" +
      name +
      " · " +
      t(arm.driver) +
      "</td><td>" +
      fmt(m.distance_m, 2) +
      " m</td><td>" +
      fmt(m.min_gap_m, 2) +
      " m</td><td>" +
      fmt(m.min_ttc_s, 2) +
      " s</td><td>" +
      m.hard_brakes +
      "</td></tr>"
    );
  };
  const table = compatible
    ? '<div class="tableWrap"><table><tr>' +
      header.map((k) => "<th>" + t(k) + "</th>").join("") +
      "</tr>" +
      row(t("reference"), reference) +
      row(t("currentBranch"), episode) +
      "</table></div>"
    : "";
  return (
    '<section class="pairing"><h2>' +
    t("pairedBranch") +
    "</h2><p>" +
    description +
    "</p>" +
    table +
    "</section>"
  );
}

function accelerationFeedback(report, episode) {
  const frames = episode.samples.filter(
    (s) => s.time_ms > report.spec.branch_ms && s.opposite_acceleration,
  );
  if (!frames.length) return "";
  return (
    '<button class="feedback" data-at="' +
    frames[0].time_ms +
    '" data-show-accel="true">' +
    t("oppositeCount", { n: frames.length }) +
    " ↗</button>"
  );
}

function insightView() {
  const ep = selected(),
    report = state.report,
    s = sampleAt(ep),
    spec = report.spec;
  const scene = spec.scene;
  const eventKey = { "lab-brake-wave": "wave_min", "lab-merge": "merged", "lab-signal": "crossed" }[
    scene
  ];
  const title = { "lab-brake-wave": "waveTitle", "lab-merge": "mergeTitle", "lab-signal": "passTitle" }[
    scene
  ];
  const events = ep.events.filter((e) => e.kind === eventKey);
  const green = ep.events.find((e) => e.kind === "green");
  const help = green
    ? t("afterGreen", { t: fmt(green.time_ms / 1000, 2) })
    : events.length && eventKey === "wave_min"
      ? t("speedWave")
      : "";
  const vehicleIds = [
    ...new Set(ep.samples.flatMap((frame) => frame.vehicles.map((v) => v.vehicle_id))),
  ];
  const order = ["lead", "ego", "trail", "tail", "ramp", "ramp_tail"];
  const priority = (id) => (order.includes(id) ? order.indexOf(id) : order.length);
  vehicleIds.sort((a, b) => priority(a) - priority(b));
  const jumps = events
    .map(
      (e) =>
        '<button class="insightTime" data-at="' +
        e.time_ms +
        '"><strong>' +
        escapeText(e.vehicle_id) +
        '</strong><span class="time">' +
        seconds(e.time_ms) +
        "</span>" +
        (e.speed_mps == null ? "" : "<small>" + fmt(e.speed_mps * 3.6) + " km/h</small>") +
        "</button>",
    )
    .join("");
  const diffRows = (report.differences || [])
    .map((d) => {
      const change = (d.delta_mps > 0 ? "+" : "") + fmt(d.delta_mps * 3.6);
      return (
        '<button class="deltaRow" data-at="' +
        d.time_ms +
        '" data-policy="' +
        d.driver +
        '">' +
        dot(d.driver) +
        '<span class="mono">' +
        fmt(d.native_speed_mps * 3.6) +
        " → " +
        fmt(d.driver_speed_mps * 3.6) +
        " km/h</span>" +
        '<strong style="color:' +
        palette[d.driver] +
        '">' +
        change +
        '</strong><span class="time">' +
        seconds(d.time_ms) +
        " ↗</span></button>"
      );
    })
    .join("");
  const ego = s.vehicles.find((v) => v.vehicle_id === "ego");
  let others = "";
  if (ego)
    for (const id of s.observed_ids) {
      const v = s.vehicles.find((car) => car.vehicle_id === id);
      if (!v) continue;
      const distance = Math.hypot(v.x_m - ego.x_m, v.y_m - ego.y_m);
      others +=
        "<tr><td>" +
        escapeText(id) +
        "</td><td>" +
        escapeText(v.lane_id) +
        "</td><td>" +
        fmt(distance) +
        " m</td><td>" +
        fmt((v.speed_mps - ego.speed_mps) * 3.6) +
        " km/h</td></tr>";
    }
  const obs = others
    ? '<div class="tableWrap"><table><tr><th>' +
      t("neighbor") +
      "</th><th>" +
      t("laneId") +
      "</th><th>" +
      t("range") +
      "</th><th>" +
      t("relSpeed") +
      "</th></tr>" +
      others +
      "</table></div>"
    : "<p>" + t("noneNearby") + "</p>";
  const differences = diffRows
    ? "<section><h2>" + t("peakDiff") + "</h2><p>" + t("diffNote") + "</p>" + diffRows + "</section>"
    : "";
  const eventStrip = events.length
    ? '<div class="insightEvents"><b>' + t(title) + "</b>" + jumps + "</div>"
    : "";
  modal(
    t("insights") + " · " + t(scene) + " / " + t(ep.driver),
    '<div class="analysis"><div class="heatHead"><h2>' +
      t("speedGrid") +
      "</h2><span>" +
      t("pickTime") +
      '</span><span class="ramp">0 <i></i> 80 km/h</span></div>' +
      '<canvas id="heat" style="height:' +
      (vehicleIds.length * 28 + 31) +
      'px"></canvas>' +
      eventStrip +
      '<p class="fine">' +
      help +
      "</p>" +
      referenceTable(report, ep) +
      accelerationFeedback(report, ep) +
      '<div class="breakdown">' +
      differences +
      "<section><h2>" +
      t("sensorTitle") +
      " · " +
      seconds(s.time_ms) +
      "</h2><p>" +
      t("sensorHelp") +
      "</p>" +
      obs +
      "</section></div></div>",
    true,
  );
  for (const button of document.querySelectorAll("[data-at]"))
    button.onclick = () => {
      $("dialog").close();
      if (button.dataset.policy) choose(button.dataset.policy);
      if (button.dataset.showAccel) {
        state.metric = "acceleration_mps2";
        render();
      }
      jump(Number(button.dataset.at));
    };
  const paint = () => drawHeat(ep, vehicleIds, events);
  const watcher = new ResizeObserver(paint);
  watcher.observe($("heat"));
  $("dialog").addEventListener("close", () => watcher.disconnect(), { once: true });
  $("heat").onclick = (event) => {
    const width = event.currentTarget.clientWidth;
    const f = clamp((event.offsetX - 82) / (width - 94), 0, 1);
    $("dialog").close();
    jump(f * spec.duration_ms);
  };
  paint();
}

function heatColor(speed) {
  const stops = [
    [233, 121, 99],
    [251, 193, 113],
    [106, 220, 182],
    [41, 168, 173],
    [42, 92, 137],
  ];
  const position = clamp((speed * 3.6) / 20, 0, 4);
  const i = Math.min(3, Math.floor(position));
  const mixed = stops[i].map((v, j) => Math.round(v + (stops[i + 1][j] - v) * (position - i)));
  return "rgb(" + mixed.join(",") + ")";
}

function drawHeat(ep, ids, events) {
  if (!$("heat")) return;
  const view = surface("heat");
  if (!view) return;
  const { c, w, h } = view,
    { spec, step_ms: tick } = state.report;
  const x = (ms) => 82 + (ms / spec.duration_ms) * (w - 94);
  for (let i = 0; i < ids.length; i++) {
    const id = ids[i],
      y = 4 + i * 28;
    textAt(c, id, 0, y + 10, id === "ego" ? palette[ep.driver] : "#b5c8db", "12px " + mono);
    rect(c, 82, y, w - 94, 20, 4, "#202d39");
    c.save();
    c.clip();
    for (const frame of ep.samples) {
      const car = frame.vehicles.find((v) => v.vehicle_id === id);
      if (!car) continue;
      c.fillStyle = heatColor(car.speed_mps);
      c.fillRect(x(frame.time_ms - tick), y, ((w - 94) * tick) / spec.duration_ms + 0.7, 20);
    }
    const marker = events.find((e) => e.vehicle_id === id);
    if (marker) circle(c, x(marker.time_ms), y + 10, 4.2, "#f9ffff", "#153139");
    c.restore();
  }
  const count = w < 480 ? 4 : 8;
  for (let i = 0; i <= count; i++) {
    const ms = (spec.duration_ms * i) / count;
    textAt(c, Number(fmt(ms / 1000, 2)) + "s", x(ms), h - 12, "#96aaba", "11px " + mono, "center");
  }
  line(
    c,
    [
      [x(state.ms), 0],
      [x(state.ms), h - 28],
    ],
    "#f9ffffb8",
    1,
    [3, 3],
  );
}
