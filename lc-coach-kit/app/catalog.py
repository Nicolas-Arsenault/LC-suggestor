"""LeetCode problem catalog: every public problem's difficulty, acceptance rate, premium flag and
topic tags, from LeetCode's problem-list GraphQL query (~42 paged requests for ~4,100 problems).

Why (user decision 2026-12-08): zerotrac rates only contest problems (#746 onward), so the classic
interview problems big tech asks most (LRU Cache, Number of Islands, …) had no rating and could
never be served. The catalog gives what estimate.py needs to rate them, and its tags make the
per-problem tag fetching (tags.py) unnecessary for every listed problem.

External call: POST https://leetcode.com/graphql (same endpoint as tags.py), 1 request/second,
generic User-Agent, no user data. Verified against the live endpoint on 2026-12-08 (4,138 problems).

Cache `data/lc_catalog.json` (git-ignored):
    {"fetched": "YYYY-MM-DD", "questions": {slug: {"title", "id", "difficulty": "EASY|MEDIUM|HARD",
                                                    "ac_rate": float %, "paid": bool, "tags": [slug],
                                                    "likes", "dislikes", "submissions", "hints": n,
                                                    "similar": [slug]}}}
The last five fields are features for estimate.py's data model (added 2026-12-08). They're
optional: a catalog saved before then lacks them, and the model treats missing values as 0.
Failure modes: HTTP 403/429 or any error stops the download (CatalogError) and writes nothing;
bootstrap only warns, and an older copy is kept.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import date
from pathlib import Path
from typing import Callable

from .config import CATALOG_MAX_AGE_DAYS, DEFAULT_DATA_DIR, DataPaths
from .store import load_json, save_json_atomic
from .tags import GRAPHQL_URL, USER_AGENT, PostJSON, TagFetchError, urllib_post_json

QUERY = ("query q($skip: Int, $limit: Int) { questionList(categorySlug: \"\", limit: $limit, skip: $skip, "
         "filters: {}) { totalNum data { titleSlug title questionFrontendId difficulty acRate isPaidOnly "
         "topicTags { slug } likes dislikes stats hints similarQuestions } } }")
PAGE = 100
MIN_QUESTIONS = 1000  # sanity check on a download


class CatalogError(Exception):
    pass


def fetch_catalog(post: PostJSON = urllib_post_json, sleep: Callable[[float], None] = time.sleep,
                  delay: float = 1.0, today: date | None = None) -> dict:
    """Download every page; returns the cache dict. Raises CatalogError on any failure."""
    headers = {"Content-Type": "application/json", "Referer": "https://leetcode.com/problemset/",
               "User-Agent": USER_AGENT}
    questions: dict[str, dict] = {}
    skip, total = 0, None
    while total is None or skip < total:
        if skip:
            sleep(delay)
        try:
            data = post(GRAPHQL_URL, {"query": QUERY, "variables": {"skip": skip, "limit": PAGE}}, headers, 30)
        except TagFetchError as exc:
            raise CatalogError(f"LeetCode problem list: {exc}") from exc
        page = ((data or {}).get("data") or {}).get("questionList")
        if data.get("errors") or not page:
            raise CatalogError(f"LeetCode problem list: unexpected answer {str(data)[:200]}")
        total = int(page.get("totalNum") or 0)
        rows = page.get("data") or []
        if not rows:
            break
        for q in rows:
            try:
                questions[q["titleSlug"]] = {
                    "title": str(q["title"]), "id": str(q.get("questionFrontendId") or ""),
                    "difficulty": str(q["difficulty"]).upper(), "ac_rate": float(q["acRate"]),
                    "paid": bool(q.get("isPaidOnly")),
                    "tags": [t["slug"] for t in q.get("topicTags") or [] if t.get("slug")],
                    **_features(q)}
            except (KeyError, TypeError, ValueError):
                continue  # one malformed row doesn't spoil the catalog
        skip += PAGE
    if len(questions) < MIN_QUESTIONS:
        raise CatalogError(f"LeetCode problem list looks wrong ({len(questions)} problems)")
    return {"fetched": (today or date.today()).isoformat(), "questions": questions}


def _features(q: dict) -> dict:
    """Optional model features from one questionList row; bad or missing values → 0 / []."""
    def num(v) -> int:
        try:
            return max(0, int(v))
        except (TypeError, ValueError):
            return 0
    try:
        subs = num(json.loads(q.get("stats") or "{}").get("totalSubmissionRaw"))
    except (TypeError, ValueError, AttributeError):
        subs = 0
    try:
        similar = [s["titleSlug"] for s in json.loads(q.get("similarQuestions") or "[]") if s.get("titleSlug")]
    except (TypeError, ValueError, AttributeError):
        similar = []
    return {"likes": num(q.get("likes")), "dislikes": num(q.get("dislikes")), "submissions": subs,
            "hints": len(q.get("hints") or []), "similar": similar}


def load(path: Path) -> dict[str, dict]:
    """slug → question; {} when the file is missing or unreadable."""
    if not path.exists():
        return {}
    try:
        return dict(load_json(path).get("questions") or {})
    except Exception:
        return {}


def ensure_catalog(paths: DataPaths, post: PostJSON = urllib_post_json,
                   sleep: Callable[[float], None] = time.sleep, today: date | None = None,
                   max_age_days: int = CATALOG_MAX_AGE_DAYS, log=print, force: bool = False) -> str:
    """Download when missing, older than max_age_days, or `force`. Never raises.
    Returns "fresh" | "downloaded" | "kept-stale" | "unavailable" (like heat.ensure_heat)."""
    today = today or date.today()
    path = paths.catalog
    current = None
    if path.exists():
        try:
            current = load_json(path)
            age = (today - date.fromisoformat(current["fetched"])).days
        except Exception:
            current, age = None, None
        if current is not None and not force and age is not None and age <= max_age_days:
            return "fresh"
    log("Downloading the LeetCode problem list (refreshed monthly, ~1 minute)…")
    try:
        data = fetch_catalog(post, sleep, today=today)
    except CatalogError as exc:
        log(f"Warning: {exc}. " + ("Keeping the older copy." if current is not None
                                   else "Unrated classics can't be served until it downloads."))
        return "kept-stale" if current is not None else "unavailable"
    save_json_atomic(path, data)
    log(f"  {len(data['questions'])} problems")
    return "downloaded"


def main(argv: list[str]) -> int:
    """`python -m app.catalog [data_dir] [--force]`: refresh the catalog now."""
    args = [a for a in argv[1:] if a != "--force"]
    paths = DataPaths(Path(args[0]) if args else DEFAULT_DATA_DIR)
    print(ensure_catalog(paths, force="--force" in argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
