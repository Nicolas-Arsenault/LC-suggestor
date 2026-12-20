"""Paths and tunable constants.

Thresholds from `data/decision_rules.md` are added here (one place to tune them) as the
milestones that use them land. Paths are resolved relative to the kit folder so the app
works no matter which directory it is launched from.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = KIT_DIR / "data"

LOG_FILENAME = "lc-log.json"
COACH_LOG_FILENAME = "lc-coach-log.json"
RATINGS_FILENAME = "zerotrac_ratings.json"
BACKUP_DIRNAME = "backups"


@dataclass(frozen=True)
class StatsConfig:
    """Window/rate tunables from decision_rules.md ("Window & representative RATES").

    window_days / window_min_cold: the decision window is the last `window_days` days OR the
        last `window_min_cold` cold entries, whichever covers more.
    trailing_n: band decisions and the headline clean-rate use the trailing 12 cold entries.
    min_attempts: below this many in-window attempts a pattern's rate is noise → needs-probe.
    half_life_days: recency weighting. NOT specified in decision_rules.md ("recent attempts weigh
        more"); 28 days (half the 8-week window) is our choice — an attempt 28 days old counts half.
    """

    window_days: int = 56
    window_min_cold: int = 40
    trailing_n: int = 12
    min_attempts: int = 5
    half_life_days: float = 28.0


STATS = StatsConfig()


@dataclass(frozen=True)
class DataPaths:
    """All on-disk locations the app reads/writes, rooted at one data directory.

    Tests pass a tmp_path copy of `data/` so the real tracker is never touched.
    """

    data_dir: Path = DEFAULT_DATA_DIR

    @property
    def log(self) -> Path:
        return self.data_dir / LOG_FILENAME

    @property
    def coach_log(self) -> Path:
        return self.data_dir / COACH_LOG_FILENAME

    @property
    def ratings(self) -> Path:
        return self.data_dir / RATINGS_FILENAME

    @property
    def backups(self) -> Path:
        return self.data_dir / BACKUP_DIRNAME

    @property
    def contests(self) -> Path:
        """Logged LeetCode contests (app/contests.py); git-ignored."""
        return self.data_dir / "contests.json"

    @property
    def catalog(self) -> Path:
        """LeetCode problem list (app/catalog.py): difficulty, acceptance, premium, tags; git-ignored."""
        return self.data_dir / "lc_catalog.json"

    @property
    def solved(self) -> Path:
        """Problems solved on LeetCode, imported from your profile (app/lc_profile.py); git-ignored."""
        return self.data_dir / "lc_solved.json"

    @property
    def classifications(self) -> Path:
        """Problem → subpattern classification cache (app/classify.py); git-ignored."""
        return self.data_dir / "classifications.json"

    @property
    def settings(self) -> Path:
        """User settings (app/settings.py): level, plan options; git-ignored."""
        return self.data_dir / "settings.json"

    @property
    def checklist(self) -> Path:
        """Coverage checklist (app/checklist.py): your editable subpattern list; git-ignored."""
        return self.data_dir / "checklist.json"


@dataclass(frozen=True)
class QueueConfig:
    """Spaced re-solve spacing and triage (app/queue.py).

    intervals_days[k] = days until the next re-solve after reaching stage k:
    a miss → stage 0 (3d); a clean re-solve advances 0→1 (7d) → 2 (16d); a clean re-solve at the
    last stage converts the problem (leaves the queue). Any non-clean re-solve resets to stage 0.
    intervals_bugs: a solved miss tagged "bugs" (an execution slip, the idea was right) has its own
      short chain: one clean re-solve after these days converts it (user decision 2026-12-19).
    Triage value = freshness (if the last attempt is at most fresh_days old) × reason_factor[last fail tag]
      × (1 + days overdue / overdue_scale). Highest first; unsolved contest questions always lead.
      (Before 2026-12-19 it also used the big-tech boost and the pattern gap; both went with the engine.)
    archive_after_days: a due item at least this overdue whose value is below the median of the due items is
      archived (kept, not shown); it comes back when the problem is logged again or restored by hand.
    daily_reviews: re-solves shown on Today at a time (user decision 2026-12-19: 3).
    """

    intervals_days: tuple[int, ...] = (3, 7, 16)
    intervals_bugs: tuple[int, ...] = (7,)
    fresh_days: int = 7
    freshness: float = 1.5
    overdue_scale: float = 30.0
    reason_factor: tuple[tuple[str, float], ...] = (("pattern", 1.3), ("state", 1.3), ("slow", 1.1),
                                                     ("bugs", 1.0), ("", 1.0))
    archive_after_days: int = 30
    daily_reviews: int = 3


QUEUE = QueueConfig()


@dataclass(frozen=True)
class KnightConfig:
    """Contest goal: LeetCode's Knight badge (user decision 2026-12-17).

    target_rating: APPROXIMATE. Knight is the top 25% of contest ratings, so the cutoff moves.
    start_rating: the user's contest rating on 2026-12-17, shown until a logged contest has one.
    remind_days: Today asks for a contest when the last live one is at least this old.
    checkpoint_contests: live contests after which the results are worth a review.
    upsolve_days: an unsolved contest question should be upsolved within this many days (the prompt's
      "within 48 hours"); Today shows the deadline.
    """

    target_rating: int = 1850
    start_rating: int = 1500
    remind_days: int = 7
    checkpoint_contests: int = 6
    upsolve_days: int = 2


KNIGHT = KnightConfig()


@dataclass(frozen=True)
class ChecklistConfig:
    """Coverage checklist states (app/checklist.py; the upgrade prompt's "never / once / practised").
    practised_at: distinct solved problems for a subpattern to count as practised (the prompt said 4+);
    1 .. practised_at-1 is "once"."""
    practised_at: int = 4


CHECKLIST = ChecklistConfig()


@dataclass(frozen=True)
class ExploreConfig:
    """Explore suggestion (app/explore.py; user: "suggestion on problems based on unexplored patterns once in a
    while with a little problem suggestion ... around my level").
    per_week: problems suggested per week for the week's subpattern, one at a time (skips don't count).
    window / wide_window: |rating - level| allowed; the wide one is tried once when nothing fits.
    min_like_ratio: likes / (likes + dislikes) from the LeetCode catalog; filters badly written problems
      (the prompt's "bad descriptions" filter). Problems without votes pass.
    cooldown_weeks: a subpattern explored in the last N weeks isn't picked again while others are left.
    history_keep: how many past weekly picks are remembered."""
    per_week: int = 4
    window: int = 100
    wide_window: int = 200
    min_like_ratio: float = 0.5
    cooldown_weeks: int = 4
    history_keep: int = 12


EXPLORE = ExploreConfig()


@dataclass(frozen=True)
class PlanConfig:
    """Weekly plan (app/plan.py). Weekdays: Monday = 0 … Sunday = 6.
    contest_weekday: LeetCode's weekly contest (Sunday 02:30 UTC) and biweekly (Saturday 14:30 UTC) are both on
      Saturday in the Americas, the user's time zone.
    biweekly_anchor: one biweekly contest date; others are every 14 days from it. Default: Biweekly Contest 100
      (2023-03-18), from memory — NOT verified against LeetCode. The latest logged biweekly contest, or
      settings.biweekly_anchor, wins over it.
    virtual_weekday: the extra practice contest that brings a week to 2 contests.
    contest_slack_days: a contest logged up to this many days after its plan date still ticks it (a Saturday-night
      contest logged on Sunday)."""
    contest_weekday: int = 5
    biweekly_anchor: date = date(2023, 3, 18)
    virtual_weekday: int = 2
    contest_slack_days: int = 1


PLAN = PlanConfig()

CATALOG_MAX_AGE_DAYS = 30  # app/catalog.py: re-download the LeetCode problem list when older than this (was HeatConfig.max_age_days)
