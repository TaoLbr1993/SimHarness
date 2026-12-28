// The only road source is the corresponding simulator package's SUMO display geometry.
const pi2 = Math.PI * 2;
const mono = '"Cascadia Mono", Consolas, monospace';
const font = '"Segoe UI", "Microsoft YaHei UI", sans-serif';
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const fmt = (n, precision = 1) => (Number.isFinite(n) ? n.toFixed(precision) : "—");

function surface(id) {
  const canvas = document.getElementById(id);
  const w = canvas.clientWidth,
    h = canvas.clientHeight,
    dpr = Math.min(3, window.devicePixelRatio || 1);
  if (!w || !h) return null;
  const x = Math.round(w * dpr),
    y = Math.round(h * dpr);
  if (canvas.width !== x || canvas.height !== y) {
    canvas.width = x;
    canvas.height = y;
  }
  const c = canvas.getContext("2d");
  c.setTransform(dpr, 0, 0, dpr, 0, 0);
  c.clearRect(0, 0, w, h);
  return { c, w, h };
}

function line(c, points, color, width = 1, dash = []) {
  if (points.length < 2) return;
  c.beginPath();
  c.moveTo(...points[0]);
  for (let i = 1; i < points.length; i++) c.lineTo(...points[i]);
  c.strokeStyle = color;
  c.lineWidth = width;
  c.setLineDash(dash);
  c.stroke();
  c.setLineDash([]);
}

function rect(c, x, y, w, h, r, fill, stroke = null) {
  c.beginPath();
  c.roundRect(x, y, w, h, r);
  if (fill) {
    c.fillStyle = fill;
    c.fill();
  }
  if (stroke) {
    c.lineWidth = 1;
    c.strokeStyle = stroke;
    c.stroke();
  }
}

function circle(c, x, y, r, fill, stroke = null) {
  c.beginPath();
  c.arc(x, y, r, 0, pi2);
  if (fill) {
    c.fillStyle = fill;
    c.fill();
  }
  if (stroke) {
    c.lineWidth = 1.2;
    c.strokeStyle = stroke;
    c.stroke();
  }
}

function textAt(c, text, x, y, color, type = "12px " + mono, align = "left") {
  c.font = type;
  c.textAlign = align;
  c.textBaseline = "middle";
  c.fillStyle = color;
  c.fillText(text, x, y);
}

function vehicleCenter(v, engine) {
  // SUMO reports the front bumper; the shared HighwayEnv adapter reports the centre.
  const shift = engine === "sumo" ? v.length_m / 2 : 0;
  return [v.x_m - shift * Math.cos(v.heading_rad), v.y_m - shift * Math.sin(v.heading_rad)];
}

function prepareRoad(network) {
  const lanes = [],
    signals = [],
    junctions = [],
    xs = [],
    ys = [];
  for (const { properties: p, geometry: g } of network.features) {
    if (g.type === "LineString") {
      const coords = g.coordinates.map(([x, y]) => [x, y]);
      const half = (p.width_m || 3.2) / 2;
      const offset = (sign) =>
        coords.map(([x, y], j) => {
          const [ax, ay] = coords[Math.max(0, j - 1)],
            [bx, by] = coords[Math.min(coords.length - 1, j + 1)];
          const a = Math.atan2(by - ay, bx - ax);
          return [x - sign * half * Math.sin(a), y + sign * half * Math.cos(a)];
        });
      const id = p.sumo_lane_id || "";
      lanes.push({
        coords,
        half,
        id,
        left: offset(1),
        right: offset(-1),
        internal: p.trafficverse_role === "sumo_internal_lane",
      });
      for (const [x, y] of coords) {
        xs.push(x);
        ys.push(y);
      }
    } else if (g.type === "Point") signals.push({ point: g.coordinates, id: p.signal_id });
    else if (g.type === "Polygon") junctions.push(g.coordinates[0]);
  }
  const ids = new Set(lanes.map((l) => l.id));
  for (const lane of lanes) {
    const i = lane.id.lastIndexOf("_"),
      n = Number(lane.id.slice(i + 1));
    lane.hasLeft = ids.has(lane.id.slice(0, i + 1) + (n + 1));
    lane.hasRight = ids.has(lane.id.slice(0, i + 1) + (n - 1));
  }
  const x0 = Math.min(...xs),
    x1 = Math.max(...xs),
    y0 = Math.min(...ys),
    y1 = Math.max(...ys);
  return {
    lanes,
    signals,
    junctions,
    center: [(x0 + x1) / 2, (y0 + y1) / 2],
    dx: x1 - x0,
    dy: y1 - y0,
  };
}

function projection(center, angle, scale, u, v) {
  const cs = Math.cos(angle) * scale,
    sn = Math.sin(angle) * scale;
  return (point) => {
    const dx = point[0] - center[0],
      dy = point[1] - center[1];
    return [u + dx * cs + dy * sn, v + dx * sn - dy * cs];
  };
}

function drawGrid(c, w, h, project, scale, center) {
  const span = Math.hypot(w, h) / scale,
    step = scale > 3 ? 10 : 50;
  const ax = Math.floor(center[0] / step) * step,
    ay = Math.floor(center[1] / step) * step;
  for (let i = -Math.ceil(span / step); i <= Math.ceil(span / step); i++) {
    const x = ax + i * step,
      y = ay + i * step;
    line(c, [project([x, ay - span]), project([x, ay + span])], "#86b4ba11");
    line(c, [project([ax - span, y]), project([ax + span, y])], "#86b4ba11");
    for (let j = -Math.ceil(span / step); j <= Math.ceil(span / step); j++) {
      const [px, py] = project([x, ay + j * step]);
      if (px < 0 || py < 0 || px > w || py > h) continue;
      c.fillStyle = "#89c3d029";
      c.fillRect(px - 1, py - 1, 2, 2);
    }
  }
}

function drawRoads(c, road, project, scale, signals) {
  c.lineJoin = "round";
  c.lineCap = "round";
  const lanes = road.lanes.map((l) => ({ ...l, pts: l.coords.map(project) }));
  for (const [color, padding] of [
    ["#06131ba6", 1.3],
    ["#536774", 0.58],
    ["#344351", 0],
  ]) {
    for (const lane of lanes)
      line(c, lane.pts, color, Math.max(1.7, (2 * lane.half + padding) * scale));
  }
  for (const polygon of road.junctions) {
    c.beginPath();
    for (const pt of polygon) c.lineTo(...project(pt));
    c.closePath();
    c.fillStyle = "#344351";
    c.fill();
  }
  c.lineCap = "butt";
  for (const lane of lanes) {
    if (lane.internal) continue;
    const edge = Math.max(0.65, scale * 0.115);
    if (!lane.hasRight) line(c, lane.right.map(project), "#c1d1dcaa", edge);
    if (lane.hasLeft) line(c, lane.left.map(project), "#e2e7f2ae", edge, [scale * 3, scale * 4]);
    else line(c, lane.left.map(project), "#c1d1dcaa", edge);
    if (scale > 3.9) {
      // Lane direction arrows follow actual geometry.
      let traveled = 0;
      for (let j = 1; j < lane.pts.length; j++) {
        const [a, b] = lane.pts[j - 1],
          [x, y] = lane.pts[j];
        const d = Math.hypot(x - a, y - b);
        for (
          let distance = 20 * scale - (traveled % (36 * scale));
          distance < d;
          distance += 36 * scale
        ) {
          if (distance <= 0) continue;
          c.save();
          c.translate(a + ((x - a) * distance) / d, b + ((y - b) * distance) / d);
          c.rotate(Math.atan2(y - b, x - a));
          const u = Math.min(scale, 10);
          line(
            c,
            [
              [-1.2 * u, 0],
              [1.2 * u, 0],
            ],
            "#b8c5cc64",
            1.7,
          );
          line(
            c,
            [
              [0.5 * u, -0.47 * u],
              [1.2 * u, 0],
              [0.5 * u, 0.47 * u],
            ],
            "#b8c5cc64",
            1.7,
          );
          c.restore();
        }
        traveled += d;
      }
    }
  }
  for (const signal of road.signals) {
    const [x, y] = project(signal.point),
      phase = signals[signal.id]?.toUpperCase();
    const color =
      { RED: "#ff6663", R: "#ff6663", GREEN: "#62efac", G: "#62efac", YELLOW: "#ffd065", Y: "#ffd065" }[
        phase
      ] || "#9aa8b2";
    circle(c, x, y, 7, color + "30");
    circle(c, x, y, 4.7, "#0c1820");
    circle(c, x, y, 3.2, color);
  }
  c.lineCap = "round";
}

function drawCar(c, x, y, heading, length, color, hero, braking) {
  c.save();
  c.translate(x, y);
  c.rotate(heading);
  const l = Math.max(8, length),
    w = l * 0.425;
  if (l < 14) {
    rect(c, -l / 2, -w / 2, l, w, 2, color);
    c.restore();
    return;
  }
  c.shadowBlur = hero ? 13 : 5;
  c.shadowColor = hero ? color + "99" : "#0009";
  rect(c, -l / 2, -w / 2, l, w, w * 0.28, color, hero ? "#ffffffa8" : "#ffffff34");
  c.shadowBlur = 0;
  rect(c, -l * 0.34, -w * 0.407, l * 0.6, w * 0.814, w * 0.17, "#132631");
  rect(c, -l * 0.205, -w * 0.335, l * 0.31, w * 0.67, w * 0.12, color);
  rect(c, -l * 0.19, -w * 0.3, l * 0.25, w * 0.6, w * 0.09, "#0002");
  for (const sign of [-1, 1]) {
    const yy = sign * w * 0.3;
    rect(c, l * 0.42, yy - w * 0.08, l * 0.055, w * 0.17, 1, "#eefbff");
    if (braking) {
      c.shadowColor = "#ff715f";
      c.shadowBlur = 6;
    }
    rect(c, -l * 0.49, yy - w * 0.1, l * 0.065, w * 0.2, 1, braking ? "#ff6359" : "#c75a56");
    c.shadowBlur = 0;
  }
  c.restore();
}

function drawTag(c, x, y, content, color, above, featured) {
  c.font = (featured ? "600 " : "") + "12px " + font;
  const width = Math.ceil(c.measureText(content).width) + 19;
  const py = y + (above ? -45 : 44);
  line(
    c,
    [
      [x, y + (above ? -13 : 13)],
      [x, py + (above ? 12 : -12)],
    ],
    color + "88",
    1,
  );
  rect(
    c,
    x - width / 2,
    py - 12,
    width,
    24,
    6,
    featured ? color : "#0c1821ed",
    featured ? null : color + "57",
  );
  textAt(
    c,
    content,
    x,
    py,
    featured ? "#061c20" : color,
    (featured ? "600 " : "") + "12px " + font,
    "center",
  );
}

function drawSensor(c, project, ego, width, scale, radiusM) {
  const [x, y] = project([ego.x_m, ego.y_m]);
  const radius = radiusM * scale;
  const shading = c.createRadialGradient(x, y, 0, x, y, Math.max(1, Math.min(width * 0.6, radius)));
  shading.addColorStop(0, "#48cbb824");
  shading.addColorStop(1, "#48cbb804");
  circle(c, x, y, radius, shading, "#61dac563");
  c.setLineDash([3, 5]);
  for (let m = 25; m < radiusM; m += 25) circle(c, x, y, m * scale, null, "#6de9ce32");
  c.setLineDash([]);
}

function drawScene(c, ep, s, w, h, split, anchor) {
  const { road, report, camera } = state;
  const ego = s.vehicles.find((v) => v.vehicle_id === "ego");
  const focus = anchor || ego;
  const all = camera === "all" || !focus;
  const merge = report.spec.scene === "lab-merge" && !all && !split;
  const bend = report.spec.scene === "lab-brake-wave";
  const scale = all
    ? Math.max(0.05, Math.min((w - 85) / Math.max(1, road.dx), (h - 110) / Math.max(1, road.dy)))
    : split
      ? Math.min(h / 14, w / 148)
      : (w / (merge ? 148 : bend ? 115 : 105)) * state.zoom;
  const angle = all ? 0 : focus.heading_rad + (split ? 0 : merge ? -0.08 : -0.15);
  const center = all ? road.center : vehicleCenter(focus, report.spec.engine);
  const project = projection(
    center,
    angle,
    scale,
    w * (merge ? 0.34 : all || split || bend ? 0.5 : 0.43),
    h * (merge ? 0.42 : 0.49),
  );
  const color = palette[ep.driver];
  const reserved = [];
  if (!split) drawGrid(c, w, h, project, scale, center);
  if (state.sense && ego && !split)
    drawSensor(c, project, ego, w, scale, s.radius_m || report.spec.radius_m);
  drawRoads(c, road, project, scale, s.signals);
  const vehicles = s.vehicles.map((v) => {
    const [x, y] = project(vehicleCenter(v, report.spec.engine));
    const hero = v.vehicle_id === "ego",
      leader = v.vehicle_id === s.leader_id;
    const visible = s.observed_ids.includes(v.vehicle_id);
    const id = v.vehicle_id;
    const tone = hero
      ? color
      : leader
        ? "#ffbd79"
        : id === "ramp"
          ? "#f7b981"
          : visible
            ? "#aec7dc"
            : "#7b8b9b";
    return { v, x, y, id, tone, hero, leader, visible };
  });
  const a = vehicles.find((e) => e.hero),
    b = vehicles.find((e) => e.leader);
  if (a && !all && !split) {
    const tail = ep.samples.slice(Math.max(0, s.sequence - 38), s.sequence).flatMap((sample) => {
      const v = sample.vehicles.find((i) => i.vehicle_id === "ego");
      return v ? [project(vehicleCenter(v, report.spec.engine))] : [];
    });
    if (tail.length > 1) {
      const glow = c.createLinearGradient(...tail[0], a.x, a.y);
      glow.addColorStop(0, color + "00");
      glow.addColorStop(1, color + "ad");
      line(c, tail, glow, Math.max(2, scale * 0.42));
    }
    if (b && s.gap_m != null && b.x - a.x > 62 && b.x < w - 25) {
      const ax = a.x + a.v.length_m * scale * 0.5,
        bx = b.x - b.v.length_m * scale * 0.5;
      const y = Math.max(a.y, b.y) + scale * 2.7;
      if (bx - ax > 12 && y < h - 57) {
        line(
          c,
          [
            [ax, y - 4],
            [ax, y + 4],
          ],
          "#d1e6e8ac",
        );
        line(
          c,
          [
            [bx, y - 4],
            [bx, y + 4],
          ],
          "#d1e6e8ac",
        );
        line(
          c,
          [
            [ax, y],
            [bx, y],
          ],
          "#d1e6e8aa",
          1,
          [3, 3],
        );
        if (bx - ax > 50) {
          rect(c, (ax + bx) / 2 - 27, y - 10, 54, 20, 5, "#12212a");
          textAt(c, fmt(s.gap_m) + " m", (ax + bx) / 2, y, "#cfdae2", "12px " + mono, "center");
          reserved.push([(ax + bx) / 2, y, 27]);
        }
      }
    }
  }
  for (const { v, x, y, id, tone, hero, visible } of vehicles) {
    if (x < -35 || x > w + 35 || y < -35 || y > h + 35) continue;
    if (state.sense && visible && !split && !all) {
      circle(c, x, y, v.length_m * scale * 0.7, null, "#79e5ce54");
    }
    const braking = hero
      ? s.acceleration_mps2 < -1
      : id === "lead" &&
        report.spec.pulse &&
        s.time_ms > report.spec.pulse.start_ms &&
        s.time_ms <= report.spec.pulse.end_ms;
    drawCar(c, x, y, angle - v.heading_rad, v.length_m * scale, tone, hero, braking);
  }
  if (split || all) {
    if (a) circle(c, a.x, a.y, Math.max(7, scale * 3.4), null, color);
    if (all && a) drawTag(c, a.x, a.y, "ego", color, a.y > h * 0.5, true);
    return;
  }
  const priority = (e) => (e.hero ? 3 : e.id === "ramp" ? 2 : e.leader ? 1 : 0);
  for (const e of vehicles.sort((l, r) => priority(r) - priority(l))) {
    const { x, y, id, hero, tone, v } = e;
    if (x < 39 || x > w - 39 || y < 35 || y > h - 35) continue;
    const above = hero || !id.match(/trail|tail/);
    const place = (dir) => {
      const yy = y + (dir ? -45 : 44);
      const title = hero ? "ego" : id + "  " + fmt(v.speed_mps * 3.6, 0) + " km/h";
      c.font = "12px " + font;
      const rx = c.measureText(title).width / 2 + 12;
      if (
        yy < 62 ||
        yy > h - 60 ||
        x < rx ||
        x > w - rx ||
        reserved.some(([u, v, r]) => Math.abs(v - yy) < 27 && Math.abs(u - x) < rx + r) ||
        vehicles.some(
          (o) =>
            o !== e &&
            Math.abs(o.x - x) < rx + (o.v.length_m * scale) / 2 &&
            Math.abs(o.y - yy) < 14 + scale * 1.1,
        )
      )
        return false;
      drawTag(c, x, y, title, tone, dir, hero);
      reserved.push([x, yy, rx]);
      return true;
    };
    if (!place(above)) place(!above);
  }
}

function drawWorld() {
  const view = surface("road");
  if (!view || !state.report) return;
  const { c, w, h } = view;
  const ep = selected(),
    s = sampleAt(ep);
  const bg = c.createRadialGradient(w * 0.49, h * 0.51, h * 0.1, w * 0.5, h * 0.5, w * 0.65);
  bg.addColorStop(0, "#193137");
  bg.addColorStop(1, "#0e1e29");
  c.fillStyle = bg;
  c.fillRect(0, 0, w, h);
  if (state.camera === "compare") {
    const episodes = state.report.episodes,
      height = (h - 62) / episodes.length;
    const anchor = s.vehicles.find((v) => v.vehicle_id === "ego");
    episodes.forEach((other, i) => {
      const sample = sampleAt(other),
        y = 56 + i * height;
      c.save();
      c.beginPath();
      c.rect(0, y, w, height - 2);
      c.clip();
      c.translate(0, y);
      c.fillStyle = other === ep ? "#213941" : "#12222d";
      c.fillRect(0, 0, w, height);
      drawScene(c, other, sample, w, height, true, anchor);
      const color = palette[other.driver];
      rect(c, 8, height / 2 - 13, lang === "en" ? 112 : 85, 26, 6, "#0a151ef5");
      textAt(c, t(other.driver), 18, height / 2, color, "600 12px " + font);
      rect(c, w - 99, height / 2 - 13, 90, 26, 6, "#0a151ef5");
      textAt(
        c,
        fmt(sample.speed_mps == null ? null : sample.speed_mps * 3.6) + " km/h",
        w - 17,
        height / 2,
        color,
        "12px " + mono,
        "right",
      );
      c.restore();
    });
    return;
  }
  drawScene(c, ep, s, w, h, false, null);
  const shade = c.createLinearGradient(0, 0, 0, h);
  shade.addColorStop(0, "#060f197a");
  shade.addColorStop(0.24, "#060f1900");
  shade.addColorStop(0.71, "#060f1900");
  shade.addColorStop(1, "#050d18bd");
  c.fillStyle = shade;
  c.fillRect(0, 0, w, h);
}

const metricUnits = { speed_mps: "km/h", acceleration_mps2: "m/s²", gap_m: "m", ttc_s: "s" };
function metricValue(s, key) {
  const v = s[key];
  return v === null ? null : key === "speed_mps" ? v * 3.6 : v;
}

function chartGeometry(w, h) {
  const left = 43,
    right = w - 17,
    top = 18,
    bottom = h - 25,
    duration = state.report.spec.duration_ms;
  const x = (ms) => left + ((right - left) * ms) / duration;
  const ms = (px) => clamp((px - left) / (right - left), 0, 1) * duration;
  return { left, right, top, bottom, x, ms };
}

// Extra traces are paired with the current run by physical time. Never repeat the last
// value of a shorter reference or connect a gap where no request was issued.
function overlays() {
  const { reference, spec, step_ms } = state.report;
  const extra = [];
  if (reference) {
    const values = reference.samples
      .filter((s) => s.time_ms <= spec.duration_ms)
      .map((s) => ({
        time: s.time_ms,
        value: s.time_ms >= spec.branch_ms ? metricValue(s, state.metric) : null,
      }));
    extra.push({ label: t("reference"), color: "#d0dce9", values });
  }
  if (state.metric === "acceleration_mps2") {
    const values = selected().samples.map((s) => ({
      time: s.time_ms,
      value: s.decision.acceleration_mps2,
    }));
    if (values.some((p) => p.value != null))
      extra.push({ label: t("wanted"), color: "#ffba69", values });
  }
  return extra.map((layer) => ({
    ...layer,
    current: layer.values[state.ms / step_ms - 1]?.value ?? null,
  }));
}

function drawChart() {
  const view = surface("chart");
  if (!view || !state.report) return;
  const { c, w, h } = view,
    { left, right, top, bottom, x } = chartGeometry(w, h);
  const report = state.report,
    { spec } = report;
  const key = state.metric;
  const extra = overlays();
  const clip = (value) => (key === "ttc_s" ? Math.min(12, value) : value);
  const all = report.episodes.flatMap((ep) =>
    ep.samples
      .map((s) => metricValue(s, key))
      .filter((v) => v != null)
      .map(clip),
  );
  for (const layer of extra)
    for (const p of layer.values) if (Number.isFinite(p.value)) all.push(clip(p.value));
  const min = Math.min(0, ...all),
    max = Math.max(1, ...all),
    span = max - min;
  const step =
    [0.25, 0.5, 1, 2, 3, 4, 5, 10, 15, 20, 25, 30, 40, 50, 100, 200, 500].find((v) => v >= span / 4) ||
    Math.max(500, Math.ceil(span / 4));
  const lo = Math.floor(min / step) * step,
    hi = Math.ceil(max / step) * step;
  const y = (value) => bottom - ((clip(value) - lo) / (hi - lo)) * (bottom - top);
  const type = "11px " + mono;
  for (let n = lo; n <= hi; n += step) {
    const py = y(n);
    line(
      c,
      [
        [left, py],
        [right, py],
      ],
      n === 0 ? "#445363" : "#283440",
      1,
      [3, 4],
    );
    textAt(c, String(n), left - 10, py, "#8d9eb1", type, "right");
  }
  const spanS = spec.duration_ms / 1000;
  const tick =
    [0.25, 0.5, 1, 2, 2.5, 4, 5, 10, 20].find((n) => spanS / n <= Math.min(10, Math.floor(w / 62))) ||
    20;
  for (let n = 0; n <= spanS; n += tick) {
    const px = x(n * 1000);
    textAt(c, n + "s", px, bottom + 15, "#8d9eb1", type, "center");
  }
  textAt(c, metricUnits[key], left - 10, top - 13, "#9baec1", "10px " + mono, "right");
  if (spec.pulse) {
    const p0 = x(spec.pulse.start_ms),
      p1 = x(spec.pulse.end_ms);
    c.fillStyle = "#f1b2650e";
    c.fillRect(p0, top, p1 - p0, bottom - top);
    for (const xx of [p0, p1])
      line(
        c,
        [
          [xx, top],
          [xx, bottom],
        ],
        "#ffd0906b",
        1,
        [3, 4],
      );
    if (p1 - p0 > 62)
      textAt(c, t("pulse_start"), (p1 + p0) / 2, top + 7, "#ffca91c7", "11px " + font, "center");
  }
  if (spec.branch_ms > 0) {
    const bx = x(spec.branch_ms);
    line(
      c,
      [
        [bx, top],
        [bx, bottom],
      ],
      "#89d6de77",
      1,
      [3, 3],
    );
  }
  if (key === "ttc_s") {
    c.fillStyle = "#ff817719";
    c.fillRect(left, y(Math.min(hi, 1.5)), right - left, bottom - y(Math.min(hi, 1.5)));
  }
  const ordered = [...report.episodes].sort(
    (a, b) => Number(a.driver === state.driver) - Number(b.driver === state.driver),
  );
  for (const ep of ordered) {
    const color = palette[ep.driver],
      active = ep.driver === state.driver;
    let segment = [];
    const flush = () => {
      if (segment.length > 1) {
        if (active && key === "speed_mps") {
          const fill = c.createLinearGradient(0, top, 0, bottom);
          fill.addColorStop(0, color + "26");
          fill.addColorStop(1, color + "00");
          c.beginPath();
          c.moveTo(segment[0][0], bottom);
          for (const pt of segment) c.lineTo(...pt);
          c.lineTo(segment.at(-1)[0], bottom);
          c.closePath();
          c.fillStyle = fill;
          c.fill();
        }
        line(c, segment, color + (active ? "ff" : "bb"), active ? 2.45 : 1.55);
      }
      segment = [];
    };
    for (const s of ep.samples) {
      const v = metricValue(s, key);
      if (v == null) flush();
      else segment.push([x(s.time_ms), y(v)]);
    }
    flush();
  }
  for (const layer of extra) {
    let points = [];
    const flush = () => {
      if (points.length === 1) circle(c, points[0][0], points[0][1], 2, layer.color, "#121c27");
      else if (points.length > 1) line(c, points, layer.color, 1.8, [5, 4]);
      points = [];
    };
    for (const { time, value } of layer.values) {
      if (!Number.isFinite(value)) flush();
      else points.push([x(time), y(value)]);
    }
    flush();
    if (layer.current != null) circle(c, x(state.ms), y(layer.current), 4, layer.color, "#101922");
  }
  const px = x(state.ms);
  line(
    c,
    [
      [px, top],
      [px, bottom],
    ],
    "#c7e2e4bc",
    1,
  );
  for (const ep of ordered) {
    const v = metricValue(sampleAt(ep), key);
    if (v != null)
      circle(c, px, y(v), ep.driver === state.driver ? 4.8 : 3.1, palette[ep.driver], "#101922");
  }
  const badge = clamp(px, left + 26, right - 26);
  rect(c, badge - 26, bottom + 3, 52, 21, 5, "#cbe2ec");
  textAt(c, fmt(state.ms / 1000, 2) + "s", badge, bottom + 14, "#0a1a22", "600 11px " + mono, "center");
}
