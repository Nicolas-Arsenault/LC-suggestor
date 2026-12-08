"""Paths and tunable constants.

Thresholds from `data/decision_rules.md` are added here (one place to tune them) as the
milestones that use them land. Paths are resolved relative to the kit folder so the app
works no matter which directory it is launched from.
"""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass(frozen=True)
class DecisionConfig:
    """Thresholds from decision_rules.md sections A–D (edit here to retune behavior).

    A) switch focus: focus_min_attempts cold attempts on the focus pattern with
       focus_min_unlabeled of them served in the mixed tail; graduate at
       >= focus_graduate_rate clean AND >= 1 clean unlabeled. Fast-track if the first
       fast_track_n attempts are all clean. Stuck if after stuck_after attempts the clean
       rate is < stuck_rate → drop the focus difficulty by stuck_rating_drop.
    B/C) band: need band_min_samples cold entries since the last band change; raise when
       >= raise_min_clean of the trailing 12 are cold-clean AND <= raise_max_leaks misses are
       execution/reading; lower when the trailing clean rate < lower_rate. Move by band_step.
    focus_override_margin: combined focus rule — a non-roadmap pattern (>=min_attempts) must
       beat the roadmap pick's weighted fail-rate by this much to take over (our choice, 0.20).
    """

    focus_min_attempts: int = 5
    focus_min_unlabeled: int = 2
    focus_graduate_rate: float = 0.70
    fast_track_n: int = 3
    stuck_after: int = 8
    stuck_rate: float = 0.50
    stuck_rating_drop: int = 50
    band_min_samples: int = 10
    raise_min_clean: int = 8
    raise_max_leaks: int = 1
    lower_rate: float = 0.35
    band_step: int = 100
    focus_override_margin: float = 0.20


DECISIONS = DecisionConfig()


@dataclass(frozen=True)
class QueueConfig:
    """Spaced re-solve spacing (build_prompt.md feature 3 / SPEC "Conversion").

    intervals_days[k] = days until the next re-solve after reaching stage k:
    a miss → stage 0 (3d); a clean re-solve advances 0→1 (7d) → 2 (16d); a clean re-solve at the
    last stage converts the problem (leaves the queue). Any non-clean re-solve resets to stage 0.
    """

    intervals_days: tuple[int, ...] = (3, 7, 16)


QUEUE = QueueConfig()


@dataclass(frozen=True)
class BatchConfig:
    """batch_prompt.md STEP 1–4 shape.

    size: problems per batch (6 = 4 focus + 2 tail, the ~70/30 split).
    focus_share: fraction of new problems drilling the focus pattern.
    edge_width: new problems are biased into [band_high - edge_width, band_high]
        (the "1680–1750 edge" of a 1600–1750 band).
    edge_bias: probability a non-probe slot draws from the edge window (else full band).
    probe_width / probes: `probes` slots drawn from the very top [high - probe_width, high]
        to probe readiness ("include 1–2 at the top of the band").
    max_resolves: due re-solves surfaced per batch (SPEC routine: 1–2/day), most overdue first.
    """

    size: int = 6
    focus_share: float = 0.7
    edge_width: int = 70
    edge_bias: float = 0.7
    probe_width: int = 25
    probes: int = 1
    max_resolves: int = 2


BATCH = BatchConfig()


@dataclass(frozen=True)
class ReadinessConfig:
    """SPEC "Definition of big-tech ready" — all five must hold.

    1 band: band low >= ready_band_low, and >= band_clean_min of the trailing 12 cold attempts
      rated >= ready_band_low are cold-clean (8/12 ≈ 65%).
    2 coverage: every core pattern (patterns.CORE_PATTERNS) graduated.
    3 mixed recognition: >= mixed_rate cold-clean over tail-served cold attempts in the decision
      window, with at least mixed_min_samples of them (our minimum; SPEC gives none).
    4 leaks: < leak_rate of in-window cold misses are execution/reading, with at least
      leak_min_cold cold attempts in the window (our minimum).
    5 performance: >= mocks_needed clean entries tagged with the "Mock" topic.
    """

    ready_band_low: int = 1700
    band_clean_min: int = 8
    mixed_rate: float = 0.70
    mixed_min_samples: int = 10
    leak_rate: float = 0.15
    leak_min_cold: int = 10
    mocks_needed: int = 5


READINESS = ReadinessConfig()
