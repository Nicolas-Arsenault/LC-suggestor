"""Contest log for the Knight push (user decision 2026-12-17): data/contests.json, git-ignored.

Why a separate file: LeetCode's Knight badge depends on the contest rating, which practice can't move,
and fresh contest questions have no published rating, so counting them in lc-log.json would skew the
pattern ratings. Contest results therefore never touch pattern ratings, the band or readiness.

Schema: {"version": 1, "contests": [contest]}, contest =
    {id, ts (epoch ms, logged at), date (YYYY-MM-DD), name, kind: live|virtual,
     rating_after: int | null (live only), questions: [question × 4]}
question = {slug ("" = not given), title, url, solved, minutes: int | null (spent on it), wrong, reason}

What it feeds:
- `seed_items`: the first unsolved question of each contest, due the next day (queue.build_queue seeds).
- `slugs`: every linked question; the service marks them served, so they never come back as "new".
- `summary`: the Knight section on Today and the Contest page.

Everything but load/save is pure. Failure mode: StoreError on invalid input or an unreadable file;
nothing is written then.
"""

from __future__ import annotations

import statistics
from datetime import date, timedelta
from pathlib import Path

from .config import KNIGHT, KnightConfig
from .patterns import RatingsIndex, normalize_slug
from .store import VALID_REASONS, StoreError, load_json, save_json_atomic

QUESTIONS = 4
KINDS = ("live", "virtual")
MAX_RATING = 5000   # sanity bound for typos, well above any real contest rating
CONTEST_FIELDS = frozenset({"date", "name", "kind", "rating_after", "questions"})
QUESTION_FIELDS = frozenset({"url", "solved", "minutes", "wrong", "reason"})


def load(path: Path) -> list[dict]:
    """Every logged contest; a missing file means none yet."""
    if not path.exists():
        return []
    doc = load_json(path)
    if not isinstance(doc, dict) or not isinstance(doc.get("contests"), list):
        raise StoreError(f"{path} has no contest list")
    return doc["contests"]


def save(path: Path, contests: list[dict]) -> None:
    save_json_atomic(path, {"version": 1, "contests": contests})


def _count(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StoreError(f"{what} must be a whole number, 0 or more")
    return value


def _question(raw, n: int, index: RatingsIndex | None) -> dict:
    if not isinstance(raw, dict):
        raise StoreError(f"Q{n} must be an object")
    if set(raw) - QUESTION_FIELDS:
        raise StoreError(f"Q{n}: unknown fields {sorted(set(raw) - QUESTION_FIELDS)}")
    solved = raw.get("solved", False)
    if not isinstance(solved, bool):
        raise StoreError(f"Q{n}: solved must be true or false")
    reason = raw.get("reason", "")
    if reason not in VALID_REASONS:
        raise StoreError(f"Q{n}: reason {reason!r} not in {sorted(VALID_REASONS)}")
    minutes = raw.get("minutes")
    text = str(raw.get("url") or "").strip()
    slug = title = ""
    if text:
        slug, matched = normalize_slug(text, "", index)
        if not matched:
            raise StoreError(f"Q{n}: paste the question's LeetCode link")
        hit = index.by_slug.get(slug) if index else None
        title = hit["title"] if hit else slug.replace("-", " ").title()
    return {"slug": slug, "title": title, "url": f"https://leetcode.com/problems/{slug}/" if slug else "",
            "solved": solved, "minutes": None if minutes is None else _count(minutes, f"Q{n} minutes"),
            "wrong": _count(raw.get("wrong", 0), f"Q{n} wrong attempts"), "reason": reason}


def check_rating(rating, kind: str) -> int | None:
    """The rating after a contest: None (not out yet), or 1..MAX_RATING for a live one."""
    if rating is None:
        return None
    if kind == "virtual":
        raise StoreError("a virtual contest doesn't change your rating: leave it empty")
    if not 0 < _count(rating, "rating") <= MAX_RATING:
        raise StoreError(f"rating must be between 1 and {MAX_RATING}")
    return rating


def first_unsolved(contest: dict) -> dict | None:
    return next((q for q in contest["questions"] if not q["solved"]), None)


def build(fields: dict, existing: list[dict], today: date, now_ms: int, new_id: str,
          index: RatingsIndex | None = None) -> dict:
    """Validate the form's fields → a full contest record. Raises StoreError on anything doubtful.

    The first unsolved question needs a link (it becomes a re-solve); other links are optional. Virtual
    contests can't carry a rating: LeetCode doesn't rate them.
    """
    if set(fields) - CONTEST_FIELDS:
        raise StoreError(f"unknown fields {sorted(set(fields) - CONTEST_FIELDS)}")
    name = str(fields.get("name") or "").strip()
    if not name:
        raise StoreError("contest name is required")
    try:
        day = date.fromisoformat(fields.get("date") or today.isoformat())
    except (TypeError, ValueError) as exc:
        raise StoreError(f"date must be YYYY-MM-DD, got {fields.get('date')!r}") from exc
    if day > today:
        raise StoreError("the contest date is in the future")
    kind = fields.get("kind", "live")
    if kind not in KINDS:
        raise StoreError(f"kind {kind!r} not in {list(KINDS)}")
    rating = check_rating(fields.get("rating_after"), kind)
    raw = fields.get("questions")
    if not isinstance(raw, list) or len(raw) != QUESTIONS:
        raise StoreError(f"a contest has {QUESTIONS} questions")
    questions = [_question(q, i, index) for i, q in enumerate(raw, 1)]
    given = [q["slug"] for q in questions if q["slug"]]
    if len(given) != len(set(given)):
        raise StoreError("the same question is linked twice")
    if kind == "live" and any(c["kind"] == "live" and c["name"].lower() == name.lower() for c in existing):
        raise StoreError(f"{name} is already logged")
    contest = {"id": new_id, "ts": now_ms, "date": day.isoformat(), "name": name, "kind": kind,
               "rating_after": rating, "questions": questions}
    todo = first_unsolved(contest)
    if todo and not todo["slug"]:
        raise StoreError(f"add the link of Q{questions.index(todo) + 1}: it's your first unsolved question, "
                         "so it comes back as a re-solve")
    return contest


def seed_items(contests: list[dict]) -> list[dict]:
    """queue.build_queue seeds: each contest's first unsolved question, due the next day."""
    out = []
    for c in contests:
        q = first_unsolved(c)
        if q:
            out.append({"slug": q["slug"], "name": q["title"], "source": "contest", "reason": q["reason"],
                        "since": c["date"],
                        "due": (date.fromisoformat(c["date"]) + timedelta(days=1)).isoformat()})
    return out


def slugs(contests: list[dict]) -> set[str]:
    return {q["slug"] for c in contests for q in c["questions"] if q["slug"]}


def q12_minutes(contest: dict) -> int | None:
    """Minutes spent on Q1 + Q2, when both were solved and timed."""
    two = contest["questions"][:2]
    return sum(q["minutes"] for q in two) if all(q["solved"] and q["minutes"] is not None for q in two) else None


def summary(contests: list[dict], today: date, cfg: KnightConfig = KNIGHT) -> dict:
    """Knight progress. `rating` = after the latest live contest that has one, else cfg.start_rating.
    Averages cover live contests only, the ones that count.
    `history` = rating after each live contest that has one, oldest first (Today sparkline, Contest chart)."""
    newest = sorted(contests, key=lambda c: (c["date"], c["ts"]), reverse=True)
    live = [c for c in newest if c["kind"] == "live"]
    rating = next((c["rating_after"] for c in live if c["rating_after"] is not None), cfg.start_rating)
    days = (today - date.fromisoformat(live[0]["date"])).days if live else None
    q12 = [m for c in live if (m := q12_minutes(c)) is not None]
    return {
        "enabled": cfg.enabled, "rating": rating, "target": cfg.target_rating,
        "to_go": max(0, cfg.target_rating - rating),
        "live_count": len(live), "virtual_count": len(newest) - len(live),
        "days_since_live": days, "remind": days is None or days >= cfg.remind_days,
        "checkpoint": cfg.checkpoint_contests, "checkpoint_reached": len(live) >= cfg.checkpoint_contests,
        "avg_solved": round(statistics.mean(sum(q["solved"] for q in c["questions"]) for c in live), 1) if live else None,
        "median_q12": round(statistics.median(q12)) if q12 else None,
        "history": [{"date": c["date"], "rating": c["rating_after"]}
                    for c in reversed(live) if c["rating_after"] is not None],
    }


def view(contests: list[dict], today: date, cfg: KnightConfig = KNIGHT) -> dict:
    """Contest page: the summary + history, newest first."""
    newest = sorted(contests, key=lambda c: (c["date"], c["ts"]), reverse=True)
    return {"summary": summary(contests, today, cfg),
            "contests": [{**c, "solved_count": sum(q["solved"] for q in c["questions"]),
                          "q12_minutes": q12_minutes(c)} for c in newest]}
