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
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from .config import MOCK, MockConfig
from .store import load_json, save_json_atomic

PHASES = ("clarify", "solve", "followup", "scoring", "done", "abandoned")
TYPES = ("coding", "ood")                    # a record without "type" is a coding mock (before 2026-12-08)
AXES = ("communication", "problem_solving", "coding", "verification")
# OOD rubric axes (docs/ood_rubric.md)
OOD_AXES = ("requirements", "modeling", "design", "code", "communication")


def type_of(m: dict) -> str:
    return m.get("type") or "coding"


def axes_for(kind: str) -> tuple[str, ...]:
    return OOD_AXES if kind == "ood" else AXES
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


def verdict(scores: dict[str, int], axes: tuple[str, ...] = AXES) -> str:
    """Rubric thresholds (docs/mock_rubric.md, docs/ood_rubric.md: same thresholds), computed here so
    it's consistent across mocks. Any axis at 1, or a missing axis → no hire."""
    vals = [scores[a] for a in axes if a in scores]
    if len(vals) < len(axes) or min(vals) <= 1:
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
    """What the browser may see: never the reference solution or the hidden tests; for OOD, the hidden
    requirements and the reference design only once the mock is done."""
    hidden = {"reference", "asserts", "header", "entry"}
    if m.get("phase") != "done":
        hidden |= {"requirements", "reference_design"}     # OOD: the interviewer's spec stays hidden until the report
    return {k: v for k, v in m.items() if k not in hidden}


def week_key(d) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def skip_key(kind: str, d) -> str:
    """Skip-week key: the bare ISO week for coding (as stored before OOD existed), "ood:<week>" for OOD."""
    return week_key(d) if kind == "coding" else f"{kind}:{week_key(d)}"


def due(history_: list[dict], today_iso: str, cfg: MockConfig = MOCK, skipped: set[str] | None = None,
        kind: str = "coding") -> dict:
    """A suggestion, never a requirement (user, 2026-12-08: mocks are optional; human mocks count too).
    Per type (coding: per_week, OOD: ood_per_week; each counts only its own mocks). Due when fewer than
    that are finished (AI or human) this ISO week, the last of that type is ≥ min_gap_days old, and
    this week wasn't skipped for that type."""
    from datetime import date
    today = date.fromisoformat(today_iso)
    per_week = cfg.ood_per_week if kind == "ood" else cfg.per_week
    done = [m for m in history_ if m.get("phase") == "done" and type_of(m) == kind]
    week = [m for m in done if week_key(date.fromisoformat(m["date"])) == week_key(today)]
    last = max((date.fromisoformat(m["date"]) for m in done), default=None)
    gap_ok = last is None or (today - last).days >= cfg.min_gap_days
    skip = skip_key(kind, today) in (skipped or set())
    return {"due": len(week) < per_week and gap_ok and not skip, "this_week": len(week),
            "per_week": per_week, "last": last.isoformat() if last else None, "skipped": skip}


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
    kind = str(fields.get("type") or "coding")
    if kind not in TYPES:
        raise ValueError(f"type must be one of {', '.join(TYPES)}")
    axes = axes_for(kind)
    scores = {}
    for a in axes:
        v = (fields.get("scores") or {}).get(a)
        if v not in (None, ""):
            if int(v) not in (1, 2, 3, 4):
                raise ValueError(f"{a} must be 1-4")
            scores[a] = int(v)
    given = str(fields.get("verdict") or "")
    if given not in HUMAN_VERDICTS:
        raise ValueError(f"verdict must be one of {', '.join(v for v in HUMAN_VERDICTS if v)}")
    title = str(fields.get("title") or "").strip()[:200]
    return {"id": mid, "kind": "human", "type": kind, "date": d, "started_ts": now_ms, "company": company, "phase": "done",
            "title": title or "Human mock", "slug": str(fields.get("slug") or ""), "url": str(fields.get("url") or ""),
            "rating": fields.get("rating"), "pattern": None, "sub": None, "transcript": [], "followups": [],
            "error": "",
            "report": {"axes": {a: {"score": s, "evidence": []} for a, s in scores.items()} or None,
                       "verdict": given or (verdict(scores, axes) if len(scores) == len(axes) else None),
                       "summary": str(fields.get("notes") or "")[:3000], "top_fixes": [],
                       "tests": {"ran": False, "reason": "human mock", "passed": 0, "total": 0, "results": []},
                       "signals": None, "fail_reason": ""}}


# ------------------------------------------------------------------ OOD mocks

@dataclass(frozen=True)
class OodCandidate:
    key: str               # bank id, or "report:<normalized title>" for a question outside the bank
    title: str
    weight_reports: float  # reports in the window (× 2 within the recent window); company-filtered
    in_bank: bool


_PLACEHOLDER = re.compile(r"unspecified|not specified|unknown|own project|code review", re.I)
_TITLE_FILLER = {"design", "designing", "a", "an", "the", "lld", "ood", "system", "class", "low", "level"}


def norm_title(t: str) -> str:
    """Report question title → key for grouping the same question across reports
    ("Design a Rate Limiter" and "rate limiter system" → "rate limiter")."""
    words = re.sub(r"[^a-z0-9 ]+", " ", t.lower()).split()
    return " ".join(w for w in words if w not in _TITLE_FILLER)


def ood_candidates(bank: dict[str, dict], questions: list[dict], today, company: str = "",
                   cfg: MockConfig = MOCK) -> list[OodCandidate]:
    """Bank problems, plus questions outside the bank reported ≥ ood_min_reports times. Report weight:
    1 per report within ood_report_days, 2 within ood_recent_days (only `company`'s when given)."""
    from datetime import date as _date
    w: dict[str, float] = {}
    titles: dict[str, str] = {}
    counts: dict[str, int] = {}
    for q in questions:
        if company and q["company"] != company:
            continue
        age = (today - _date.fromisoformat(q["date"])).days
        if age > cfg.ood_report_days:
            continue
        if not q.get("bank_id") and _PLACEHOLDER.search(q["title"]):
            continue                                   # "LLD (problem not specified)" isn't a question
        key = q["bank_id"] if q.get("bank_id") in bank else f"report:{norm_title(q['title'])}"
        if key == "report:":
            continue
        w[key] = w.get(key, 0.0) + (2.0 if age <= cfg.ood_recent_days else 1.0)
        counts[key] = counts.get(key, 0) + 1
        titles.setdefault(key, q["title"])
    out = [OodCandidate(i, p["title"], w.get(i, 0.0), True) for i, p in bank.items()]
    out += [OodCandidate(k, titles[k], w[k], False) for k in w
            if k.startswith("report:") and counts[k] >= cfg.ood_min_reports]
    return out


def choose_ood(cands: list[OodCandidate], done_keys: set[str], rng: random.Random) -> OodCandidate | None:
    """Weighted draw: 1 + report weight; problems from finished OOD mocks are excluded."""
    pool = [c for c in cands if c.key not in done_keys]
    if not pool:
        return None
    return rng.choices(pool, weights=[1.0 + c.weight_reports for c in pool])[0]


def ood_facts(code: str) -> dict:
    """Measured facts about submitted OOD code (via ast; nothing runs): parses or not, classes with
    bases / methods / abstract methods / enum flag, which other classes each class uses
    (composition / association), and the size. A syntax error is a fact, never a crash."""
    import ast
    lines = len([l for l in code.splitlines() if l.strip() and not l.strip().startswith("#")])
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {"parses": False, "error": f"line {exc.lineno}: {exc.msg}", "classes": [], "lines": lines}
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    names = {c.name for c in classes}

    def base_name(b) -> str:
        return b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else ast.unparse(b))

    out = []
    for c in classes:
        bases = [base_name(b) for b in c.bases]
        methods = [f for f in c.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]
        abstract = [f.name for f in methods if any(base_name(d) == "abstractmethod" for d in f.decorator_list)]
        uses = sorted({n.id for n in ast.walk(c) if isinstance(n, ast.Name) and n.id in names and n.id != c.name}
                      - set(bases))
        out.append({"name": c.name, "bases": bases, "methods": [f.name for f in methods], "abstract": abstract,
                    "enum": any(b in ("Enum", "IntEnum", "StrEnum", "Flag") for b in bases), "uses": uses})
    return {"parses": True, "error": "", "classes": out, "lines": lines}


def ood_facts_text(f: dict) -> str:
    if not f["parses"]:
        return f"The code does NOT parse ({f['error']}); {f['lines']} code lines."
    if not f["classes"]:
        return f"No classes defined; {f['lines']} code lines."
    rows = []
    for c in f["classes"]:
        kind = "enum" if c["enum"] else ("abstract class" if c["abstract"] else "class")
        rows.append(f"- {kind} {c['name']}" + (f"({', '.join(c['bases'])})" if c["bases"] else "")
                    + (f": methods {', '.join(c['methods'])}" if c["methods"] else ": no methods")
                    + (f"; uses {', '.join(c['uses'])}" if c["uses"] else ""))
    return f"The code parses; {len(f['classes'])} classes, {f['lines']} code lines:\n" + "\n".join(rows)
