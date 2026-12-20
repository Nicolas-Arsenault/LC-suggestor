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

    @property
    def current_batch(self) -> Path:
        """The active batch (service.Coach): kept until every problem in it is logged."""
        return self.data_dir / "current_batch.json"

    @property
    def contests(self) -> Path:
        """Logged LeetCode contests (app/contests.py, Knight push); git-ignored."""
        return self.data_dir / "contests.json"

    @property
    def company_freq(self) -> Path:
        """Big-tech company-frequency dataset (app/heat.py), downloaded by bootstrap; git-ignored."""
        return self.data_dir / "company_freq.json"

    @property
    def catalog(self) -> Path:
        """LeetCode problem list (app/catalog.py): difficulty, acceptance, premium, tags; git-ignored."""
        return self.data_dir / "lc_catalog.json"

    @property
    def lc_dataset(self) -> Path:
        """LeetCodeDataset: statements + verified tests for mocks (app/lcdataset.py); git-ignored."""
        return self.data_dir / "lc_dataset.json"

    @property
    def lld_bank(self) -> Path:
        """OOD problem bank (app/lld.py; GPL-3.0 source, downloaded locally, git-ignored)."""
        return self.data_dir / "lld_bank.json"

    @property
    def interview_reports(self) -> Path:
        """Interview reports mined from LeetCode Discuss (app/reports.py); git-ignored."""
        return self.data_dir / "interview_reports.json"

    @property
    def mocks(self) -> Path:
        """One folder per mock interview (app/mock.py); git-ignored."""
        return self.data_dir / "mocks"

    @property
    def solved(self) -> Path:
        """Problems solved on LeetCode, imported from your profile (app/lc_profile.py); git-ignored."""
        return self.data_dir / "lc_solved.json"

    @property
    def classifications(self) -> Path:
        """Problem → subpattern classification cache (app/classify.py); git-ignored."""
        return self.data_dir / "classifications.json"

    @property
    def estimate_calibration(self) -> Path:
        """Calibration written by `python -m app.estimate --benchmark` (overrides EstimateConfig)."""
        return self.data_dir / "estimate_calibration.json"

    @property
    def estimates(self) -> Path:
        """Estimated ratings for unrated hot problems (app/estimate.py); git-ignored."""
        return self.data_dir / "estimated_ratings.json"


@dataclass(frozen=True)
class SkillConfig:
    """Per-pattern skill ratings (app/skill.py) — replaces "graduated" (user decision 2026-12-07).

    A pattern's rating S solves  Σ w·(score − E(S,R)) + prior_weight·(0.5 − E(S,R0)) = 0
    with E(S,R) = 1/(1+10^((R−S)/400)), R0 = band low.
    score: clean 1, solved-messy `messy_score`, miss 0.
    w = recency × (redo_weight for redo/drill) × (history_weight before the stats baseline).
    passing: rating ≥ band top AND attempts ≥ min_attempts.
    focus_window: focus problems are served in [focus rating, focus rating + focus_window].
    near_margin: UI shows "near" when within this many points of the bar.
    """

    prior_weight: float = 2.0
    history_weight: float = 0.5
    redo_weight: float = 0.5
    messy_score: float = 0.5
    # Time-aware scoring (user, 2026-12-08): a clean solve over the target time scores
    # over_time_score instead of 1. Target = target_minutes_low below time_split_rating, else
    # target_minutes_high (interviews give ~20 min per medium, ~30 for a hard one). No time → 1.
    over_time_score: float = 0.75
    # How the problem felt (user decision 2026-12-08, entry field `felt`): multiplies the score, so a
    # shaky solve moves the rating (and the band solve rate) less. "" = not given.
    # Imported LeetCode solves (lc_profile.py, user decision 2026-12-08: "light evidence"): each
    # counts as score import_score (solved, cleanliness unknown) with weight
    # import_weight × 0.5^(age / import_half_life_days); no date → import_undated_age_days old.
    # A pattern's import weight is capped at import_cap pseudo-attempts. Imports never count as
    # attempts (passing still needs min_attempts logged ones), coverage or band evidence.
    import_score: float = 0.75
    import_weight: float = 0.2
    import_half_life_days: int = 365
    import_undated_age_days: int = 730
    import_cap: float = 3.0
    felt_factor: tuple[tuple[str, float], ...] = (("", 1.0), ("easy", 1.0), ("ok", 1.0),
                                                   ("hard", 0.9), ("struggled", 0.8))
    target_minutes_low: int = 20
    target_minutes_high: int = 30
    time_split_rating: int = 1800
    # A pattern rated ≥ the bar but missing key subpatterns isn't passing; its focus priority uses
    # at least this many points per missing key subpattern as its gap (coverage.py).
    coverage_gap_per_sub: int = 25
    min_attempts: int = 5
    focus_window: int = 100
    near_margin: int = 100
    search_lo: float = 600.0
    search_hi: float = 3600.0
    # P(solve) fitted to the user's own results (skill.fit_solve_offset, user decision 2026-12-19):
    # P(solve) = E(S + δ, R). The pattern rating S predicts a CLEAN solve; δ says how much more likely
    # any solve is. Prior δ0 = solve_delta_prior with solve_delta_prior_n pseudo-attempts (keeps the fit
    # stable on ~60 problems); clamped to solve_delta_bounds.
    solve_delta_prior: float = 100.0
    solve_delta_prior_n: float = 20.0
    solve_delta_bounds: tuple[float, float] = (0.0, 250.0)


SKILL = SkillConfig()


@dataclass(frozen=True)
class DecisionConfig:
    """Band decisions (decision_rules.md, as amended 2026-12-07).

    RAISE (+band_step), user decision 2026-12-08 ("my recent band solve rate >= 50% throughout the
       patterns, weighted"; replaced "85% of core patterns passing, none > 100 below"):
       decisions.band_solve_rate over live cold attempts since the band change, in the last
       raise_window_days, rated >= band low, newest raise_window_n:
       - rate = interview-weighted mean of per-pattern mean outcome scores >= raise_rate
       - breadth: core patterns with >= raise_min_per_pattern attempts hold >= raise_breadth of
         the total interview weight (you can't raise by grinding one pattern)
       - >= raise_min_samples attempts in the window
       Pattern passing / coverage still drive the focus, not the raise.
    LOWER (−band_step): with >= band_min_samples live cold entries since the last band change,
       the MEDIAN core-pattern rating is more than lower_margin below the band's low end
       (user decision 2026-12-08, replacing rule C "trailing-12 cold-clean < 35%": the coach serves
       problems you clean-solve ~36–50% of the time on purpose, so rule C fired constantly; in
       simulation it dropped the band 1600 → 1100 and kept it there, tools/simulate.py).
    FOCUS BLOCK (user decision 2026-12-08): the focus switches when it passes OR after
       focus_block_attempts attempts / focus_block_days days on it, to the next-best pattern
       (in simulation a sticky focus on a pattern with no servable problems lasted 106 days).
    Rule A (graduation) and the 8-of-12 raise rule were removed by the user's redesign.
    """

    band_min_samples: int = 10
    lower_margin: int = 50
    focus_block_attempts: int = 10
    focus_block_days: int = 7
    band_step: int = 100
    raise_rate: float = 0.5
    raise_breadth: float = 0.6
    raise_min_per_pattern: int = 2
    raise_min_samples: int = 15
    raise_window_days: int = 30
    raise_window_n: int = 60


DECISIONS = DecisionConfig()


@dataclass(frozen=True)
class QueueConfig:
    """Spaced re-solve spacing (build_prompt.md feature 3 / SPEC "Conversion").

    intervals_days[k] = days until the next re-solve after reaching stage k:
    a miss → stage 0 (3d); a clean re-solve advances 0→1 (7d) → 2 (16d); a clean re-solve at the
    last stage converts the problem (leaves the queue). Any non-clean re-solve resets to stage 0.
    """

    intervals_days: tuple[int, ...] = (3, 7, 16)
    # Triage (user decision 2026-12-19: the queue grew faster than 2 re-solves a day could clear it).
    # intervals_bugs: a solved miss tagged "bugs" (an execution slip, the idea was right) has its own
    #   short chain: one clean re-solve after these days converts it.
    # value = big-tech boost × (1 + pattern gap / gap_scale) × freshness (if the lesson is at most
    #   fresh_days old) × reason_factor[last fail tag]. Highest value is re-solved first.
    # archive_after_days: a due item at least this overdue whose value is below the median of the due
    #   items is archived (kept, not served) until its pattern becomes the focus.
    intervals_bugs: tuple[int, ...] = (7,)
    gap_scale: float = 100.0
    fresh_days: int = 7
    freshness: float = 1.5
    reason_factor: tuple[tuple[str, float], ...] = (("pattern", 1.3), ("state", 1.3), ("slow", 1.1),
                                                     ("bugs", 1.0), ("", 1.0))
    archive_after_days: int = 30


QUEUE = QueueConfig()


@dataclass(frozen=True)
class BatchConfig:
    """batch_prompt.md STEP 1–4 shape.

    size: problems per batch (6 = 4 focus + 2 tail, the ~70/30 split).
    focus_share: fraction of new problems drilling the focus pattern.
    edge_width: picks are biased into the top `edge_width` of their window
        (the "1680–1750 edge" of a 1600–1750 band; for focus, of the focus window).
    edge_bias: probability a non-probe slot draws from the edge window (else the full window).
    probe_width / probes: `probes` TAIL slots drawn from the very top [high - probe_width, high]
        of the band to probe cross-pattern readiness ("include 1–2 at the top of the band").
    max_resolves: due re-solves surfaced per batch (SPEC routine: 1–2/day), in the order given.
    contest_slots: new problems drawn from the top of the band, [high - contest_width, high], real
        contest ratings only. contest_allow_tags: topics the interview filter drops but contests ask,
        let in for these slots only. The focus/tail split applies to the remaining slots.
    targeting (user decision 2026-12-19): "solve" aims every focus/tail/weakness/maintenance pick at
        `target_solve` = the predicted chance to solve it, P(solve) = E(S + δ, R) with δ fitted to the
        user's results (skill.fit_solve_offset) and S the problem's own pattern rating (the focus
        rating for focus slots). Weight = big-tech boost × exp(−((R − R*)/sigma)²), where
        R* = S + δ + 400·log10(1/target_solve − 1). "edge" = the previous window + edge-bias picker
        (edge_width/edge_bias), kept ONLY so tools/simulate.py can compare against it.
    source_mix: share of new problems per source over a rolling `source_days` window
        (big_tech = on the company-frequency lists or rating-estimated; report = asked in a LeetCode
        Discuss interview report; contest = real contest rating, on neither list). Each slot draws
        from the most under-quota source that has a candidate; an empty source falls through to the
        next. Empty tuple = no quota.
    """

    size: int = 6
    focus_share: float = 0.7
    edge_width: int = 70
    edge_bias: float = 0.7
    probe_width: int = 25
    probes: int = 1
    max_resolves: int = 2
    serve_premium: bool = True   # user has LeetCode Premium (2026-12-08); False skips premium-only problems
    contest_slots: int = 0
    contest_width: int = 100
    contest_allow_tags: tuple[str, ...] = ("number-theory", "combinatorics")
    targeting: str = "solve"
    target_solve: float = 0.5    # simulation 2026-12-19: 0.45–0.55 tie, 0.6 worse, 0.7 −1 pt; user prefers harder
    sigma: float = 50.0
    source_mix: tuple[tuple[str, float], ...] = (("big_tech", 0.5), ("contest", 0.25), ("report", 0.25))
    source_days: int = 7


BATCH = BatchConfig()

# Knight push (user decision 2026-12-17): ~2 h a day = 3 new problems (30 min each) + 2 re-solves
# (15 min each). 1 focus + 1 tail + 1 contest problem: less focus than BATCH's 4 + 2 on purpose, for
# cold recognition and for the breadth the band raise needs. No separate probe: the contest slot
# already sits at the top of the band. It was planned ABOVE the band (high to high + 100), but in
# simulation that mix lost to BATCH for learners at 1500-1600 (docs/ARCHITECTURE.md, Knight push).
PUSH_BATCH = BatchConfig(size=3, focus_share=0.5, probes=0, max_resolves=2, contest_slots=1)


@dataclass(frozen=True)
class KnightConfig:
    """Push for LeetCode's Knight badge, next to the interview goal (user decision 2026-12-17).

    enabled: batches use PUSH_BATCH; False restores BATCH. Due re-solves are ordered by queue.triage
        either way (2026-12-19). The contest log works either way.
    target_rating: APPROXIMATE. Knight is the top 25% of contest ratings, so the cutoff moves.
    start_rating: the user's contest rating on 2026-12-17, shown until a logged contest has one.
    remind_days: Today asks for a contest when the last live one is at least this old.
    checkpoint_contests: live contests after which the results are worth a review.
    """

    enabled: bool = True
    target_rating: int = 1850
    start_rating: int = 1500
    remind_days: int = 7
    checkpoint_contests: int = 6


KNIGHT = KnightConfig()


@dataclass(frozen=True)
class ReadinessConfig:
    """SPEC "Definition of big-tech ready" — all five must hold.

    1 band: band low >= ready_band_low, and >= band_clean_min of the trailing 12 cold attempts
      rated >= ready_band_low are cold-clean (8/12 ≈ 65%).
    2 coverage: every core pattern (patterns.CORE_PATTERNS) passing (skill.py: rated ≥ band top, ≥ 5 attempts).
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


@dataclass(frozen=True)
class HeatSource:
    """One company-frequency dataset repo (app/heat.py downloads every source and blends them).

    - name: short id, used in the cache's "sources" block and in "missing" entries.
    - repo_raw: base URL of the raw files; a file is <repo_raw>/<company dir>/<filename>.
    - commits_api: GitHub API URL of the repo's latest commit; its date is the source's "as of"
      date, which decides the staleness weight. A failed call → as_of None → full weight.
    - window_files: (window key, filename) pairs. Window keys are shared by all sources.
    - lower_dirs: company folders are lower-case ("google") instead of HeatConfig.companies' case.
    """
    name: str
    repo_raw: str
    commits_api: str
    window_files: tuple[tuple[str, str], ...]
    lower_dirs: bool = False


# Checked 2026-12-08: liquidslr last updated 2026-10-20; snehasishroy holds data "as of 12 July"
# 2026 (commit 2026-08-15). Both have no license: personal-use cache only, never committed.
LIQUIDSLR = HeatSource(
    name="liquidslr",
    repo_raw="https://raw.githubusercontent.com/liquidslr/leetcode-company-wise-problems/main",
    commits_api="https://api.github.com/repos/liquidslr/leetcode-company-wise-problems/commits?per_page=1",
    window_files=(("30d", "1. Thirty Days.csv"), ("3mo", "2. Three Months.csv"),
                  ("6mo", "3. Six Months.csv"), ("older", "4. More Than Six Months.csv")),
)
SNEHASISHROY = HeatSource(
    name="snehasishroy",
    repo_raw="https://raw.githubusercontent.com/snehasishroy/leetcode-companywise-interview-questions/master",
    commits_api="https://api.github.com/repos/snehasishroy/leetcode-companywise-interview-questions/commits?per_page=1",
    window_files=(("30d", "thirty-days.csv"), ("3mo", "three-months.csv"),
                  ("6mo", "six-months.csv"), ("older", "more-than-six-months.csv")),
    lower_dirs=True,
)


@dataclass(frozen=True)
class HeatConfig:
    """Big-tech "heat" (app/heat.py): how often and how recently big tech asked each problem.

    heat(problem) = Σ_company company_weight × Σ_window window_weight[window] × frequency/100,
    where frequency (0–100) is relative within one company+window list of the dataset.
    - companies: the combined big-tech signal (user decision 2026-12-08: no single target company,
      every big-tech company counts equally). Folder names of the dataset repo.
    - window_weights: recent asks weigh most. The windows overlap (a problem asked last week is in
      the 30-day AND the 3-month list), which adds to the recency boost on purpose.
    - pattern_difficulties: only these difficulties shape the per-pattern frequency (EASY problems
      like Two Sum top every list but say little about the 1600–2000 goal).
    - batch_boost / boost_percentile: in a batch draw, a problem's weight is multiplied by
      1 + batch_boost × min(1, heat / P), P = the boost_percentile of non-zero heats.
      Never-asked problems keep weight × 1: they're less likely, not excluded.
    - max_age_days: run.sh re-downloads the dataset when the cached copy is older than this.
    - sources: the dataset repos, blended per company+window (user decision 2026-12-08: a second
      source cuts the single-source risk). A source whose as-of date is more than
      stale_gap_days older than the newest source's counts stale_weight instead of 1.
    """
    sources: tuple[HeatSource, ...] = (LIQUIDSLR, SNEHASISHROY)
    stale_gap_days: int = 90
    stale_weight: float = 0.5
    companies: tuple[str, ...] = (
        "Google", "Meta", "Amazon", "Microsoft", "Apple", "Uber", "Bloomberg", "LinkedIn", "Airbnb",
        "Netflix", "ByteDance", "TikTok", "DoorDash", "Stripe", "Databricks", "Snowflake", "Nvidia",
        "Salesforce", "Oracle", "Adobe",
    )
    window_weights: tuple[tuple[str, float], ...] = (
        ("30d", 1.0), ("3mo", 0.6), ("6mo", 0.35), ("older", 0.1),
    )
    pattern_difficulties: tuple[str, ...] = ("MEDIUM", "HARD")
    batch_boost: float = 3.0
    boost_percentile: float = 0.9
    max_age_days: int = 30
    min_problems: int = 200   # sanity check on each source's download


HEAT = HeatConfig()


@dataclass(frozen=True)
class EstimateConfig:
    """Estimated ratings for unrated hot problems (app/estimate.py, user decision 2026-12-08).

    - difficulties: which LeetCode difficulties get an estimate (EASY sits below the goal range).
    - Only problems big tech asked (heat > 0) and without a zerotrac rating are estimated.
    - Data estimate: per difficulty, rating = a + b·logit(acceptance), fit on the zerotrac-rated
      problems. Mean error ≈ ±175 (MEDIUM) / ±205 (HARD) on 2026-12-08 data, and classics (#1–745)
      are extrapolated (the first real CLI run put most classics 100–400 BELOW the data estimate),
      so it's only the starting point.
    - CLI refinement: cli_chunk problems per Claude CLI call, with anchors known ratings for
      calibration; the answer is clamped to data ± cli_max_shift and to [rating_min, rating_max].
      cli_max_errors consecutive failed calls stop the background job.
    - Calibration (measured 2026-12-08 by `python -m app.estimate --benchmark`, on the 60 newest
      rated problems, which the CLI can't have memorized; on 60 OLD rated problems the CLI was off by
      only ±7, i.e. it recalled published ratings, so that set is useless for calibration):
      data alone MAE 154, CLI alone (median of 3) 149, blend 0.8·CLI + 0.2·data + bias → MAE 130.
      final = calib_weight_cli·cli + (1 − w)·data + calib_bias[difficulty]  (negative bias: both
      sources rate problems too high). `data/estimate_calibration.json`, written by a new
      benchmark run, overrides these values.
    - Skill weight: an attempt on an estimated problem counts × 1/(1 + (mae/200)²), clamped to
      [0.5, 1] (mae 130 → 0.70): the outcome is real, its difficulty is uncertain.
    """
    difficulties: tuple[str, ...] = ("MEDIUM", "HARD")
    cli_chunk: int = 25
    anchors: int = 16
    cli_max_shift: int = 400
    cli_max_errors: int = 3
    rating_min: int = 800
    rating_max: int = 3200
    calib_weight_cli: float = 0.8
    calib_bias: tuple[tuple[str, int], ...] = (("MEDIUM", -39), ("HARD", -109))
    calib_mae: int = 130
    calib_note: str = "measured 2026-12-08 on the 60 newest rated problems"


ESTIMATE = EstimateConfig()


@dataclass(frozen=True)
class CoverageConfig:
    """Subpattern coverage (app/coverage.py).
    key_share: key subpatterns = the hottest ones holding ≥ this share of the pattern's heat.
    window_days: a cold-clean on-time solve covers its subpattern for this long.
    maintenance_days: a passing pattern untouched this long gets one tail slot."""
    key_share: float = 0.8
    window_days: int = 45
    maintenance_days: int = 21
    # Weakness slot (user decision 2026-12-08): a recent non-clean or "struggled" attempt whose
    # subpattern you haven't solved clean since gets one batch slot from that subpattern.
    # weak_days: how far back to look. weak_recognition: rating window (below the failed problem)
    # for "pattern" misses / struggled; weak_execution: ± window for bugs/state/slow/messy.
    weak_days: int = 14
    weak_recognition: tuple[int, int] = (-100, -50)
    weak_execution: tuple[int, int] = (-50, 50)


COVERAGE = CoverageConfig()


@dataclass(frozen=True)
class ExpectedConfig:
    """Expected readiness (app/expected.py).
    low/high: the rating range of big-tech questions it averages over (the goal range).
    uncovered_factor: P(clean) multiplier for a problem whose subpattern you haven't covered.
    step: the rating a focus block is assumed to add when ranking patterns by gain."""
    low: int = 1600
    high: int = 2000
    uncovered_factor: float = 0.7
    step: int = 100


EXPECTED = ExpectedConfig()


@dataclass(frozen=True)
class MockConfig:
    """Voice mock interviews (app/mock.py, speech.py, runner.py), user decision 2026-12-08.
    minutes: the round length (auto-submit). followups: spoken follow-up questions after submit.
    per_week / min_gap_days: "Mock due" on Today. test_timeout: seconds per hidden test.
    model_file: Whisper model under data/. keep_audio: keep recordings after transcription.
    recent_patterns: no pattern repeats from this many previous mocks.
    OOD mocks (user, 2026-12-08): ood_minutes per round, ood_per_week suggested (separate from the
    coding per_week), ood_report_days / ood_recent_days: report windows for the pick weight,
    ood_min_reports: reports needed before a question outside the bank becomes a candidate.
    ood_max_requirements: a bank spec longer than this (some are whole products, e.g. LinkedIn has 17)
    is trimmed by Claude to a 50-minute core chosen from that list (llm.ood_trim: indices only)."""
    minutes: int = 45
    followups: int = 2
    per_week: int = 2
    min_gap_days: int = 2
    test_timeout: float = 10.0
    model_file: str = "models/ggml-small.en.bin"
    keep_audio: bool = False
    recent_patterns: int = 4
    ood_minutes: int = 50
    ood_per_week: int = 1
    ood_report_days: int = 365
    ood_recent_days: int = 180
    ood_min_reports: int = 2
    ood_max_requirements: int = 8


MOCK = MockConfig()


@dataclass(frozen=True)
class GoalConfig:
    """Long-term goal (user, 2026-12-08): interview-type problems up to 1800–2000, the hard end
    of big-tech loops. Reached when the band's top (the passing bar) is >= target_high."""

    target_low: int = 1800
    target_high: int = 2000


GOAL = GoalConfig()
