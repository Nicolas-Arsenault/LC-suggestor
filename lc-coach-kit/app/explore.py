"""Explore suggestion (user decision 2026-12-19): "suggestion on problems based on unexplored patterns once in
a while with a little problem suggestion", "around my level". You pick your own problems; this is the only
thing the app suggests.

How it works (pure functions here; Coach.explore_view keeps the weekly state in app_state.explore):
1. Once a week (weeks start Monday) one checklist item is chosen (`rank_items` → first with candidates):
     a. items flagged missed_in_contest   ("missed in Weekly Contest 530")
     b. items never practised             ("never practised")
     c. items practised once (1–3 solved) ("practised once · 2 solved")
   in checklist order within each tier. Hidden items are skipped. Items picked in the last
   ExploreConfig.cooldown_weeks weeks go last, so the weeks rotate even when you skip.
2. For that item, ONE problem is suggested at a time, up to ExploreConfig.per_week a week. The next appears
   once the current one is logged (or skipped; skips don't count toward the week's total). A logged problem
   then follows the normal spaced re-solve rules.
3. Candidates (`candidates`): classified into the item's subpattern (classify.py), a contest rating within
   level ± window (± wide_window when nothing fits), never attempted (not in your log, not in your imported
   LeetCode solves, never suggested before), interview-class (problems.is_interview_class: contest-only topics
   out), and likes / (likes + dislikes) ≥ min_like_ratio when the catalog has votes. Premium problems are
   allowed. Nearest to your level first, then better liked, then slug (deterministic).

Custom checklist items have no classification, so they never get suggestions; they are skipped.
"""

from __future__ import annotations

from datetime import date, timedelta

from .config import EXPLORE, ExploreConfig
from .problems import is_interview_class


def week_start(day: date) -> date:
    """The Monday of day's week."""
    return day - timedelta(days=day.weekday())


def reason_for(item: dict) -> str:
    if item["missed_in_contest"]:
        return f"missed in {', '.join(item['missed_in_contest'])}"
    if item["state"] == "never":
        return "never practised"
    return f"practised once · {item['solved']} solved"


def rank_items(checklist_view: dict, recent: list[str]) -> list[dict]:
    """Checklist items in explore order (see module docstring). `recent` = item ids picked in the last
    cooldown weeks; they go after all others. Practised and hidden items are left out."""
    items = [i for g in checklist_view["groups"] for i in g["items"] if not i["hidden"]]
    tiers = ([i for i in items if i["missed_in_contest"]],
             [i for i in items if not i["missed_in_contest"] and i["state"] == "never"],
             [i for i in items if not i["missed_in_contest"] and i["state"] == "once"])
    ordered = [i for tier in tiers for i in tier]
    return [i for i in ordered if i["id"] not in recent] + [i for i in ordered if i["id"] in recent]


def like_ratio(q: dict | None) -> float | None:
    """likes / (likes + dislikes) from a catalog record; None when there are no votes."""
    if not q:
        return None
    votes = (q.get("likes") or 0) + (q.get("dislikes") or 0)
    return (q.get("likes") or 0) / votes if votes else None


def candidates(sub_id: str, level: int, window: int, rated: list[dict], classes: dict, tags: dict,
               catalog: dict, exclude: set[str], cfg: ExploreConfig = EXPLORE) -> list[dict]:
    """Problems for one subpattern, best first. rated = [{slug, title, rating}] (zerotrac);
    classes = slug → [(pattern, sub)]; tags = slug → [tag]; catalog = slug → {likes, dislikes, …}."""
    out = []
    for p in rated:
        slug = p["slug"]
        if slug in exclude or abs(p["rating"] - level) > window:
            continue
        if sub_id not in {s for _, s in classes.get(slug) or []}:
            continue
        if not is_interview_class(slug, p["title"], tags):
            continue
        ratio = like_ratio(catalog.get(slug))
        if ratio is not None and ratio < cfg.min_like_ratio:
            continue
        out.append({**p, "like_ratio": ratio})
    out.sort(key=lambda p: (abs(p["rating"] - level), -(p["like_ratio"] if p["like_ratio"] is not None else 0),
                            p["slug"]))
    return out


def find(sub_id: str, level: int, rated: list[dict], classes: dict, tags: dict, catalog: dict,
         exclude: set[str], cfg: ExploreConfig = EXPLORE) -> tuple[list[dict], int]:
    """(candidates, window used): level ± window first, then ± wide_window once."""
    for window in (cfg.window, cfg.wide_window):
        found = candidates(sub_id, level, window, rated, classes, tags, catalog, exclude, cfg)
        if found:
            return found, window
    return [], cfg.wide_window


def choose_item(ranked: list[dict], has_candidates) -> dict | None:
    """The first ranked item for which has_candidates(item_id) is true; None when none has any."""
    return next((i for i in ranked if has_candidates(i["id"])), None)
