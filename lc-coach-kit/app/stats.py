"""Local statistics over lc-log.json entries (decision_rules.md "Definitions" + "Window").

Everything here is pure: functions take entry lists (+ a `today` date for determinism) and
return plain dicts/dataclasses. Nothing is sent to the LLM; later milestones build a bounded
digest from these results.

Definitions (decision_rules.md)
- cold        = kind in {core, stretch} (first-time attempt, not redo/drill)
- cold-clean  = cold AND solved AND wrong == 0 AND not hint AND reason == ""
- fail        = a cold attempt that is NOT cold-clean (so fail-rate = 1 − clean-rate;
                a solved-but-messy cold attempt counts as a fail for weakness purposes)

Baseline: callers pass `live_entries(log)` to the rate/decision functions, never the raw
entry list. Entries before `settings.statsSinceTs` are history only (see store.STATS_SINCE_KEY).

Design choice: weakness rates use COLD entries only. Redo/drill attempts re-practice known
problems and would distort how well a pattern is recognized cold. They still feed the
re-solve queue (milestone 4) and the bucket counts here.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from .config import STATS, StatsConfig
from .patterns import patterns_for_entry
from .store import STATS_SINCE_KEY

COLD_KINDS = frozenset({"core", "stretch"})

# lc-log-schema.md: reason (fail tag) → coaching bucket.
REASON_TO_BUCKET = {
    "bugs": "execution",
    "pattern": "recognition",
    "state": "reading",
    "slow": "complexity",
}
UNTAGGED_BUCKET = "untagged"  # not clean but reason == "" (e.g. wrong>0 or hint, no tag given)


def split_by_baseline(log: dict) -> tuple[list[dict], list[dict]]:
    """Split a log into (history, live) at settings.statsSinceTs.

    history = ts < baseline → re-solve queue + no-repeats only.
    live    = ts >= baseline → stats and decisions.
    No baseline set → everything is live (history is empty).
    """
    since = log["settings"].get(STATS_SINCE_KEY)
    if since is None:
        return [], list(log["entries"])
    history = [e for e in log["entries"] if e["ts"] < since]
    live = [e for e in log["entries"] if e["ts"] >= since]
    return history, live


def live_entries(log: dict) -> list[dict]:
    """Entries that count toward stats/decisions (on or after the baseline)."""
    return split_by_baseline(log)[1]


def is_cold(entry: dict) -> bool:
    return entry["kind"] in COLD_KINDS


def is_clean(entry: dict) -> bool:
    """Solved first try without help or a fail tag (kind-agnostic)."""
    return (entry["solved"] and entry["wrong"] == 0 and not entry["hint"]
            and entry["reason"] == "")


def is_cold_clean(entry: dict) -> bool:
    return is_cold(entry) and is_clean(entry)


def entry_date(entry: dict) -> date:
    return date.fromisoformat(entry["date"])


def newest_first(entries: list[dict]) -> list[dict]:
    """Sort by ts descending (ties keep input order)."""
    return sorted(entries, key=lambda e: e["ts"], reverse=True)


def recency_weight(entry: dict, today: date, cfg: StatsConfig = STATS) -> float:
    """0.5 ** (age_days / half_life). Today → 1.0; one half-life ago → 0.5.

    Future-dated entries (clock skew / typos) are clamped to age 0 → weight 1.0.
    """
    age = max((today - entry_date(entry)).days, 0)
    return 0.5 ** (age / cfg.half_life_days)


def decision_window(entries: list[dict], today: date, cfg: StatsConfig = STATS) -> list[dict]:
    """Cold entries in the decision window, newest first.

    Window = last `window_days` days OR last `window_min_cold` cold entries, whichever covers
    MORE (both are newest-first prefixes, so we take the longer one). Edge: fewer cold entries
    than window_min_cold → all of them.
    """
    cold = [e for e in newest_first(entries) if is_cold(e)]
    cutoff = today - timedelta(days=cfg.window_days)
    by_days = [e for e in cold if entry_date(e) >= cutoff]
    by_count = cold[: cfg.window_min_cold]
    return by_days if len(by_days) >= len(by_count) else by_count


@dataclass(frozen=True)
class RateResult:
    clean: int
    total: int

    @property
    def rate(self) -> float | None:
        """clean / total, or None when there is no data (never divide by zero)."""
        return self.clean / self.total if self.total else None


def trailing_clean_rate(entries: list[dict], n: int | None = None,
                        cfg: StatsConfig = STATS) -> RateResult:
    """Cold-clean count over the trailing `n` (default 12) cold entries.

    `total` may be < n when there isn't enough history yet — callers show "X/N".
    """
    n = cfg.trailing_n if n is None else n
    cold = [e for e in newest_first(entries) if is_cold(e)][:n]
    return RateResult(sum(is_cold_clean(e) for e in cold), len(cold))


@dataclass(frozen=True)
class PatternStat:
    pattern: str
    attempts: int          # in-window cold attempts tagged with this pattern
    fails: int             # of those, not cold-clean
    weighted_fail_rate: float | None  # recency-weighted; None when attempts == 0
    needs_probe: bool      # attempts < min_attempts → rate is noise, gather data first


def pattern_stats(entries: list[dict], today: date,
                  cfg: StatsConfig = STATS) -> dict[str, PatternStat]:
    """Per-pattern in-window weakness, as a recency-weighted RATE (never a raw count).

    weighted_fail_rate = Σ w·fail / Σ w over in-window cold attempts, w = recency_weight.
    An entry with several topics counts once for each distinct pattern it maps to.
    """
    acc: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0.0, 0.0])  # n, fails, Σw·fail, Σw
    for e in decision_window(entries, today, cfg):
        w = recency_weight(e, today, cfg)
        failed = not is_cold_clean(e)
        for p in patterns_for_entry(e):
            a = acc[p]
            a[0] += 1
            a[1] += failed
            a[2] += w * failed
            a[3] += w
    return {
        p: PatternStat(p, int(n), int(f), (wf / ws) if ws else None, n < cfg.min_attempts)
        for p, (n, f, wf, ws) in acc.items()
    }


def bucket_counts(entries: list[dict], today: date | None = None,
                  cfg: StatsConfig = STATS) -> dict[str, dict[str, float]]:
    """Weakness buckets from `reason` among non-clean entries (any kind).

    Returns {bucket: {"count": int, "weighted": float}}. `weighted` is recency-weighted when
    `today` is given (newest-weighted view), else equals count. Non-clean entries with an empty
    reason land in "untagged" so nothing is silently dropped.
    """
    out: dict[str, dict[str, float]] = {}
    for e in entries:
        if is_clean(e):
            continue
        bucket = REASON_TO_BUCKET.get(e["reason"], UNTAGGED_BUCKET)
        w = recency_weight(e, today, cfg) if today else 1.0
        slot = out.setdefault(bucket, {"count": 0, "weighted": 0.0})
        slot["count"] += 1
        slot["weighted"] += w
    return out


def topic_clean_rates(entries: list[dict]) -> dict[str, RateResult]:
    """Cold clean-rate per raw free-text topic (as the user typed it), over the given entries."""
    acc: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for e in entries:
        if not is_cold(e):
            continue
        for t in dict.fromkeys(e["topics"]):  # de-dupe, keep order
            acc[t][0] += is_cold_clean(e)
            acc[t][1] += 1
    return {t: RateResult(c, n) for t, (c, n) in acc.items()}


@dataclass
class Momentum:
    streak_days: int      # consecutive days with >= 1 logged attempt, ending today (or yesterday)
    week_total: int       # attempts in the last 7 days (incl. today)
    week_clean: int       # clean attempts in the last 7 days
    logged_today: bool


def momentum(entries: list[dict], today: date) -> Momentum:
    """Motivation numbers for Today (any kind, history included — showing up is what counts).

    The streak survives until the end of the day: if nothing is logged today yet, it counts back
    from yesterday, so the morning screen still shows yesterday's streak.
    """
    days = {entry_date(e) for e in entries}
    start = today if today in days else today - timedelta(days=1)
    streak, d = 0, start
    while d in days:
        streak += 1
        d -= timedelta(days=1)
    week = [e for e in entries if 0 <= (today - entry_date(e)).days < 7]
    return Momentum(streak, len(week), sum(is_clean(e) for e in week), today in days)
