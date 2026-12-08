"""Claude Code CLI integration (no API key — uses the user's CLI subscription).

How a call works
    claude -p <prompt> --output-format json --json-schema <schema> --tools "" --no-session-persistence
run from a neutral temp directory (so no project CLAUDE.md is picked up), with a timeout.
The CLI's JSON envelope is {"is_error": bool, "subtype": "success", "structured_output": {...},
"result": "<text>"}; we use `structured_output` (validated by the CLI against the schema) and
fall back to parsing `result`.

Why not --bare: it disables OAuth/keychain auth, i.e. the subscription; it'd need an API key.

Context is BOUNDED: callers pass a digest (see build_digest) plus only the specific kit docs and
candidates for the task — never the full log or the full ratings file.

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
from datetime import date
from pathlib import Path

from .patterns import PATTERNS
from .queue import QueueItem
from .state import CoachState
from .stats import RateResult, newest_first, pattern_stats, trailing_clean_rate

DIGEST_MAX_CHARS = 4000
RECENT_LINES = 15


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


# ---------------------------------------------------------------- digest

def _entry_line(e: dict) -> str:
    if e["solved"] and not e["wrong"] and not e["hint"] and not e["reason"]:
        outcome = "clean"
    elif e["solved"]:
        outcome = f"solved-messy({e['reason'] or str(e['wrong']) + ' wrong'})"
    else:
        outcome = f"MISS({e['reason'] or 'untagged'})"
    topics = ",".join(e["topics"]) or "-"
    return f"{e['date']} {e['kind']} {e['rating'] or '?'} {e['name'][:60]} [{topics}] {outcome}"


def build_digest(entries: list[dict], live: list[dict], state: CoachState,
                 due: list[QueueItem], today: date, max_chars: int = DIGEST_MAX_CHARS,
                 skills: dict | None = None) -> str:
    """Bounded summary for any CLI call: band/focus, live per-pattern rates, last 15 entries as
    one-liners, top due re-solves. Hard-capped at max_chars (truncated with a marker)."""
    t: RateResult = trailing_clean_rate(live)
    lines = [f"Band {state.band[0]}-{state.band[1]}; focus {PATTERNS.get(state.focus, state.focus)}; "
             f"trailing cold-clean {t.clean}/{t.total}."]
    if skills:
        weakest = sorted(skills.values(), key=lambda s: -s.priority)[:8]
        lines.append(f"Pattern ratings vs bar {state.band[1]} (weakest first): " + "; ".join(
            f"{s.label} {round(s.rating)} ({s.attempts})" for s in weakest))
    ps = sorted(pattern_stats(live, today).values(), key=lambda s: -(s.weighted_fail_rate or 0))
    if ps:
        lines.append("Live pattern fail-rates: " + "; ".join(
            f"{PATTERNS.get(s.pattern, s.pattern)} {s.fails}/{s.attempts}" for s in ps[:8]))
    lines.append(f"Last {RECENT_LINES} attempts (newest first):")
    lines += ["- " + _entry_line(e) for e in newest_first(entries)[:RECENT_LINES]]
    if due:
        lines.append("Due re-solves: " + "; ".join(f"{i.name} (missed {i.misses}x)" for i in due[:5]))
    text = "\n".join(lines)
    return text if len(text) <= max_chars else text[: max_chars - 15] + "\n…[truncated]"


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


# ---------------------------------------------------------------- debrief (M8)

BUCKETS = ["reading", "execution", "complexity", "recognition", "knowledge"]
# Debrief bucket → lc-log.json `reason` (schema has no "knowledge" tag; a knowledge gap is logged
# as "pattern" — the technique wasn't available to recognize).
BUCKET_TO_REASON = {"reading": "state", "execution": "bugs", "complexity": "slow",
                    "recognition": "pattern", "knowledge": "pattern"}

DEBRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "root_cause": {"type": "string"},
        "fix": {"type": "string"},
        "trigger": {"type": "string"},
        "bucket": {"type": "string", "enum": BUCKETS},
        "matched_reframe": {"type": "string"},
        "new_reframe": {"type": "string"},
    },
    "required": ["root_cause", "fix", "trigger", "bucket", "matched_reframe", "new_reframe"],
}

METHOD_FALLBACK = ("Workflow: model-read; state plan + invariant; disqualify-the-tool; code to the invariant; "
                   "trace n=1 and an adversarial case before submitting; on WA reproduce, don't guess.")
LIBRARY_FALLBACK = "(no recognition library yet)"


def debrief_prompt(method: str, library: str, digest: str, problem: str, code: str, stuck: str) -> str:
    return f"""You are my LeetCode coach. Give a specific, honest debrief in the house style below —
no generic praise, no full solution dump. Use my history to spot repeated mistakes.

=== HOUSE METHOD (follow it) ===
{method}

=== RECOGNITION LIBRARY (canonical signal -> reframe entries) ===
{library}

=== MY RECENT HISTORY (digest) ===
{digest}

=== THIS ATTEMPT ===
Problem: {problem.strip()[:200] or "(not given)"}
Where I got stuck:
{stuck.strip()[:2000]}
My code:
{code.strip()[:6000]}

Answer fields:
- root_cause: the REAL root cause (which workflow step failed / which invariant broke), 1-3 sentences.
- fix: the concrete fix or correct approach, short; reference my code.
- trigger: ONE line "signal -> technique" I can recognize cold next time.
- bucket: reading | execution | complexity | recognition | knowledge.
- matched_reframe: the library entry this matches, quoted briefly, or "" if none.
- new_reframe: if this is a reframe NOT in the library, one line in the library's
  "**signal** -> **reframe** (why)" style; else ""."""


def debrief(cli: ClaudeCLI, method: str, library: str, digest: str,
            problem: str, code: str, stuck: str) -> dict:
    """Run a debrief; returns the sanitized fields + the lc-log reason for the bucket."""
    if not (code.strip() or stuck.strip()):
        raise LLMError("paste your code or describe where you got stuck")
    raw = cli.run_json(debrief_prompt(method, library, digest, problem, code, stuck), DEBRIEF_SCHEMA)
    bucket = raw.get("bucket") if raw.get("bucket") in BUCKETS else "recognition"
    out = {k: str(raw.get(k) or "").strip() for k in
           ("root_cause", "fix", "trigger", "matched_reframe", "new_reframe")}
    out["bucket"] = bucket
    out["reason"] = BUCKET_TO_REASON[bucket]
    return out
