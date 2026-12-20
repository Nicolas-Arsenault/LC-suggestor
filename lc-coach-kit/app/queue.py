"""Spaced re-solve queue, computed from ALL lc-log.json entries (history + live).

This is where the pre-baseline history matters: those failures are exactly the problems to
convert. A problem is "converted" only when re-solved CLEAN at every spacing step.

Algorithm (per problem, attempts grouped by slug via patterns.normalize_slug, oldest first):
- not in queue + clean attempt        → stays out (nothing to convert)
- not in queue + non-clean attempt    → enters at stage 0, due = attempt date + 3d
- in queue + clean attempt            → stage += 1, due = date + intervals[stage];
                                        clean at the LAST stage → converted (leaves queue)
- in queue + non-clean attempt        → reset to stage 0, due = date + 3d
- a SOLVED miss tagged "bugs" uses the short chain QueueConfig.intervals_bugs (one clean re-solve
  after 7 days converts it): the idea was right, only the execution slipped (user decision 2026-12-19)
"Clean" = solved, 0 wrong, no hint, no fail tag (stats.is_clean). A solved-but-messy re-solve
counts as a reset: SPEC says done means re-solved cold *clean*. Kind doesn't matter (a redo,
drill or even a repeat core attempt all count as attempts on that problem).

Seed merge: items in lc-coach-log.json `resolve_queue` whose slug has NO lc-log entry are added
as-is (stage 0, their stored due date) so nothing the coach queued is lost. lc-log wins otherwise.
Contest seeds (contests.seed_items, source "contest") also carry `since`: log entries OLDER than the
contest don't answer its miss, so the question is still added unless it's already queued.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from .config import QUEUE, QueueConfig
from .patterns import RatingsIndex, normalize_slug
from .stats import entry_date, is_clean


@dataclass(frozen=True)
class QueueItem:
    slug: str
    name: str
    url: str
    rating: int | None
    stage: int                 # 0..len(intervals)-1; next clean re-solve advances it
    due: date
    last_attempt: date | None  # None for coach-seeded items with no lc-log entry
    attempts: int
    misses: int                # non-clean attempts on this problem (priority signal)
    last_reason: str           # fail tag of the latest non-clean attempt ("" if unknown)
    source: str = "log"        # log | coach-seed | contest
    chain: str = "full"        # full (intervals_days) | bugs (intervals_bugs)

    def days_overdue(self, today: date) -> int:
        return (today - self.due).days


def _url(slug: str) -> str:
    return f"https://leetcode.com/problems/{slug}/"


def build_queue(entries: list[dict], index: RatingsIndex | None = None,
                coach_seed: list[dict] | None = None, cfg: QueueConfig = QUEUE) -> list[QueueItem]:
    """Return every problem currently awaiting conversion, sorted by due date, then misses desc.

    Inputs: all log entries (any order); optional ratings index for slug resolution/ratings;
    optional coach `resolve_queue` list ({slug, due, reason?}). Pure; does not touch disk.
    Edge cases: entries for the same problem under different names merge via the slug; a
    malformed seed item (missing slug/due) is skipped rather than guessed.
    """
    by_slug: dict[str, list[dict]] = defaultdict(list)
    for e in sorted(entries, key=lambda e: e["ts"]):
        by_slug[normalize_slug(e["name"], e["url"], index)[0]].append(e)

    items: list[QueueItem] = []
    for slug, attempts in by_slug.items():
        stage: int | None = None  # None = not in queue
        due = None
        misses = 0
        last_reason = ""
        chain = "full"
        for e in attempts:
            d = entry_date(e)
            intervals = cfg.intervals_bugs if chain == "bugs" else cfg.intervals_days
            if is_clean(e):
                if stage is None:
                    continue
                if stage >= len(intervals) - 1:
                    stage, due = None, None      # converted
                    continue
                stage += 1
                due = d + timedelta(days=intervals[stage])
            else:
                misses += 1
                last_reason = e["reason"]
                chain = "bugs" if e.get("solved") and e["reason"] == "bugs" else "full"
                intervals = cfg.intervals_bugs if chain == "bugs" else cfg.intervals_days
                stage = 0
                due = d + timedelta(days=intervals[0])
        if stage is None:
            continue
        latest = attempts[-1]
        rating = next((e["rating"] for e in reversed(attempts) if e["rating"] is not None), None)
        if rating is None and index is not None:
            rating = index.rating(slug)
        hit = index.by_slug.get(slug) if index else None
        items.append(QueueItem(
            slug=slug, name=hit["title"] if hit else latest["name"],
            url=latest["url"] or _url(slug), rating=rating, stage=stage, due=due,
            last_attempt=entry_date(latest), attempts=len(attempts), misses=misses,
            last_reason=last_reason, chain=chain))

    for seed in coach_seed or []:
        slug, due_s = seed.get("slug"), seed.get("due")
        if not slug or not due_s or any(i.slug == slug for i in items):
            continue
        since = seed.get("since")
        if any(since is None or entry_date(e) >= date.fromisoformat(since) for e in by_slug.get(slug, [])):
            continue
        hit = index.by_slug.get(slug) if index else None
        items.append(QueueItem(
            slug=slug, name=hit["title"] if hit else seed.get("name") or slug, url=_url(slug),
            rating=index.rating(slug) if index else None, stage=0,
            due=date.fromisoformat(due_s), last_attempt=None, attempts=0, misses=1,
            last_reason=seed.get("reason", "") if since else "", source=seed.get("source", "coach-seed")))

    return sorted(items, key=lambda i: (i.due, -i.misses, i.slug))


def due_items(queue: list[QueueItem], today: date) -> list[QueueItem]:
    """Items due today or overdue (queue order preserved: most overdue first)."""
    return [i for i in queue if i.due <= today]


def value(item: QueueItem, boost: float, gap: float, today: date, cfg: QueueConfig = QUEUE) -> float:
    """How much re-solving this item is worth now (triage, user decision 2026-12-19).

    boost: big-tech boost of the problem (heat.boost, 1 for never-asked); gap: how far its weakest
    pattern sits below the bar (PatternSkill.gap, 0 when passing). Fresh lessons (last attempt at
    most fresh_days ago) and recognition/model misses ("pattern", "state") count more.
    """
    fresh = item.last_attempt is not None and (today - item.last_attempt).days <= cfg.fresh_days
    return (boost * (1.0 + gap / cfg.gap_scale) * (cfg.freshness if fresh else 1.0)
            * dict(cfg.reason_factor).get(item.last_reason, 1.0))


def triage(due: list[QueueItem], values: dict[str, float]) -> list[QueueItem]:
    """Unsolved contest questions first (fresh contest lessons), then by value, highest first; ties
    keep the queue order (most overdue first). Replaces push_order. Pure; no item is dropped."""
    contest = [i for i in due if i.source == "contest"]
    rest = sorted((i for i in due if i.source != "contest"), key=lambda i: -values.get(i.slug, 0.0))
    return contest + rest


def to_archive(due: list[QueueItem], values: dict[str, float], today: date,
               cfg: QueueConfig = QUEUE) -> list[QueueItem]:
    """Due items at least archive_after_days overdue AND worth less than the median due item.
    Contest questions are never archived. Fewer than 2 due items → nothing (no median to compare)."""
    if len(due) < 2:
        return []
    vs = sorted(values.get(i.slug, 0.0) for i in due)
    median = vs[len(vs) // 2] if len(vs) % 2 else (vs[len(vs) // 2 - 1] + vs[len(vs) // 2]) / 2
    return [i for i in due if i.source != "contest" and i.days_overdue(today) >= cfg.archive_after_days
            and values.get(i.slug, 0.0) < median]
