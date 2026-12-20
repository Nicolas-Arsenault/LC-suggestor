"""Claude Code CLI integration (no API key — uses the user's CLI subscription).

How a call works
    claude -p <prompt> --output-format json --json-schema <schema> --tools "" --no-session-persistence
run from a neutral temp directory (so no project CLAUDE.md is picked up), with a timeout.
The CLI's JSON envelope is {"is_error": bool, "subtype": "success", "structured_output": {...},
"result": "<text>"}; we use `structured_output` (validated by the CLI against the schema) and
fall back to parsing `result`.

Why not --bare: it disables OAuth/keychain auth, i.e. the subscription; it'd need an API key.

Context is BOUNDED: callers pass only the specific kit docs and candidates for the task — never
the full log or the full ratings file. (The paste-code debrief and its log digest were removed on
2026-12-08 by user request.)

Failure modes → LLMError with a human-readable message (CLI missing, timeout, non-zero exit,
is_error, unparsable output). Callers degrade gracefully (form fallback, random focus picks).
Env: LC_CLAUDE_BIN (default "claude"), LC_CLAUDE_MODEL (default: the CLI's own default),
LC_CLAUDE_TIMEOUT seconds (default 120).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .patterns import PATTERNS, is_mock



class LLMError(Exception):
    """The CLI could not produce a usable answer. Message is safe to show in the UI."""


@dataclass
class ClaudeCLI:
    # read env at construction time (not import time) so tests/launchers can set it
    binary: str = field(default_factory=lambda: os.environ.get("LC_CLAUDE_BIN", "claude"))
    model: str | None = field(default_factory=lambda: os.environ.get("LC_CLAUDE_MODEL") or None)
    timeout: float = field(default_factory=lambda: float(os.environ.get("LC_CLAUDE_TIMEOUT", "120")))

    def available(self) -> bool:
        return shutil.which(self.binary) is not None

    def run_json(self, prompt: str, schema: dict) -> dict:
        """Run one non-interactive call and return the schema-shaped object."""
        exe = shutil.which(self.binary)
        if not exe:
            raise LLMError("Claude Code CLI not found on PATH — install it or use the form.")
        cmd = [exe, "-p", prompt, "--output-format", "json", "--json-schema", json.dumps(schema),
               "--tools", "", "--no-session-persistence"]
        if self.model:
            cmd += ["--model", self.model]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout,
                                  cwd=tempfile.gettempdir())
        except subprocess.TimeoutExpired as exc:
            raise LLMError(f"Claude CLI timed out after {self.timeout:.0f}s") from exc
        except OSError as exc:
            raise LLMError(f"could not start Claude CLI: {exc}") from exc
        if proc.returncode != 0:
            raise LLMError(f"Claude CLI failed (exit {proc.returncode}): {proc.stderr.strip()[-300:]}")
        return parse_envelope(proc.stdout)


def parse_envelope(stdout: str) -> dict:
    """Extract the structured object from the CLI's --output-format json envelope."""
    try:
        env = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise LLMError("Claude CLI returned non-JSON output") from exc
    if not isinstance(env, dict) or env.get("is_error") or env.get("subtype") not in (None, "success"):
        detail = env.get("result") if isinstance(env, dict) else None
        raise LLMError(f"Claude CLI reported an error: {str(detail)[:300]}")
    out = env.get("structured_output")
    if isinstance(out, dict):
        return out
    try:
        out = json.loads(env.get("result", ""))
    except (TypeError, json.JSONDecodeError) as exc:
        raise LLMError("Claude CLI answer was not the expected JSON") from exc
    if not isinstance(out, dict):
        raise LLMError("Claude CLI answer was not a JSON object")
    return out


def read_kit_doc(data_dir: Path, name: str, fallback: str) -> str:
    """Kit docs are private (git-ignored); use a short built-in fallback when absent."""
    path = data_dir / name
    return path.read_text(encoding="utf-8") if path.exists() else fallback


# ---------------------------------------------------------------- tasks

PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "kind": {"type": "string", "enum": ["core", "stretch", "redo", "drill"]},
        "solved": {"type": "boolean"},
        "wrong": {"type": "integer", "minimum": 0},
        "time": {"type": ["integer", "null"], "minimum": 0},
        "hint": {"type": "boolean"},
        "reason": {"type": "string", "enum": ["", "bugs", "pattern", "state", "slow"]},
        "topics": {"type": "array", "items": {"type": "string"}},
        "note": {"type": "string"},
        "felt": {"type": "string", "enum": ["", "easy", "ok", "hard", "struggled"]},
    },
    "required": ["name", "kind", "solved", "wrong", "time", "hint", "reason", "topics", "note", "felt"],
}

TOPIC_VOCAB = ["Arrays & hashing", "Two pointers", "Sliding window", "Prefix sum", "Difference array",
               "Binary search", "Binary search on answer", "Stack", "Heap", "Sweep", "Intervals",
               "Linked list", "Tree", "Trie", "Graph BFS/DFS", "Union-find", "Topological sort",
               "Backtracking", "1D DP", "2D DP", "Greedy", "Bit manipulation", "Design", "Sorting"]


def parse_prompt(text: str, prefill: dict) -> str:
    return f"""You convert a LeetCode practice report into a log entry. Output only the JSON object.

Field rules:
- name: the problem title (keep "<number>. Title" if given). Prefilled: {json.dumps(prefill.get('name', ''))}.
- kind: core (new, in band) | stretch (above band) | redo (re-solve of a past problem) | drill. Prefilled: {json.dumps(prefill.get('kind', 'core'))}.
- solved: did they get an accepted solution without seeing the answer?
- wrong: number of wrong submissions (0 if not mentioned).
- time: minutes spent, or null if not mentioned.
- hint: true only if they used a hint/editorial/help.
- reason (fail tag): "" if clean (solved, 0 wrong, no hint); "bugs" = execution errors (off-by-one,
  edge cases, crash); "pattern" = didn't recognize the technique/insight; "state" = misread the problem
  or wrong model/invariant/structure; "slow" = too slow / TLE / MLE / complexity.
- topics: 1-3 from this vocabulary: {", ".join(TOPIC_VOCAB)}.
- note: one or two sentences in the user's voice capturing the lesson (the signal -> technique trigger).
- felt: how it felt to them: "easy" | "ok" | "hard" | "struggled" (e.g. "it was rough", "barely got
  it" -> struggled; "tough but fine" -> hard); "" if they don't say.

Report:
\"\"\"{text.strip()[:3000]}\"\"\""""


def parse_free_text(cli: ClaudeCLI, text: str, prefill: dict | None = None) -> dict:
    """Free-text solve description → draft entry fields (NOT saved; the user confirms).

    Output is sanitized: unknown keys dropped, enums/ints coerced, prefilled name/kind/rating/url
    kept when the model leaves them empty.
    """
    if not text.strip():
        raise LLMError("describe how it went first")
    prefill = prefill or {}
    raw = cli.run_json(parse_prompt(text, prefill), PARSE_SCHEMA)
    draft = {
        "name": str(raw.get("name") or prefill.get("name") or "").strip(),
        "kind": raw.get("kind") if raw.get("kind") in ("core", "stretch", "redo", "drill") else prefill.get("kind", "core"),
        "solved": bool(raw.get("solved")),
        "wrong": max(0, int(raw.get("wrong") or 0)),
        "time": int(raw["time"]) if isinstance(raw.get("time"), (int, float)) else None,
        "hint": bool(raw.get("hint")),
        "reason": raw.get("reason") if raw.get("reason") in ("", "bugs", "pattern", "state", "slow") else "",
        "topics": [str(t) for t in (raw.get("topics") or [])][:3],
        "note": str(raw.get("note") or ""),
        "felt": raw.get("felt") if raw.get("felt") in ("", "easy", "ok", "hard", "struggled") else "",
    }
    for key in ("rating", "url"):
        if prefill.get(key) not in (None, ""):
            draft[key] = prefill[key]
    # Meta topics ("Mock") describe HOW it was practised, which free text rarely repeats:
    # keep them from the prefill (readiness criterion 5 counts entries with topic "Mock").
    meta = [t for t in prefill.get("topics") or [] if is_mock({"topics": [t]})]
    draft["topics"] = meta + [t for t in draft["topics"] if t not in meta][:3]
    return draft


PICK_SCHEMA = {
    "type": "object",
    "properties": {"slugs": {"type": "array", "items": {"type": "string"}}},
    "required": ["slugs"],
}

FILTER_FALLBACK = ("KEEP reusable interview patterns and canonical classics; DROP exotic number theory, "
                   "game theory, brainteasers, probability, and contest-specific one-off tricks.")


def pick_focus(cli: ClaudeCLI, candidates: list[dict], focus: str, k: int, filter_doc: str) -> list[str]:
    """Ask the CLI which `k` candidates (≤40, title+rating only) best drill `focus` and pass the
    interview-class rubric. Returns slugs; the caller ignores any slug not in candidates."""
    lines = "\n".join(f"{c['slug']} | {c['title']} | {round(c['rating'])}" for c in candidates)
    prompt = f"""Pick exactly {k} LeetCode problems from the candidate list that best drill the pattern
"{PATTERNS.get(focus, focus)}" and are interview-class per this rubric:

{filter_doc[:2500]}

Prefer problems where the pattern is disguised (recognition practice), spread across sub-variants,
and avoid near-duplicates. Return their slugs exactly as written.

Candidates (slug | title | rating):
{lines}"""
    return [str(s) for s in cli.run_json(prompt, PICK_SCHEMA).get("slugs", [])]


# ---------------------------------------------------------------- rating estimates (estimate.py)

ESTIMATE_SCHEMA = {
    "type": "object",
    "properties": {"ratings": {"type": "array", "items": {
        "type": "object",
        "properties": {"slug": {"type": "string"}, "rating": {"type": "number"}},
        "required": ["slug", "rating"]}}},
    "required": ["ratings"],
}


def estimate_ratings(cli: ClaudeCLI, items: list[dict], anchors: list[dict]) -> dict[str, float]:
    """Ask the CLI for zerotrac-scale ratings of `items` ({slug, title, difficulty, data}), given
    calibration `anchors` ({title, rating}). Returns {slug: rating}; only slugs that were asked
    are kept, and the caller clamps the values (estimate.clamp_cli). Raises LLMError on failure."""
    anchor_lines = "\n".join(f"{a['title']} = {a['rating']}" for a in anchors)
    lines = "\n".join(f"{i['slug']} | {i['title']} | {i['difficulty']} | data model ≈ {i['data']}"
                      for i in items)
    prompt = f"""Estimate the zerotrac rating of each LeetCode problem below. zerotrac rates problems on
the contest Elo scale (a ~1500 problem is solved by a ~1500-rated contestant half the time).

Calibration, real zerotrac ratings:
{anchor_lines}

Each line also gives a rough data-model estimate from difficulty + acceptance rate. It has a typical
error of ±175 and is least reliable for old classics (problem numbers below ~750). Judge each problem
by the insight and implementation it needs in a timed setting, not by how famous it is.

Problems (slug | title | difficulty | data estimate):
{lines}

Return one rating per slug, slugs exactly as written."""
    asked = {i["slug"] for i in items}
    out: dict[str, float] = {}
    for r in cli.run_json(prompt, ESTIMATE_SCHEMA).get("ratings", []):
        if isinstance(r, dict) and r.get("slug") in asked and isinstance(r.get("rating"), (int, float)):
            out[r["slug"]] = float(r["rating"])
    return out


# ---------------------------------------------------------------- classification (classify.py)

def _classify_schema() -> dict:
    from .taxonomy import SUBPATTERNS
    return {"type": "object", "properties": {"problems": {"type": "array", "items": {
        "type": "object",
        "properties": {"slug": {"type": "string"},
                       "subpatterns": {"type": "array", "items": {"type": "string", "enum": sorted(SUBPATTERNS)}}},
        "required": ["slug", "subpatterns"]}}},
        "required": ["problems"]}


def classify_problems(cli: ClaudeCLI, items: list[dict]) -> dict[str, list[dict]]:
    """Classify problems ({slug, title, difficulty, tags}) into 1–2 taxonomy subpatterns each.
    Returns {slug: [{"subpattern": id}]} for asked slugs only; taxonomy.valid_pairs validates ids.
    Raises LLMError on failure."""
    from .taxonomy import SUBPATTERNS
    menu = "\n".join(f"{sid} = {label}" for sid, label in SUBPATTERNS.items())
    lines = "\n".join(f"{i['slug']} | {i['title']} | {i.get('difficulty') or '?'} | tags: {', '.join(i.get('tags') or []) or '-'}"
                      for i in items)
    prompt = f"""Classify each LeetCode problem by the technique an interviewer expects in the optimal solution.
Give 1 subpattern id (2 only if the solution truly needs both, primary first), from this list only:
{menu}

Rules: classify by the core insight, not by surface tags ("array"/"string" tags say little). Use an
adhoc_observation/* id only when no named technique applies and the key is an observation. Interval
problems (merging, overlaps, rooms, scheduling by end time) belong to intervals_sweep/*, even when
LeetCode tags them only as array/sorting/greedy.

Problems (slug | title | difficulty | LeetCode tags):
{lines}

Return every slug exactly as written."""
    asked = {i["slug"] for i in items}
    out: dict[str, list[dict]] = {}
    for p in cli.run_json(prompt, _classify_schema()).get("problems", []):
        if isinstance(p, dict) and p.get("slug") in asked:
            out[p["slug"]] = [{"subpattern": s} for s in p.get("subpatterns") or [] if s in SUBPATTERNS][:2]
    return out


# ---------------------------------------------------------------- interview reports (reports.py)

REPORTS_SCHEMA = {
    "type": "object",
    "properties": {"posts": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "topic": {"type": "string"},
            "problems": {"type": "array", "items": {
                "type": "object",
                "properties": {"slug": {"type": "string"}, "problem": {"type": "string"},
                               "follow_ups": {"type": "array", "items": {"type": "string"}},
                               "round": {"type": "string"}},
                "required": ["slug", "problem", "follow_ups", "round"]}}},
        "required": ["topic", "problems"]}}},
    "required": ["posts"],
}


def extract_reports(cli: ClaudeCLI, posts: list[dict]) -> dict[str, list[dict]]:
    """Interview-experience posts → per topic: the CODING problems asked (+ follow-ups).
    `slug` must be the exact LeetCode problem when confident, else "" (reports.py validates it)."""
    body = "\n\n".join(f"=== POST {p['topic']} ({p['company']}) — {p['title']}\n{p['content']}" for p in posts)
    prompt = f"""You read software-engineering interview reports and extract the CODING questions asked.
For every post return its topic id and a list of coding problems (empty list when the post has none:
behavioral, system design only, questions about chances/compensation, etc.).
Per problem:
- slug: the LeetCode problem's URL slug (e.g. "time-based-key-value-store") ONLY when you are confident
  the question is that LeetCode problem or a trivially reworded version of it; otherwise "".
- problem: one line describing what was asked, in your words.
- follow_ups: the follow-up questions the interviewer asked, as reported (one line each; [] if none).
- round: "phone", "onsite", "oa" or "" if unclear.
Never invent problems or follow-ups that the post doesn't report.

{body}"""
    raw = cli.run_json(prompt, REPORTS_SCHEMA)
    return {str(p.get("topic")): list(p.get("problems") or []) for p in raw.get("posts") or []}


# ---------------------------------------------------------------- mock interviews (mock.py)

def _who(company: str) -> str:
    return f"a {company} software engineer interviewing a candidate" if company else \
        "a big-tech software engineer interviewing a candidate"


INTERVIEWER_SCHEMA = {"type": "object", "properties": {"reply": {"type": "string"}}, "required": ["reply"]}


def interviewer_reply(cli: ClaudeCLI, company: str, statement: str, reference: str,
                      qa: list[dict], question: str) -> str:
    """Answer a clarifying question the way a real interviewer would: facts about the problem
    (constraints, edge cases, input/output format), short, NO hints toward the solution."""
    hist = "\n".join(f"Candidate: {x['q']}\nYou: {x['a']}" for x in qa[-6:])
    prompt = f"""You are {_who(company)} in a 45-minute coding round. Answer the candidate's clarifying question
in 1-3 short spoken sentences, like a real interviewer: give facts about the problem (constraints, edge cases,
input/output format, what to return). NEVER hint at the algorithm or data structure, and never reveal the
solution; if they ask for a hint, say they should think out loud about their approach first.
If the question isn't clear (speech-to-text may garble words), ask them to rephrase.

Problem:
{statement[:6000]}

{"(Private, for answering accurately only: a reference solution)" + chr(10) + reference[:3000] if reference else ""}

Conversation so far:
{hist or "(none)"}

Candidate's question: {question}"""
    return str(cli.run_json(prompt, INTERVIEWER_SCHEMA).get("reply", "")).strip()


FOLLOWUPS_SCHEMA = {
    "type": "object",
    "properties": {"followups": {"type": "array", "items": {
        "type": "object",
        "properties": {"question": {"type": "string"}, "source": {"type": "string"}},
        "required": ["question", "source"]}}},
    "required": ["followups"],
}


def mock_followups(cli: ClaudeCLI, company: str, statement: str, code: str, reported: list[dict],
                   context: str, n: int = 2) -> list[dict]:
    """n spoken follow-ups. Sources, in order of preference (user decision 2026-12-08): follow-ups
    reported in real interviews for this problem, Claude's knowledge of the usual follow-ups, and the
    app's data (`context`: harder related subpatterns, similar problems, the user's weak spots)."""
    rep = "\n".join(f"- ({r['company']}, {r['date']}) {f}" for r in reported for f in r["follow_ups"])
    prompt = f"""You are {_who(company)}. The candidate just submitted the code below. Ask exactly {n} follow-up
questions, each 1-2 spoken sentences, the way a real interviewer would after this problem.
Choose them in this order of preference:
1. Follow-ups that were actually asked in reported interviews for this problem (listed below), adapted to the
   candidate's code. Prefer the company's own reports. Set source to "reported: <company> <date>".
2. The standard follow-ups interviewers use for this problem (complexity, edge cases, a variant, scale/streaming,
   memory limits). Set source to "common".
3. Questions that probe the related areas below. Set source to "related: <area>".
Don't ask them to write new code; these are discussion questions. Don't repeat what their code already answers.

Problem:
{statement[:5000]}

Candidate's code:
{code[:5000]}

Reported follow-ups for this problem:
{rep or "(none reported)"}

Related areas (app data):
{context or "(none)"}"""
    items = cli.run_json(prompt, FOLLOWUPS_SCHEMA).get("followups") or []
    return [{"question": str(i.get("question", "")).strip(), "source": str(i.get("source", "")).strip()[:80]}
            for i in items if str(i.get("question", "")).strip()][:n]


SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "axes": {"type": "object", "properties": {a: {"type": "object", "properties": {
            "score": {"type": "integer", "minimum": 1, "maximum": 4},
            "evidence": {"type": "array", "items": {"type": "string"}}}, "required": ["score", "evidence"]}
            for a in ("communication", "problem_solving", "coding", "verification")},
            "required": ["communication", "problem_solving", "coding", "verification"]},
        "summary": {"type": "string"},
        "top_fixes": {"type": "array", "items": {"type": "string"}},
        "fail_reason": {"type": "string", "enum": ["", "bugs", "pattern", "state", "slow"]},
    },
    "required": ["axes", "summary", "top_fixes", "fail_reason"],
}


def score_mock(cli: ClaudeCLI, rubric: str, company: str, statement: str, transcript: str, code_timeline: str,
               final_code: str, tests: str, followups: str, signals: str) -> dict:
    """Score a finished mock against the rubric. Every score must cite evidence (a timestamped quote
    or a code line). The measured facts (tests, timings) must not be contradicted."""
    prompt = f"""You are a calibrated {company or "big-tech"} interviewer writing feedback for a 45-minute coding round.
Score the candidate strictly by the rubric below. Each axis: an integer 1-4 and 1-3 pieces of evidence, each a
quote with its [mm:ss] timestamp from the transcript or a line of their code. The transcript is speech-to-text,
so ignore garbled words; judge what they meant. The MEASURED FACTS are ground truth: never contradict them.
- summary: 2-3 sentences, direct, like real interview feedback.
- top_fixes: the 3 most valuable concrete things to do differently next time.
- fail_reason (for the practice log): "" if the solution is correct and optimal and was well verified; else the
  main cause: "pattern" (didn't find the right approach), "bugs" (approach right, implementation wrong), "state"
  (misread the problem / wrong model), "slow" (correct but sub-optimal complexity or too slow to finish).

=== RUBRIC ===
{rubric[:8000]}

=== PROBLEM ===
{statement[:5000]}

=== MEASURED FACTS ===
{signals}
Hidden tests: {tests}

=== TRANSCRIPT (timestamps since the start) ===
{transcript[:30000]}

=== CODE TIMELINE (snapshots) ===
{code_timeline[:8000]}

=== FINAL CODE ===
{final_code[:6000]}

=== FOLLOW-UPS ===
{followups[:4000]}"""
    raw = cli.run_json(prompt, SCORE_SCHEMA)
    axes = {a: {"score": max(1, min(4, int((raw.get("axes") or {}).get(a, {}).get("score", 1)))),
                "evidence": [str(x)[:400] for x in ((raw.get("axes") or {}).get(a, {}).get("evidence") or [])][:3]}
            for a in ("communication", "problem_solving", "coding", "verification")}
    reason = raw.get("fail_reason") if raw.get("fail_reason") in ("", "bugs", "pattern", "state", "slow") else ""
    return {"axes": axes, "summary": str(raw.get("summary", ""))[:1500],
            "top_fixes": [str(x)[:400] for x in raw.get("top_fixes") or []][:3], "fail_reason": reason}


# ---------------------------------------------------------------- OOD / LLD (lld.py, reports.py, mocks)

LLD_REPORTS_SCHEMA = {
    "type": "object",
    "properties": {"posts": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "topic": {"type": "string"},
            "questions": {"type": "array", "items": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "bank_id": {"type": "string"},
                               "requirements": {"type": "array", "items": {"type": "string"}},
                               "follow_ups": {"type": "array", "items": {"type": "string"}},
                               "round": {"type": "string"}},
                "required": ["title", "bank_id", "requirements", "follow_ups", "round"]}}},
        "required": ["topic", "questions"]}}},
    "required": ["posts"],
}


def extract_lld_reports(cli: ClaudeCLI, posts: list[dict], bank: dict[str, str]) -> dict[str, list[dict]]:
    """Interview posts → per topic: the object-oriented / low-level design questions asked (NOT
    algorithm problems, NOT distributed system design). `bank` = {id: title} of known problems; bank_id
    must be one of those ids or "" (reports.py validates it)."""
    body = "\n\n".join(f"=== POST {p['topic']} ({p['company']}) — {p['title']}\n{p['content']}" for p in posts)
    known = "\n".join(f"- {i}: {t}" for i, t in sorted(bank.items()))
    prompt = f"""You read software-engineering interview reports and extract the OBJECT-ORIENTED / LOW-LEVEL DESIGN
questions (a.k.a. LLD, OOD, machine coding: design the classes of a parking lot, an elevator, a rate limiter
class, a file system API, …). Ignore LeetCode-style algorithm questions and high-level distributed system design
(scaling, databases, load balancers) unless the post says the round was LLD/OOD.
For every post return its topic id and its LLD questions (empty list when none). Per question:
- title: short name of what was designed (e.g. "Parking lot", "Pluggable-eviction cache").
- bank_id: the id from the list below when it is the same problem, else "".
- requirements: requirements or constraints the post says the interviewer gave (one line each; [] if none).
- follow_ups: follow-up questions reported (extensibility, concurrency, patterns, …); [] if none.
- round: "phone", "onsite", "oa" or "".
Skip a question when the post doesn't say what was designed (no "unspecified" entries).
Never invent anything the post doesn't report.

Known problems:
{known}

{body}"""
    raw = cli.run_json(prompt, LLD_REPORTS_SCHEMA)
    return {str(p.get("topic")): list(p.get("questions") or []) for p in raw.get("posts") or []}


OOD_SPEC_SCHEMA = {"type": "object", "properties": {
    "requirements": {"type": "array", "items": {"type": "string"}}}, "required": ["requirements"]}


def ood_spec(cli: ClaudeCLI, title: str, reported: list[dict]) -> list[str]:
    """The interviewer's hidden requirements for an OOD question outside the bank: 5-8 one-line
    requirements sized for a 50-minute round, grounded in what interview reports say was asked."""
    rep = "\n".join(f"- ({r['company']}, {r['date']}) " + "; ".join(r.get("requirements") or []) for r in reported[:8])
    prompt = f"""You are preparing a 50-minute object-oriented / low-level design interview: "Design {title}".
Write the interviewer's hidden requirements: 5 to 8 concrete, testable requirements of the scope a strong candidate
should elicit (actors, core use cases, rules/constraints, one concurrency or extensibility requirement).
Each requirement is ONE short sentence (at most 25 words), like "Users can cancel a booking before it starts."
Prefer what real interviews asked (reports below); keep it the size of a 50-minute round, not a full product.

Reported requirements:
{rep or "(none reported)"}"""
    reqs = cli.run_json(prompt, OOD_SPEC_SCHEMA).get("requirements") or []
    return [str(r).strip()[:240] for r in reqs if str(r).strip()][:8]


OOD_TRIM_SCHEMA = {"type": "object", "properties": {
    "keep": {"type": "array", "items": {"type": "integer"}}}, "required": ["keep"]}


def ood_trim(cli: ClaudeCLI, title: str, full: list[str], reported: list[dict], n: int = 8) -> list[str]:
    """A bank spec that is a whole product (e.g. 17 items with scale and real-time delivery) → the
    best 50-minute core. Claude returns INDICES into `full`, so it can only choose, never rewrite or
    invent. Falls back to the first n on an empty or invalid answer."""
    rep = "\n".join(f"- ({r['company']}) " + "; ".join(r.get("requirements") or []) for r in reported[:8])
    listing = "\n".join(f"{i}. {r}" for i, r in enumerate(full))
    prompt = f"""A 50-minute object-oriented design round: "Design {title}". The numbered list below is a whole
product. Choose the 5 to {n} requirements that make the best core for the round: actors, core use cases, key
rules, and at most one concurrency/extensibility item. Leave out infrastructure (scale, real-time delivery,
security, availability). Prefer what real interviews asked (reports below). Return only their numbers.

{listing}

Reported requirements:
{rep or "(none reported)"}"""
    keep = cli.run_json(prompt, OOD_TRIM_SCHEMA).get("keep") or []
    idx = sorted({int(k) for k in keep if isinstance(k, int) and 0 <= k < len(full)})[:n]
    return [full[k] for k in idx] if len(idx) >= 3 else full[:n]


def ood_interviewer_reply(cli: ClaudeCLI, company: str, title: str, requirements: list[str],
                          qa: list[dict], question: str) -> str:
    """A clarifying answer in an OOD round: consistent with the hidden spec, but never volunteering
    requirements the candidate didn't ask about, and never suggesting classes or patterns."""
    hist = "\n".join(f"Candidate: {x['q']}\nYou: {x['a']}" for x in qa[-8:])
    spec = "\n".join(f"- {r}" for r in requirements)
    prompt = f"""You are {_who(company)} in a 50-minute object-oriented design round: "Design {title}".
Answer the candidate's question in 1-3 short spoken sentences, like a real interviewer:
- Answer only what was asked, consistently with your hidden requirements below. Don't list or volunteer the other
  requirements: eliciting them is part of what you assess.
- If they ask about something your requirements don't cover, make a reasonable decision and stay consistent with
  earlier answers.
- Never suggest classes, design patterns or an approach. If asked for a hint, tell them to propose something and
  you'll react.
- If the question is unclear (speech-to-text may garble words), ask them to rephrase.

Your hidden requirements:
{spec}

Conversation so far:
{hist or "(none)"}

Candidate's question: {question}"""
    return str(cli.run_json(prompt, INTERVIEWER_SCHEMA).get("reply", "")).strip()


def ood_followups(cli: ClaudeCLI, company: str, title: str, requirements: list[str], code: str,
                  reported: list[dict], n: int = 2) -> list[dict]:
    """n spoken OOD follow-ups: reported ones first, then standard ones (extensibility, concurrency,
    a pattern's trade-off, persistence / API) adapted to the candidate's classes."""
    rep = "\n".join(f"- ({r['company']}, {r['date']}) {f}" for r in reported for f in r.get("follow_ups") or [])
    prompt = f"""You are {_who(company)} in an object-oriented design round: "Design {title}". The candidate just
submitted the classes below. Ask exactly {n} follow-up questions, each 1-2 spoken sentences, that test whether the
design absorbs change. Prefer, in order:
1. Follow-ups reported from real interviews for this problem (below), adapted to their classes; prefer the
   company's own. Set source to "reported: <company> <date>".
2. Standard LLD follow-ups: add a new type/variant without editing existing classes, concurrency (two users at the
   same time), swapping a policy/strategy, persistence or an API on top. Set source to "common".
Refer to their actual class names. These are discussion questions, not new coding tasks.

Requirements of the round:
{chr(10).join('- ' + r for r in requirements)}

Candidate's code:
{code[:6000]}

Reported follow-ups:
{rep or "(none reported)"}"""
    items = cli.run_json(prompt, FOLLOWUPS_SCHEMA).get("followups") or []
    return [{"question": str(i.get("question", "")).strip(), "source": str(i.get("source", "")).strip()[:80]}
            for i in items if str(i.get("question", "")).strip()][:n]


OOD_AXES_LLM = ("requirements", "modeling", "design", "code", "communication")

SCORE_OOD_SCHEMA = {
    "type": "object",
    "properties": {
        "axes": {"type": "object", "properties": {a: {"type": "object", "properties": {
            "score": {"type": "integer", "minimum": 1, "maximum": 4},
            "evidence": {"type": "array", "items": {"type": "string"}}}, "required": ["score", "evidence"]}
            for a in OOD_AXES_LLM}, "required": list(OOD_AXES_LLM)},
        "requirements": {"type": "array", "items": {"type": "object", "properties": {
            "requirement": {"type": "string"}, "status": {"type": "string", "enum": ["covered", "partial", "missed"]},
            "note": {"type": "string"}}, "required": ["requirement", "status", "note"]}},
        "summary": {"type": "string"},
        "top_fixes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["axes", "requirements", "summary", "top_fixes"],
}


def score_ood(cli: ClaudeCLI, rubric: str, company: str, title: str, requirements: list[str], transcript: str,
              code_timeline: str, final_code: str, facts: str, followups: str, signals: str,
              reference: str = "") -> dict:
    """Score a finished OOD mock against docs/ood_rubric.md. Every score cites evidence; measured
    facts (parse result, classes, timings) are ground truth. `reference` (a known good design, when
    the bank has one) is for calibration only: other good designs score just as well."""
    prompt = f"""You are a calibrated {company or "big-tech"} interviewer writing feedback for a 50-minute
object-oriented design round: "Design {title}". Score strictly by the rubric. Each axis: an integer 1-4 and 1-3
pieces of evidence, each a [mm:ss] transcript quote, a line of their code, or a measured fact. The transcript is
speech-to-text: ignore garbled words. The MEASURED FACTS are ground truth: never contradict them.
- requirements: for EACH hidden requirement below, whether the final design covers it ("covered", "partial",
  "missed") with a one-line note.
- summary: 2-3 direct sentences, like real interview feedback.
- top_fixes: the 3 most valuable concrete things to do differently next time.

=== RUBRIC ===
{rubric[:8000]}

=== HIDDEN REQUIREMENTS (the interviewer's spec) ===
{chr(10).join('- ' + r for r in requirements)}

=== MEASURED FACTS ===
{signals}
{facts}

=== TRANSCRIPT (timestamps since the start) ===
{transcript[:30000]}

=== CODE TIMELINE (snapshots) ===
{code_timeline[:8000]}

=== FINAL CODE ===
{final_code[:8000]}

=== FOLLOW-UPS ===
{followups[:4000]}

=== ONE REFERENCE DESIGN (calibration only; other good designs are equally valid) ===
{reference[:6000] or "(none)"}"""
    raw = cli.run_json(prompt, SCORE_OOD_SCHEMA)
    axes = {a: {"score": max(1, min(4, int((raw.get("axes") or {}).get(a, {}).get("score", 1)))),
                "evidence": [str(x)[:400] for x in ((raw.get("axes") or {}).get(a, {}).get("evidence") or [])][:3]}
            for a in OOD_AXES_LLM}
    reqs = [{"requirement": str(r.get("requirement", ""))[:240],
             "status": r.get("status") if r.get("status") in ("covered", "partial", "missed") else "missed",
             "note": str(r.get("note", ""))[:300]} for r in raw.get("requirements") or []][:12]
    return {"axes": axes, "requirements": reqs, "summary": str(raw.get("summary", ""))[:1500],
            "top_fixes": [str(x)[:400] for x in raw.get("top_fixes") or []][:3], "fail_reason": ""}
