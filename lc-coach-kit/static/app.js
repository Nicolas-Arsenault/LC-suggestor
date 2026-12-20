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
// A problem line with its LeetCode link and a "Log" shortcut that pre-fills the log form.
function problemLine(title, url, extra, prefill) {
  return h("li", {},
    url ? h("a", { href: url, target: "_blank", rel: "noopener" }, title) : h("span", {}, title),
    extra ? h("span", { class: "muted small" }, ` ${extra}`) : null, " ",
    prefill ? h("a", { class: "link small", href: "#log", onclick: () => {
      sessionStorage.setItem("lc-prefill", JSON.stringify(prefill));
    } }, "Log") : null);
}

async function showToday() {
  const t = await api("/api/today");
  render(
    ...knightSection(t.knight),
    planStrip(t.plan),
    t.upsolve.length ? [h("h1", {}, `Upsolve (${t.upsolve.length})`),
      h("ul", { class: "plain" }, t.upsolve.map((u) => problemLine(u.title || `Q${u.n}`, u.url,
        `${u.contest} Q${u.n} · by ${u.deadline}`, { name: u.title, url: u.url, kind: "redo" })))] : null,
    h("h1", {}, "Re-solves"),
    t.reviews.length
      ? h("ul", { class: "plain" }, t.reviews.map((r) => problemLine(r.name, r.url,
          [r.rating, r.source === "contest" ? "contest" : null, `due ${r.due}`].filter(Boolean).join(" · "),
          { name: r.name, url: r.url, rating: r.rating, kind: "redo" })))
      : h("p", { class: "line muted" }, "Nothing due"),
    t.due_count > t.reviews.length ? h("p", { class: "small muted" },
      `${t.reviews.length} of ${t.due_count} due shown, most valuable first`,
      why(`Today shows ${t.daily_reviews} at a time: unsolved contest questions first, then fresh lessons and recognition misses. Log one and the next appears. A solved miss tagged "bugs" leaves after one clean re-solve.`)) : null,
    ...exploreSection(t.explore),
    h("p", { class: "small muted" }, `Coverage: ${t.coverage.practised} practised · ${t.coverage.once} once · ${t.coverage.never} never `,
      h("a", { class: "link small", href: "#progress" }, "checklist")),
    h("a", { class: "link secondary", href: "#log" }, "Log a solve"),
  );
}

// This week (plan.py): one cell per day, ✓ once the contest log shows it done.
function planStrip(w) {
  const mark = (i) => (i.kind === "practice" ? "·" : i.done ? "✓" : "○");
  return h("div", { class: "plan" },
    w.days.map((d) => h("div", { class: `day${d.today ? " today" : ""}`, title: d.date },
      h("div", { class: "muted small" }, d.name),
      d.items.map((i) => h("div", { class: `small ${i.kind}${i.done ? " ok" : ""}` }, `${mark(i)} ${i.label}`)))),
    why(`Weekly contest every Saturday, biweekly every other Saturday (dates from ${
      { you: "your setting", log: "your last logged biweekly", default: "a built-in date: check it on Progress → Data" }[w.anchor_source]}), ` +
      "a virtual on Wednesday when the week has no biweekly, and upsolving within 48 h of each contest."));
}

// Explore (explore.py): one small suggestion at a time for a subpattern you haven't covered.
function exploreSection(x) {
  const skip = async () => {
    try { await api("/api/explore/skip", { method: "POST" }); showToday(); } catch (err) { view.append(errorBox(err)); }
  };
  return [
    h("h1", {}, "Explore", x.label ? h("span", { class: "muted small" }, ` · ${x.label}`) : null),
    x.problem
      ? h("ul", { class: "plain" }, problemLine(x.problem.title, x.problem.url,
          `${x.problem.rating ?? "unrated"} · ${x.reason} · ${x.logged}/${x.per_week} this week`,
          { name: x.problem.title, url: x.problem.url, rating: x.problem.rating, kind: "core" }),
        h("li", {}, h("button", { class: "link small", onclick: skip }, "skip")))
      : h("p", { class: "line muted" }, x.message),
    x.problem ? why(`Within ±${x.problem.window} of your level, never attempted, not a contest-only topic, well rated by LeetCode users. Log it and the next one appears, up to ${x.per_week} a week; next week picks another subpattern.`) : null,
  ];
}

// Contest goal (contests.py): rating vs the approximate Knight cutoff, and a nudge when there's no recent contest.
function knightSection(k) {
  if (!k) return [];
  // sparkline (charts.js) once 2+ live contests have a rating
  const spark = window.LC_SPARK && k.history && k.history.length > 1 ? window.LC_SPARK(k.history, k.target) : null;
  return [
    h("h1", {}, "Knight"),
    h("p", { class: "line" }, k.to_go ? `${k.rating} → ~${k.target}` : `${k.rating} · past ~${k.target}`, spark,
      h("span", { class: "muted" }, k.to_go ? ` · ${k.to_go} to go` : ""),
      h("a", { class: "link small", href: "#contest", style: "margin-left:10px" }, "contests"),
      k.remind ? h("br") : null,
      k.remind ? h("span", { class: "muted small" }, k.days_since_live === null
        ? "No live contest yet" : `Last live: ${k.days_since_live} days ago`) : null,
      why("Knight is the top 25% of contest ratings, so the cutoff moves.")),
  ];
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
  return h("div", { class: "notice" }, r.scheduled ? `Logged. Re-solve scheduled for ${r.scheduled}.` : "Clean — logged.");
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
  const restore = async (slug) => {
    try { await api(`/api/queue/${encodeURIComponent(slug)}/restore`, { method: "POST" }); showProgress(); }
    catch (err) { view.append(errorBox(err)); }
  };
  render(
    h("section", { id: "checklist" }, h("p", { class: "muted small" }, "Loading checklist…")),
    h("section", {},
      h("h1", {}, live ? "Weakness buckets (since baseline)" : "Weakness buckets (history)"),
      bucketBar(live ? p.buckets_live : p.buckets_history)),
    h("section", {},
      h("h1", {}, "Cold clean-rate (trailing 12)"),
      h("p", { class: "line" }, p.trailing.total ? `${p.trailing.clean}/${p.trailing.total}` : "Not enough data yet — 0 cold solves logged.")),
    h("section", {},
      h("h1", {}, `Re-solve queue (${p.queue.length})`,
        why("Spaced 3, 7 and 16 days after a miss; a clean re-solve moves a problem on, a messy one starts it over. Due ones are ordered by value: unsolved contest questions, fresh lessons (7 days or less), recognition misses and long waits first.")),
      h("ul", { class: "plain" }, p.queue.slice(0, 15).map((q) =>
        h("li", {}, h("a", { class: "link", href: q.url, target: "_blank", rel: "noopener" }, q.name), h("span", { class: "muted" }, q.due)))),
      p.archived.length ? [h("p", { class: "muted small" }, `Archived (${p.archived.length})`,
          why("Low-value re-solves 30+ days overdue are set aside so the list stays doable. Logging the problem again or Restore brings one back.")),
        h("ul", { class: "plain" }, p.archived.map((a) => h("li", { class: "small" },
          h("a", { href: a.url, target: "_blank", rel: "noopener" }, a.name),
          h("span", { class: "muted" }, ` archived ${a.date} `),
          h("button", { class: "link", onclick: () => restore(a.slug) }, "Restore"))))] : null),
    h("section", {},
      h("h1", {}, "Recent"),
      h("ul", { class: "plain" }, p.recent.map((e) =>
        h("li", {}, h("span", {}, e.name),
          h("span", { class: e.solved && !e.wrong && !e.hint && !e.reason ? "ok" : "bad" },
            `${e.date} · ${e.solved ? (e.reason || (e.wrong ? `${e.wrong} wrong` : "clean")) : `miss${e.reason ? " · " + e.reason : ""}`}`)))),
      h("a", { class: "link secondary", href: "#entries" }, "Edit entries")),
    h("details", { class: "data" }, h("summary", {}, "Data: your level · weekly plan · import history · topic tags"),
      levelSection(p.level), planSettings(p.settings), importSection(p.imported), tagSection()),
  );
  fillChecklist(document.getElementById("checklist"));
}

// Coverage checklist (checklist.py): never / once / practised per subpattern, editable. Fills the
// #checklist section after Progress renders, and re-renders only itself after an edit.
const CHECK_MARK = { never: "○", once: "◐", practised: "●" };
async function fillChecklist(section) {
  let v;
  try { v = await api("/api/checklist"); } catch (err) { return section.replaceChildren(errorBox(err)); }
  const edit = async (op) => {
    try { await api("/api/checklist", { method: "POST", body: op }); fillChecklist(section); }
    catch (err) { section.append(errorBox(err)); }
  };
  const rename = (it) => {
    const label = prompt("New name", it.label);
    if (label && label.trim() && label !== it.label) edit({ op: "rename", id: it.id, label });
  };
  const itemLine = (it) => h("li", { class: it.hidden ? "hidden-item" : "" },
    h("span", { class: `state ${it.state}` }, `${CHECK_MARK[it.state]} ${it.label}`),
    h("span", { class: "muted small" },
      it.solved ? ` ${it.solved} solved` : "",
      it.missed_in_contest.length ? h("span", { class: "bad" }, ` · missed in ${it.missed_in_contest.join(", ")}`) : null,
      " ",
      h("button", { class: "link", onclick: () => rename(it) }, "rename"), " ",
      h("button", { class: "link", onclick: () => edit({ op: "hide", id: it.id, hidden: !it.hidden }) }, it.hidden ? "unhide" : "hide")));
  const groups = v.groups.map((g) => {
    const shown = g.items.filter((i) => !i.hidden);
    const missed = shown.some((i) => i.missed_in_contest.length);
    return h("details", {},
      h("summary", {}, `${g.label} · ${g.counts.practised}/${shown.length} practised`, missed ? h("span", { class: "bad" }, " · contest miss") : null),
      h("ul", { class: "plain checklist" }, [...shown, ...g.items.filter((i) => i.hidden)].map(itemLine)));
  });
  const patternSelect = h("select", {}, [h("option", { value: "custom" }, "Your own"),
    ...v.groups.filter((g) => g.pattern !== "custom").map((g) => h("option", { value: g.pattern }, g.label))]);
  const labelInput = h("input", { type: "text", placeholder: "New item", maxlength: 60 });
  const s = v.summary;
  section.replaceChildren(
    h("h1", {}, "Coverage checklist",
      why(`● practised = ${v.practised_at}+ different problems solved · ◐ once = 1–${v.practised_at - 1} · ○ never. ` +
        "Counts solved log entries (by their subpattern, or a topic typed as an item's name) and questions solved in contests, by their tags. " +
        "\"Missed in\" = a tagged contest question you haven't upsolved yet. Hidden items don't count.")),
    h("p", { class: "line" }, `${s.practised} practised · ${s.once} once · ${s.never} never`,
      s.hidden ? h("span", { class: "muted small" }, ` · ${s.hidden} hidden`) : null),
    groups,
    h("div", { class: "row" }, patternSelect, labelInput,
      h("button", { class: "link", onclick: () => labelInput.value.trim() &&
        edit({ op: "add", label: labelInput.value, pattern: patternSelect.value }) }, "Add")));
}

// Weekly plan settings (settings.py): the biweekly date and the virtual-contest skip.
function planSettings(st) {
  const anchor = h("input", { type: "date", value: st.biweekly_anchor || "" });
  const skip = h("input", { type: "checkbox" }); skip.checked = st.skip_virtual_on_biweekly;
  const status = h("span", { class: "small muted" });
  const save = async () => {
    try {
      await api("/api/settings", { method: "PUT", body: { biweekly_anchor: anchor.value || null, skip_virtual_on_biweekly: skip.checked } });
      status.textContent = " saved";
    } catch (err) { status.textContent = ` ${err.message}`; }
  };
  return h("div", {},
    h("h2", {}, "Weekly plan"),
    h("p", { class: "small muted" }, "Date of any biweekly contest (empty = your last logged one, else a built-in date)."),
    h("div", { class: "row" }, anchor, h("button", { class: "link", onclick: save }, "Save"), status),
    h("label", { class: "small" }, skip, " Skip the virtual contest on biweekly weeks"));
}

// Your level (settings.py): what explore suggestions aim at. The app never estimates it.
function levelSection(lv) {
  const input = h("input", { type: "number", min: 800, max: 3500, value: lv.stored ?? "", placeholder: String(lv.level) });
  const status = h("span", { class: "small muted" });
  const save = async (value) => {
    try {
      const r = await api("/api/settings", { method: "PUT", body: { level: value } });
      status.textContent = ` saved: ${r.effective_level.level} (${r.effective_level.source === "you" ? "yours" : "from contests"})`;
    } catch (err) { status.textContent = ` ${err.message}`; }
  };
  return h("div", {},
    h("h2", {}, "Your level"),
    h("p", { class: "small muted" }, `Now ${lv.level} (${{ you: "set by you", contest: "latest contest rating", start: "starting rating" }[lv.source]}). Leave empty to follow your contest rating.`),
    h("div", { class: "row" }, input,
      h("button", { class: "link", onclick: () => save(input.value === "" ? null : Number(input.value)) }, "Save"), status));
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
    : `${s.cached} problems tagged · ${s.uncached_candidates} untagged near your level` +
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
const ROUTES = { today: showToday, log: showLog, progress: showProgress, entries: showEntries,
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
