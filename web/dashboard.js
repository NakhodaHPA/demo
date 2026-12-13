// Dashboard of the Nakhoda demo. It draws one compact recording, either the bundled
// one (replay) or the one that the local server builds during a live run.
"use strict";

const $ = (selector) => document.querySelector(selector);
const LANES = {
  nakhoda: { color: "--m-nakhoda", marker: "circle", dash: [], hatch: "", note: "CPU target 60%. Adds replicas based on the growth in requests or its forecast, and removes them based on the CPU use of its pods. The count never falls below what CPU use asks for." },
  hpa: { color: "--m-hpa", marker: "square", dash: [7, 4], hatch: "/", note: "CPU target 50%. The Kubernetes default. Adds replicas when CPU use rises and keeps them for 5 minutes." },
  fasthpa: { color: "--m-fasthpa", marker: "triangle", dash: [2, 3], hatch: "\\", note: "CPU target 50%. Works like HPA but keeps extra replicas for 30 s." },
  predictive: { color: "--m-phpa", marker: "down", dash: [9, 3, 2, 3], hatch: ".", note: "CPU target 50%. HPA with a linear forecast of the replica count." },
  "keda-rps": { color: "--m-keda-rps", marker: "plus", dash: [5, 2], hatch: "+", note: "request rate per pod" },
  "keda-lat": { color: "--m-keda-lat", marker: "cross", dash: [1, 2], hatch: "-", note: "tail latency" },
  autopilot: { color: "--m-autopilot", marker: "diamond", dash: [12, 4], hatch: "x", note: "horizontal recommender" },
};
const MARKERS = {
  circle: '<circle cx="8" cy="8" r="6"/>', square: '<rect x="2.5" y="2.5" width="11" height="11"/>',
  triangle: '<path d="M8 1.5l7 12.5H1z"/>', down: '<path d="M8 14.5L1 2h14z"/>',
  plus: '<path d="M6 1h4v5h5v4h-5v5H6v-5H1V6h5z"/>', cross: '<path d="M3 1l5 5 5-5 2 2-5 5 5 5-2 2-5-5-5 5-2-2 5-5-5-5z"/>',
  diamond: '<path d="M8 1l7 7-7 7-7-7z"/>',
};
const MECHANISMS = {
  lookout: "Lookout adds replicas because requests grow",
  spotter: "Lookout adds replicas because a burst starts",
  forecast: "Lookout adds replicas because the forecast expects growth",
  anchor: "Anchor sets the replicas from CPU use",
};

const state = { rec: null, t: 0, playing: false, speed: 30, live: false, config: null, running: false, runId: null, follow: false, mode: "ours", library: null };
let lanes = [];
let frame = 0;
let lastTick = 0;

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const clock = (seconds) => `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
const number = (value, digits = 0) => Number(value).toFixed(digits);

function prepare(rec) {
  state.rec = rec;
  lanes = Object.entries(rec.lanes).map(([key, lane]) => {
    const offered = [0], violations = [0];
    for (let i = 0; i < rec.seconds; i++) {
      offered.push(offered[i] + (lane.offered[i] || 0));
      violations.push(violations[i] + (lane.violations[i] || 0));
    }
    // Pod-seconds up to each replica sample, for a fast integral at any time.
    const area = [0];
    for (let i = 1; i < lane.replicas.length; i++) {
      area.push(area[i - 1] + (lane.replicas[i][0] - lane.replicas[i - 1][0]) * lane.replicas[i - 1][1]);
    }
    return { key, ...lane, cumOffered: offered, cumViolations: violations, area, style: LANES[key] || LANES.nakhoda };
  });
  $("#scrub").max = rec.seconds;
}

function replicaIndex(lane, t) {
  let low = 0, high = lane.replicas.length - 1, found = -1;
  while (low <= high) {
    const mid = (low + high) >> 1;
    if (lane.replicas[mid][0] <= t) { found = mid; low = mid + 1; } else high = mid - 1;
  }
  return found;
}

function totalsAt(lane, t) {
  const second = Math.min(state.rec.seconds, Math.floor(t));
  const index = replicaIndex(lane, t);
  const sample = index < 0 ? null : lane.replicas[index];
  const podSeconds = index < 0 ? 0 : lane.area[index] + (t - sample[0]) * sample[1];
  let tick = null;
  for (const entry of lane.ticks) {
    if (entry.at_ms / 1000 > t) break;
    tick = entry;
  }
  if (tick && t - tick.at_ms / 1000 > 16) tick = null;
  return { offered: lane.cumOffered[second], violations: lane.cumViolations[second], podSeconds, sample, tick };
}

// ---------- layout of the page ----------

function swatch(lane) {
  return `<svg class="sw" viewBox="0 0 30 18" aria-hidden="true"><line x1="0" y1="9" x2="30" y2="9" stroke="var(${lane.style.color})" stroke-width="2.6" stroke-dasharray="${lane.style.dash.join(" ")}"/><g fill="var(${lane.style.color})" transform="translate(9 3) scale(.75)">${MARKERS[lane.style.marker]}</g></svg>`;
}

const SHORT = { hpa: "HPA", fasthpa: "FastHPA", predictive: "PredictiveHPA", nakhoda: "Nakhoda" };
const NAMES = { hpa: "the Kubernetes Horizontal Pod Autoscaler (HPA)", fasthpa: "FastHPA", predictive: "PredictiveHPA", nakhoda: "Nakhoda" };
const CAPTIONS = {
  nakhoda: "Nakhoda requests replicas as soon as the request rate at the ingress grows, about one control period before utilization shows the burst, and releases them soon after the burst.",
  hpa: "HPA adds replicas after CPU utilization has risen and holds them for minutes, so we pay for them after the burst.",
  fasthpa: "FastHPA also waits for utilization, and it releases replicas an order of magnitude faster than HPA.",
  predictive: "PredictiveHPA extends the recommendations of HPA with a linear forecast.",
};
const WORDS_NUM = ["", "One", "Two", "Three", "Four"];

function listing(items) {
  return items.length < 3 ? items.join(" and ") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

// The paper compares cost under a limit on SLO violations.
const LIMIT = 5;

// At the end of a run: the autoscalers under the limit, cheapest first, if Nakhoda is the
// cheapest of at least two. Otherwise null.
function cheapestUnderLimit() {
  if (!state.rec.done) return null;
  const under = lanes.filter((lane) => !lane.pending && lane.totals.violation_rate <= LIMIT)
    .sort((a, b) => a.totals.pod_seconds - b.totals.pod_seconds);
  return under.length > 1 && under[0].key === "nakhoda" ? under : null;
}

function texts() {
  const rec = state.rec, keys = lanes.map((lane) => lane.key);
  $("#lane-names").textContent = (WORDS_NUM[keys.length] || String(keys.length)).toLowerCase();
  const by = Object.fromEntries(lanes.map((lane) => [lane.key, lane.totals]));
  let headline = `${keys.length === 2 ? "Two" : WORDS_NUM[keys.length] || keys.length} autoscalers serve the same thumbnail requests`;
  let timeline = "Replicas and late requests over time";
  const under = cheapestUnderLimit();
  if (under) {
    const saved = Math.round(100 * (1 - under[0].totals.pod_seconds / under[1].totals.pod_seconds));
    headline = under.length === lanes.length
      ? `${lanes.length === 2 ? "Both autoscalers stay" : "All autoscalers stay"} under ${LIMIT}% SLO violations, and Nakhoda uses ${saved}% fewer resources than ${SHORT[under[1].key] || under[1].name}`
      : `Nakhoda is the cheapest autoscaler that stays under ${LIMIT}% SLO violations`;
    if (by.hpa && by.nakhoda.pod_seconds < by.hpa.pod_seconds) timeline = "After a burst, HPA holds its replicas for minutes and Nakhoda releases them";
  } else if (rec.done && by.nakhoda && by.hpa && by.hpa.violations && by.hpa.pod_seconds) {
    const fewer = Math.round(100 * (1 - by.nakhoda.violations / by.hpa.violations));
    const cheaper = Math.round(100 * (1 - by.nakhoda.pod_seconds / by.hpa.pod_seconds));
    if (fewer > 0 && cheaper > 0) headline = `Nakhoda had ${fewer}% fewer SLO violations than HPA at ${cheaper}% lower cost`;
    else headline = `Nakhoda had ${Math.abs(fewer)}% ${fewer >= 0 ? "fewer" : "more"} SLO violations and ${Math.abs(cheaper)}% ${cheaper >= 0 ? "lower" : "higher"} cost than HPA`;
    if (cheaper > 0) timeline = "After a burst, HPA holds its replicas for minutes and Nakhoda releases them";
  }
  if ($("#headline")) $("#headline").textContent = headline;
  $("#timeline-title").textContent = timeline;
}

function buildStatic() {
  const rec = state.rec, meta = rec.metadata, work = meta.workload;
  const wave = rec.pulses.filter((pulse) => pulse.kind !== "manual").length;
  const facts = [
    ["Request trace", work.label || "Synthetic", `${wave} ${wave === 1 ? "burst" : "bursts"} of ${rec.pulses[0] ? rec.pulses[0].seconds : 0} s, 15 minutes`],
    ["SLO", `${meta.slo_ms} ms`, "Service level objective: the latency a request should stay under"],
    ["Replicas", `${meta.min_replicas ?? meta.initial_replicas} to ${meta.max_replicas}`, `New pods become Ready after ${meta.startup_delay_s ?? 0} s, as on a cluster`],
  ];
  $("#facts").innerHTML = facts.map(([term, value, hint]) => `<div title="${hint}"><dt>${term}</dt><dd>${value}</dd></div>`).join("");

  buildGalleries();
  flow.particles = []; flow.last = null;
  texts();
  $("#legend-mech").hidden = !lanes.some((lane) => lane.key === "nakhoda" && lane.ticks.length);
  buildSummary();
}

function buildSummary() {
  const rec = state.rec, meta = rec.metadata;
  const misses = lanes.reduce((sum, lane) => sum + lane.totals.deadline_misses, 0);
  $("#provenance").textContent = rec.done && misses ? `The load generator sent ${misses} requests more than ${meta.generator_deadline_tolerance_ms} ms late, so this machine was too busy for a fair comparison.` : "";
}

// ---------- drawing ----------

function setup(canvas, height) {
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    canvas.style.height = `${height}px`;
  }
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  return [context, width];
}

// The measured run, after a narrow strip for the warm-up when the run had one.
function geometry(width) {
  const axis = width < 560 ? 38 : 44, right = width < 560 ? 8 : 14;
  const warmup = (state.rec.metadata.workload || {}).warmup;
  const strip = warmup ? Math.round((width - axis - right) * 0.1) : 0, gap = warmup ? 10 : 0;
  const left = axis + strip + gap;
  return { left, right, plot: width - left - right, strip: warmup ? { x0: axis, x1: axis + strip, seconds: warmup.seconds, rates: warmup.rates } : null,
    x: (t) => left + (t / state.rec.seconds) * (width - left - right) };
}

function timeAxis(context, g, y, colors) {
  const seconds = state.rec.seconds;
  const step = g.plot < 420 ? 300 : seconds > 600 ? 120 : 60;
  context.font = `400 11px ${css("--mono")}`;
  context.fillStyle = colors.faint;
  context.textAlign = "center";
  context.textBaseline = "top";
  for (let t = 0; t <= seconds; t += step) {
    context.textAlign = t === 0 ? "left" : t + step > seconds && t === seconds ? "right" : "center";
    context.fillText(clock(t), g.x(t), y + 5);
  }
}

function palette() {
  return {
    text: css("--text"), muted: css("--muted"), faint: css("--faint"), line: css("--line"), soft: css("--line-soft"),
    sea: css("--sea"), seaDeep: css("--sea-deep"), violation: css("--violation"), surface: css("--surface"),
  };
}

const narrowSea = () => ($("#timeline").clientWidth < 560 ? 54 : 66);
const rowHeight = () => ($("#timeline").clientWidth < 560 ? 84 : 98);

function drawTimeline() {
  const rec = state.rec;
  const narrow = $("#timeline").clientWidth < 560;
  const seaH = narrowSea(), rowH = rowHeight(), gap = 16, axisH = 24, top = 4;
  const height = top + seaH + lanes.length * (rowH + gap) + axisH;
  const [context, width] = setup($("#timeline"), height);
  const g = geometry(width), colors = palette(), t = state.t;
  const axisX = g.strip ? g.strip.x0 : g.left;
  const bottom = height - axisH;

  // Timed bursts as bands over all rows.
  for (const pulse of rec.pulses) {
    const x0 = g.x(pulse.start_s), x1 = g.x(Math.min(rec.seconds, pulse.start_s + pulse.seconds));
    context.fillStyle = colors.violation;
    context.globalAlpha = 0.1;
    context.fillRect(x0, top, x1 - x0, bottom - top);
    context.globalAlpha = 0.4;
    context.fillRect(x0, top, 1, bottom - top);
    context.fillRect(x1 - 1, top, 1, bottom - top);
    context.globalAlpha = 1;
  }

  // Warm-up: the end of the trace, replayed before the run while the autoscalers are off.
  if (g.strip) {
    const s = g.strip, w = s.x1 - s.x0, peakW = Math.max(10, ...lanes.map((lane) => Math.max(...lane.offered)), ...s.rates);
    context.save();
    context.beginPath(); context.rect(s.x0, top, w, bottom - top); context.clip();
    context.fillStyle = colors.soft;
    context.fillRect(s.x0, top, w, bottom - top);
    context.strokeStyle = colors.line; context.lineWidth = 1;
    for (let k = -bottom; k < w; k += 7) { context.beginPath(); context.moveTo(s.x0 + k, bottom); context.lineTo(s.x0 + k + (bottom - top), top); context.stroke(); }
    context.restore();
    context.save(); context.beginPath(); context.rect(s.x0, top, w, bottom - top); context.clip();
    context.fillStyle = colors.faint; context.globalAlpha = 0.55;
    const seaH = narrowSea(), step = w / s.rates.length;
    s.rates.forEach((rate, i) => { const h = (rate / peakW) * (seaH - 20); context.fillRect(s.x0 + i * step, top + seaH - h, Math.max(1, step), h); });
    context.restore();
    context.fillStyle = colors.muted; context.font = `600 11px ${css("--sans")}`; context.textAlign = "center"; context.textBaseline = "top";
    context.fillText("warm-up", (s.x0 + s.x1) / 2, top + narrowSea() + 6);
    context.strokeStyle = colors.text; context.globalAlpha = 0.6; context.setLineDash([3, 3]);
    context.beginPath(); context.moveTo(g.left - 4.5, top); context.lineTo(g.left - 4.5, bottom); context.stroke();
    context.setLineDash([]); context.globalAlpha = 1;
  }

  // The sea: offered requests per second, the same for every method.
  const offered = (lanes.find((lane) => !lane.pending) || lanes[0]).offered;
  const peak = Math.max(10, ...offered);
  const seaY = (value) => top + seaH - (value / peak) * (seaH - 20);
  const area = (until, alpha) => {
    context.beginPath();
    context.moveTo(g.x(0), top + seaH);
    const last = Math.min(rec.seconds, Math.ceil(until));
    for (let i = 0; i < last; i++) { context.lineTo(g.x(i), seaY(offered[i])); context.lineTo(g.x(Math.min(i + 1, until)), seaY(offered[i])); }
    context.lineTo(g.x(Math.min(last, until)), top + seaH);
    context.closePath();
    context.globalAlpha = alpha;
    context.fillStyle = colors.sea;
    context.fill();
    context.globalAlpha = 1;
  };
  area(rec.seconds, 0.45);
  area(t, 1);
  context.font = `500 11px ${css("--mono")}`;
  context.fillStyle = colors.muted;
  context.textAlign = "left";
  context.textBaseline = "top";
  context.fillText("incoming throughput (requests/s)", g.left + 6, top);
  context.textAlign = "right";
  context.textBaseline = "middle";
  context.fillStyle = colors.faint;
  context.fillText(String(peak), axisX - 6, seaY(peak));
  context.fillText("0", axisX - 6, top + seaH);

  // One row per method.
  const cap = rec.metadata.max_replicas;
  lanes.forEach((lane, row) => {
    const y0 = top + seaH + gap + row * (rowH + gap), y1 = y0 + rowH;
    const color = css(lane.style.color);
    const ry = (value) => y1 - (value / cap) * (rowH - 20);
    if (lane.pending) {
      context.globalAlpha = 0.5;
      context.font = `700 14px ${css("--sans")}`; context.fillStyle = color; context.textAlign = "left"; context.textBaseline = "top";
      context.fillText(SHORT[lane.key] || lane.name, g.left + 6, y0 - 2);
      context.font = `400 13px ${css("--sans")}`; context.fillStyle = colors.muted; context.textAlign = "center"; context.textBaseline = "middle";
      context.fillText(state.running ? "Waiting for its turn" : "Not measured yet. Start a run to measure it.", g.left + g.plot / 2, (y0 + y1) / 2);
      context.globalAlpha = 1;
      context.strokeStyle = colors.soft; context.setLineDash([4, 4]);
      context.strokeRect(g.left + .5, y0 + 18.5, g.plot - 1, rowH - 20); context.setLineDash([]);
      return;
    }
    context.strokeStyle = colors.soft;
    context.lineWidth = 1;
    for (const value of [0, cap / 2, cap]) {
      context.beginPath(); context.moveTo(g.left, Math.round(ry(value)) + .5); context.lineTo(g.left + g.plot, Math.round(ry(value)) + .5); context.stroke();
      context.fillStyle = colors.faint; context.textAlign = "right"; context.textBaseline = "middle";
      context.font = `400 11px ${css("--mono")}`;
      context.fillText(String(value), axisX - 6, ry(value));
    }
    // Share of the requests of each second that miss the SLO, as bars.
    const until = Math.min(rec.seconds, Math.floor(t));
    const barW = Math.max(1, g.plot / rec.seconds);
    context.fillStyle = colors.violation;
    for (let i = 0; i < until; i++) {
      if (!lane.violations[i]) continue;
      const share = lane.violations[i] / Math.max(1, lane.offered[i]);
      const h = Math.max(2, share * (rowH - 20) * 0.5);
      context.globalAlpha = 0.7;
      context.fillRect(g.x(i), y1 - h, barW + .3, h);
    }
    context.globalAlpha = 1;
    // Replica step lines up to the playhead. Ready is dashed, allocated is solid.
    for (const [column, dash, widthPx, alpha] of [[2, [5, 3], 2, 0.9], [1, [], 3.2, 1]]) {
      context.beginPath();
      let started = false;
      let value = null;
      for (const sample of lane.replicas) {
        if (sample[0] > t) break;
        if (!started) { context.moveTo(g.x(sample[0]), ry(sample[column])); started = true; }
        else { context.lineTo(g.x(sample[0]), ry(value)); context.lineTo(g.x(sample[0]), ry(sample[column])); }
        value = sample[column];
      }
      if (started) context.lineTo(g.x(Math.min(t, rec.seconds)), ry(value));
      context.lineJoin = "round";
      if (column === 1) { context.lineWidth = widthPx + 3; context.strokeStyle = colors.surface; context.globalAlpha = 0.85; context.stroke(); }
      context.setLineDash(dash); context.lineWidth = widthPx; context.strokeStyle = color; context.globalAlpha = alpha;
      context.stroke();
      context.setLineDash([]); context.globalAlpha = 1;
    }
    // Control periods in which Nakhoda raised its target above the Anchor.
    if (lane.key === "nakhoda") {
      context.fillStyle = color;
      for (const tick of lane.ticks) {
        const at = tick.at_ms / 1000;
        if (at > t) break;
        if (!["lookout", "spotter", "forecast"].includes(tick.mechanism)) continue;
        const x = g.x(at);
        context.beginPath(); context.moveTo(x - 4.5, y0 + 17); context.lineTo(x + 4.5, y0 + 17); context.lineTo(x, y0 + 25); context.closePath(); context.fill();
      }
    }
    context.font = `700 14px ${css("--sans")}`;
    context.fillStyle = color; context.textAlign = "left"; context.textBaseline = "top";
    context.fillText(`${SHORT[lane.key] || lane.name}${lane.status === "done" && state.running ? " (done)" : ""}`, g.left + 6, y0 - 2);
    if (row === 0) {
      context.font = `400 11px ${css("--mono")}`; context.fillStyle = colors.faint; context.textAlign = "right";
      context.fillText("replicas", g.left + g.plot - 4, y0);
    }
  });

  timeAxis(context, g, bottom, colors);
  // Playhead.
  context.fillStyle = colors.text;
  context.globalAlpha = 0.75;
  context.fillRect(Math.round(g.x(Math.min(t, rec.seconds))), top, 1, bottom - top);
  context.globalAlpha = 1;
}


function hatchFill(context, kind, color, surface) {
  if (!kind) return color;
  const tile = document.createElement("canvas");
  tile.width = tile.height = 8;
  const pen = tile.getContext("2d");
  pen.fillStyle = color; pen.fillRect(0, 0, 8, 8);
  pen.strokeStyle = surface; pen.lineWidth = 1.6; pen.globalAlpha = 0.75;
  pen.beginPath();
  if (kind === "/") { pen.moveTo(-2, 10); pen.lineTo(10, -2); pen.moveTo(-6, 6); pen.lineTo(6, -6); pen.moveTo(2, 14); pen.lineTo(14, 2); }
  else if (kind === "\\") { pen.moveTo(-2, -2); pen.lineTo(10, 10); pen.moveTo(-6, 2); pen.lineTo(6, 14); pen.moveTo(2, -6); pen.lineTo(14, 6); }
  else { pen.moveTo(0, 4); pen.lineTo(8, 4); if (kind !== "-") { pen.moveTo(4, 0); pen.lineTo(4, 8); } }
  pen.stroke();
  return context.createPattern(tile, "repeat");
}

// Requests of the whole run. A live run is not over yet, so we extrapolate it.
function requestsOfRun(lane) {
  const known = lane.status === "done" || !state.running ? state.rec.seconds : Math.max(1, Math.min(state.rec.seconds, limit()));
  return Math.max(1, lane.cumOffered[lane.cumOffered.length - 1] * (state.rec.seconds / known));
}

function shape(context, marker, x, y, r) {
  context.beginPath();
  if (marker === "square") context.rect(x - r * .85, y - r * .85, r * 1.7, r * 1.7);
  else if (marker === "triangle") { context.moveTo(x, y - r * 1.1); context.lineTo(x + r, y + r * .75); context.lineTo(x - r, y + r * .75); context.closePath(); }
  else if (marker === "down") { context.moveTo(x, y + r * 1.1); context.lineTo(x + r, y - r * .75); context.lineTo(x - r, y - r * .75); context.closePath(); }
  else if (marker === "diamond") { context.moveTo(x, y - r * 1.2); context.lineTo(x + r * 1.2, y); context.lineTo(x, y + r * 1.2); context.lineTo(x - r * 1.2, y); context.closePath(); }
  else context.arc(x, y, r, 0, Math.PI * 2);
}

function arrow(context, x0, y0, x1, y1, color, width = 1.6) {
  const angle = Math.atan2(y1 - y0, x1 - x0), head = 7;
  context.strokeStyle = color; context.fillStyle = color; context.lineWidth = width;
  context.beginPath(); context.moveTo(x0, y0); context.lineTo(x1 - Math.cos(angle) * head * .6, y1 - Math.sin(angle) * head * .6); context.stroke();
  context.beginPath(); context.moveTo(x1, y1);
  context.lineTo(x1 - head * Math.cos(angle - .45), y1 - head * Math.sin(angle - .45));
  context.lineTo(x1 - head * Math.cos(angle + .45), y1 - head * Math.sin(angle + .45));
  context.closePath(); context.fill();
}

// Cost and reliability frontier as in the paper. x is the cost relative to the costliest
// autoscaler at that time, and y the share of requests that missed the SLO. Both axes are
// reversed, so better points lie up and to the right.
function drawFrontier() {
  const canvas = $("#frontier");
  if (!canvas) return;
  // Match the height of the timeline panel when the two stand side by side.
  const panel = canvas.closest(".panel"), charts = $(".flow-panel");
  const besides = panel && charts && panel.getBoundingClientRect().left > charts.getBoundingClientRect().right;
  const height = besides ? Math.max(260, Math.round(charts.offsetHeight - (panel.offsetHeight - canvas.offsetHeight))) : 300;
  const [context, width] = setup(canvas, height);
  const colors = palette(), t = state.t;
  const left = 40, right = 12, top = 14, bottom = height - 40;
  const point = (s) => {
    const now = lanes.map((lane) => totalsAt(lane, s));
    const most = Math.max(1e-9, ...now.filter((entry, index) => !lanes[index].pending).map((entry) => entry.podSeconds));
    // Violations so far as a share of all requests of the run: the 5% limit is a budget
    // for the whole run, and a point only moves toward more violations.
    return now.map((entry, index) => [100 * entry.podSeconds / most, (100 * entry.violations) / requestsOfRun(lanes[index])]);
  };
  const current = point(t), final = point(limit());
  // Fixed ranges, so the points of different runs compare at a glance. Points outside
  // the ranges sit on the edge.
  const yMax = 15, xMin = 40;
  const X = (cost) => left + ((100 - Math.max(xMin, cost)) / (100 - xMin)) * (width - left - right);
  const Y = (viol) => top + (Math.min(yMax, viol) / yMax) * (bottom - top);
  // Grid and ticks.
  context.font = `400 11px ${css("--mono")}`;
  for (let cost = 100; cost >= xMin; cost -= 10) {
    context.strokeStyle = colors.soft; context.lineWidth = 1;
    context.beginPath(); context.moveTo(Math.round(X(cost)) + .5, top); context.lineTo(Math.round(X(cost)) + .5, bottom); context.stroke();
    context.fillStyle = colors.faint; context.textAlign = cost === 100 ? "left" : cost === xMin ? "right" : "center"; context.textBaseline = "top";
    context.fillText(String(cost), X(cost), bottom + 4);
  }
  for (let viol = 0; viol <= yMax; viol += 5) {
    context.strokeStyle = colors.soft; context.lineWidth = 1;
    context.beginPath(); context.moveTo(left, Math.round(Y(viol)) + .5); context.lineTo(width - right, Math.round(Y(viol)) + .5); context.stroke();
    context.fillStyle = colors.faint; context.textAlign = "right"; context.textBaseline = "middle";
    context.fillText(String(viol), left - 6, Y(viol) + (viol === 0 ? 5 : 0));
  }
  // The 5% limit.
  context.strokeStyle = colors.violation; context.lineWidth = 1.4; context.setLineDash([5, 4]);
  context.beginPath(); context.moveTo(left, Y(LIMIT)); context.lineTo(width - right, Y(LIMIT)); context.stroke(); context.setLineDash([]);
  context.fillStyle = colors.violation; context.textAlign = "right"; context.textBaseline = "top";
  context.fillText(`${LIMIT}% limit`, width - right - 4, Y(LIMIT) + 3);
  // Axes with arrows toward better values.
  arrow(context, left, bottom, width - right, bottom, colors.muted, 1.4);
  arrow(context, left, bottom, left, top - 6, colors.muted, 1.4);
  context.font = `400 11.5px ${css("--sans")}`; context.fillStyle = colors.muted;
  context.textAlign = "center"; context.textBaseline = "top";
  context.fillText("cost, % of the costliest", (left + width - right) / 2, bottom + 20);
  context.save(); context.translate(11, (top + bottom) / 2); context.rotate(-Math.PI / 2);
  context.textBaseline = "middle"; context.fillText("SLO violations, %", 0, 0); context.restore();
  // Paths so far, final points and current points.
  const samples = [];
  for (let s = 15; s < t; s += 15) samples.push(point(s));
  samples.push(current);
  lanes.forEach((lane, index) => {
    if (lane.pending) return;
    const color = css(lane.style.color);
    context.strokeStyle = color; context.globalAlpha = 0.45; context.lineWidth = 1.6; context.setLineDash(lane.style.dash);
    context.beginPath();
    samples.forEach((p, k) => { const [x, y] = [X(p[index][0]), Y(Math.min(yMax, p[index][1]))]; if (k) context.lineTo(x, y); else context.moveTo(x, y); });
    context.stroke(); context.setLineDash([]); context.globalAlpha = 1;
    if (limit() > t) {
      shape(context, lane.style.marker, X(final[index][0]), Y(Math.min(yMax, final[index][1])), 6);
      context.strokeStyle = color; context.lineWidth = 1.5; context.globalAlpha = 0.6; context.stroke(); context.globalAlpha = 1;
    }
  });
  const labels = [], right_pad = right;
  lanes.forEach((lane, index) => {
    if (lane.pending) return;
    const color = css(lane.style.color), [cost, viol] = current[index];
    const x = X(cost), y = Y(Math.min(yMax, viol));
    shape(context, lane.style.marker, x, y, 7);
    context.fillStyle = color; context.fill();
    context.strokeStyle = colors.surface; context.lineWidth = 2; context.stroke();
    labels.push({ text: SHORT[lane.key] || lane.name, color, x, y });
  });
  betterArrows(context, colors, width - right, top, left, bottom, labels, samples.map((p) => p.map(([c, v]) => [X(c), Y(v)])).flat(), final.map(([c, v]) => [X(c), Y(v)]));
  // Labels below their points, moved down until they do not overlap, with a leader line.
  context.font = `700 12px ${css("--sans")}`;
  context.textBaseline = "top";
  const placed = [];
  for (const label of labels.sort((a, b) => a.y - b.y || a.x - b.x)) {
    const w = context.measureText(label.text).width + 6, h = 15;
    const right = label.x + 10 + w > width - right_pad;
    let lx = right ? label.x - 10 - w : label.x + 10, ly = label.y + 8;
    while (placed.some((box) => lx < box.x + box.w && box.x < lx + w && ly < box.y + h && box.y < ly + h)) ly += h;
    placed.push({ x: lx, y: ly, w });
    if (ly > label.y + 10) {
      context.strokeStyle = label.color; context.globalAlpha = 0.5; context.lineWidth = 1;
      context.beginPath(); context.moveTo(label.x, label.y + 7); context.lineTo(right ? lx + w : lx, ly + 7); context.stroke();
      context.globalAlpha = 1;
    }
    context.fillStyle = label.color; context.textAlign = "left";
    context.fillText(label.text, lx + 3, ly);
  }
}

// Two arrows from one tail, one per axis, toward better values. They go to the first
// free spot from the lower left, so they never cover a point, a path or a label.
function betterArrows(context, colors, xRight, yTop, xLeft, yBottom, labels, path, finals) {
  context.font = `600 11.5px ${css("--sans")}`;
  const len = 34, right = context.measureText("cheaper").width, up = context.measureText("fewer violations").width;
  const box = (tx, ty) => ({ x0: tx - 4, x1: tx + Math.max(len + 6 + right, up + 4), y0: ty - len - 18, y1: ty + 4 });
  const busy = [...labels.map((l) => [l.x, l.y, 18]), ...labels.map((l) => [l.x + 30, l.y + 16, 22]), ...path.map(([x, y]) => [x, y, 8]), ...finals.map(([x, y]) => [x, y, 10])];
  const free = (b) => b.x1 <= xRight && b.y0 >= yTop && !busy.some(([x, y, r]) => x + r > b.x0 && x - r < b.x1 && y + r > b.y0 && y - r < b.y1);
  let spot = null;
  for (let ty = yBottom - 10; ty > yTop + len + 18 && !spot; ty -= 12) {
    for (let tx = xLeft + 12; tx < xRight - 40 && !spot; tx += 12) if (free(box(tx, ty))) spot = [tx, ty];
  }
  if (!spot) return;
  const [tx, ty] = spot;
  arrow(context, tx, ty, tx + len, ty, colors.text, 1.8);
  arrow(context, tx, ty, tx, ty - len, colors.text, 1.8);
  context.fillStyle = colors.text; context.textBaseline = "middle"; context.textAlign = "left";
  context.fillText("cheaper", tx + len + 5, ty);
  context.textBaseline = "bottom";
  context.fillText("fewer violations", tx - 2, ty - len - 4);
}

const TILES = 12;

const TAGS = { running: "running", done: "done", ours: "our run", waiting: "waiting for its turn" };
const laneState = (lane) => (lane.pending ? "waiting" : lane.status || "");
const tagHtml = (lane) => (laneState(lane) ? `<span class="tag ${laneState(lane)}">${TAGS[laneState(lane)]}</span>` : "");
function buildGalleries() {
  $("#galleries").innerHTML = lanes.map((lane) => `
    <div class="gallery" data-lane="${lane.key}" data-state="${laneState(lane)}" style="--c: var(${lane.style.color})">
      <div class="gallery-name" title="${lane.style.note}">${swatch(lane)}<b>${SHORT[lane.key] || lane.name}</b>${tagHtml(lane)}</div>
      <div class="tiles">${'<span class="tile"><img alt=""></span>'.repeat(TILES)}</div>
    </div>`).join("");
}

function updateGalleries() {
  const t = state.t;
  for (const lane of lanes) {
    const box = document.querySelector(`.gallery[data-lane="${lane.key}"] .tiles`);
    if (!box || !lane.gallery) continue;
    const entries = lane.gallery;
    let end = 0;
    while (end < entries.length && entries[end][0] <= t) end++;
    const shown = entries.slice(Math.max(0, end - TILES), end);
    const tiles = box.children;
    for (let i = 0; i < TILES; i++) {
      const tile = tiles[i], entry = shown[i - (TILES - shown.length)];
      let kind = "empty", src = "", title = "";
      if (entry) {
        const [at, latency, outcome, photo] = entry;
        const finished = at + (latency == null ? 5000 : latency) / 1000;
        if (t < finished) { kind = "wait"; title = `waiting for ${((t - at) * 1000).toFixed(0)} ms`; }
        else if (outcome === 2) { kind = "fail"; title = latency == null ? "failed" : `failed after ${latency} ms`; }
        else { kind = outcome === 1 ? "slow" : "ok"; src = `thumbs/${photo}.jpg`; title = `${latency} ms`; }
      }
      if (tile.dataset.kind !== kind) tile.dataset.kind = kind;
      const img = tile.firstChild;
      if (src && img.getAttribute("src") !== src) img.setAttribute("src", src);
      if (!src && img.hasAttribute("src")) img.removeAttribute("src");
      if (tile.title !== title) tile.title = title;
    }
  }
}

function updateSide() {
  const now = lanes.map((lane) => totalsAt(lane, state.t));
  drawFrontier();
}

function render() {
  if (!state.rec) return;
  drawTimeline();
  drawFlow();
  updateSide();
  updateGalleries();
  $("#scrub").value = state.t;
  const seconds = state.rec.seconds, edge = state.running ? limit() : seconds;
  $("#scrub").style.setProperty("--played", `${(100 * state.t) / seconds}%`);
  $("#scrub").style.setProperty("--measured", `${(100 * edge) / seconds}%`);
  $("#clock").textContent = `${clock(state.t)} / ${clock(seconds)}`;
  $("#edge").hidden = !state.running;
  $("#edge").textContent = `measured up to ${clock(edge)}`;
  $("#golive").hidden = !state.running || state.follow;
  const behind = !state.running || (!state.follow && state.t < edge - 1);
  for (const button of document.querySelectorAll("#speeds button")) {
    button.disabled = !behind;
    button.title = behind ? button.dataset.hint : "The run measures in real time. Move back on the slider to replay faster.";
  }
  $("#play").classList.toggle("playing", state.playing);
  $("#play").setAttribute("aria-label", state.playing ? "Pause" : "Play");
  $("#play-label").textContent = state.playing ? "Pause" : "Play";
}


// ---------- flow of all requests ----------
// Photos fly from the top of a column to a pile (served in time) or into a bucket (late or
// failed). One photo stands for a fixed number of requests, so the number of photos per
// second follows the request rate times the playback speed.

const flow = { particles: [], last: null, acc: {}, frame: 0, images: [], perPhoto: 1, clock: 0 };
const FLIGHT_S = 0.9;

function flowImages() {
  if (flow.images.length || !lanes.length) return;
  const ids = [...new Set(lanes.flatMap((lane) => (lane.gallery || []).map((entry) => entry[3])))].slice(0, 48);
  flow.images = ids.map((id) => { const img = new Image(); img.src = `thumbs/${id}.jpg`; return img; });
}

function cumulative(array, t) {
  const second = Math.max(0, Math.min(state.rec.seconds - 1, Math.floor(t)));
  const fraction = Math.max(0, Math.min(1, t - second));
  return array[second] + fraction * ((array[second + 1] ?? array[second]) - array[second]);
}

function flowColumns(width) {
  const columnW = width / lanes.length;
  return lanes.map((lane, index) => {
    const x = index * columnW;
    return { lane, x, w: columnW, source: [x + columnW / 2, 64], pile: x + columnW * 0.3, bucket: x + columnW * 0.7 };
  });
}

function spawnFlow(width, height) {
  const t = state.t;
  const jump = flow.last === null || t < flow.last || t - flow.last > 4 * Math.max(1, state.speed / 30);
  if (jump) { flow.particles = []; flow.acc = {}; flow.last = t; return; }
  const columns = flowColumns(width);
  for (const column of columns) {
    const lane = column.lane;
    if (lane.pending) continue;
    const offered = cumulative(lane.cumOffered, t) - cumulative(lane.cumOffered, flow.last);
    const bad = cumulative(lane.cumViolations, t) - cumulative(lane.cumViolations, flow.last);
    const acc = flow.acc[lane.key] || (flow.acc[lane.key] = { ok: 0, bad: 0 });
    acc.ok += Math.max(0, offered - bad);
    acc.bad += Math.max(0, bad);
    const mine = flow.particles.filter((particle) => particle.lane === lane.key).length;
    for (const kind of ["bad", "ok"]) {
      // A crossed photo stands for a tenth as many requests, so a few late ones show too.
      const unit = kind === "bad" ? Math.max(1, flow.perPhoto / 10) : flow.perPhoto;
      while (acc[kind] >= unit) {
        acc[kind] -= unit;
        if (mine > 90 && kind === "ok") continue;
        const target = kind === "ok" ? [column.pile, height - 70] : [column.bucket, height - 112];
        flow.particles.push({
          lane: lane.key, kind, born: flow.clock, from: column.source, to: target,
          bend: (Math.random() - 0.5) * column.w * 0.18, image: flow.images[Math.floor(Math.random() * flow.images.length)],
        });
      }
    }
  }
  flow.last = t;
}

function drawFlow() {
  const canvas = $("#flow");
  if (!canvas || !state.rec) return;
  flowImages();
  // One photo stands for 5 requests at 1x, so the count scales with the speed.
  flow.perPhoto = 5 * (state.follow ? 1 : state.speed);
  const height = 296;
  const [context, width] = setup(canvas, height);
  const colors = palette();
  if (state.playing || state.follow) spawnFlow(width, height); else flow.last = state.t;
  const t = state.t, columns = flowColumns(width);
  const bottom = height - 40;
  // One request schedule feeds all copies.
  context.font = `600 12px ${css("--sans")}`;
  const label = "same request schedule for all autoscalers", boxW = context.measureText(label).width + 24;
  context.strokeStyle = colors.faint; context.lineWidth = 1.2;
  context.strokeRect(width / 2 - boxW / 2 + .5, 2.5, boxW, 21);
  context.fillStyle = colors.text; context.textAlign = "center"; context.textBaseline = "middle";
  context.fillText(label, width / 2, 13);
  for (const column of columns) {
    const lane = column.lane, color = css(lane.style.color);
    if (column.x > 0) { context.fillStyle = colors.line; context.fillRect(Math.round(column.x) + .5, 36, 1, height - 42); }
    if (lane.pending) {
      context.globalAlpha = 0.5; context.font = `700 13px ${css("--sans")}`; context.fillStyle = color; context.textAlign = "left"; context.textBaseline = "top";
      context.fillText(SHORT[lane.key] || lane.name, column.x + 12, 62);
      context.font = `400 12.5px ${css("--sans")}`; context.fillStyle = colors.muted; context.textAlign = "center"; context.textBaseline = "middle";
      context.fillText(state.running ? "waiting for its turn" : "not measured yet", column.x + column.w / 2, height / 2);
      context.globalAlpha = 1;
      continue;
    }
    const served = cumulative(lane.cumOffered, t) - cumulative(lane.cumViolations, t);
    const bad = cumulative(lane.cumViolations, t);
    const runTotal = requestsOfRun(lane);
    // Source.
    context.font = `700 13px ${css("--sans")}`; context.fillStyle = color; context.textAlign = "left"; context.textBaseline = "top";
    context.fillText(SHORT[lane.key] || lane.name, column.x + 12, 62);
    // Each copy has its own load generator, fed by the same request schedule.
    const [sx, sy] = column.source;
    context.strokeStyle = colors.faint; context.lineWidth = 1.2;
    context.beginPath(); context.moveTo(width / 2, 24); context.lineTo(width / 2, 31); context.lineTo(sx, 31); context.lineTo(sx, 38); context.stroke();
    context.font = `400 10.5px ${css("--sans")}`;
    const lgW = Math.min(column.w - 12, context.measureText("load generator").width + 14);
    context.strokeRect(Math.round(sx - lgW / 2) + .5, 38.5, lgW, 17);
    context.fillStyle = colors.muted; context.textAlign = "center"; context.textBaseline = "middle";
    context.fillText("load generator", sx, 47);
    // Pile of served thumbnails: up to 30 cards for the whole run.
    const cards = Math.round(30 * served / Math.max(1, runTotal));
    const cardW = Math.min(64, column.w * 0.34), cardH = 40;
    for (let i = 0; i < cards; i++) {
      const y = bottom - cardH - i * 3;
      context.fillStyle = i % 2 ? colors.surface : css("--bg-deep");
      context.strokeStyle = color; context.lineWidth = 1.5;
      context.fillRect(column.pile - cardW / 2 + (i % 3) - 1, y, cardW, cardH);
      context.strokeRect(column.pile - cardW / 2 + (i % 3) - 1, y, cardW, cardH);
    }
    const topImage = flow.images[cards % Math.max(1, flow.images.length)];
    if (cards && topImage && topImage.complete && topImage.naturalWidth) {
      const y = bottom - cardH - (cards - 1) * 3;
      context.drawImage(topImage, column.pile - cardW / 2 + 2, y + 2, cardW - 4, cardH - 4);
    }
    // Trash can for late and failed requests. Full means 5% of the requests of the run.
    const bw = Math.min(62, column.w * 0.28), bh = 70, bx = column.bucket - bw / 2, by = bottom - bh;
    const inset = 7, level = bad / Math.max(1, (LIMIT / 100) * runTotal);
    const body = new Path2D();
    body.moveTo(bx, by); body.lineTo(bx + bw, by); body.lineTo(bx + bw - inset, bottom); body.lineTo(bx + inset, bottom); body.closePath();
    context.save(); context.clip(body);
    context.fillStyle = colors.violation; context.globalAlpha = 0.8;
    const fill = Math.min(1, level) * bh;
    context.fillRect(bx, bottom - fill, bw, fill);
    context.restore();
    context.strokeStyle = colors.text; context.lineWidth = 2; context.lineJoin = "round";
    context.stroke(body);
    // Ribs of the can.
    context.lineWidth = 1.2; context.globalAlpha = 0.55;
    for (const share of [0.3, 0.5, 0.7]) {
      const top = bx + bw * share, low = bx + inset + (bw - 2 * inset) * share;
      context.beginPath(); context.moveTo(top, by + 8); context.lineTo(low, bottom - 6); context.stroke();
    }
    context.globalAlpha = 1;
    // Lid, lifted a little, with its handle.
    context.lineWidth = 2;
    context.beginPath(); context.moveTo(bx - 5, by - 7); context.lineTo(bx + bw + 5, by - 3); context.stroke();
    const hx = bx + bw / 2;
    context.beginPath(); context.moveTo(hx - 8, by - 5); context.lineTo(hx - 7, by - 12); context.lineTo(hx + 7, by - 11); context.lineTo(hx + 8, by - 4); context.stroke();
    if (level > 1) {
      context.fillStyle = colors.surface; context.font = `700 11px ${css("--sans")}`; context.textAlign = "center"; context.textBaseline = "top";
      context.fillText("over 5%", column.bucket, by + 6);
    }
    // Counts.
    context.font = `500 12px ${css("--mono")}`; context.textBaseline = "top"; context.textAlign = "center";
    context.fillStyle = colors.text;
    context.fillText(String(Math.round(served)), column.pile, bottom + 6);
    context.fillStyle = colors.violation;
    context.fillText(String(Math.round(bad)), column.bucket, bottom + 6);
    context.font = `400 11.5px ${css("--sans")}`;
    context.fillStyle = colors.muted; context.fillText("in time", column.pile, bottom + 21);
    context.fillStyle = colors.violation; context.fillText("late or failed", column.bucket, bottom + 21);
  }
  // Photos in flight.
  flow.particles = flow.particles.filter((particle) => flow.clock - particle.born < FLIGHT_S);
  for (const particle of flow.particles) {
    const u = (flow.clock - particle.born) / FLIGHT_S, ease = u * u * (3 - 2 * u);
    const [x0, y0] = particle.from, [x1, y1] = particle.to;
    const x = x0 + (x1 - x0) * ease + particle.bend * Math.sin(Math.PI * ease);
    const y = y0 + (y1 - y0) * ease;
    const size = 16, lane = lanes.find((item) => item.key === particle.lane);
    context.globalAlpha = u > 0.85 ? (1 - u) / 0.15 : 1;
    if (particle.image && particle.image.complete && particle.image.naturalWidth) {
      if (particle.kind === "bad") context.filter = "grayscale(1)";
      context.drawImage(particle.image, x - size / 2, y - size / 2, size, size);
      context.filter = "none";
    }
    context.strokeStyle = particle.kind === "bad" ? colors.violation : css(lane.style.color);
    context.lineWidth = 2;
    context.strokeRect(x - size / 2, y - size / 2, size, size);
    if (particle.kind === "bad") {
      // A cross marks a request that came back too late or failed.
      context.beginPath(); context.moveTo(x - 5, y - 5); context.lineTo(x + 5, y + 5); context.moveTo(x + 5, y - 5); context.lineTo(x - 5, y + 5); context.stroke();
    }
    context.globalAlpha = 1;
  }
  const note = `At ${state.follow ? 1 : state.speed}×, a photo stands for ${flow.perPhoto} requests and a crossed photo for ${Math.max(1, flow.perPhoto / 10)}.`;
  if (canvas.title !== note) canvas.title = note;
  if (flow.particles.length && !state.playing && !state.follow && !flow.frame) flow.frame = requestAnimationFrame(flowTick);
}

// Lets photos in flight land after a pause.
function flowTick(now) {
  flow.frame = 0;
  flow.clock = now / 1000;
  if (!state.playing) drawFlow();
}

// ---------- playback ----------

function limit() {
  if (!state.running) return state.rec.seconds;
  return Math.max(0, (state.rec.data_end_s ?? state.rec.position_s) - 1);
}

// While a run measures and the page follows it, time advances at 1x between two polls.
let followFrame = 0;
// The view refreshes every 2 s and the page polls every 2 s, so 5.5 s of delay keeps the
// shown second inside the data at any time.
const FOLLOW_LAG_S = 5.5;
function followTick(now) {
  followFrame = 0;
  if (!state.follow || !state.running || !state.anchor) return;
  flow.clock = now / 1000;
  // Follow the run a few seconds behind the end of the data, so every request of the
  // seconds shown is already in the view and becomes a photo.
  state.t = Math.max(0, Math.min(state.anchor.end, state.anchor.pos + (now - state.anchor.at) / 1000 - FOLLOW_LAG_S));
  render();
  followFrame = requestAnimationFrame(followTick);
}

function step(now) {
  frame = 0;
  if (!state.playing) return;
  const elapsed = Math.min(0.25, (now - lastTick) / 1000);
  lastTick = now;
  flow.clock = now / 1000;
  state.t = Math.min(limit(), state.t + elapsed * state.speed);
  if (state.t >= state.rec.seconds) { state.playing = false; $("#next").classList.add("ended"); }
  // Caught up with a measuring run: follow it again.
  if (state.running && state.t >= limit() - 0.5) { state.playing = false; follow(); return; }
  render();
  if (state.playing) frame = requestAnimationFrame(step);
}

function play(on) {
  state.playing = on;
  state.follow = false;
  if (on && state.t >= state.rec.seconds) state.t = 0;
  lastTick = performance.now();
  if (on && !frame) frame = requestAnimationFrame(step);
  render();
}

function seek(t) {
  state.follow = false;
  state.t = Math.max(0, Math.min(limit(), t));
  render();
}

function bindControls() {
  $("#play").addEventListener("click", () => play(!state.playing));
  for (const button of document.querySelectorAll("#speeds button")) button.dataset.hint = button.title;
  $("#golive").addEventListener("click", () => follow());
  $("#speeds").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-speed]");
    if (!button) return;
    state.speed = Number(button.dataset.speed);
    for (const other of $("#speeds").children) other.setAttribute("aria-pressed", String(other === button));
  });
  $("#scrub").addEventListener("input", (event) => { state.playing = false; seek(Number(event.target.value)); });
  const canvas = $("#timeline");
  const fromPointer = (event) => {
    const box = canvas.getBoundingClientRect(), g = geometry(box.width);
    seek(((event.clientX - box.left - g.left) / g.plot) * state.rec.seconds);
  };
  canvas.addEventListener("pointerdown", (event) => { state.playing = false; canvas.setPointerCapture(event.pointerId); fromPointer(event); });
  canvas.addEventListener("pointermove", (event) => { if (event.buttons & 1) fromPointer(event); });
  document.addEventListener("keydown", (event) => {
    if (event.target.matches("input, select, button, textarea")) return;
    if (event.key === " ") { event.preventDefault(); play(!state.playing); }
    if (event.key === "ArrowRight") seek(state.t + 5);
    if (event.key === "ArrowLeft") seek(state.t - 5);
  });
  $("#theme").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("nakhoda-theme", next); } catch (e) { /* private window */ }
    speckle();
    render();
  });
  new ResizeObserver(() => render()).observe($(".charts"));
}

// ---------- live mode ----------

// The page on the project site can show the runs of the visitor's own machine. The
// browser connects to the local server directly, so the data stays on the machine.
const LOCAL_SERVER = "http://127.0.0.1:17881/";
const API_VERSION = 1;
let API = "";

async function fetchConfig(base) {
  // The browser may hold the request to this machine until the visitor answers its
  // question about the local network, so we wait long enough for that.
  const response = await fetch(`${base}api/config`, { signal: AbortSignal.timeout(base ? 90000 : 4000) });
  return response.ok ? response.json() : null;
}

async function findServer() {
  try { const found = await fetchConfig(""); if (found) return found; } catch (error) { /* static page */ }
  // Only after the launcher opened this page, or after an earlier connection. Other
  // visitors do not get the browser's question about the local network.
  const asked = new URLSearchParams(location.search).has("local");
  let remembered = false;
  try { remembered = localStorage.getItem("nakhoda-local") === "1"; } catch (error) { /* private window */ }
  if (location.protocol !== "https:" || !(asked || remembered)) return null;
  if (asked) $("#connect").hidden = false;
  try {
    const found = await fetchConfig(LOCAL_SERVER);
    if (found && found.api === API_VERSION) {
      API = LOCAL_SERVER;
      $("#connect").hidden = true;
      try { localStorage.setItem("nakhoda-local", "1"); } catch (error) { /* private window */ }
      return found;
    }
    if (found) blocked("This page is newer than your download. Download the demo again, or open");
  } catch (error) {
    if (asked) blocked("We cannot reach the demo on your machine. If it still runs, your browser keeps this page from reaching it. Open");
  }
  return null;
}

function blocked(text) {
  $("#connect").hidden = false;
  $("#connect-note").innerHTML = `${text} <a href="http://127.0.0.1:17881/">127.0.0.1:17881</a>.`;
  $("#connect-note").classList.add("warning-text");
  $("#connect-alt").hidden = true;
}

async function newerDownload(found) {
  try {
    const site = await fetch("version.json", { cache: "no-store" }).then((response) => response.json());
    if (site.version && found.version && site.version !== found.version) {
      const note = document.createElement("span");
      note.innerHTML = ' A newer version of the demo is available. <a href="nakhoda-demo.zip" download>Download it again</a>.';
      $("#warning").append(note);
      $("#warning").hidden = false;
    }
  } catch (error) { /* no version file */ }
}

async function api(path, body) {
  const response = await fetch(API + path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

function status(text, error = false) {
  $("#status").textContent = text;
  $("#status").classList.toggle("error", error);
}

// A run takes long, so a line about patience keeps the visitor company. It changes every
// two minutes while a run measures.
const PATIENCE = [
  ["The strongest of all warriors are these two, Time and Patience.", "Leo Tolstoy, War and Peace"],
  ["He that can have patience can have what he will.", "Benjamin Franklin, Poor Richard's Almanack"],
  ["Do you have the patience to wait until your mud settles and the water is clear?", "Lao Tzu, Tao Te Ching, translated by Stephen Mitchell"],
  ["Be patient, and you will make halva from unripe grapes.", "Persian proverb"],
  ["Drop by drop, a river forms.", "Persian proverb"],
  ["Haste is the work of the devil.", "Persian proverb"],
  ["Lost Joseph will return to Canaan, do not grieve.", "Hafez, Divan"],
  ["Patience and silence draw mercy.", "Rumi, Masnavi"],
  ["Patience is the key to relief.", "Arabic proverb"],
  ["So patience is most fitting.", "Quran 12:18"],
  ["Indeed, God is with the patient.", "Quran 2:153"],
  ["Patience is bitter, but its fruit is sweet.", "Turkish proverb"],
  ["How poor are they that have not patience! What wound did ever heal but by degrees?", "William Shakespeare, Othello"],
  ["Wisely and slow; they stumble that run fast.", "William Shakespeare, Romeo and Juliet"],
  ["She sat like Patience on a monument, smiling at grief.", "William Shakespeare, Twelfth Night"],
  ["You heavens, give me that patience, patience I need!", "William Shakespeare, King Lear"],
  ["Patience is for poltroons.", "William Shakespeare, Henry VI, Part 3"],
  ["Patience is a high virtue.", "Geoffrey Chaucer, The Franklin's Tale"],
  ["The patient conquer.", "William Langland, Piers Plowman"],
  ["They also serve who only stand and wait.", "John Milton, When I consider how my light is spent"],
  ["Beware the fury of a patient man.", "John Dryden, Absalom and Achitophel"],
  ["Learn to labor and to wait.", "Henry Wadsworth Longfellow, A Psalm of Life"],
  ["All things come round to him who will but wait.", "Henry Wadsworth Longfellow, Tales of a Wayside Inn"],
  ["Everything comes if a man will only wait.", "Benjamin Disraeli, Tancred"],
  ["If you can wait and not be tired by waiting.", "Rudyard Kipling, If"],
  ["Teach us to sit still.", "T. S. Eliot, Ash-Wednesday"],
  ["Adopt the pace of nature: her secret is patience.", "Ralph Waldo Emerson"],
  ["All human wisdom is contained in these two words, wait and hope.", "Alexandre Dumas, The Count of Monte Cristo"],
  ["Time will explain.", "Jane Austen, Persuasion"],
  ["All we have to decide is what to do with the time that is given us.", "J. R. R. Tolkien, The Fellowship of the Ring"],
  ["Begin at the beginning, and go on till you come to the end, then stop.", "Lewis Carroll, Alice's Adventures in Wonderland"],
  ["We're waiting for Godot.", "Samuel Beckett, Waiting for Godot"],
  ["Nothing to be done.", "Samuel Beckett, Waiting for Godot"],
  ["Be patient toward all that is unsolved in your heart and try to love the questions themselves.", "Rainer Maria Rilke, Letters to a Young Poet"],
  ["All human errors are impatience, a premature breaking off of methodical procedure.", "Franz Kafka, Zürau Aphorisms"],
  ["There are two main human sins from which all the others derive: impatience and indolence.", "Franz Kafka, Zürau Aphorisms"],
  ["All of humanity's problems stem from man's inability to sit quietly in a room alone.", "Blaise Pascal, Pensées"],
  ["Patience is the art of hoping.", "Vauvenargues, Reflections and Maxims"],
  ["Patience and time do more than strength or rage.", "Jean de La Fontaine, The Lion and the Rat"],
  ["Patience, and shuffle the cards.", "Miguel de Cervantes, Don Quixote"],
  ["Our patience will achieve more than our force.", "Edmund Burke, Reflections on the Revolution in France"],
  ["Patience: a minor form of despair, disguised as a virtue.", "Ambrose Bierce, The Devil's Dictionary"],
  ["Have patience with all things, but first of all with yourself.", "Francis de Sales"],
  ["Without haste, but without rest.", "Johann Wolfgang von Goethe"],
  ["By perseverance the snail reached the ark.", "Charles Spurgeon, Salt-Cellars"],
  ["Wise to resolve, and patient to perform.", "Homer, Odyssey, translated by Alexander Pope"],
  ["Endure, my heart; a worse thing even than this you once endured.", "Homer, Odyssey"],
  ["Endure, and keep yourselves for better days.", "Virgil, Aeneid"],
  ["Dripping water hollows out stone.", "Ovid, Letters from Pontus"],
  ["Make haste slowly.", "Augustus, as told by Suetonius"],
  ["The greatest remedy for anger is delay.", "Seneca, On Anger"],
  ["Patience is a remedy for every sorrow.", "Publilius Syrus, Sentences"],
  ["Patience is the best remedy for every trouble.", "Plautus, Rudens"],
  ["No great thing is created suddenly, any more than a bunch of grapes or a fig.", "Epictetus, Discourses"],
  ["Wait for the wisest of all counselors, Time.", "Pericles, as told by Plutarch"],
  ["To every thing there is a season.", "Ecclesiastes 3:1"],
  ["The patient in spirit is better than the proud in spirit.", "Ecclesiastes 7:8"],
  ["Better a patient person than a warrior.", "Proverbs 16:32"],
  ["Let patience have her perfect work.", "James 1:4"],
  ["In due season we shall reap, if we faint not.", "Galatians 6:9"],
  ["Patience is the highest austerity.", "Dhammapada 184"],
  ["A journey of a thousand miles begins with a single step.", "Lao Tzu, Tao Te Ching"],
  ["The wish to have things done quickly prevents their being done thoroughly.", "Confucius, Analects"],
  ["Do not be like the man of Song, who pulled at his sprouts to help them grow.", "Mencius"],
  ["Slowly, slowly, O mind, everything happens in its own time. The gardener may pour a hundred pots of water, yet fruit comes only in its season.", "Kabir"],
  ["With time and patience the mulberry leaf becomes a silk gown.", "Chinese proverb"],
  ["Be not afraid of growing slowly; be afraid only of standing still.", "Chinese proverb"],
  ["One moment of patience may ward off great disaster.", "Chinese proverb"],
  ["Even a stone gets warm if you sit on it for three years.", "Japanese proverb"],
  ["Fall seven times, stand up eight.", "Japanese proverb"],
  ["Patience can cook a stone.", "West African proverb"],
  ["Hurry, hurry has no blessing.", "Swahili proverb"],
  ["Who goes slowly goes safely and goes far.", "Italian proverb"],
  ["With patience, heaven is won.", "Spanish proverb"],
  ["Good things take time.", "German proverb"],
  ["Patience and work will grind everything.", "Russian proverb"],
  ["Little by little, the bird builds its nest.", "French proverb"],
  ["Everything comes in time to those who can wait.", "French proverb"],
  ["Rome was not built in a day.", "English proverb"],
  ["Haste makes waste.", "English proverb"],
  ["A watched pot never boils.", "English proverb"],
  ["Slow and steady wins the race.", "Moral of Aesop's The Tortoise and the Hare"],
  ["The bearing of a child takes nine months, no matter how many women are assigned.", "Frederick P. Brooks, The Mythical Man-Month"],
  ["It always takes longer than you expect, even when you take into account Hofstadter's Law.", "Douglas Hofstadter, Gödel, Escher, Bach"],
  ["Premature optimization is the root of all evil.", "Donald Knuth"],
  ["A distributed system is one in which the failure of a computer you didn't even know existed can render your own computer unusable.", "Leslie Lamport"],
  ["The first 90 percent of the code accounts for the first 90 percent of the development time. The remaining 10 percent accounts for the other 90 percent.", "Tom Cargill"],
  ["Nakhoda does not wait for a burst. You, however, may have to wait for Nakhoda.", "This demo"],
  ["A pod in Pending is a pod with hope.", "This demo"],
  ["HPA waits five minutes before it lets go. You can wait a little longer than HPA.", "This demo"],
  ["Every request in this run is real. So is every second of it.", "This demo"],
  ["The bursts arrive on schedule. The results arrive on schedule too, just later.", "This demo"],
  ["Our laptop needed the same patience when we recorded the replay.", "This demo"],
  ["A thumbnail takes milliseconds. A fair comparison takes a little longer.", "This demo"],
  ["Four autoscalers, one trace, one machine. Fairness is slow.", "This demo"],
  ["The cluster is busy so that you don't have to be. Maybe get a tea.", "This demo"],
  ["Warm-up is part of the experiment, not a delay.", "This demo"],
  ["The fastest way to see the result is the Replay button. The honest way is to wait.", "This demo"],
  ["Somewhere in this cluster, a replica is starting just for you.", "This demo"],
];
let patienceTimer = 0;
function patience(on) {
  const line = $("#patience");
  if (!on) { line.hidden = true; clearInterval(patienceTimer); patienceTimer = 0; return; }
  if (patienceTimer) return;
  let index = Math.floor(Math.random() * PATIENCE.length);
  const show = () => { const [quote, by] = PATIENCE[index++ % PATIENCE.length]; line.innerHTML = `${quote} <span>${by}</span>`; };
  show();
  line.hidden = false;
  patienceTimer = setInterval(show, 120000);
}

function setupLive(config) {
  state.live = true;
  state.config = config;
  $("#live").hidden = false;
  $("#lane-select").insertAdjacentHTML("beforeend", Object.entries(config.lanes).map(([key, name]) => `<label title="${(LANES[key] || {}).note || ""}"><input type="checkbox" value="${key}" checked> ${SHORT[key] || name}</label>`).join(""));
  $("#batch-note").textContent = "Estimated time for full results: about 1.5 hours. We run one autoscaler at a time.";
  if (config.warning) { $("#warning").textContent = config.warning; $("#warning").hidden = false; }
  $("#start").addEventListener("click", async () => {
    const selected = [...document.querySelectorAll("#lane-select input:checked")].map((input) => input.value);
    try {
      const result = await api("api/run", { lanes: selected });
      state.runId = result.run_id;
      state.ownRun = true;
      showMode("yours");
      status("Preparing the first turn.");
      poll();
    } catch (error) { status(error.message, true); }
  });
  $("#stop").addEventListener("click", async () => {
    try { await api("api/stop", { run_id: state.runId }); } catch (error) { status(error.message, true); }
  });
  for (const button of document.querySelectorAll("#view button")) button.addEventListener("click", () => showMode(button.dataset.view));
  refreshLibrary().then(() => poll());
}

async function refreshLibrary() {
  try { state.library = (await api("api/library")).recording; } catch (error) { state.library = null; }
  liveButton();
}

// The live view is there once this machine has measured something.
function liveButton() {
  const button = $('#view button[data-view="yours"]'), ready = Boolean(state.library || state.ownRun);
  button.disabled = !ready;
  button.title = ready ? "The autoscalers measured on this machine" : "Press Start to measure on this machine";
}

// Our recording or the results measured on this machine.
function showMode(mode) {
  state.mode = mode;
  for (const button of document.querySelectorAll("#view button")) button.setAttribute("aria-pressed", String(button.dataset.view === mode));
  if (mode === "ours") { state.running = false; state.follow = false; if (state.bundled) { prepare(state.bundled); buildStatic(); render(); } }
  else if (state.lastLive || state.library) { state.playing = false; state.follow = true; show(state.lastLive); }
}

function placeholder(name, seconds) {
  const zeros = Array(seconds).fill(0);
  return { name, pending: true, offered: zeros, violations: zeros, errors: zeros, p95_ms: [], p50_ms: [], replicas: [], ticks: [], gallery: [],
    totals: { offered: 0, resolved: 0, violations: 0, violation_rate: 0, pod_seconds: 0, deadline_misses: 0, oom_kills: 0, peak_allocated: 0 } };
}

// One view of this machine: the running turn, the autoscalers finished in earlier turns
// (they play in step with the running one), and those that still wait for their turn.
function compose(live) {
  const queue = (live && live.queue) || { batches: [], index: 0 };
  const active = live && live.active;
  const base = (live && live.recording) || state.library;
  if (!base) return null;
  const waiting = new Set(active ? queue.batches.slice(queue.index + 1).flat() : []);
  const library = state.library && state.library.metadata.workload.sha256 === base.metadata.workload.sha256 ? state.library.lanes : {};
  const running = (live && live.recording && live.recording.lanes) || {};
  // Autoscalers not measured here yet play our recording of the same trace, if there is one.
  const ours = state.bundled && state.bundled.seconds === base.seconds
    && state.bundled.metadata.workload.sha256 === base.metadata.workload.sha256 ? state.bundled.lanes : {};
  const out = {};
  for (const [key, name] of Object.entries(state.config.lanes)) {
    if (running[key]) out[key] = { ...running[key], status: active ? "running" : null };
    else if (!waiting.has(key) && library[key]) out[key] = { ...library[key], status: "done" };
    else if (ours[key]) out[key] = { ...ours[key], status: "ours" };
    else out[key] = placeholder(SHORT[key] || name, base.seconds);
  }
  return { ...base, lanes: out };
}

function show(live) {
  const rec = compose(live);
  if (!rec) return;
  const active = live && live.active;
  const first = !state.running && active;
  const wasAtEnd = state.follow || first || !state.rec || state.rec.metadata.run_id !== rec.metadata.run_id;
  prepare(rec);
  const done = rec.done;
  if (first || done !== state.shownDone || document.querySelectorAll(".gallery").length !== lanes.length
      || lanes.some((lane) => !document.querySelector(`.gallery[data-lane="${lane.key}"][data-state="${lane.pending ? "waiting" : lane.status || ""}"]`))) buildStatic();
  else buildSummary();
  state.shownDone = done;
  state.running = Boolean(active && live.recording);
  if (state.running) {
    const end = (live.recording.data_end_s ?? live.recording.position_s) - 1;
    state.anchor = { pos: live.recording.position_s, end, at: performance.now() };
    if (wasAtEnd && !state.playing) follow();
  } else { state.follow = false; if (wasAtEnd) state.t = rec.seconds; }
  render();
}

function follow() {
  state.follow = true;
  state.playing = false;
  if (!followFrame) followFrame = requestAnimationFrame(followTick);
}

let pollTimer = 0, lastIndex = -1;
async function poll() {
  clearTimeout(pollTimer);
  let live;
  try { live = await api("api/state"); } catch (error) { status("The local server does not answer. Is the demo still running?", true); return; }
  const active = live.active, queue = live.queue || { batches: [], index: 0 };
  $("#start").disabled = active;
  $("#stop").disabled = !active;
  for (const input of document.querySelectorAll("#lane-select input")) input.disabled = active;
  if (live.run_id) state.runId = live.run_id;
  // A finished turn joins the library.
  if (queue.index !== lastIndex || (!active && state.wasActive)) { lastIndex = queue.index; await refreshLibrary(); }
  state.wasActive = active;
  if (active) state.ownRun = true;
  liveButton();
  state.lastLive = live;
  if (state.mode === "yours") show(live);
  if (!active && !state.ownRun) return;
  if (state.mode !== "yours" && active) {
    status("A run is measuring. Choose Live on this machine to watch it.");
    pollTimer = setTimeout(poll, 2000);
    return;
  }
  const turn = queue.batches.length > 1 ? `Turn ${queue.index + 1} of ${queue.batches.length}: ${listing((queue.batches[queue.index] || []).map((key) => SHORT[key] || key))}. ` : "";
  if (live.error) status(live.error, true);
  else if (live.phase === "preparing" && active) status(`${turn}Resetting the copies to ${state.config.min_replicas} replicas, up to a minute.`);
  else if (live.phase === "warm-up") status(`${turn}Warm-up, ${clock(live.warmup_ms / 1000)} of ${clock(live.warmup_s)}.`);
  else if (live.phase === "measuring") status(live.stopping ? "Stopping." : `${turn}Running.`);
  else if (live.phase === "done") status("All turns finished. Your results replay together.");
  else if (live.phase === "stopped") status("Stopped.");
  patience(active);
  if (active) pollTimer = setTimeout(poll, 2000);
}

// ---------- identity cover ----------
// The copyright holder stays covered until the visitor asks for it, as on the project page.

function speckle() {
  const ink = document.documentElement.dataset.theme === "dark" ? "236,234,246" : "23,20,43";
  const tile = (seed, n) => {
    const canvas = document.createElement("canvas"); canvas.width = canvas.height = 96;
    const context = canvas.getContext("2d"); let s = seed;
    const random = () => (s = (s * 16807) % 2147483647) / 2147483647;
    for (let i = 0; i < n; i++) {
      context.fillStyle = `rgba(${ink},${(0.25 + random() * 0.6).toFixed(2)})`;
      context.beginPath(); context.arc(random() * 96, random() * 96, 0.5 + random() * 0.9, 0, 7); context.fill();
    }
    return `url(${canvas.toDataURL()})`;
  };
  document.documentElement.style.setProperty("--speckle-a", tile(7, 420));
  document.documentElement.style.setProperty("--speckle-b", tile(91, 300));
}

function applyIdentity() {
  const root = document.documentElement, shown = root.dataset.identity === "shown";
  const button = $("#identity");
  const label = shown ? "Deanonymized version. Switch to the anonymized version" : "Anonymized version. Switch to the deanonymized version";
  button.setAttribute("aria-pressed", String(shown)); button.setAttribute("aria-label", label); button.title = label;
  for (const el of document.querySelectorAll(".idc")) {
    el.style.setProperty("--w", el.dataset.w || 20);
    if (!shown) { el.textContent = ""; el.title = "Covered for double-blind review"; continue; }
    const owner = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(OWNER.split("").reverse().join("")), (c) => c.charCodeAt(0))));
    el.removeAttribute("title");
    el.innerHTML = `<a href="${owner.url}" target="_blank" rel="noopener">${owner.name}</a>`;
  }
}

function bindIdentity() {
  speckle();
  applyIdentity();
  const root = document.documentElement, reveal = $("#id-confirm");
  const set = (value) => {
    root.dataset.identity = value;
    try { localStorage.setItem("nakhoda-identity", value); } catch (e) { /* private window */ }
    applyIdentity();
  };
  // Reviewers should stay anonymized, so the eye button asks before it shows the names.
  $("#identity").addEventListener("click", () => {
    if (root.dataset.identity === "shown") return set("covered");
    if (!reveal.showModal) return set("shown");
    reveal.returnValue = "keep";
    reveal.showModal();
  });
  reveal.addEventListener("close", () => { if (reveal.returnValue === "show") set("shown"); });
}

// ---------- start ----------

function buildLinks() {
  const paper = PAPER_URL ? `<a href="${PAPER_URL}">Paper</a>` : "<span>Paper, coming to arXiv soon</span>";
  $("#links").innerHTML = `<a class="docs-link" href="${SITE}demo/docs.html">How the demo works</a><a href="${SITE}">Project page</a>${paper}<a href="${SITE}#teaser">Teaser</a><a href="${SITE}#results">Results</a><a href="${SITE}#code">Code</a><a href="${SITE}#cite">Cite</a>`;
  $("#home").href = SITE;
  $("#download").href = `${SITE}demo/nakhoda-demo.zip`;
  for (const link of document.querySelectorAll(".docs-link")) link.href = `${SITE}demo/docs.html`;
  const cards = [
    [PAPER_URL || null, "Read the paper", PAPER_URL ? "The full design and evaluation" : "Coming to arXiv soon"],
    [SITE, "Project page", "The problem, the design and the results"],
    [`${SITE}#teaser`, "Watch the teaser", "The paper in two minutes"],
    [CODE_URL, "Get the code", "The controller, its capacity model and tests"],
    [null, "Reproduce the paper", "Guide and artifact for a multi-node cluster, coming soon"],
    [`${SITE}#cite`, "Cite the paper", "BibTeX on the project page"],
  ];
  $("#next-links").innerHTML = cards.map(([href, title, text]) => href
    ? `<a class="next-card" href="${href}"><b>${title}</b><span>${text}</span></a>`
    : `<div class="next-card off"><b>${title}</b><span>${text}</span></div>`).join("");
  // Every link of the demo leads to another page, so it opens in a new tab.
  for (const link of document.querySelectorAll("a[href]")) { link.target = "_blank"; link.rel = "noopener"; }
}

async function start() {
  bindControls();
  buildLinks();
  bindIdentity();
  const config = await findServer();
  const bundled = await fetch("recording.json").then((response) => (response.ok ? response.json() : null)).catch(() => null);
  state.bundled = bundled;
  if (bundled) { prepare(bundled); buildStatic(); }
  if (config) setupLive(config);
  else if ($("#connect").hidden) $("#get").hidden = false;
  if (config && API) newerDownload(config);
  if (!state.rec) { status("No recording is available yet. Start a run.", true); return; }
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(render);
  render();
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const wanted = new URLSearchParams(location.search).get("t");
  if (wanted !== null) seek(Number(wanted));
  else if (!state.running && !reduced) play(true);
  else if (!state.running) seek(state.rec.seconds);
}

start();
