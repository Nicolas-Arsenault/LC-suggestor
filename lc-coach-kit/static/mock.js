// Mock interviews (mock.py / mock_service.py). Loaded after app.js and uses its helpers (h, api,
// render, errorBox). Audio is recorded with MediaRecorder and uploaded ONLY to this local server,
// which transcribes it with local Whisper. The interviewer's voice is the browser's own
// speechSynthesis (on-device voices on macOS). All text is inserted via textContent.
"use strict";

const MOCK_AXES = [["communication", "Communication"], ["problem_solving", "Problem solving"],
                   ["coding", "Coding"], ["verification", "Verification"]];
// OOD rounds (docs/ood_rubric.md)
const OOD_AXES = [["requirements", "Requirements & scope"], ["modeling", "Object modeling"],
                  ["design", "Design quality"], ["code", "Code"], ["communication", "Communication"]];
const axesOf = (m) => (m.type === "ood" ? OOD_AXES : MOCK_AXES);

function speak(text) {
  if (!("speechSynthesis" in window) || !text) return;
  window.speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.rate = 1.0;
  window.speechSynthesis.speak(u);
}

function recorderMime() {
  for (const m of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"]) {
    if (window.MediaRecorder && MediaRecorder.isTypeSupported(m)) return m;
  }
  return "";
}
const extOf = (mime) => (mime.includes("mp4") ? "mp4" : "webm");

async function postAudio(path, blob) {
  const res = await fetch(path, { method: "POST", body: blob, headers: { "Content-Type": "application/octet-stream" } });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

// Click to start talking, click again to send. onBlob(blob, ext) runs after the clip stops.
function talkButton(label, onBlob) {
  let rec = null, chunks = [];
  const btn = h("button", {}, label);
  btn.onclick = async () => {
    if (rec) { rec.stop(); return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = recorderMime();
      rec = new MediaRecorder(stream, mime ? { mimeType: mime } : {});
      chunks = [];
      rec.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
      rec.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunks, { type: rec.mimeType });
        rec = null;
        btn.textContent = "Transcribing…"; btn.disabled = true;
        try { await onBlob(blob, extOf(blob.type)); } finally { btn.textContent = label; btn.disabled = false; }
      };
      rec.start();
      btn.textContent = "● Recording: click to send";
    } catch (err) { btn.after(errorBox(err)); }
  };
  return btn;
}

// The solve recording: 10 s chunks uploaded in order; the first chunk of each recorder starts a new part.
function solveRecorder(mid) {
  let rec = null, stream = null, first = true, queue = Promise.resolve();
  return {
    async start() {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = recorderMime();
      rec = new MediaRecorder(stream, mime ? { mimeType: mime } : {});
      const ext = extOf(rec.mimeType || mime);
      rec.ondataavailable = (e) => {
        if (!e.data.size) return;
        const f = first; first = false;
        queue = queue.then(() => postAudio(`/api/mock/${mid}/chunk?first=${f ? 1 : 0}&ext=${ext}`, e.data)).catch(() => {});
      };
      rec.start(10000);
    },
    async stop() {   // resolves once every chunk is uploaded
      if (!rec) return;
      await new Promise((ok) => { rec.onstop = ok; rec.stop(); });
      stream.getTracks().forEach((t) => t.stop());
      rec = null;
      await queue;
    },
  };
}

function timer(m, minutes, onEnd) {
  const el = h("span", { class: "timer" });
  const deadline = m.started_ts + minutes * 60000;
  let fired = false;
  const tick = () => {
    const left = Math.max(0, deadline - Date.now());
    el.textContent = `${String(Math.floor(left / 60000)).padStart(2, "0")}:${String(Math.floor(left / 1000) % 60).padStart(2, "0")} left`;
    if (!left && !fired) { fired = true; onEnd(); }
  };
  tick();
  const id = setInterval(() => { if (!document.body.contains(el)) clearInterval(id); else tick(); }, 1000);
  return el;
}

function codeEditor(initial) {
  const ta = h("textarea", { class: "code", spellcheck: "false", autocomplete: "off" });
  ta.value = initial;
  ta.addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    e.preventDefault();
    const s = ta.selectionStart;
    ta.setRangeText("    ", s, ta.selectionEnd, "end");
  });
  return ta;
}

// ---------- screens ----------
async function showMock() {
  const st = await api("/api/mock/status");
  if (st.active) return runMock(st.active, st);
  const hist = await api("/api/mock/history").catch(() => []);
  const kind = sessionStorage.getItem("lc-mock-type") === "ood" ? "ood" : "coding";
  const company = h("select", {}, h("option", { value: "" }, "All big tech"),
    st.companies.map((c) => h("option", { value: c }, c)));
  const label = kind === "ood" ? "Start OOD mock" : "Start mock";
  const go = h("button", { class: "primary", disabled: st.missing.length > 0, onclick: async () => {
    go.disabled = true; go.textContent = "Picking a problem…";
    try { const m = await api("/api/mock/start", { method: "POST", body: { company: company.value, type: kind } });
          speak(m.intro); runMock(m.id, st); }
    catch (err) { view.append(errorBox(err)); go.disabled = false; go.textContent = label; }
  } }, label);
  const r = st.reports;
  const due = kind === "ood" ? st.due_ood : st.due;
  const skip = due.due ? h("button", { class: "link small", onclick: async () => {
    await api("/api/mock/skip-week", { method: "POST", body: { type: kind } }); showMock();
  } }, "skip") : null;
  const tab = (k, text) => h("button", { class: k === kind ? "primary" : "secondary", "aria-pressed": String(k === kind),
    onclick: () => { sessionStorage.setItem("lc-mock-type", k); showMock(); } }, text);
  render(
    h("h1", {}, "Mock interview"),
    h("div", { class: "row", role: "group", "aria-label": "Round type" }, tab("coding", "Coding"), tab("ood", "OOD / low-level design")),
    h("p", { class: "line" }, due.due ? "Suggested this week " :
        `${due.this_week}/${due.per_week} this week${due.skipped ? " · skipped" : ""} `,
      h("span", { class: "muted small" }, due.last ? `· last ${due.last} ` : ""), skip),
    h("p", { class: "muted small" }, `${kind === "ood" ? st.ood_minutes : st.minutes} min · talk aloud · nothing runs`,
    kind === "ood" ? why(
      `${st.ood_minutes} minutes, like an Amazon-style LLD round. You get a one-line prompt ("Design a parking lot."): ` +
      "the requirements are vague on purpose, so ask out loud. Then write the core classes in Python while explaining your " +
      `choices (nothing runs). After you submit, the interviewer asks ${st.followups} follow-ups about extending the design. ` +
      `The report scores 5 rubric axes and checks which of the interviewer's requirements you covered. ` +
      `${st.ood_bank} problems in the bank, plus questions from interview reports.`)
    : why(
      `${st.minutes} minutes, like a real round. Read the problem, ask clarifying questions out loud, talk through your approach, ` +
      `then code while thinking out loud (nothing runs). After you submit, the interviewer asks ${st.followups} follow-ups. ` +
      "You get a scored report: hidden tests, timings and the 4 rubric axes.")),
    st.missing.length
      ? h("div", { class: "notice bad" }, "Set up first:", h("ul", { class: "plain" }, st.missing.map((m) => h("li", {}, m))))
      : null,
    h("label", {}, "Company (optional)"), company,
    go,
    h("p", { class: "muted small" }, "Question source",
      why(kind === "ood" && r.lld
        ? `OOD questions from interview reports: ${r.lld.posts} posts mention an LLD/OOD round, ${r.lld.read} read · ` +
          `${r.lld.questions} questions, ${r.lld.in_bank} matched to the bank · ${r.lld.with_followups} with follow-ups.` : null,
        r.posts
          ? `Interview reports (LeetCode Discuss): ${r.posts} posts, ${r.extracted} read · ${r.questions} coding questions, ` +
            `${r.mapped} matched to a LeetCode problem (${r.problems} distinct) · ${r.with_followups} with follow-ups` +
            `${r.job.running ? ` · updating (${r.job.phase}${r.job.source ? " " + r.job.source : ""})…` : ""}${r.job.stopped_reason ? ` · ${r.job.stopped_reason}` : ""}.`
          : "Interview reports are being collected in the background.")),
    humanForm(st, kind),
    hist.length ? h("section", {}, h("h1", {}, "Past mocks"), h("ul", { class: "plain" }, hist.slice(0, 10).map((x) =>
      h("li", {}, h("a", { class: "link", href: `#mock-${x.id}` },
          `${x.date} · ${x.type === "ood" ? "OOD · " : ""}${x.kind === "human" ? "human · " : ""}${x.company || "big tech"} · ${x.title || "—"}`),
        h("span", { class: "muted" }, `${x.verdict || "—"}${x.kind === "human" || x.type === "ood" ? "" : ` · tests ${x.tests}`}`))))) : null,
  );
}

// A mock done with a person: what they told you. Counts toward the weekly mocks, history and graphs.
function humanForm(st, kind) {
  const f = {};
  const axes = kind === "ood" ? st.ood_axes : st.axes;
  const inp = (k, attrs = {}) => (f[k] = h("input", attrs));
  const sel = (k, opts) => (f[k] = h("select", {}, h("option", { value: "" }, "—"), opts.map((o) => h("option", { value: o }, o))));
  const save = h("button", { class: "primary", type: "submit" }, "Save human mock");
  const form = h("form", { onsubmit: async (e) => {
    e.preventDefault(); save.disabled = true;
    const scores = {};
    axes.forEach((a) => { if (f[a].value) scores[a] = Number(f[a].value); });
    try {
      const m = await api("/api/mock/human", { method: "POST", body: {
        type: kind, date: f.date.value, company: f.company.value, title: f.title.value.trim(), url: f.url.value.trim(),
        scores, verdict: f.verdict.value, notes: f.notes.value } });
      if (m.log_prefill && confirm("Saved. Log the problem you solved too?")) {
        sessionStorage.setItem("lc-prefill", JSON.stringify(m.log_prefill)); location.hash = "#log";
      } else showMock();
    } catch (err) { form.append(errorBox(err)); save.disabled = false; }
  } },
    h("label", {}, "Date"), inp("date", { type: "date", value: localDate() }),
    h("label", {}, "Company (optional)"), sel("company", st.companies),
    h("label", {}, "Problem (optional)"), inp("title", { placeholder: "e.g. LRU Cache" }),
    h("label", {}, "Problem link (optional)"), inp("url", { placeholder: "https://leetcode.com/problems/…" }),
    h("p", { class: "muted small" }, "Their scores, 1–4 (optional)"),
    h("div", { class: "row" }, axes.map((a) => h("div", {},
      h("label", {}, a.replace("_", " ")), sel(a, ["1", "2", "3", "4"])))),
    h("label", {}, "Their verdict (optional)"), sel("verdict", st.verdicts),
    h("label", {}, "Feedback / notes"), (f.notes = h("textarea", { placeholder: "What they said, what to fix" })),
    save);
  return h("details", {}, h("summary", {}, kind === "ood" ? "Did an OOD mock with a person? Log it" : "Did a mock with a person? Log it"), form);
}

async function runMock(mid, st) {
  const m = await api(`/api/mock/${mid}`);
  if (m.phase === "done" || m.phase === "abandoned") return renderReport(m);
  if (m.phase === "scoring") return waitReport(mid);
  if (m.phase === "followup") return followups(m);
  const statement = m.statement ? h("pre", { class: "out statement" }, m.statement)
    : h("p", { class: "notice" }, `${m.title}: the statement is premium-only, so read it on LeetCode: `,
        h("a", { class: "link", href: m.url, target: "_blank", rel: "noopener" }, "open the problem"),
        ". The interviewer knows the problem.");
  const noTests = m.type === "ood"
    ? h("p", { class: "muted small" }, "Ask about scope, then write the core classes",
        why("Object-oriented design round: the requirements are left vague on purpose. Ask about actors, use cases " +
          "and constraints, state the scope you agree on, then write the core classes in Python and explain your choices."))
    : m.has_tests === false
    ? h("p", { class: "muted small" }, "No hidden tests",
        why("No hidden tests exist for this problem: the report judges correctness by reading your code.")) : null;
  const qa = h("div", {}, m.qa.map((x) => h("p", { class: "small" }, h("b", {}, "You: "), x.q, h("br"), h("b", {}, "Interviewer: "), x.a)));
  const ask = talkButton("Ask a question (talk)", async (blob, ext) => {
    try {
      const r = await postAudio(`/api/mock/${mid}/clip?purpose=clarify&ext=${ext}`, blob);
      qa.append(h("p", { class: "small" }, h("b", {}, "You: "), r.heard || "(nothing heard)", h("br"),
        h("b", {}, "Interviewer: "), r.reply || ""));
      speak(r.reply);
    } catch (err) { qa.append(errorBox(err)); }
  });
  const recorder = solveRecorder(mid);
  const saved = localStorage.getItem(`mock-code-${mid}`);
  const editor = codeEditor(saved || m.starter);
  const submitBtn = h("button", { class: "primary" }, "Submit");
  const abandon = h("a", { class: "link secondary", href: "#mock", onclick: async (e) => {
    e.preventDefault();
    if (!confirm("Abandon this mock? It won't be scored.")) return;
    await recorder.stop(); await api(`/api/mock/${mid}/abandon`, { method: "POST" }); showMock();
  } }, "Abandon");
  const solveArea = h("div", { hidden: m.phase !== "solve" }, h("label", {}, "Your code (think out loud; nothing runs)"), editor, submitBtn);
  let snapTimer = null;
  const begin = async () => {
    try { await recorder.start(); } catch (err) { solveArea.prepend(errorBox(err)); }
    solveArea.hidden = false; beginBtn.hidden = true;
    snapTimer = setInterval(() => {
      if (!document.body.contains(editor)) return clearInterval(snapTimer);
      localStorage.setItem(`mock-code-${mid}`, editor.value);
      api(`/api/mock/${mid}/snapshot`, { method: "POST", body: { code: editor.value } }).catch(() => {});
    }, 30000);
  };
  const beginBtn = h("button", { class: "primary", hidden: m.phase === "solve", onclick: async () => {
    await api(`/api/mock/${mid}/begin`, { method: "POST" }); begin();
  } }, "I'm ready: start solving (recording starts)");
  let submitting = false;      // the timer and a click can both fire
  const submit = async () => {
    if (submitting) return;
    submitting = true;
    submitBtn.disabled = true; submitBtn.textContent = "Submitting…";
    clearInterval(snapTimer);
    await recorder.stop();
    try {
      const s = await api(`/api/mock/${mid}/submit`, { method: "POST", body: { code: editor.value } });
      localStorage.removeItem(`mock-code-${mid}`);
      followups(s);
    } catch (err) { solveArea.append(errorBox(err)); submitting = false; submitBtn.disabled = false; submitBtn.textContent = "Submit"; }
  };
  submitBtn.onclick = submit;
  render(
    h("h1", {}, m.type === "ood" ? "OOD mock " : "Mock interview ", timer(m, (m.type === "ood" ? st.ood_minutes : st.minutes) || 45, () => { if (!solveArea.hidden) submit(); })),
    h("p", { class: "muted small" }, m.company ? `${m.company} round` : "Big-tech round"),
    statement, noTests,
    h("section", {}, h("h1", {}, "Clarifying questions"), qa, ask),
    beginBtn, solveArea, abandon,
  );
  if (m.phase === "solve") begin();   // resumed after a reload: a new recording part starts
}

function followups(m) {
  const list = h("div");
  m.followups.forEach((f, i) => {
    const heard = h("p", { class: "small muted" }, f.answer || "");
    list.append(h("section", {},
      h("h1", {}, `Follow-up ${i + 1}`),
      h("p", { class: "line" }, f.question, " ", h("button", { onclick: () => speak(f.question) }, "▶ Hear it")),
      talkButton("Answer (talk)", async (blob, ext) => {
        try { const r = await postAudio(`/api/mock/${m.id}/clip?purpose=followup&index=${i}&ext=${ext}`, blob);
              heard.textContent = (heard.textContent + " " + (r.heard || "")).trim(); }
        catch (err) { list.append(errorBox(err)); }
      }), heard));
  });
  if (m.followups.length) speak(m.followups[0].question);
  const finish = h("button", { class: "primary", onclick: async () => {
    finish.disabled = true;
    try { await api(`/api/mock/${m.id}/finish`, { method: "POST" }); waitReport(m.id); }
    catch (err) { list.append(errorBox(err)); finish.disabled = false; }
  } }, "Finish: get my report");
  render(h("h1", {}, "Follow-ups"), m.error ? h("p", { class: "notice" }, m.error) : null,
    h("p", { class: "muted small" }, "Answer out loud, like in the interview."), list, finish);
}

async function waitReport(mid) {
  render(h("h1", {}, "Scoring your mock…"),
    h("p", { class: "muted small" }, "Transcribing locally, checking the code and scoring against the rubric: about 1–3 minutes."));
  for (;;) {
    await new Promise((ok) => setTimeout(ok, 4000));
    if (!location.hash.startsWith("#mock")) return;
    const m = await api(`/api/mock/${mid}`).catch(() => null);
    if (m && m.phase === "done") return renderReport(m);
  }
}

function renderReport(m) {
  const r = m.report;
  if (!r) return render(h("h1", {}, m.title), h("p", { class: "muted" }, m.phase === "abandoned" ? "Abandoned." : "No report."));
  const t = r.tests;
  const sig = r.signals;
  const fmt = (s) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(Math.round(s) % 60).padStart(2, "0")}`;
  render(
    h("h1", {}, m.rating ? `${m.title} · ${m.rating}` : m.title),
    h("p", { class: "muted small" }, `${m.date} · ${m.kind === "human" ? "human mock · " : ""}${m.company || "big tech"}`,
      m.url ? [" · ", h("a", { class: "link", href: m.url, target: "_blank", rel: "noopener" }, "problem")] : null),
    m.error ? h("p", { class: "notice" }, m.error) : null,
    h("p", { class: "big" }, r.verdict || (m.kind === "human" ? "no verdict given" : "not scored")),
    r.summary ? h("p", { class: "line" }, r.summary) : null,
    r.axes ? h("section", {}, h("h1", {}, "Rubric"), axesOf(m).filter(([k]) => r.axes[k]).map(([k, label]) => h("div", {},
      h("p", { class: "line" }, h("b", {}, `${label}: ${r.axes[k].score}/4`)),
      h("ul", { class: "plain small" }, r.axes[k].evidence.map((e) => h("li", {}, e)))))) : null,
    r.requirements && r.requirements.length ? h("section", {}, h("h1", {}, "Interviewer's requirements"),
      h("ul", { class: "plain small" }, r.requirements.map((x) => h("li", {},
        h("b", {}, x.status === "covered" ? "✓ covered" : x.status === "partial" ? "~ partial" : "✗ missed"), ` · ${x.requirement}`,
        x.note ? h("span", { class: "muted" }, ` (${x.note})`) : null)))) : null,
    r.top_fixes.length ? h("section", {}, h("h1", {}, "Do differently next time"),
      h("ol", {}, r.top_fixes.map((x) => h("li", {}, x)))) : null,
    sig ? h("section", {}, h("h1", {}, "Facts"),
      h("ul", { class: "plain" },
        r.facts ? h("li", {}, r.facts.parses
          ? `Code parses: ${r.facts.classes.length} classes (${r.facts.classes.map((c) => c.name).join(", ") || "none"}), ${r.facts.lines} lines`
          : `Code doesn't parse: ${r.facts.error}`)
        : h("li", {}, t.ran ? `Hidden tests: ${t.passed}/${t.total} passed` : `Hidden tests not run: ${t.reason}`),
        h("li", {}, `Solve time: ${sig.solve_minutes} min · first code at ${sig.first_code_s === null ? "never" : fmt(sig.first_code_s)}`),
        h("li", {}, `Talking: ${Math.round(sig.talk_share * 100)}% of the solve time · silences ≥ 60 s: ` +
          (sig.silences.length ? sig.silences.map((g) => `${fmt(g.start)} (${g.length} s)`).join(", ") : "none"))),
      t.ran && t.passed < t.total ? h("details", {}, h("summary", {}, "Failing tests"),
        h("ul", { class: "plain small" }, t.results.filter((x) => !x.passed).slice(0, 5).map((x) =>
          h("li", {}, h("code", {}, x.args[0]), ` → ${x.error}`)))) : null) : null,
    m.followups.length ? h("section", {}, h("h1", {}, "Follow-ups"), m.followups.map((f) =>
      h("p", { class: "small" }, h("b", {}, f.question), h("span", { class: "muted" }, ` (${f.source})`), h("br"), f.answer || "(no answer)"))) : null,
    m.transcript.length ? h("details", {}, h("summary", {}, "Transcript"),
      h("pre", { class: "out small" }, m.transcript.map((s) => `[${fmt(s.start)}] ${s.who === "interviewer" ? "Interviewer" : "You"}: ${s.text}`).join("\n"))) : null,
    m.final_code ? h("details", {}, h("summary", {}, "Your code"), h("pre", { class: "out small code" }, m.final_code)) : null,
    m.reference_design ? h("details", {}, h("summary", {}, "One reference design (awesome-low-level-design; other designs are just as valid)"),
      h("pre", { class: "out small code" }, m.reference_design)) : null,
    r.log_prefill ? h("button", { class: "primary", onclick: () => {
      sessionStorage.setItem("lc-prefill", JSON.stringify(r.log_prefill)); location.hash = "#log";
    } }, "Log this mock") : null,
    h("a", { class: "link secondary", href: "#mock" }, "Back to mocks"),
  );
}

// #mock → the Mock page; #mock-<id> → that mock's report (app.js routes on the part before "-").
window.LC_ROUTES.mock = async () => {
  const mid = location.hash.slice("#mock-".length);
  if (location.hash.startsWith("#mock-") && mid) return renderReport(await api(`/api/mock/${mid}`));
  return showMock();
};
