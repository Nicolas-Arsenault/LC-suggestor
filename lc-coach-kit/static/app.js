// LC Coach UI — plain JS, hash routing, one primary action per screen (ui_prompt.md).
// All user/log text is inserted via textContent (never innerHTML) — notes are free text.
"use strict";

const view = document.getElementById("view");

// ---------- tiny DOM helper ----------
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function render(...nodes) { view.replaceChildren(...nodes.flat().filter((n) => n !== null && n !== undefined && n !== false)); }
function errorBox(err) { return h("p", { class: "notice bad" }, String(err.message || err)); }
const fmtBand = (b) => `${b[0]}–${b[1]}`;
// Local calendar date (toISOString() would give the UTC date — wrong in the evening).
const localDate = (d = new Date()) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const pct = (x) => (x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`);

// ---------- motivation ----------
// Short coaching lines (original), one per day — same line all day, a new one tomorrow.
const MANTRAS = [
  "Recognition beats memorization. Name the pattern before you code.",
  "A clean cold solve is worth three with hints.",
  "Slow is smooth, smooth is fast. Trace before you submit.",
  "Every miss you log is a re-solve you'll nail later.",
  "The interview rewards the boring, correct solution first.",
  "Say the invariant out loud. If you can't, you're not ready to code.",
  "Small batches, every day. Consistency compounds.",
  "Hard problems are just easy problems you haven't recognized yet.",
  "Edge cases are where offers are won.",
  "You don't rise to the interview; you fall to your practice.",
  "Read the constraints. They tell you the complexity they want.",
  "Today's weak pattern is next month's strength.",
  "One focused hour beats a distracted afternoon.",
  "Struggle for 25 minutes, then learn. Both halves matter.",
];
const CLEAN_CHEERS = ["Clean solve. That's the one that counts.", "Cold and clean. Pattern recognized.",
                      "No hints, no wrong submits. Interview-grade.", "That's how it's done.",
                      "Clean. Your rating just moved the right way."];
const MISS_CHEERS = ["Logged. The re-solve will lock it in.", "Misses are data. This one's scheduled.",
                     "Good log. You'll see it again when it counts."];
const pickBy = (list, n) => list[((n % list.length) + list.length) % list.length];
const dayNumber = () => Math.floor(Date.now() / 86400000);

function momentumPills(m) {
  if (!m) return null;
  const pills = [];
  if (m.streak_days >= 2) pills.push(h("span", { class: "pill hot", title: "consecutive days with a logged attempt" }, `🔥 ${m.streak_days}-day streak`));
  else if (m.streak_days === 1) pills.push(h("span", { class: "pill" }, m.logged_today ? "Day 1 — keep it going" : "Log today to keep your streak"));
  else pills.push(h("span", { class: "pill" }, "Log a solve to start a streak"));
  if (m.week_total) pills.push(h("span", { class: "pill" }, `${m.week_total} this week · ${m.week_clean} clean`));
  return h("div", { class: "momentum" }, pills);
}

function focusProgress(rating, bar) {
  if (rating === null || rating === undefined) return null;
  const span = 300;  // the bar sits at 100%; 300 points below it is empty
  const pctFill = Math.max(4, Math.min(100, ((rating - (bar - span)) / span) * 100));
  const togo = bar - rating;
  return h("div", {},
    h("div", { class: "progress", role: "progressbar", "aria-valuenow": rating, "aria-valuemax": bar },
      h("span", { style: `width:${pctFill}%` })),
    h("div", { class: "muted small" }, togo > 0 ? `${togo} points to pass` : "At the bar — keep it there"));
}

// ---------- Today ----------
async function showToday() {
  const t = await api("/api/today");
  const start = h("button", { class: "primary", onclick: async (e) => {
    e.target.disabled = true; e.target.textContent = "Picking problems…";
    try { await api("/api/batch", { method: "POST" }); location.hash = "#batch"; }
    catch (err) { view.append(errorBox(err)); e.target.disabled = false; }
  } }, "Start today's batch");
  render(
    momentumPills(t.momentum),
    h("h1", {}, "Band"),
    h("p", { class: "big" }, fmtBand(t.band)),
    h("p", { class: "line muted" }, t.band_message),
    h("h1", {}, "Focus"),
    h("div", { class: "line" },
      h("div", {}, t.focus_label,
        t.focus_rating !== null ? h("span", { class: "muted" }, ` · ${t.focus_rating} → ${t.focus_bar}`) : null),
      focusProgress(t.focus_rating, t.focus_bar),
      h("div", { class: "muted small" }, t.focus_why)),
    h("h1", {}, "Big-tech readiness"),
    h("p", { class: "line" }, `${t.readiness_met}/${t.readiness_total} criteria met`,
      h("a", { class: "link small", href: "#progress", style: "margin-left:10px" }, "details")),
    h("h1", {}, "Re-solves"),
    h("p", { class: "line" }, t.due_count === 0 ? "Nothing due." : `${t.due_count} re-solve${t.due_count > 1 ? "s" : ""} due.`,
      t.due_count > 2 ? h("span", { class: "muted small" }, " Each batch includes the 2 most overdue.") : null),
    start,
    t.has_batch ? h("a", { class: "link secondary", href: "#batch" }, "Open current batch") : null,
    h("a", { class: "link secondary", href: "#log" }, "Log a solve"),
    h("p", { class: "mantra" }, pickBy(MANTRAS, dayNumber())),
  );
}

// ---------- Batch ----------
const doneKey = (slug) => `lc-done:${slug}`;
async function showBatch() {
  const b = await api("/api/batch");
  if (!b.items || !b.items.length) {
    return render(h("p", {}, "No batch yet."), h("a", { class: "link", href: "#today" }, "Back to Today"));
  }
  const list = h("ol", { class: "batch" }, b.items.map((it) => {
    const li = h("li", { class: localStorage.getItem(doneKey(it.slug)) ? "done" : "" });
    const box = h("input", { type: "checkbox", "aria-label": "attempted",
      checked: !!localStorage.getItem(doneKey(it.slug)),
      onchange: (e) => {
        e.target.checked ? localStorage.setItem(doneKey(it.slug), "1") : localStorage.removeItem(doneKey(it.slug));
        li.classList.toggle("done", e.target.checked);
      } });
    const logLink = h("a", { class: "link", href: "#log", onclick: () => {
      sessionStorage.setItem("lc-prefill", JSON.stringify({
        name: it.title, url: it.url, rating: it.rating, kind: it.resolve ? "redo" : "core" }));
    } }, "Log");
    li.append(
      h("div", { class: "title" }, it.title),
      h("div", { class: "meta" },
        h("span", { class: "muted" }, it.rating ?? "unrated"),
        it.resolve ? h("span", { class: "muted" }, "re-solve") : null,
        h("a", { class: "link", href: it.url, target: "_blank", rel: "noopener" }, "Open on LeetCode"),
        logLink, box),
    );
    return li;
  }));
  render(
    h("h1", {}, `Batch · ${b.date}`),
    list,
    ...(b.notes || []).map((n) => h("p", { class: "notice small muted" }, n)),
    h("p", { class: "small muted" }, b.reminder || ""),
  );
}

// ---------- Log ----------
const REASONS = [["", "clean"], ["bugs", "bugs (execution)"], ["pattern", "pattern (recognition)"],
                 ["state", "state (reading/model)"], ["slow", "slow (complexity)"]];
const KINDS = ["core", "stretch", "redo", "drill"];

function entryForm(initial, onSave, saveLabel = "Save") {
  const v = { name: "", url: "", rating: "", kind: "core", topics: [], time: "", cap: 30,
              wrong: 0, solved: true, hint: false, reason: "", note: "",
              date: localDate(), ...initial };
  const f = {};
  const input = (key, attrs = {}) => (f[key] = h("input", { value: v[key] ?? "", ...attrs }));
  const form = h("form", { onsubmit: async (e) => {
    e.preventDefault();
    const num = (x) => (x.value === "" ? null : Number(x.value));
    const fields = {
      name: f.name.value.trim(), url: f.url.value.trim(), date: f.date.value,
      rating: num(f.rating), kind: f.kind.value, time: num(f.time), cap: num(f.cap) ?? 30,
      wrong: num(f.wrong) ?? 0, solved: f.solved.checked, hint: f.hint.checked,
      reason: f.reason.value, note: f.note.value,
      topics: f.topics.value.split(",").map((s) => s.trim()).filter((t) => t && t.toLowerCase() !== "mock"),
    };
    if (f.mock.checked) fields.topics.push("Mock");  // readiness criterion 5
    const btn = form.querySelector("button[type=submit]");
    btn.disabled = true;
    try { await onSave(fields); } catch (err) { form.append(errorBox(err)); } finally { btn.disabled = false; }
  } },
    h("label", {}, "Problem (name or URL)"), input("name", { required: true }),
    h("div", { class: "row" },
      h("div", {}, h("label", {}, "Rating"), input("rating", { type: "number" })),
      h("div", {}, h("label", {}, "Kind"), (f.kind = h("select", {}, KINDS.map((k) => h("option", { value: k, selected: k === v.kind }, k))))),
      h("div", {}, h("label", {}, "Date"), input("date", { type: "date" }))),
    h("div", { class: "row" },
      h("div", {}, h("label", {}, "Minutes"), input("time", { type: "number", min: 0 })),
      h("div", {}, h("label", {}, "Cap"), input("cap", { type: "number", min: 0 })),
      h("div", {}, h("label", {}, "Wrong subs"), input("wrong", { type: "number", min: 0 }))),
    h("div", { class: "row" },
      h("label", { class: "check" }, (f.solved = h("input", { type: "checkbox", checked: v.solved })), "Solved"),
      h("label", { class: "check" }, (f.hint = h("input", { type: "checkbox", checked: v.hint })), "Used a hint"),
      h("label", { class: "check" }, (f.mock = h("input", { type: "checkbox",
        checked: (v.topics || []).some((t) => t.toLowerCase() === "mock") })), "Timed mock")),
    h("label", {}, "Fail tag"),
    (f.reason = h("select", {}, REASONS.map(([val, txt]) => h("option", { value: val, selected: val === v.reason }, txt)))),
    h("label", {}, "Topics (comma-separated)"),
    (f.topics = h("input", { value: (v.topics || []).filter((t) => t.toLowerCase() !== "mock").join(", ") })),
    h("label", {}, "Note"), (f.note = h("textarea", {}, v.note || "")),
    input("url", { type: "hidden" }),
    h("button", { class: "primary", type: "submit" }, saveLabel),
  );
  return form;
}

function savedMessage(r) {
  const clean = !r.scheduled;
  const msgs = [];
  if (r.band_action === "raise") msgs.push(`🎉 ${r.band_message}`);
  else if (r.band_action === "lower") msgs.push(r.band_message);
  if (r.focus_action === "switch") msgs.push(`🎯 ${r.focus_message}`);
  const n = Math.floor(Math.random() * 1000);
  const head = clean ? `✓ ${pickBy(CLEAN_CHEERS, n)}` : pickBy(MISS_CHEERS, n);
  return h("div", { class: `notice${clean || r.band_action === "raise" ? " win" : ""}` },
    h("div", { class: "head" }, head),
    r.scheduled ? h("div", { class: "muted" }, `Re-solve scheduled for ${r.scheduled}.`) : null,
    msgs.map((m) => h("div", {}, m)));
}

async function showLog() {
  const prefill = JSON.parse(sessionStorage.getItem("lc-prefill") || "{}");
  sessionStorage.removeItem("lc-prefill");
  const title = h("h1", {}, prefill.name ? `Log · ${prefill.name}` : "Log a solve");

  const save = async (fields) => {
    const r = await api("/api/entries", { method: "POST", body: fields });
    render(h("h1", {}, "Log a solve"), savedMessage(r),
      h("a", { class: "link secondary", href: "#today" }, "Back to Today"),
      h("button", { class: "link secondary", onclick: showLog }, "Log another"));
  };
  const showForm = (values, banner) =>
    render(title, banner || null, entryForm(values, save),
      h("p", { class: "small muted" }, "Check the fields, then save."));

  const { available } = await api("/api/llm").catch(() => ({ available: false }));
  if (!available) return showForm(prefill, h("p", { class: "notice small muted" },
    "Claude Code CLI not found — using the form."));

  // Primary: free text → CLI parses → pre-filled form to confirm (ui_prompt.md screen 3).
  const text = h("textarea", { placeholder:
    "Describe how it went — e.g. \"solved median-K, missed that the median minimizes the shifts, ~30 min, 0 wrong\"" });
  const status = h("p", { class: "thinking" });
  const go = h("button", { class: "primary", onclick: async () => {
    go.disabled = true; status.textContent = "thinking…";
    try {
      const { draft } = await api("/api/parse-log", { method: "POST", body: { text: text.value, prefill } });
      showForm({ ...prefill, ...draft });
    } catch (err) {
      showForm({ ...prefill, note: text.value }, h("p", { class: "notice small" },
        `Couldn't parse automatically (${err.message}). Fill the form instead.`));
    }
  } }, "Continue");
  render(title, text, go, status,
    h("button", { class: "link secondary", onclick: () => showForm(prefill) }, "enter manually"));
}

// ---------- Progress (read-only) ----------
const BUCKET_COLORS = { reading: "var(--amber)", execution: "var(--red)", complexity: "var(--accent)",
                        recognition: "var(--green)", untagged: "var(--grey)" };
function bucketBar(buckets) {
  const entries = Object.entries(buckets);
  const total = entries.reduce((a, [, v]) => a + v.count, 0);
  if (!total) return h("p", { class: "muted small" }, "No misses logged yet.");
  return h("div", {},
    h("div", { class: "bar" }, entries.map(([k, v]) =>
      h("span", { style: `width:${(100 * v.count) / total}%;background:${BUCKET_COLORS[k] || "var(--grey)"}`, title: k }))),
    h("div", { class: "legend" }, entries.map(([k, v]) => h("span", {}, `${k} ${v.count}`))));
}

async function showProgress() {
  const p = await api("/api/progress");
  const live = p.live_count > 0;
  render(
    h("section", {},
      h("h1", {}, `Big-tech readiness (${p.readiness.filter((c) => c.met).length}/${p.readiness.length})`),
      h("ul", { class: "plain" }, p.readiness.map((c) => h("li", {},
        h("span", { class: c.met ? "ok" : "" }, `${c.met ? "✓" : "○"} ${c.label}`),
        h("span", { class: "muted", title: `target: ${c.target}` }, c.value))))),
    h("section", {},
      h("h1", {}, `Pattern ratings (bar ${p.bar})`),
      h("p", { class: "muted small" }, "Weakest for interviews first. Green = passing · amber = within 100 · red = below · grey = fewer than 5 attempts."),
      h("div", { class: "chips" }, p.patterns.map((x) =>
        h("span", { class: `chip ${x.state}${x.pattern === p.focus ? " focus" : ""}`,
                    title: `${x.attempts} attempts · fail ${pct(x.fail_rate)} · ${x.state}` },
          `${x.label} · ${x.rating}`)))),
    h("section", {},
      h("h1", {}, live ? "Weakness buckets (since baseline)" : "Weakness buckets (history)"),
      bucketBar(live ? p.buckets_live : p.buckets_history)),
    h("section", {},
      h("h1", {}, "Cold clean-rate (trailing 12)"),
      h("p", { class: "line" }, p.trailing.total ? `${p.trailing.clean}/${p.trailing.total}` : "Not enough data yet — 0 cold solves logged."),
      h("h1", {}, "Band history"),
      p.band_history.length
        ? h("ul", { class: "plain" }, p.band_history.map((b) => h("li", {}, h("span", {}, fmtBand(b.band)), h("span", { class: "muted" }, b.why))))
        : h("p", { class: "muted small" }, `${fmtBand(p.band)} since start.`)),
    h("section", {},
      h("h1", {}, `Re-solve queue (${p.queue.length})`),
      h("ul", { class: "plain" }, p.queue.slice(0, 10).map((q) =>
        h("li", {}, h("a", { class: "link", href: q.url, target: "_blank", rel: "noopener" }, q.name), h("span", { class: "muted" }, q.due))))),
    h("section", {},
      h("h1", {}, "Recent"),
      h("ul", { class: "plain" }, p.recent.map((e) =>
        h("li", {}, h("span", {}, e.name),
          h("span", { class: e.solved && !e.wrong && !e.hint && !e.reason ? "ok" : "bad" },
            `${e.date} · ${e.solved ? (e.reason || (e.wrong ? `${e.wrong} wrong` : "clean")) : `miss${e.reason ? " · " + e.reason : ""}`}`)))),
      h("a", { class: "link secondary", href: "#entries" }, "Edit entries")),
    tagSection(),
  );
}

// Opt-in LeetCode topic tags (external call) — improves focus picks and filtering.
function tagSection() {
  const line = h("p", { class: "small muted" }, "…");
  const btn = h("button", { onclick: async () => {
    btn.disabled = true;
    try { await api("/api/tags/fetch", { method: "POST", body: { limit: 150 } }); poll(); }
    catch (err) { line.textContent = err.message; btn.disabled = false; }
  } }, "Fetch topic tags");
  const describe = (s) => s.running
    ? `Fetching tags… ${s.done}/${s.total}`
    : `${s.cached} problems tagged · ${s.uncached_candidates} untagged near your band` +
      (s.stopped_reason ? ` · ${s.stopped_reason}` : "") + (s.errors ? ` · ${s.errors} errors` : "");
  async function poll() {
    const s = await api("/api/tags/status").catch(() => null);
    if (!s) return;
    line.textContent = describe(s);
    btn.disabled = s.running || s.uncached_candidates === 0;
    if (s.running && document.body.contains(line)) setTimeout(poll, 2000);
  }
  poll();
  return h("section", {}, h("h1", {}, "Topic tags (from LeetCode)"), line, btn);
}

// ---------- Entries (edit/delete) ----------
async function showEntries() {
  const entries = await api("/api/entries");
  render(h("h1", {}, `All entries (${entries.length})`),
    h("ul", { class: "plain" }, entries.map((e) => h("li", {},
      h("span", {}, `${e.date} · ${e.name}`),
      h("span", {},
        h("button", { class: "link", onclick: () => editEntry(e) }, "Edit"), " ",
        h("button", { class: "link", onclick: async () => {
          if (!confirm(`Delete "${e.name}"?`)) return;
          await api(`/api/entries/${encodeURIComponent(e.id)}`, { method: "DELETE" });
          showEntries();
        } }, "Delete"))))));
}

function editEntry(e) {
  render(h("h1", {}, "Edit entry"), entryForm(e, async (fields) => {
    await api(`/api/entries/${encodeURIComponent(e.id)}`, { method: "PUT", body: fields });
    location.hash = "#entries"; showEntries();
  }), h("a", { class: "link secondary", href: "#entries" }, "Cancel"));
}

// ---------- Debrief ----------
const DEBRIEF_TO_REASON = { reading: "state", execution: "bugs", complexity: "slow", recognition: "pattern", knowledge: "pattern" };
async function showDebrief() {
  const problem = h("input", { placeholder: "Problem (optional)" });
  const stuck = h("textarea", { placeholder: "Where did you get stuck?" });
  const code = h("textarea", { placeholder: "Paste your code", style: "font-family: ui-monospace, Menlo, monospace; font-size: 14px" });
  const status = h("p", { class: "thinking" });
  const out = h("div");
  const go = h("button", { class: "primary", onclick: async () => {
    go.disabled = true; status.textContent = "thinking…"; out.replaceChildren();
    try {
      const d = await api("/api/debrief", { method: "POST",
        body: { problem: problem.value, code: code.value, stuck: stuck.value } });
      status.textContent = "";
      const field = (label, text) => text ? h("section", {}, h("h1", {}, label), h("pre", { class: "out" }, text)) : null;
      out.append(
        field("Root cause", d.root_cause), field("Fix", d.fix), field("Trigger", d.trigger),
        field("Bucket", d.bucket), field("Matches library", d.matched_reframe));
      if (d.new_reframe) {
        const add = h("button", { onclick: async () => {
          add.disabled = true;
          try { await api("/api/reframe", { method: "POST", body: { text: d.new_reframe } });
                add.textContent = "Added to recognition library"; }
          catch (err) { out.append(errorBox(err)); add.disabled = false; }
        } }, "Add to recognition library");
        out.append(h("section", {}, h("h1", {}, "New reframe"), h("pre", { class: "out" }, d.new_reframe), add));
      }
      out.append(h("a", { class: "link secondary", href: "#log", onclick: () => {
        sessionStorage.setItem("lc-prefill", JSON.stringify({
          name: problem.value, solved: false, reason: d.reason || DEBRIEF_TO_REASON[d.bucket] || "",
          note: d.trigger }));
      } }, "log this"));
    } catch (err) { status.textContent = ""; out.append(errorBox(err)); }
    finally { go.disabled = false; }
  } }, "Get debrief");
  render(h("h1", {}, "Debrief"), problem, h("label", {}, "Where you got stuck"), stuck,
    h("label", {}, "Code"), code, go, status, out);
}

// ---------- router ----------
const ROUTES = { today: showToday, batch: showBatch, log: showLog, progress: showProgress, entries: showEntries,
                 debrief: showDebrief };
window.LC_ROUTES = ROUTES;  // later milestones register extra screens here
async function route() {
  const name = (location.hash || "#today").slice(1);
  const fn = ROUTES[name] || showToday;
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === name));
  try { await fn(); } catch (err) { render(errorBox(err)); }
}
window.addEventListener("hashchange", route);
route();
