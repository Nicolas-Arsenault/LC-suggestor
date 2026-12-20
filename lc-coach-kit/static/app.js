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

// One short fact per line; the explanation sits behind a collapsed "why" (ui_prompt.md, 2026-12-19).
// children: strings or nodes (text only via textContent). Returns null when there is nothing to show.
// more(label, ...) is the same toggle with another word, for a line that stands alone (e.g. "notes").
function more(label, ...children) {
  const kids = children.flat().filter((c) => c !== null && c !== undefined && c !== false && c !== "");
  if (!kids.length) return null;
  return h("details", { class: "why" }, h("summary", {}, label),
    h("div", {}, kids.map((c) => (c instanceof Node ? c : h("p", {}, c)))));
}
const why = (...children) => more("why", ...children);

// ---------- Today ----------
async function showToday() {
  const t = await api("/api/today");
  // A batch stays until every problem in it is logged; only then can a new one start.
  const active = t.batch && !t.batch.complete;
  const start = active
    ? h("button", { class: "primary", onclick: () => { location.hash = "#batch"; } },
        `Continue batch · ${t.batch.done}/${t.batch.total} logged`)
    : h("button", { class: "primary", onclick: async (e) => {
        e.target.disabled = true; e.target.textContent = "Picking problems…";
        try { await api("/api/batch", { method: "POST" }); location.hash = "#batch"; }
        catch (err) { view.append(errorBox(err)); e.target.disabled = false; }
      } }, t.batch ? "Start next batch" : "Start today's batch");
  const goal = t.goal ? (t.goal.to_go ? `Goal ${fmtBand(t.goal.band)} · ${t.goal.to_go} to go`
                                      : `Goal ${fmtBand(t.goal.band)} reached`) : null;
  const exp = t.expected && t.expected.value !== null ? t.expected : null;
  render(
    h("h1", {}, "Band"),
    h("p", { class: "big" }, fmtBand(t.band)),
    h("p", { class: "line muted" }, t.band_headline || t.band_message, why(t.band_message, goal)),
    h("h1", {}, "Focus"),
    h("p", { class: "line" }, t.focus_label,
      t.focus_rating !== null ? h("span", { class: "muted" }, ` · ${t.focus_rating} → ${t.focus_bar}`) : null,
      why(t.focus_why)),
    h("h1", {}, "Big-tech readiness"),
    h("p", { class: "line" }, `${t.readiness_met}/${t.readiness_total}`,
      exp ? h("span", { class: "muted" }, ` · ≈ ${exp.value}% clean`) : null,
      h("a", { class: "link small", href: "#progress", style: "margin-left:10px" }, "details"),
      why(exp ? `≈ ${exp.value}% of recent big-tech questions (${fmtBand(exp.range)}) you'd solve clean.` : null,
        `${t.readiness_met} of ${t.readiness_total} readiness criteria met.`)),
    ...knightSection(t.knight),
    h("h1", {}, "Re-solves"),
    h("p", { class: "line" }, t.due_count === 0 ? "Nothing due" : `${t.due_count} due`,
      t.due_count > t.resolves_per_batch ? why(`Each batch includes ${t.resolves_per_batch} re-solves, most valuable first.`) : null),
    start,
    h("a", { class: "link secondary", href: "#log" }, "Log a solve"),
  );
}

// Knight push (contests.py): rating vs the approximate cutoff, and a nudge when there's no recent contest.
function knightSection(k) {
  if (!k || !k.enabled) return [];
  // sparkline (charts.js) once 2+ live contests have a rating
  const spark = window.LC_SPARK && k.history && k.history.length > 1 ? window.LC_SPARK(k.history, k.target) : null;
  return [
    h("h1", {}, "Knight"),
    h("p", { class: "line" }, k.to_go ? `${k.rating} → ~${k.target}` : `${k.rating} · past ~${k.target}`, spark,
      h("span", { class: "muted" }, ` · ${k.live_count} live`),
      h("a", { class: "link small", href: "#contest", style: "margin-left:10px" }, "contests"),
      k.remind ? h("br") : null,
      k.remind ? h("span", { class: "muted small" }, k.days_since_live === null
        ? "No live contest yet" : `Last live: ${k.days_since_live} days ago`) : null,
      why("Knight is the top 25% of contest ratings, so the cutoff moves.",
        "On contest days, the contest replaces the batch.")),
  ];
}

// ---------- Batch ----------
async function showBatch() {
  const b = await api("/api/batch");
  if (!b.items || !b.items.length) {
    return render(h("p", {}, "No batch yet."), h("a", { class: "link", href: "#today" }, "Back to Today"));
  }
  const list = h("ol", { class: "batch" }, b.items.map((it) => {
    const li = h("li", { class: it.done ? "done" : "" });
    const logLink = h("a", { class: "link", href: "#log", onclick: () => {
      sessionStorage.setItem("lc-prefill", JSON.stringify({
        // the log stores real ratings only; pattern ratings look estimates up server-side
        name: it.title, url: it.url, rating: it.estimated ? null : it.rating, kind: it.resolve ? "redo" : "core" }));
    } }, "Log");
    li.append(
      h("div", { class: "title" }, it.title),
      h("div", { class: "meta" },
        h("span", { class: "muted", title: it.estimated ? "estimated rating" : "" }, it.rating === null ? "unrated" : `${it.estimated ? "~" : ""}${it.rating}`),
        it.resolve ? h("span", { class: "muted" }, "re-solve") : null,
        h("a", { class: "link", href: it.url, target: "_blank", rel: "noopener" }, "Open on LeetCode"),
        it.done ? h("span", { class: "muted" }, "✓ logged") : logLink),
    );
    return li;
  }));
  render(
    h("h1", {}, `Batch · ${b.date} · ${b.done_count}/${b.items.length} logged`),
    list,
    b.complete ? h("p", { class: "notice" }, "All logged. ", h("a", { class: "link", href: "#today" }, "Start the next batch")) : null,
    more("notes", ...(b.notes || []), b.reminder || null),
  );
}

// ---------- Log ----------
const REASONS = [["", "clean"], ["bugs", "bugs (execution)"], ["pattern", "pattern (recognition)"],
                 ["state", "state (reading/model)"], ["slow", "slow (complexity)"]];
const KINDS = ["core", "stretch", "redo", "drill"];
// How it felt (scores: hard ×0.9, struggled ×0.8; struggled also doesn't cover the subpattern).
const FELT = [["easy", "Easy"], ["ok", "OK"], ["hard", "Hard"], ["struggled", "Struggled"]];

// requireMinutes: new problems (core/stretch) need a time, because contests and interviews are timed.
// Off when editing: older entries may have none.
const NEW_KINDS = ["core", "stretch"];
function entryForm(initial, onSave, { saveLabel = "Save", requireMinutes = false } = {}) {
  const v = { name: "", url: "", rating: "", kind: "core", topics: [], time: "", cap: 30,
              wrong: 0, solved: true, hint: false, reason: "", note: "", felt: "",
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
      felt: (f.felt.querySelector("input:checked") || { value: "" }).value,
      topics: f.topics.value.split(",").map((s) => s.trim()).filter(Boolean),
    };
    if (f.sub.value && !fields.topics.includes(f.sub.value)) fields.topics.push(f.sub.value);  // overrides the classification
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
      h("label", { class: "check" }, (f.hint = h("input", { type: "checkbox", checked: v.hint })), "Used a hint")),
    h("label", {}, "How did it feel?"),
    (f.felt = h("div", { class: "row" }, FELT.map(([val, txt]) =>
      h("label", { class: "check" }, h("input", { type: "radio", name: "felt", value: val, checked: v.felt === val }), txt)))),
    h("label", {}, "Fail tag"),
    (f.reason = h("select", {}, REASONS.map(([val, txt]) => h("option", { value: val, selected: val === v.reason }, txt)))),
    h("label", {}, "What it drilled"),
    (f.subInfo = h("p", { class: "muted small" }, "…")),
    (f.sub = h("select", {}, h("option", { value: "" }, "Use the classification"))),
    h("label", {}, "Topics (comma-separated)"),
    (f.topics = h("input", { value: (v.topics || []).join(", ") })),
    h("label", {}, "Note"), (f.note = h("textarea", {}, v.note || "")),
    input("url", { type: "hidden" }),
    h("button", { class: "primary", type: "submit" }, saveLabel),
  );
  if (requireMinutes) {
    const sync = () => { f.time.required = NEW_KINDS.includes(f.kind.value); };
    f.kind.addEventListener("change", sync);
    sync();
  }
  // Classification (Claude CLI, background): shown so a wrong one can be corrected. A pick is
  // saved as a subpattern topic (e.g. "Two heaps"), which wins over the classification.
  const loadClass = async () => {
    const name = f.name.value.trim();
    if (!name) { f.subInfo.textContent = "Enter the problem to see how it's classified."; return; }
    try {
      const c = await api(`/api/classification?name=${encodeURIComponent(name)}&url=${encodeURIComponent(f.url.value)}`);
      f.subInfo.textContent = c.classified.length
        ? "Classified as: " + c.classified.map((x) => `${x.pattern_label} › ${x.label}`).join(" + ")
        : "Not classified yet: your topics are used. Pick a subpattern to be precise.";
      if (f.sub.options.length === 1) {
        const chosen = (v.topics || []).map((t) => t.toLowerCase());
        c.menu.forEach((g) => f.sub.append(h("optgroup", { label: g.pattern_label },
          g.subpatterns.map((s) => h("option", { value: s, selected: chosen.includes(s.toLowerCase()) }, s)))));
        // a subpattern topic lives in the picker only, so changing the pick can't leave a stale one
        const labels = new Set(c.menu.flatMap((g) => g.subpatterns.map((s) => s.toLowerCase())));
        f.topics.value = f.topics.value.split(",").map((t) => t.trim())
          .filter((t) => t && !labels.has(t.toLowerCase())).join(", ");
      }
    } catch (err) { f.subInfo.textContent = ""; }
  };
  f.name.addEventListener("change", loadClass);
  loadClass();
  return form;
}

function savedMessage(r) {
  const msgs = [r.scheduled ? `Logged. Re-solve scheduled for ${r.scheduled}.` : "Clean — logged."];
  if (r.band_action === "raise" || r.band_action === "lower") msgs.push(r.band_message);
  if (r.focus_action === "switch") msgs.push(r.focus_message);
  return h("div", { class: "notice" }, msgs.map((m) => h("div", {}, m)));
}

async function showLog() {
  const prefill = JSON.parse(sessionStorage.getItem("lc-prefill") || "{}");
  sessionStorage.removeItem("lc-prefill");
  const title = h("h1", {}, prefill.name ? `Log · ${prefill.name}` : "Log a solve");

  const save = async (fields) => {
    const r = await api("/api/entries", { method: "POST", body: fields });
    render(h("h1", {}, "Log a solve"), savedMessage(r),
      prefill.name
        ? h("a", { class: "link secondary", href: "#batch" }, "Back to batch") : null,
      h("a", { class: "link secondary", href: "#today" }, "Back to Today"),
      h("button", { class: "link secondary", onclick: showLog }, "Log another"));
  };
  const showForm = (values, banner) =>
    render(title, banner || null, entryForm(values, save, { requireMinutes: true }),
    );

  const { available } = await api("/api/llm").catch(() => ({ available: false }));
  if (!available) return showForm(prefill, h("p", { class: "small muted" }, "Manual form",
    why("The Claude Code CLI wasn't found, so the free-text box is off.")));

  // Primary: free text → CLI parses → pre-filled form to confirm (ui_prompt.md screen 3).
  const text = h("textarea", { placeholder:
    "How did it go?" });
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
const BUCKET_COLORS = { reading: "var(--amber)", execution: "var(--red)", complexity: "var(--s5)",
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
      h("h1", {}, `Pattern ratings (bar ${p.bar})`,
        why("Sorted by rating; the dashed line is the bar. Green = passing · yellow = within 100 · red = below · grey = fewer than 5 attempts. Bold = current focus.",
          p.heat.available
            ? `Weighted by what big tech asked recently: ${p.heat.problems} problems, data from ${p.heat.fetched}.`
            : "Weighted by built-in topic frequencies (big-tech data not downloaded yet: it refreshes on ./run.sh).",
          p.solve_model ? `Solve prediction fitted on ${p.solve_model.n} of your problems: you solve about half of the problems rated ${Math.round(p.solve_model.delta)} above your pattern rating. New problems aim at the target solve chance.` : null,
          p.ratings.estimated
            ? `${p.ratings.rated} contest-rated problems + ${p.ratings.estimated} big-tech problems with an estimated rating (~), ${p.ratings.refined} refined by Claude, accurate to about ±${p.ratings.accuracy} (${p.ratings.accuracy_note})${p.ratings.refining.running ? ` · refining ${p.ratings.refining.done}/${p.ratings.refining.total}…` : ""}${p.ratings.refining.stopped_reason ? ` · ${p.ratings.refining.stopped_reason}` : ""}.`
            : `${p.ratings.rated} contest-rated problems (unrated classics need the LeetCode problem list: it downloads on ./run.sh).`)),
      window.LC_PATTERN_BARS ? window.LC_PATTERN_BARS(p.patterns, p.bar, p.focus)
        : h("div", { class: "chips" }, p.patterns.map((x) =>
            h("span", { class: `chip ${x.state}${x.pattern === p.focus ? " focus" : ""}`,
                        title: `${x.attempts} attempts · fail ${pct(x.fail_rate)} · ${x.state}` },
              `${x.label} · ${x.rating}`)))),
    h("section", {},
      h("h1", {}, "Subpattern coverage",
        why("A pattern passes only once its key (⭐) subpatterns have a clean, on-time cold solve in the last 45 days. Key = the variants big tech asks most.")),
      p.patterns.filter((x) => x.subs && x.subs.length).map((x) => {
        const key = x.subs.filter((s) => s.key);
        const done = key.filter((s) => s.covered).length;
        return h("details", { open: x.pattern === p.focus },
          h("summary", {}, `${x.label} · ${key.length ? `${done}/${key.length} key covered` : "not classified yet"}`),
          h("ul", { class: "plain" }, x.subs.map((s) => h("li", {},
            h("span", { class: s.covered ? "ok" : "" }, `${s.key ? "⭐ " : ""}${s.covered ? "✓" : "○"} ${s.label}`),
            h("span", { class: "muted" }, `${s.share ? Math.round(s.share * 100) + "% of asks" : ""}${s.covered ? " · " + s.covered : ""}` +
              `${!s.covered && p.imported.per_sub[s.id] ? ` · seen before ×${p.imported.per_sub[s.id]}` : ""}`)))));
      })),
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
      h("h1", {}, `Re-solve queue (${p.queue.length})`,
        why("Due re-solves are ordered by value: how often big tech asks the problem, how far its pattern is below the bar, a fresh lesson (7 days or less) and recognition misses first. A solved miss tagged \"bugs\" leaves after one clean re-solve.",
          p.archived && p.archived.length ? `Archived (${p.archived.length}): low-value re-solves 30+ days overdue. They return when their pattern becomes the focus. ` +
            p.archived.map((a) => a.name).join(" · ") : null)),
      h("ul", { class: "plain" }, p.queue.slice(0, 10).map((q) =>
        h("li", {}, h("a", { class: "link", href: q.url, target: "_blank", rel: "noopener" }, q.name), h("span", { class: "muted" }, q.due))))),
    h("section", {},
      h("h1", {}, "Recent"),
      h("ul", { class: "plain" }, p.recent.map((e) =>
        h("li", {}, h("span", {}, e.name),
          h("span", { class: e.solved && !e.wrong && !e.hint && !e.reason ? "ok" : "bad" },
            `${e.date} · ${e.solved ? (e.reason || (e.wrong ? `${e.wrong} wrong` : "clean")) : `miss${e.reason ? " · " + e.reason : ""}`}`)))),
      h("a", { class: "link secondary", href: "#entries" }, "Edit entries")),
    h("details", { class: "data" }, h("summary", {}, "Data: import history · topic tags"),
      importSection(p.imported), tagSection()),
  );
}

// Import your LeetCode solved history (lc_profile.py). The cookies are your login: they go to this
// local server once, are sent only to leetcode.com, and are never saved. Fields are cleared after use.
function importSection(info) {
  const line = h("p", { class: "small muted" }, "");
  const describe = (s, i) => s.running
    ? `Importing… ${s.done}/${s.total || "?"} solved problems`
    : (i.count
      ? `Imported ${i.count} solved problems (${i.in_log} already in your log; ${i.weighed} weighed lightly in your ratings)` +
        (i.fetched ? ` · last import ${i.fetched}` : "")
      : "Nothing imported yet.") + (s.error ? ` · ${s.error}` : "");
  line.textContent = describe(info.status, info);
  const session = h("input", { type: "password", autocomplete: "off", placeholder: "LEETCODE_SESSION" });
  const csrf = h("input", { type: "password", autocomplete: "off", placeholder: "csrftoken" });
  async function poll() {
    const i = await api("/api/import-profile").catch(() => null);
    if (!i) return;
    line.textContent = describe(i.status, i);
    if (i.status.running) setTimeout(poll, 1500);
  }
  const btn = h("button", { onclick: async () => {
    btn.disabled = true;
    try {
      await api("/api/import-profile", { method: "POST", body: { session: session.value, csrf: csrf.value } });
      poll();
    } catch (err) { line.textContent = err.message; }
    finally { session.value = ""; csrf.value = ""; btn.disabled = false; }
  } }, "Import");
  return h("section", {},
    h("h1", {}, "Import LeetCode history"),
    h("p", { class: "muted small" },
      "On leetcode.com (logged in): DevTools → Application → Cookies → https://leetcode.com → copy LEETCODE_SESSION and csrftoken. These are your login: they're used for this import only, sent only to leetcode.com, and never saved."),
    why("Adds every problem you've solved on LeetCode as light evidence: it gives untested patterns a starting rating and shows what you've seen before. It never counts as an attempt, coverage or toward the bar."),
    h("div", { class: "row" }, session, csrf, btn),
    line);
}

// LeetCode topic tags (external call, automatic in the background) — improves focus picks and filtering.
function tagSection() {
  const line = h("p", { class: "small muted" }, "…");
  const btn = h("button", { hidden: true, onclick: async () => {
    btn.disabled = true;
    try { await api("/api/tags/fetch", { method: "POST", body: { limit: 1000 } }); poll(); }
    catch (err) { line.textContent = err.message; btn.disabled = false; }
  } });
  const describe = (s) => s.running
    ? `Fetching tags in the background… ${s.done}/${s.total}`
    : `${s.cached} problems tagged · ${s.uncached_candidates} untagged near your band` +
      (s.stopped_reason ? ` · ${s.stopped_reason}` : "");
  async function poll() {
    const s = await api("/api/tags/status").catch(() => null);
    if (!s) return;
    line.textContent = describe(s);
    // auto mode: a button only to retry after LeetCode stopped us; manual mode: the fetch button
    const show = !s.running && s.uncached_candidates > 0 && (!s.auto || s.stopped_reason);
    btn.hidden = !show; btn.disabled = false;
    btn.textContent = s.stopped_reason ? "Retry" : "Fetch topic tags";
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

// ---------- Contests (contests.py, v2 2026-12-19) ----------
const CONTEST_KINDS = [["weekly", "Weekly (rated)"], ["biweekly", "Biweekly (rated)"], ["virtual", "Virtual (practice)"]];
let SUB_MENU = null;   // /api/subpatterns, loaded once
async function subMenu() { return SUB_MENU || (SUB_MENU = await api("/api/subpatterns")); }
const subLabel = (id) => {
  for (const g of SUB_MENU || []) { const s = g.subpatterns.find((x) => x.id === id); if (s) return s.label; }
  return id;
};

// A multi-select of subpatterns (max 3, contests.MAX_TAGS) with a "Suggest" button (Claude or the cache).
function tagPicker(menu, chosen, urlInput) {
  const sel = h("select", { multiple: true, size: 4, "aria-label": "subpatterns" },
    menu.map((g) => h("optgroup", { label: g.pattern_label },
      g.subpatterns.map((x) => h("option", { value: x.id, selected: chosen.includes(x.id) }, x.label)))));
  const note = h("span", { class: "small muted" });
  const suggest = h("button", { type: "button", class: "link small", onclick: async () => {
    const url = urlInput ? urlInput.value.trim() : "";
    if (!url) { note.textContent = " add the link first"; return; }
    note.textContent = " asking…";
    try {
      const r = await api("/api/contests/suggest-tags", { method: "POST", body: { url } });
      [...sel.options].forEach((o) => { o.selected = r.subpatterns.includes(o.value); });
      note.textContent = r.subpatterns.length ? ` suggested (${r.source}): check and adjust` : " no suggestion";
    } catch (err) { note.textContent = ` ${err.message}`; }
  } }, "Suggest tags");
  return { node: h("div", {}, h("label", {}, "Patterns (pick up to 3)"), sel, suggest, note),
           value: () => [...sel.selectedOptions].map((o) => o.value) };
}

function contestForm(menu) {
  const name = h("input", { required: true, placeholder: "Weekly Contest 530" });
  const day = h("input", { type: "date", value: localDate(), max: localDate(), required: true });
  const before = h("input", { type: "number", min: 1, max: 5000, placeholder: "auto" });
  const rating = h("input", { type: "number", min: 1, max: 5000 });
  const kind = h("select", { onchange: () => {
    const virtual = kind.value === "virtual";
    [rating, before].forEach((x) => { x.disabled = virtual; if (virtual) x.value = ""; });
  } }, CONTEST_KINDS.map(([v, txt]) => h("option", { value: v }, txt)));
  name.addEventListener("change", () => {
    if (/biweekly/i.test(name.value) && kind.value === "weekly") kind.value = "biweekly";
  });
  const num = (x) => (x.value === "" ? null : Number(x.value));
  const qs = [1, 2, 3, 4].map((n) => {
    const label = (what) => ({ "aria-label": `Q${n} ${what}` });
    const q = {
      url: h("input", { placeholder: "LeetCode link (required if unsolved)", ...label("link") }),
      solved: h("input", { type: "checkbox", ...label("solved") }),
      minutes: h("input", { type: "number", min: 0, ...label("minutes spent") }),
      wrong: h("input", { type: "number", min: 0, value: 0, ...label("wrong attempts") }),
      reason: h("select", label("miss reason"), REASONS.map(([v, txt]) => h("option", { value: v }, v ? txt : "—"))),
    };
    q.tags = tagPicker(menu, [], q.url);
    q.node = h("fieldset", { class: "question" },
      h("legend", {}, `Q${n}`), q.url,
      h("label", { class: "check" }, q.solved, "Solved in the contest"),
      h("div", { class: "row" },
        h("div", {}, h("label", {}, "Minutes on it"), q.minutes),
        h("div", {}, h("label", {}, "Wrong"), q.wrong),
        h("div", {}, h("label", {}, "If missed, why"), q.reason)),
      q.tags.node);
    return q;
  });
  const status = h("div", {});
  const form = h("form", { onsubmit: async (e) => {
    e.preventDefault();
    const btn = form.querySelector("button[type=submit]");
    btn.disabled = true; status.replaceChildren();
    try {
      await api("/api/contests", { method: "POST", body: {
        name: name.value.trim(), date: day.value, kind: kind.value, rating_before: num(before), rating_after: num(rating),
        questions: qs.map((q) => ({ url: q.url.value.trim(), solved: q.solved.checked, minutes: num(q.minutes),
                                    wrong: num(q.wrong) ?? 0, reason: q.reason.value, subpatterns: q.tags.value() })) } });
      await showContest();
    } catch (err) { status.replaceChildren(errorBox(err)); btn.disabled = false; }
  } },
    h("label", {}, "Contest"), name,
    h("div", { class: "row" },
      h("div", {}, h("label", {}, "Type"), kind),
      h("div", {}, h("label", {}, "Date"), day)),
    h("div", { class: "row" },
      h("div", {}, h("label", {}, "Rating before"), before),
      h("div", {}, h("label", {}, "Rating after, if out"), rating)),
    qs.map((q) => q.node),
    status,
    h("button", { class: "primary", type: "submit" }, "Save contest"),
    h("p", { class: "small muted" }, "Every unsolved question comes back as a re-solve tomorrow; upsolve it within 2 days."));
  return form;
}

function monthlyTable(rows) {
  if (!rows.length) return null;
  return h("table", { class: "monthly" },
    h("tr", {}, ["Month", "Contests", "Avg change", "Q3 solved", "Q4 solved"].map((t) => h("th", {}, t))),
    rows.map((r) => h("tr", {}, h("td", {}, r.month), h("td", {}, `${r.contests} (${r.live} rated)`),
      h("td", {}, r.avg_change === null ? "—" : (r.avg_change > 0 ? "+" : "") + r.avg_change),
      h("td", {}, pct(r.q3_rate)), h("td", {}, pct(r.q4_rate)))));
}

function questionLine(c, q, n, menu) {
  const state = q.solved ? "solved" : q.upsolved ? `upsolved ${q.upsolved_date}` : "not upsolved";
  const patch = async (body) => {
    try { await api(`/api/contests/${encodeURIComponent(c.id)}/questions/${n}`, { method: "PATCH", body }); showContest(); }
    catch (err) { view.append(errorBox(err)); }
  };
  const line = h("li", { class: "small" },
    `Q${n} `, q.url ? h("a", { href: q.url, target: "_blank", rel: "noopener" }, q.title || `Q${n}`) : (q.title || "—"),
    h("span", { class: "muted" }, ` · ${state}`, q.subpatterns.length ? ` · ${q.subpatterns.map(subLabel).join(", ")}` : ""), " ",
    !q.solved && !q.upsolved ? h("button", { class: "link", onclick: () => patch({ upsolved: true }) }, "Mark upsolved") : null,
    q.upsolved_by_hand ? h("button", { class: "link", onclick: () => patch({ upsolved: false }) }, "Undo upsolve") : null, " ",
    h("button", { class: "link", onclick: () => {
      const urlInput = { value: q.url };
      const picker = tagPicker(menu, q.subpatterns, urlInput);
      line.append(h("div", {}, picker.node,
        h("button", { class: "link", onclick: () => patch({ subpatterns: picker.value() }) }, "Save tags")));
    } }, "Tags"));
  return line;
}

async function showContest() {
  const [{ summary: s, contests, monthly, upsolve }, menu] = await Promise.all([api("/api/contests"), subMenu()]);
  const stats = [s.avg_solved !== null ? `${s.avg_solved} of 4 solved on average` : null,
                 s.median_q12 !== null ? `Q1+Q2 in ${s.median_q12} min (median)` : null].filter(Boolean).join(" · ");
  render(
    h("section", {},
      h("h1", {}, "Contest rating"),
      h("p", { class: "big" }, s.rating),
      h("p", { class: "line muted" }, `Knight ≈ ${s.target} · ${s.to_go} to go`, why("Knight is the top 25% of contest ratings, so the cutoff moves."),
        stats ? h("br") : null, stats ? h("span", { class: "small" }, stats) : null),
      window.LC_RATING_CHART ? window.LC_RATING_CHART(s.history || [], s.target) : null,
      h("p", { class: "muted small" }, "By month", why("The trend matters more than any single contest. Q3/Q4 rates include virtual contests.")),
      monthlyTable(monthly) || h("p", { class: "muted small" }, "Shows after your first contest."),
      s.checkpoint_reached ? h("p", { class: "notice" },
        `${s.live_count} live contests: review Q1+Q2 speed vs Q3.`) : null),
    upsolve.length ? h("section", {}, h("h1", {}, `To upsolve (${upsolve.length})`),
      h("ul", { class: "plain" }, upsolve.map((u) => h("li", {},
        h("a", { href: u.url, target: "_blank", rel: "noopener" }, u.title || `Q${u.n}`),
        h("span", { class: "muted small" }, ` ${u.contest} Q${u.n} · by ${u.deadline}`))))) : null,
    h("section", {}, h("h1", {}, "Log a contest"), contestForm(menu)),
    h("section", {},
      h("h1", {}, `History (${contests.length})`),
      contests.length ? h("ul", { class: "plain" }, contests.map((c) => h("li", {},
        h("div", {},
          h("span", {}, `${c.date} · ${c.name}${c.kind === "virtual" ? " (virtual)" : ""}`),
          h("span", { class: "muted" }, " ",
            [`${c.solved_count}/4`, c.q12_minutes !== null ? `Q1+Q2 ${c.q12_minutes} min` : null,
             c.rating_after, c.change !== null ? `${c.change > 0 ? "+" : ""}${c.change}` : null]
              .filter((x) => x !== null && x !== undefined).join(" · "), " ",
            c.kind !== "virtual" ? [h("button", { class: "link", onclick: async () => {
              const typed = prompt(`Your rating after ${c.name}:`, c.rating_after ?? "");
              if (typed === null) return;
              try {
                await api(`/api/contests/${encodeURIComponent(c.id)}/rating`, { method: "PUT",
                  body: { rating_after: typed.trim() === "" ? null : Number(typed) } });
                showContest();
              } catch (err) { view.append(errorBox(err)); }
            } }, c.rating_after === null ? "Add rating" : "Edit rating"), " "] : null,
            h("button", { class: "link", onclick: async () => {
              if (!confirm(`Delete "${c.name}"?`)) return;
              await api(`/api/contests/${encodeURIComponent(c.id)}`, { method: "DELETE" });
              showContest();
            } }, "Delete"))),
        h("ul", { class: "plain questions" }, c.questions.map((q, i) => questionLine(c, q, i + 1, menu)))))) :
        h("p", { class: "muted small" }, "None yet.")),
  );
}

// ---------- router ----------
const ROUTES = { today: showToday, batch: showBatch, log: showLog, progress: showProgress, entries: showEntries,
                 contest: showContest };
window.LC_ROUTES = ROUTES;  // later milestones register extra screens here
async function route() {
  const name = (location.hash || "#today").slice(1).split("-")[0];
  const fn = ROUTES[name] || showToday;
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === name));
  try { await fn(); } catch (err) { render(errorBox(err)); }
}
window.addEventListener("hashchange", route);
// First render after every script (charts.js) has registered/wrapped its routes.
document.addEventListener("DOMContentLoaded", route);
