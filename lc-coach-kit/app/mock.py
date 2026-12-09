"""Voice mock interviews (user decisions 2026-12-08): problem choice, the record, measured signals.

Flow (driven by service.Coach + the Mock page):
  clarify → solve → followup → scoring → done
- clarify: the statement is shown; push-to-talk questions are answered by the CLI "interviewer".
- solve: the mic records continuously (chunks appended to data/mocks/<id>/main.webm); the code is
  snapshotted every ~30 s; nothing runs (like a real round). Submit or auto-submit at MockConfig.minutes.
- followup: MockConfig.followups spoken questions, answered by push-to-talk.
- scoring: transcribe (speech.py), hidden tests (runner.run_asserts on LeetCodeDataset asserts),
  measured signals (here), CLI scoring against docs/mock_rubric.md → report; audio deleted.

Problem choice (choose_problem): only problems in LeetCodeDataset (statement + verified tests;
~85–90% of big-tech heat). Weight = heat (all big tech, or ONE company when the user names one)
× 2 when it appears in recent interview reports (reports.py) × 2 when its pattern isn't passing
× 2 when its subpattern is an uncovered key one. Filters: never attempted / served / imported /
mocked, interview-class, rating in the band (widened by 100 twice if empty), MEDIUM (HARD too once
the bar is ≥ 1850), no pattern from the last MockConfig.recent_patterns mocks.
"""

from __future__ import annotations

import json
import random
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from .config import MOCK, MockConfig
from .store import load_json, save_json_atomic

PHASES = ("clarify", "solve", "followup", "scoring", "done", "abandoned")
AXES = ("communication", "problem_solving", "coding", "verification")
VERDICTS = ((3.5, "strong hire"), (3.0, "hire"), (2.5, "lean hire"), (2.0, "lean no hire"))


@dataclass(frozen=True)
class Candidate:
    slug: str
    title: str
    rating: float
    difficulty: str        # Easy / Medium / Hard (dataset)
    heat: float            # all big tech, or the chosen company
    reports: int           # recent interview reports naming it (chosen company only, if any)
    pattern: str | None
    sub: str | None


def choose_problem(cands: list[Candidate], band: list[int], weak_patterns: set[str], uncovered: set[str],
                   recent_patterns: list[str], rng: random.Random) -> Candidate | None:
    """Weighted draw (see module doc). `cands` are already filtered for repeats / class / dataset."""
    low, high = band
    diffs = {"Medium"} | ({"Hard"} if high >= 1850 else set())
    recent = {p for p in recent_patterns if p}          # an unclassified past mock blocks nothing
    pool = [c for c in cands if c.difficulty in diffs and (c.heat > 0 or c.reports) and c.pattern not in recent]
    for widen in (0, 100, 200):
        inband = [c for c in pool if low - widen <= c.rating <= high + widen]
        if inband:
            break
    else:
        return None

    def w(c: Candidate) -> float:
        x = max(c.heat, 0.05)                 # a reported-but-unlisted problem still gets a chance
        x *= 2 if c.reports else 1
        x *= 2 if c.pattern in weak_patterns else 1
        x *= 2 if c.sub in uncovered else 1
        return x
    return rng.choices(inband, weights=[w(c) for c in inband])[0]


def verdict(scores: dict[str, int]) -> str:
    """Rubric thresholds (docs/mock_rubric.md), computed here so it's consistent across mocks."""
    vals = [scores[a] for a in AXES if a in scores]
    if len(vals) < len(AXES) or min(vals) <= 1:
        return "no hire"
    avg = sum(vals) / len(vals)
    return next((v for t, v in VERDICTS if avg >= t), "no hire")


def signals(transcript: list[dict], snapshots: list[dict], starter: str, solve_start_s: float,
            submit_s: float, silence_s: float = 60.0) -> dict:
    """Measured facts (seconds since the mock started):
    - first_code_s: first snapshot whose code differs from the starter (None: never)
    - silences: gaps ≥ silence_s with no speech during solve (start, length)
    - talk_share: share of the solve time with speech
    - solve_minutes: solve start → submit"""
    norm = " ".join(starter.split())
    first = next((s["t"] for s in snapshots if " ".join(s["code"].split()) not in ("", norm)), None)
    segs = sorted((s for s in transcript if s["end"] >= solve_start_s and s.get("who", "candidate") == "candidate"),
                  key=lambda s: s["start"])
    gaps, cur = [], solve_start_s
    spoken = 0.0
    for s in segs:            # intervals may overlap: count each second of speech once
        a, b = max(s["start"], solve_start_s), min(s["end"], submit_s)
        if a - cur >= silence_s:
            gaps.append({"start": round(cur), "length": round(a - cur)})
        if b > max(a, cur):
            spoken += b - max(a, cur)
        cur = max(cur, b)
    if submit_s - cur >= silence_s:
        gaps.append({"start": round(cur), "length": round(submit_s - cur)})
    span = max(1.0, submit_s - solve_start_s)
    return {"first_code_s": None if first is None else round(first), "silences": gaps,
            "talk_share": round(min(1.0, spoken / span), 2), "solve_minutes": round(span / 60, 1)}


def speech_seconds(text: str, words_per_s: float = 2.5) -> float:
    """How long speechSynthesis takes to say `text` (≈150 words/min) plus a second of lead-in."""
    return round(len(text.split()) / words_per_s + 1.0, 1)


def drop_overlapping(segments: list[dict], windows: list[list[float]]) -> list[dict]:
    """Recording segments whose midpoint is inside a window (a push-to-talk clip, or the interviewer
    speaking through the speakers) are duplicates or not the candidate: drop them."""
    def inside(s: dict) -> bool:
        mid = (s["start"] + s["end"]) / 2
        return any(a <= mid <= b for a, b in windows)
    return [s for s in segments if not inside(s)]


def fmt_ts(sec: float) -> str:
    return f"{int(sec // 60):02d}:{int(sec % 60):02d}"


def transcript_text(transcript: list[dict]) -> str:
    return "\n".join(f"[{fmt_ts(s['start'])}] ({s.get('who', 'candidate')}) {s['text']}" for s in transcript)


# ------------------------------------------------------------------ storage (data/mocks/<id>/mock.json)

def new_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def mock_dir(root: Path, mid: str) -> Path:
    if not mid.replace("-", "").isalnum():          # ids are generated here; refuse path tricks
        raise KeyError(mid)
    return root / mid


def save(root: Path, m: dict) -> None:
    d = mock_dir(root, m["id"])
    d.mkdir(parents=True, exist_ok=True)
    save_json_atomic(d / "mock.json", m)


def load(root: Path, mid: str) -> dict:
    p = mock_dir(root, mid) / "mock.json"
    if not p.exists():
        raise KeyError(mid)
    return load_json(p)


def history(root: Path) -> list[dict]:
    """Every mock, newest first (the full records)."""
    if not root.exists():
        return []
    out = []
    for d in root.iterdir():
        p = d / "mock.json"
        if p.exists():
            try:
                out.append(json.loads(p.read_text()))
            except json.JSONDecodeError:
                continue
    return sorted(out, key=lambda m: m["started_ts"], reverse=True)


def public(m: dict) -> dict:
    """What the browser may see: never the reference solution or the hidden tests."""
    hidden = {"reference", "asserts", "header", "entry"}
    return {k: v for k, v in m.items() if k not in hidden}


def week_key(d) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def due(history_: list[dict], today_iso: str, cfg: MockConfig = MOCK, skipped: set[str] | None = None) -> dict:
    """A suggestion, never a requirement (user, 2026-12-08: mocks are optional; human mocks count too).
    Due when < per_week finished mocks (AI or human) this ISO week, the last is ≥ min_gap_days old,
    and this week wasn't skipped."""
    from datetime import date
    today = date.fromisoformat(today_iso)
    done = [m for m in history_ if m.get("phase") == "done"]
    week = [m for m in done if week_key(date.fromisoformat(m["date"])) == week_key(today)]
    last = max((date.fromisoformat(m["date"]) for m in done), default=None)
    gap_ok = last is None or (today - last).days >= cfg.min_gap_days
    skip = week_key(today) in (skipped or set())
    return {"due": len(week) < cfg.per_week and gap_ok and not skip, "this_week": len(week),
            "per_week": cfg.per_week, "last": last.isoformat() if last else None, "skipped": skip}


HUMAN_VERDICTS = ("strong hire", "hire", "lean hire", "lean no hire", "no hire", "")


def human_record(fields: dict, mid: str, now_ms: int, today_iso: str, companies: tuple[str, ...]) -> dict:
    """A mock done with a person (not this app): what they told you, stored like an AI mock so it
    counts toward the weekly cadence, the history and the graphs. Scores are optional (1–4 per axis).
    Raises ValueError on bad input."""
    from datetime import date
    d = str(fields.get("date") or today_iso)
    date.fromisoformat(d)                                   # ValueError if malformed
    company = str(fields.get("company") or "")
    if company and company not in companies:
        raise ValueError(f"unknown company {company!r}")
    scores = {}
    for a in AXES:
        v = (fields.get("scores") or {}).get(a)
        if v not in (None, ""):
            if int(v) not in (1, 2, 3, 4):
                raise ValueError(f"{a} must be 1-4")
            scores[a] = int(v)
    given = str(fields.get("verdict") or "")
    if given not in HUMAN_VERDICTS:
        raise ValueError(f"verdict must be one of {', '.join(v for v in HUMAN_VERDICTS if v)}")
    title = str(fields.get("title") or "").strip()[:200]
    return {"id": mid, "kind": "human", "date": d, "started_ts": now_ms, "company": company, "phase": "done",
            "title": title or "Human mock", "slug": str(fields.get("slug") or ""), "url": str(fields.get("url") or ""),
            "rating": fields.get("rating"), "pattern": None, "sub": None, "transcript": [], "followups": [],
            "error": "",
            "report": {"axes": {a: {"score": s, "evidence": []} for a, s in scores.items()} or None,
                       "verdict": given or (verdict(scores) if len(scores) == len(AXES) else None),
                       "summary": str(fields.get("notes") or "")[:3000], "top_fixes": [],
                       "tests": {"ran": False, "reason": "human mock", "passed": 0, "total": 0, "results": []},
                       "signals": None, "fail_reason": ""}}
