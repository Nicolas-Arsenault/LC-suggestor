"""Contest log: data/contests.json, git-ignored (v1 2026-12-17, v2 2026-12-19).

Why a separate file: the Knight badge depends on the contest rating, which practice can't move, and
fresh contest questions have no published rating, so contests are kept apart from lc-log.json.

Schema v2: {"version": 2, "contests": [contest]}, contest =
    {id, ts (epoch ms, logged at), date (YYYY-MM-DD), name, kind: weekly|biweekly|virtual,
     rating_before: int | null, rating_after: int | null (both live only), questions: [question × 4]}
question = {slug ("" = not given), title, url, solved, minutes: int | null (spent on it), wrong, reason,
            upsolved: bool, upsolved_date: YYYY-MM-DD | null, subpatterns: [taxonomy sub id]}

"Live" = weekly or biweekly (rated). `rating_before` defaults to the previous live contest's
`rating_after` when the form leaves it empty.

Upsolving (user decision 2026-12-19): EVERY unsolved question needs its link and becomes a spaced
re-solve due the next day (`seed_items`). A question counts as upsolved when it was ticked by hand
(`upsolved`) or when lc-log.json has a solved entry for it on/after the contest date (`upsolve_status`,
derived at view time, so logging the re-solve is enough).

Migration (`upgrade`): v1 had kind live|virtual and no upsolve/tag fields. live → biweekly when the name
says "biweekly", else weekly; missing fields get defaults. `migrate_file` writes the upgraded file back
once, after copying the old one to data/backups (store.ensure_backup).

Everything but load/save/migrate_file is pure. Failure mode: StoreError on invalid input or an
unreadable file; nothing is written then.
"""

from __future__ import annotations

import statistics
from datetime import date, timedelta
from pathlib import Path

from .config import KNIGHT, KnightConfig
from .patterns import RatingsIndex, normalize_slug
from .store import VALID_REASONS, StoreError, ensure_backup, load_json, save_json_atomic
from .taxonomy import SUBPATTERNS

VERSION = 2
QUESTIONS = 4
KINDS = ("weekly", "biweekly", "virtual")
LIVE_KINDS = ("weekly", "biweekly")
MAX_RATING = 5000   # sanity bound for typos, well above any real contest rating
MAX_TAGS = 3        # subpatterns per question
CONTEST_FIELDS = frozenset({"date", "name", "kind", "rating_before", "rating_after", "questions"})
QUESTION_FIELDS = frozenset({"url", "solved", "minutes", "wrong", "reason", "upsolved", "upsolved_date",
                             "subpatterns"})
QUESTION_PATCH_FIELDS = frozenset({"upsolved", "upsolved_date", "subpatterns"})
MISSING = object()  # "field not sent" (service.rate_contest), distinct from an explicit null


def is_live(contest: dict) -> bool:
    return contest["kind"] in LIVE_KINDS


# ---------- load / migrate / save ----------

def upgrade(doc: dict) -> tuple[dict, bool]:
    """Bring a loaded document to the current schema. Returns (doc, changed). Pure (copies)."""
    if not isinstance(doc, dict) or not isinstance(doc.get("contests"), list):
        raise StoreError("contests file has no contest list")
    if doc.get("version") == VERSION:
        return doc, False
    out = []
    for c in doc["contests"]:
        c = dict(c)
        if c.get("kind") == "live" or c.get("kind") not in KINDS:
            c["kind"] = "biweekly" if "biweekly" in str(c.get("name", "")).lower() else "weekly"
        c.setdefault("rating_before", None)
        c.setdefault("rating_after", None)
        c["questions"] = [{**q, "upsolved": q.get("upsolved", False), "upsolved_date": q.get("upsolved_date"),
                           "subpatterns": list(q.get("subpatterns") or [])} for q in c.get("questions", [])]
        out.append(c)
    return {"version": VERSION, "contests": out}, True


def load(path: Path) -> list[dict]:
    """Every logged contest, upgraded in memory; a missing file means none yet."""
    if not path.exists():
        return []
    return upgrade(load_json(path))[0]["contests"]


def migrate_file(path: Path, backup_dir: Path, today: date) -> bool:
    """Upgrade the file on disk once (backup first). Returns True when it was rewritten."""
    if not path.exists():
        return False
    doc, changed = upgrade(load_json(path))
    if changed:
        ensure_backup(path, backup_dir, today)
        save_json_atomic(path, doc)
    return changed


def save(path: Path, contests: list[dict]) -> None:
    save_json_atomic(path, {"version": VERSION, "contests": contests})


# ---------- validation ----------

def _count(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StoreError(f"{what} must be a whole number, 0 or more")
    return value


def check_tags(raw, what: str) -> list[str]:
    """Subpattern ids from taxonomy.SUBPATTERNS, deduped, at most MAX_TAGS."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(t, str) for t in raw):
        raise StoreError(f"{what}: subpatterns must be a list of ids")
    unknown = [t for t in raw if t not in SUBPATTERNS]
    if unknown:
        raise StoreError(f"{what}: unknown subpatterns {unknown}")
    out = list(dict.fromkeys(raw))
    if len(out) > MAX_TAGS:
        raise StoreError(f"{what}: at most {MAX_TAGS} subpatterns")
    return out


def check_day(raw, what: str, today: date, not_before: date | None = None) -> str:
    try:
        day = date.fromisoformat(raw)
    except (TypeError, ValueError) as exc:
        raise StoreError(f"{what} must be YYYY-MM-DD, got {raw!r}") from exc
    if day > today:
        raise StoreError(f"{what} is in the future")
    if not_before and day < not_before:
        raise StoreError(f"{what} is before the contest")
    return day.isoformat()


def _question(raw, n: int, index: RatingsIndex | None, today: date, contest_day: date) -> dict:
    if not isinstance(raw, dict):
        raise StoreError(f"Q{n} must be an object")
    if set(raw) - QUESTION_FIELDS:
        raise StoreError(f"Q{n}: unknown fields {sorted(set(raw) - QUESTION_FIELDS)}")
    solved = raw.get("solved", False)
    upsolved = raw.get("upsolved", False)
    if not isinstance(solved, bool) or not isinstance(upsolved, bool):
        raise StoreError(f"Q{n}: solved and upsolved must be true or false")
    if solved and upsolved:
        raise StoreError(f"Q{n}: a question solved in the contest can't be upsolved")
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
    if not solved and not slug:
        raise StoreError(f"Q{n}: add the link of every unsolved question: it comes back as a re-solve")
    up_day = None
    if upsolved:
        up_day = check_day(raw.get("upsolved_date") or today.isoformat(), f"Q{n} upsolve date", today, contest_day)
    return {"slug": slug, "title": title, "url": f"https://leetcode.com/problems/{slug}/" if slug else "",
            "solved": solved, "minutes": None if minutes is None else _count(minutes, f"Q{n} minutes"),
            "wrong": _count(raw.get("wrong", 0), f"Q{n} wrong attempts"), "reason": reason,
            "upsolved": upsolved, "upsolved_date": up_day,
            "subpatterns": check_tags(raw.get("subpatterns"), f"Q{n}")}


def check_rating(rating, kind: str, what: str = "rating") -> int | None:
    """A contest rating: None (not out yet), or 1..MAX_RATING for a live contest."""
    if rating is None:
        return None
    if kind == "virtual":
        raise StoreError("a virtual contest doesn't change your rating: leave it empty")
    if not 0 < _count(rating, what) <= MAX_RATING:
        raise StoreError(f"{what} must be between 1 and {MAX_RATING}")
    return rating


def previous_rating(existing: list[dict], day: str) -> int | None:
    """rating_after of the latest live contest on or before `day` that has one."""
    rated = [c for c in existing if is_live(c) and c["rating_after"] is not None and c["date"] <= day]
    return max(rated, key=lambda c: (c["date"], c["ts"]))["rating_after"] if rated else None


def build(fields: dict, existing: list[dict], today: date, now_ms: int, new_id: str,
          index: RatingsIndex | None = None) -> dict:
    """Validate the form's fields → a full contest record. Raises StoreError on anything doubtful.

    Every unsolved question needs a link (it becomes a re-solve). Virtual contests carry no rating.
    rating_before left empty → the previous live contest's rating_after (None if there is none).
    """
    if set(fields) - CONTEST_FIELDS:
        raise StoreError(f"unknown fields {sorted(set(fields) - CONTEST_FIELDS)}")
    name = str(fields.get("name") or "").strip()
    if not name:
        raise StoreError("contest name is required")
    day = date.fromisoformat(check_day(fields.get("date") or today.isoformat(), "the contest date", today))
    kind = fields.get("kind", "weekly")
    if kind not in KINDS:
        raise StoreError(f"kind {kind!r} not in {list(KINDS)}")
    after = check_rating(fields.get("rating_after"), kind, "rating after")
    before = check_rating(fields.get("rating_before"), kind, "rating before")
    if before is None and kind != "virtual":
        before = previous_rating(existing, day.isoformat())
    raw = fields.get("questions")
    if not isinstance(raw, list) or len(raw) != QUESTIONS:
        raise StoreError(f"a contest has {QUESTIONS} questions")
    questions = [_question(q, i, index, today, day) for i, q in enumerate(raw, 1)]
    given = [q["slug"] for q in questions if q["slug"]]
    if len(given) != len(set(given)):
        raise StoreError("the same question is linked twice")
    if kind != "virtual" and any(is_live(c) and c["name"].lower() == name.lower() for c in existing):
        raise StoreError(f"{name} is already logged")
    return {"id": new_id, "ts": now_ms, "date": day.isoformat(), "name": name, "kind": kind,
            "rating_before": before, "rating_after": after, "questions": questions}


def patch_question(contest: dict, n: int, fields: dict, today: date) -> dict:
    """Edit Q`n` (1-based) of a stored contest in place: upsolved (+ date) and/or subpatterns.
    Returns the question. Raises StoreError on bad input, IndexError on a bad n."""
    if not 1 <= n <= len(contest["questions"]):
        raise IndexError(n)
    if not fields or set(fields) - QUESTION_PATCH_FIELDS:
        raise StoreError(f"editable fields: {sorted(QUESTION_PATCH_FIELDS)}")
    q = contest["questions"][n - 1]
    if "subpatterns" in fields:
        q["subpatterns"] = check_tags(fields["subpatterns"], f"Q{n}")
    if "upsolved" in fields:
        if not isinstance(fields["upsolved"], bool):
            raise StoreError("upsolved must be true or false")
        if fields["upsolved"] and q["solved"]:
            raise StoreError(f"Q{n} was solved in the contest")
        q["upsolved"] = fields["upsolved"]
        q["upsolved_date"] = (check_day(fields.get("upsolved_date") or today.isoformat(), f"Q{n} upsolve date",
                                        today, date.fromisoformat(contest["date"]))
                              if fields["upsolved"] else None)
    return q


# ---------- derived ----------

def unsolved(contest: dict) -> list[dict]:
    return [q for q in contest["questions"] if not q["solved"]]


def seed_items(contests: list[dict]) -> list[dict]:
    """queue.build_queue seeds: every unsolved, linked question, due the day after its contest."""
    out = []
    for c in contests:
        due = (date.fromisoformat(c["date"]) + timedelta(days=1)).isoformat()
        for q in unsolved(c):
            if q["slug"]:
                out.append({"slug": q["slug"], "name": q["title"], "source": "contest", "reason": q["reason"],
                            "since": c["date"], "due": due})
    return out


def slugs(contests: list[dict]) -> set[str]:
    return {q["slug"] for c in contests for q in c["questions"] if q["slug"]}


def solved_on(entries: list[dict], slug_of) -> dict[str, str]:
    """slug → first date (YYYY-MM-DD) with a solved lc-log entry for it, for upsolve detection."""
    out: dict[str, str] = {}
    for e in entries:
        if e.get("solved"):
            s, d = slug_of(e), str(e.get("date", ""))[:10]
            if s and d and (s not in out or d < out[s]):
                out[s] = d
    return out


def upsolve_status(contest: dict, q: dict, solved: dict[str, str]) -> tuple[bool, str | None]:
    """(upsolved?, date): ticked by hand, or a solved log entry on/after the contest date.
    Limitation: `solved` keeps the FIRST solve date, so a solve before the contest hides a later one; a
    question solved before its own contest can't happen for fresh contest questions."""
    if q["solved"]:
        return False, None
    if q["upsolved"]:
        return True, q["upsolved_date"]
    d = solved.get(q["slug"])
    return (True, d) if d and d >= contest["date"] else (False, None)


def upsolve_queue(contests: list[dict], solved: dict[str, str], cfg: KnightConfig = KNIGHT) -> list[dict]:
    """Unsolved questions not upsolved yet, oldest contest first, each with its deadline
    (contest date + cfg.upsolve_days) — Today's upsolve list."""
    out = []
    for c in sorted(contests, key=lambda c: (c["date"], c["ts"])):
        deadline = (date.fromisoformat(c["date"]) + timedelta(days=cfg.upsolve_days)).isoformat()
        for n, q in enumerate(c["questions"], 1):
            if not q["solved"] and not upsolve_status(c, q, solved)[0]:
                out.append({"contest_id": c["id"], "contest": c["name"], "n": n, "title": q["title"],
                            "url": q["url"], "deadline": deadline, "subpatterns": q["subpatterns"]})
    return out


def q12_minutes(contest: dict) -> int | None:
    """Minutes spent on Q1 + Q2, when both were solved and timed."""
    two = contest["questions"][:2]
    return sum(q["minutes"] for q in two) if all(q["solved"] and q["minutes"] is not None for q in two) else None


def monthly(contests: list[dict]) -> list[dict]:
    """Per calendar month, newest first: contests (live / virtual), average rating change over live contests
    with both ratings, and Q3 / Q4 solve rates over every contest of the month (virtual included: they are
    the same questions). Rates are fractions 0–1, None when there is nothing to average."""
    months: dict[str, list[dict]] = {}
    for c in contests:
        months.setdefault(c["date"][:7], []).append(c)
    out = []
    for m in sorted(months, reverse=True):
        cs = months[m]
        live = [c for c in cs if is_live(c)]
        deltas = [c["rating_after"] - c["rating_before"] for c in live
                  if c["rating_after"] is not None and c["rating_before"] is not None]
        out.append({"month": m, "contests": len(cs), "live": len(live),
                    "avg_change": round(statistics.mean(deltas), 1) if deltas else None,
                    "q3_rate": round(sum(c["questions"][2]["solved"] for c in cs) / len(cs), 2),
                    "q4_rate": round(sum(c["questions"][3]["solved"] for c in cs) / len(cs), 2)})
    return out


def latest_rating(contests: list[dict]) -> int | None:
    """rating_after of the most recent live contest that has one, else None."""
    rated = [c for c in contests if is_live(c) and c["rating_after"] is not None]
    return max(rated, key=lambda c: (c["date"], c["ts"]))["rating_after"] if rated else None


def summary(contests: list[dict], today: date, cfg: KnightConfig = KNIGHT) -> dict:
    """Knight progress. `rating` = after the latest live contest that has one, else cfg.start_rating.
    Averages cover live contests only, the ones that count.
    `history` = rating after each live contest that has one, oldest first (Today sparkline, Contest chart)."""
    newest = sorted(contests, key=lambda c: (c["date"], c["ts"]), reverse=True)
    live = [c for c in newest if is_live(c)]
    rating = latest_rating(contests)
    rating = cfg.start_rating if rating is None else rating
    days = (today - date.fromisoformat(live[0]["date"])).days if live else None
    q12 = [m for c in live if (m := q12_minutes(c)) is not None]
    return {
        "rating": rating, "target": cfg.target_rating,
        "to_go": max(0, cfg.target_rating - rating),
        "live_count": len(live), "virtual_count": len(newest) - len(live),
        "days_since_live": days, "remind": days is None or days >= cfg.remind_days,
        "checkpoint": cfg.checkpoint_contests, "checkpoint_reached": len(live) >= cfg.checkpoint_contests,
        "avg_solved": round(statistics.mean(sum(q["solved"] for q in c["questions"]) for c in live), 1) if live else None,
        "median_q12": round(statistics.median(q12)) if q12 else None,
        "history": [{"date": c["date"], "rating": c["rating_after"]}
                    for c in reversed(live) if c["rating_after"] is not None],
    }


def view(contests: list[dict], today: date, solved: dict[str, str] | None = None,
         cfg: KnightConfig = KNIGHT) -> dict:
    """Contest page: summary, monthly table, upsolve queue and history (newest first), each question with
    its derived upsolve status."""
    solved = solved or {}
    newest = sorted(contests, key=lambda c: (c["date"], c["ts"]), reverse=True)

    def with_status(c: dict) -> dict:
        qs = []
        for q in c["questions"]:
            up, d = upsolve_status(c, q, solved)
            qs.append({**q, "upsolved": up, "upsolved_date": d, "upsolved_by_hand": q["upsolved"]})
        return {**c, "questions": qs, "solved_count": sum(q["solved"] for q in c["questions"]),
                "q12_minutes": q12_minutes(c),
                "change": (c["rating_after"] - c["rating_before"]
                           if c.get("rating_after") is not None and c.get("rating_before") is not None else None)}
    return {"summary": summary(contests, today, cfg), "monthly": monthly(contests),
            "upsolve": upsolve_queue(contests, solved, cfg),
            "contests": [with_status(c) for c in newest]}
