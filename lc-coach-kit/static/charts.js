// Progress graphs (readiness % over time, mock rubric scores, pattern bars, daily activity), the contest
// rating chart + Today sparkline, and the Today "Mock due" card.
// Loaded after app.js; wraps its Today/Progress routes and appends to them. Inline SVG, no library.
// Style (2026-12-19, user: "not stick graphs"): smooth monotone curves, soft area fill, hover crosshair.
// Colors: categorical slots 1–4 of the dataviz reference palette (validated light + dark; light
// contrast < 3:1 for slots 2–4, so every chart has a legend + a table view).
"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";
function s(tag, attrs = {}, ...kids) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  kids.flat().forEach((c) => el.append(c instanceof Node ? c : document.createTextNode(String(c))));
  return el;
}

// Smooth path through points sorted by x: monotone cubic (Fritsch–Carlson), so the curve never
// overshoots the data (a smoothed rating must not show a peak that didn't happen). pts: [[x, y], ...].
function monotonePath(pts) {
  const n = pts.length;
  if (n < 2) return "";
  if (n === 2) return `M${pts[0][0]},${pts[0][1]}L${pts[1][0]},${pts[1][1]}`;
  const dx = [], m = [];
  for (let i = 0; i < n - 1; i++) {
    dx.push(pts[i + 1][0] - pts[i][0]);
    m.push(dx[i] ? (pts[i + 1][1] - pts[i][1]) / dx[i] : 0);
  }
  const t = [m[0]];
  for (let i = 1; i < n - 1; i++) t.push(m[i - 1] * m[i] <= 0 ? 0 : (m[i - 1] + m[i]) / 2);
  t.push(m[n - 2]);
  for (let i = 0; i < n - 1; i++) {        // clamp tangents to keep each segment monotone
    if (m[i] === 0) { t[i] = 0; t[i + 1] = 0; continue; }
    const a = t[i] / m[i], b = t[i + 1] / m[i], r = a * a + b * b;
    if (r > 9) { const k = 3 / Math.sqrt(r); t[i] = k * a * m[i]; t[i + 1] = k * b * m[i]; }
  }
  let d = `M${pts[0][0]},${pts[0][1]}`;
  for (let i = 0; i < n - 1; i++) {
    const h3 = dx[i] / 3;
    d += `C${pts[i][0] + h3},${pts[i][1] + t[i] * h3} ${pts[i + 1][0] - h3},${pts[i + 1][1] - t[i + 1] * h3} ${pts[i + 1][0]},${pts[i + 1][1]}`;
  }
  return d;
}

let gradientId = 0;

// series: [{name, color, points: [{x: "YYYY-MM-DD", y: number, label}]}]; one y-axis [yMin, yMax].
// A single series is drawn as a smooth area (soft fill) with its latest value labelled at the end;
// several series are smooth lines without fill (overlapping fills are unreadable).
// target: optional {value, label} drawn as a dashed line. Hover: crosshair + one tooltip listing every series.
// Edge cases: one date → dots only; values outside [yMin, yMax] are drawn as they are (callers size the axis).
function lineChart(series, { yMin, yMax, yTicks, fmt = (v) => v, target = null }) {
  const W = 600, H = 200, L = 40, R = 56, T = 12, B = 24;
  const xs = [...new Set(series.flatMap((se) => se.points.map((p) => p.x)))].sort();
  const t = (d) => new Date(d + "T00:00:00").getTime();
  const x0 = t(xs[0]), x1 = Math.max(t(xs[xs.length - 1]), x0 + 86400000);
  const X = (d) => L + ((t(d) - x0) / (x1 - x0)) * (W - L - R);
  const Y = (v) => T + (1 - (v - yMin) / (yMax - yMin)) * (H - T - B);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img" });
  const single = series.length === 1;
  yTicks.forEach((v) => {
    svg.append(s("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v), class: "grid" }));
    svg.append(s("text", { x: L - 8, y: Y(v) + 4, "text-anchor": "end", class: "tick" }, fmt(v)));
  });
  [xs[0], xs[xs.length - 1]].filter((d, i, a) => a.indexOf(d) === i).forEach((d, i) =>
    svg.append(s("text", { x: X(d), y: H - 6, "text-anchor": i ? "end" : "start", class: "tick" }, d.slice(5))));
  if (target) {
    svg.append(s("line", { x1: L, x2: W - R, y1: Y(target.value), y2: Y(target.value), class: "target" }));
    svg.append(s("text", { x: W - R, y: Y(target.value) - 6, "text-anchor": "end", class: "targetlabel" }, target.label));
  }
  for (const se of series) {
    const pts = se.points.map((p) => [X(p.x), Y(p.y)]);
    const line = monotonePath(pts);
    if (line && single) {
      const id = `lc-grad-${++gradientId}`;
      svg.append(s("defs", {}, s("linearGradient", { id, x1: 0, y1: 0, x2: 0, y2: 1 },
        s("stop", { offset: "0%", "stop-color": se.color, "stop-opacity": 0.28 }),
        s("stop", { offset: "100%", "stop-color": se.color, "stop-opacity": 0 }))));
      const base = H - B;
      svg.append(s("path", { d: `${line}L${pts[pts.length - 1][0]},${base}L${pts[0][0]},${base}Z`, fill: `url(#${id})` }));
    }
    if (line) svg.append(s("path", { d: line, fill: "none", stroke: se.color, "stroke-width": 2,
      "stroke-linecap": "round", "stroke-linejoin": "round" }));
    se.points.forEach((p, i) => {
      const last = i === se.points.length - 1;
      if (se.points.length > 24 && !last) return;           // dense series: the line is enough
      svg.append(s("circle", { cx: X(p.x), cy: Y(p.y), r: last ? 4.5 : 3.5, fill: se.color, stroke: "var(--bg)", "stroke-width": 2 }));
    });
    if (single && se.points.length) {
      const lp = se.points[se.points.length - 1];
      svg.append(s("text", { x: X(lp.x) + 9, y: Y(lp.y) + 4, class: "endlabel" }, fmt(lp.y)));
    }
  }
  // hover layer: crosshair snaps to the nearest date; the tooltip lists every series at that date
  const cross = s("line", { y1: T, y2: H - B, class: "crosshair" });
  svg.append(cross);
  const tip = h("div", { class: "tip" });
  const hit = s("rect", { x: L, y: 0, width: W - L - R, height: H, fill: "transparent" });
  svg.append(hit);
  const wrap = h("div", { class: "chartwrap" }, svg, tip);
  hit.addEventListener("pointermove", (ev) => {
    const box = svg.getBoundingClientRect();
    const vx = ((ev.clientX - box.left) / box.width) * W;
    const d = xs.reduce((a, b) => (Math.abs(X(b) - vx) < Math.abs(X(a) - vx) ? b : a));
    cross.setAttribute("x1", X(d)); cross.setAttribute("x2", X(d)); cross.style.opacity = 1;
    const rows = series.map((se) => [se, se.points.find((q) => q.x === d)]).filter(([, p]) => p);
    tip.replaceChildren(h("b", {}, d), ...rows.map(([se, p]) => h("div", {},
      series.length > 1 ? h("i", { style: `display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:${se.color}` }) : null,
      String(p.label ?? fmt(p.y)), series.length > 1 ? h("span", { class: "muted" }, ` · ${se.name}`) : null)));
    const top = Math.min(...rows.map(([, p]) => Y(p.y)));
    tip.style.left = `${(X(d) / W) * 100}%`;
    tip.style.top = `${(top / H) * 100}%`;
    tip.style.display = "block";
  });
  hit.addEventListener("pointerleave", () => { cross.style.opacity = 0; tip.style.display = "none"; });
  const legend = series.length > 1 ? h("p", { class: "legend small" }, series.map((se) =>
    h("span", {}, h("i", { style: `background:${se.color}` }), se.name))) : null;
  const table = h("details", { class: "small" }, h("summary", {}, "Table"),
    h("table", {}, h("tr", {}, h("th", {}, "Date"), series.map((se) => h("th", {}, se.name))),
      xs.map((d) => h("tr", {}, h("td", {}, d), series.map((se) => {
        const p = se.points.find((q) => q.x === d);
        return h("td", {}, p ? (p.label ?? fmt(p.y)) : "");
      })))));
  return h("div", {}, wrap, legend, table);
}

// ---------- Knight: contest rating ----------
// history: [{date, rating}] oldest first (contests.summary). Fewer than 2 points → a short line, no chart.
function ratingChart(history, target) {
  if (history.length < 2) return h("p", { class: "muted small" }, "Rating chart after 2 rated contests");
  const vals = history.map((p) => p.rating).concat(target);
  const yMin = Math.floor((Math.min(...vals) - 50) / 100) * 100;
  const yMax = Math.ceil((Math.max(...vals) + 50) / 100) * 100;
  return lineChart([{ name: "Contest rating", color: "var(--accent)",
    points: history.map((p) => ({ x: p.date, y: p.rating })) }],
    { yMin, yMax, yTicks: [yMin, Math.round((yMin + yMax) / 100) * 50, yMax], target: { value: target, label: `Knight ~${target}` } });
}

// Today: tiny trend of the same data (no axes; the number next to it carries the value).
function sparkline(history, target) {
  const W = 90, H = 22, P = 3;
  const vals = history.map((p) => p.rating);
  const lo = Math.min(...vals), hi = Math.max(...vals, lo + 1);
  const pts = history.map((p, i) => [P + (i / (history.length - 1)) * (W - 2 * P), P + (1 - (p.rating - lo) / (hi - lo)) * (H - 2 * P)]);
  const last = pts[pts.length - 1];
  return s("svg", { viewBox: `0 0 ${W} ${H}`, class: "spark", role: "img", "aria-label": `Contest rating trend, latest ${vals[vals.length - 1]}, target ${target}` },
    s("title", {}, history.map((p) => `${p.date}: ${p.rating}`).join("\n")),
    s("path", { d: monotonePath(pts), fill: "none", stroke: "var(--accent)", "stroke-width": 1.8, "stroke-linecap": "round" }),
    s("circle", { cx: last[0], cy: last[1], r: 2.6, fill: "var(--accent)" }));
}

// ---------- Progress: pattern ratings as bars ----------
// patterns: skill.to_dict() rows; sorted by rating, highest first; colour = status; dashed marker = the bar.
// Axis: from 50 under the weakest pattern (floor, at most 1400 down) to 100 over the bar or the best
// pattern, so the differences that matter around the bar fill the width instead of empty headroom.
function patternBars(patterns, bar, focus) {
  const rs = patterns.map((x) => x.rating);
  const lo = Math.max(1400, Math.floor((Math.min(...rs, bar) - 50) / 50) * 50);
  const hi = Math.ceil((Math.max(...rs, bar) + 100) / 50) * 50;
  const pos = (r) => `${(100 * (Math.min(Math.max(r, lo), hi) - lo)) / (hi - lo)}%`;
  const rows = patterns.slice().sort((a, b) => b.rating - a.rating).map((x) =>
    h("div", { class: `pbar${x.pattern === focus ? " focus" : ""}`, tabindex: 0,
               title: `${x.label} · ${x.rating} · ${x.attempts} attempts · fail ${pct(x.fail_rate)} · ${x.state}` },
      h("span", { class: "name" }, x.label),
      h("span", { class: "track" }, h("span", { class: `fill ${x.state}`, style: `width:${pos(x.rating)}` }),
        h("span", { class: "mark", style: `left:${pos(bar)}` })),
      h("span", { class: "val" }, x.rating)));
  return h("div", { class: "pbars", role: "list", "aria-label": `Pattern ratings, bar ${bar}` }, rows);
}

// ---------- Progress: daily activity ----------
// entries: the log (/api/entries). Last ACT_WEEKS weeks, Monday-first columns; 5-step accent ramp by count.
const ACT_WEEKS = 16;
function activityHeatmap(entries) {
  const counts = {};
  entries.forEach((e) => { if (e.date) counts[e.date] = (counts[e.date] || 0) + 1; });
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const start = new Date(today);
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7) - 7 * (ACT_WEEKS - 1));   // Monday, 15 weeks back
  const cells = [];
  let active = 0, total = 0;
  for (let d = new Date(start); cells.length < 7 * ACT_WEEKS; d.setDate(d.getDate() + 1)) {
    if (d > today) { cells.push(h("i", { class: "empty" })); continue; }
    const key = localDate(d), n = counts[key] || 0;
    if (n) { active += 1; total += n; }
    cells.push(h("i", { class: n ? `l${Math.min(n, 4)}` : "", title: `${key} · ${n} logged` }));
  }
  const days = Math.round((today - start) / 86400000) + 1;
  return h("section", {},
    h("h1", {}, "Activity"),
    h("div", { class: "heat", role: "img", "aria-label": `${active} active days in the last ${ACT_WEEKS} weeks` }, cells),
    h("p", { class: "muted small" }, `${active} of ${days} days · ${total} logged`));
}

window.LC_SPARK = sparkline;
window.LC_RATING_CHART = ratingChart;
window.LC_PATTERN_BARS = patternBars;

const AXIS_COLORS = { communication: "var(--s1)", problem_solving: "var(--s2)", coding: "var(--s3)", verification: "var(--s4)" };
const AXIS_LABELS = { communication: "Communication", problem_solving: "Problem solving", coding: "Coding", verification: "Verification" };

// OOD rounds: 5 axes (docs/ood_rubric.md); slot 5 magenta validated with slots 1-4 (adjacent pairs, both modes).
const OOD_COLORS = { requirements: "var(--s1)", modeling: "var(--s2)", design: "var(--s3)", code: "var(--s4)", communication: "var(--s5)" };
const OOD_LABELS = { requirements: "Requirements & scope", modeling: "Object modeling", design: "Design quality", code: "Code", communication: "Communication" };

function scoreChart(mocks, labels, colors) {
  return lineChart(Object.keys(labels).map((a) => ({ name: labels[a], color: colors[a],
    points: mocks.filter((m) => m.scores[a]).map((m) => ({ x: m.date, y: m.scores[a],
      label: `${m.scores[a]}/4 · ${m.kind === "human" ? "human · " : ""}${m.title || "—"} · ${m.verdict || ""}` })) })),
    { yMin: 1, yMax: 4, yTicks: [1, 2, 3, 4] });
}

async function progressGraphs() {
  const g = await api("/api/progress/history");
  const out = h("section", {}, h("h1", {}, "Over time"));
  if (g.readiness.length) {
    out.append(h("p", { class: "muted small" }, "Readiness",
      why("Expected readiness: ≈ share of recent big-tech questions you'd clean-solve. " +
        "Replayed weekly from your log; early points use today's data, so they're approximate.")),
    lineChart([{ name: "Readiness", color: "var(--accent)",
                 points: g.readiness.map((r) => ({ x: r.date, y: r.value, label: `${r.value}% (${r.attempts} attempts)` })) }],
              { yMin: 0, yMax: 100, yTicks: [0, 50, 100], fmt: (v) => `${v}%` }));
  } else out.append(h("p", { class: "muted small" }, "Readiness shows once you've logged attempts"));
  const all = g.mocks.slice().reverse();
  const mocks = all.filter((m) => m.type !== "ood");
  const ood = all.filter((m) => m.type === "ood");
  if (mocks.length) {
    out.append(h("p", { class: "muted small" }, "Coding mock scores (1–4)"),
      scoreChart(mocks, AXIS_LABELS, AXIS_COLORS));
  } else out.append(h("p", { class: "muted small" }, "Mock scores show after your first mock"));
  if (ood.length) {
    out.append(h("p", { class: "muted small" }, "OOD mock scores (1–4)"),
      scoreChart(ood, OOD_LABELS, OOD_COLORS));
  }
  return out;
}

function wrapRoute(name, after) {
  const orig = window.LC_ROUTES[name];
  window.LC_ROUTES[name] = async () => {
    await orig();
    try { const node = await after(); if (node) view.append(node); } catch (err) { /* extras are optional */ }
  };
}

// "Over time" goes above the collapsed Data section, which stays last
wrapRoute("progress", async () => {
  const node = await progressGraphs();
  const data = view.querySelector("details.data");
  if (data) data.before(node); else view.append(node);
  return null;
});
// activity goes near the top of Progress (after readiness), so gaps in practice are the first thing seen
wrapRoute("progress", async () => {
  const node = activityHeatmap(await api("/api/entries"));
  const first = view.querySelector("section");
  if (first) first.after(node); else view.append(node);
  return null;
});
wrapRoute("today", async () => {
  const st = await api("/api/mock/status");
  if (st.active) return h("p", { class: "notice" }, "A mock is in progress. ", h("a", { class: "link", href: "#mock" }, "Resume it"));
  const cards = [["coding", st.due, "Mock"], ["ood", st.due_ood, "OOD mock"]].filter(([, d]) => d && d.due).map(([kind, d, name]) => {
    const card = h("p", { class: "small", style: "margin:6px 0" }, `${name} · ${d.this_week}/${d.per_week} this week `,
      h("a", { class: "link", href: "#mock", onclick: () => sessionStorage.setItem("lc-mock-type", kind) },
        "Start"), " · ",
      h("button", { class: "link", onclick: async () => {
        await api("/api/mock/skip-week", { method: "POST", body: { type: kind } }); card.remove();
      } }, "Skip"));
    return card;
  });
  return cards.length ? h("div", {}, cards) : null;
});
