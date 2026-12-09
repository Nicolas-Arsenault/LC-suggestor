// Progress graphs (readiness % over time, mock rubric scores) and the Today "Mock due" card.
// Loaded after app.js; wraps its Today/Progress routes and appends to them. Inline SVG, no library.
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

// series: [{name, color, points: [{x: "YYYY-MM-DD", y: number, label}]}]; one y-axis [yMin, yMax].
function lineChart(series, { yMin, yMax, yTicks, fmt = (v) => v }) {
  const W = 600, H = 200, L = 34, R = 12, T = 10, B = 24;
  const xs = [...new Set(series.flatMap((se) => se.points.map((p) => p.x)))].sort();
  const t = (d) => new Date(d + "T00:00:00").getTime();
  const x0 = t(xs[0]), x1 = Math.max(t(xs[xs.length - 1]), x0 + 86400000);
  const X = (d) => L + ((t(d) - x0) / (x1 - x0)) * (W - L - R);
  const Y = (v) => T + (1 - (v - yMin) / (yMax - yMin)) * (H - T - B);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img" });
  yTicks.forEach((v) => {
    svg.append(s("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v), class: "grid" }));
    svg.append(s("text", { x: L - 6, y: Y(v) + 4, "text-anchor": "end", class: "tick" }, fmt(v)));
  });
  [xs[0], xs[xs.length - 1]].filter((d, i, a) => a.indexOf(d) === i).forEach((d, i) =>
    svg.append(s("text", { x: X(d), y: H - 6, "text-anchor": i ? "end" : "start", class: "tick" }, d.slice(5))));
  for (const se of series) {
    if (se.points.length > 1) svg.append(s("polyline", { points: se.points.map((p) => `${X(p.x)},${Y(p.y)}`).join(" "),
      fill: "none", stroke: se.color, "stroke-width": 2, "stroke-linejoin": "round" }));
    for (const p of se.points) {
      const g = s("g", { class: "pt" },
        s("circle", { cx: X(p.x), cy: Y(p.y), r: 10, fill: "transparent" }),   // hit target
        s("circle", { cx: X(p.x), cy: Y(p.y), r: 4, fill: se.color, stroke: "var(--bg)", "stroke-width": 2 }),
        s("title", {}, `${se.name} · ${p.x}: ${p.label ?? fmt(p.y)}`));
      svg.append(g);
    }
  }
  const legend = series.length > 1 ? h("p", { class: "legend small" }, series.map((se) =>
    h("span", {}, h("i", { style: `background:${se.color}` }), se.name))) : null;
  const table = h("details", { class: "small" }, h("summary", {}, "Table"),
    h("table", {}, h("tr", {}, h("th", {}, "Date"), series.map((se) => h("th", {}, se.name))),
      xs.map((d) => h("tr", {}, h("td", {}, d), series.map((se) => {
        const p = se.points.find((q) => q.x === d);
        return h("td", {}, p ? (p.label ?? fmt(p.y)) : "");
      })))));
  return h("div", {}, svg, legend, table);
}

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
    out.append(h("p", { class: "muted small" }, "Expected readiness: ≈ share of recent big-tech questions you'd clean-solve. " +
      "Replayed weekly from your log; early points use today's data, so they're approximate."),
    lineChart([{ name: "Readiness", color: "var(--s1)",
                 points: g.readiness.map((r) => ({ x: r.date, y: r.value, label: `${r.value}% (${r.attempts} attempts)` })) }],
              { yMin: 0, yMax: 100, yTicks: [0, 25, 50, 75, 100], fmt: (v) => `${v}%` }));
  } else out.append(h("p", { class: "muted small" }, "Readiness appears here once you've logged attempts."));
  const all = g.mocks.slice().reverse();
  const mocks = all.filter((m) => m.type !== "ood");
  const ood = all.filter((m) => m.type === "ood");
  if (mocks.length) {
    out.append(h("p", { class: "muted small" }, "Coding mock rubric scores (1–4) per axis."),
      scoreChart(mocks, AXIS_LABELS, AXIS_COLORS));
  } else out.append(h("p", { class: "muted small" }, "Mock scores appear here after your first mock."));
  if (ood.length) {
    out.append(h("p", { class: "muted small" }, "OOD mock rubric scores (1–4) per axis."),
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

wrapRoute("progress", progressGraphs);
wrapRoute("today", async () => {
  const st = await api("/api/mock/status");
  if (st.active) return h("p", { class: "notice" }, "A mock is in progress. ", h("a", { class: "link", href: "#mock" }, "Resume it"));
  const cards = [["coding", st.due, "Mock"], ["ood", st.due_ood, "OOD mock"]].filter(([, d]) => d && d.due).map(([kind, d, name]) => {
    const card = h("p", { class: "notice" }, `${name} suggested (${d.this_week}/${d.per_week} this week, optional). `,
      h("a", { class: "link", href: "#mock", onclick: () => sessionStorage.setItem("lc-mock-type", kind) },
        "Start one or log a human mock"), " · ",
      h("button", { class: "link secondary", onclick: async () => {
        await api("/api/mock/skip-week", { method: "POST", body: { type: kind } }); card.remove();
      } }, "Skip this week"));
    return card;
  });
  return cards.length ? h("div", {}, cards) : null;
});
