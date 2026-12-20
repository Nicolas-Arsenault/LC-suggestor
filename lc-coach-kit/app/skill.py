"""Per-pattern skill ratings for the current band — the core of focus selection.

Replaces the one-way "graduated" status (user decision 2026-12-07): every pattern always has a
rating that can rise or fall, so practice is continuous.

Rating model (Elo-style performance rating, see config.SkillConfig):
    Σ_i w_i·(score_i − E(S, R_i)) + w0·(0.5 − E(S, R0)) = 0,   E(S,R) = 1/(1 + 10^((R − S)/400))
- R_i: the problem's rating (band midpoint if unknown). Difficulty enters through E: a miss on
  a hard problem lowers S less than a miss on an easy one; a clean solve of a hard one raises it more.
- score_i: clean 1 · solved-messy 0.5 · miss 0.
- w_i = recency (stats.recency_weight) × kind (redo/drill 0.5) × era (pre-baseline history 0.5).
- prior: w0 pseudo-attempts at R0 = band low pull a thinly-sampled pattern toward the floor.
The left side decreases monotonically in S, so the root is unique; we find it by bisection.

Focus (interview-optimizing): among core patterns that are NOT passing, priority =
gap-to-bar × interview weight (1 + min(asked-topic frequency, 20) / 20). The current focus is sticky
until it passes; a passing pattern that decays becomes a candidate again.
"""

from __future__ import annotations

import math

from dataclasses import asdict, dataclass, field
from datetime import date, datetime

from typing import Callable

from .config import SKILL, SkillConfig
from .patterns import CORE_PATTERNS, PATTERN_FREQUENCY, PATTERNS, patterns_for_entry
from .stats import is_clean, recency_weight

REDO_KINDS = frozenset({"redo", "drill"})


@dataclass
class PatternSkill:
    pattern: str
    rating: float
    attempts: int          # raw number of attempts mapped to this pattern (any era/kind)
    weighted_n: float      # Σ w (data weight, excluding the prior)
    fail_rate: float | None  # weighted share of non-clean outcomes; None without data
    passing: bool
    gap: float             # max(0, band top − rating)
    priority: float        # gap × interview weight (0 when passing)
    missing: list[str] = field(default_factory=list)  # key subpatterns not covered (coverage.py)

    @property
    def label(self) -> str:
        return PATTERNS.get(self.pattern, self.pattern)

    def state(self, cfg: SkillConfig = SKILL) -> str:
        """UI bucket: passing | near (within near_margin) | below | probe (too few attempts)."""
        if self.passing:
            return "passing"
        if self.attempts < cfg.min_attempts:
            return "probe"
        return "near" if self.gap <= cfg.near_margin else "below"

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(label=self.label, state=self.state(), rating=round(self.rating))
        return d


def expected(skill: float, rating: float) -> float:
    return 1.0 / (1.0 + 10 ** ((rating - skill) / 400.0))


def target_minutes(rating: float | None, cfg: SkillConfig = SKILL) -> int:
    """Interview time budget for a problem: low below time_split_rating, high from it.
    Unknown rating → the lenient (high) target."""
    if rating is None or rating >= cfg.time_split_rating:
        return cfg.target_minutes_high
    return cfg.target_minutes_low


def on_time(entry: dict, rating: float | None, cfg: SkillConfig = SKILL) -> bool:
    """True when the entry has no time (untimed) or took at most the target minutes."""
    t = entry.get("time")
    return t is None or t <= target_minutes(rating, cfg)


def outcome_score(entry: dict, cfg: SkillConfig = SKILL, rating: float | None = None) -> float:
    """clean on time 1 · clean over time over_time_score · solved-messy messy_score · miss 0,
    × the felt factor (SkillConfig.felt_factor: hard 0.9, struggled 0.8; unknown/absent 1).
    `rating` = the problem's rating (for the time target); None skips the time check."""
    if is_clean(entry):
        base = cfg.over_time_score if rating is not None and not on_time(entry, rating, cfg) else 1.0
    else:
        base = cfg.messy_score if entry["solved"] else 0.0
    return base * dict(cfg.felt_factor).get(entry.get("felt", ""), 1.0)


def solve_rating(samples: list[tuple[float, float, float]], prior_rating: float,
                 cfg: SkillConfig = SKILL) -> float:
    """samples = [(weight, problem_rating, score)]. Returns S solving the weighted equation."""
    def f(s: float) -> float:
        total = cfg.prior_weight * (0.5 - expected(s, prior_rating))
        for w, r, sc in samples:
            total += w * (sc - expected(s, r))
        return total  # decreasing in s

    lo, hi = cfg.search_lo, cfg.search_hi
    for _ in range(60):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


FREQ_CAP = 20.0  # % — Arrays & hashing (53%) is a catch-all tag on half of all problems


Freq = dict[str, float]  # pattern → asked frequency in %


NEW_KINDS = frozenset({"core", "stretch"})


def fit_solve_offset(samples: list[tuple[float, float, bool]], cfg: SkillConfig = SKILL) -> tuple[float, int]:
    """δ for P(solve) = E(S + δ, R), fitted to the user's own results (user decision 2026-12-19).

    samples: (S = pattern rating in effect, R = problem rating, solved?) for rated NEW problems.
    Returns (δ, n). Penalized maximum likelihood: solve_delta_prior_n pseudo-attempts at R = S whose
    soft outcome is E(δ0, 0), so the prior alone peaks at δ0 and real data pulls away from it as n grows.
    Grid search (1-point steps) over solve_delta_bounds: the likelihood is concave in δ, so the grid
    maximum is the optimum to within a point. No samples → (δ0, 0).
    """
    d0, k = cfg.solve_delta_prior, cfg.solve_delta_prior_n
    lo, hi = cfg.solve_delta_bounds
    p0 = expected(d0, 0.0)

    def ll(d: float) -> float:
        tot = 0.0
        for s, r, solved in samples:
            p = min(max(expected(s + d, r), 1e-9), 1 - 1e-9)
            tot += math.log(p if solved else 1 - p)
        q = min(max(expected(d, 0.0), 1e-9), 1 - 1e-9)
        return tot + k * (p0 * math.log(q) + (1 - p0) * math.log(1 - q))

    if not samples:
        return d0, 0
    best = max((lo + i for i in range(int(hi - lo) + 1)), key=ll)
    return float(best), len(samples)


def solve_samples(entries: list[dict], baseline_ts: int, ratings: dict[str, float],
                  rating_of: Callable[[dict], float | None],
                  patterns_of: Callable[[dict], list[str]]) -> list[tuple[float, float, bool]]:
    """(S, R, solved) for live rated NEW problems (core/stretch since the baseline).
    S = the weakest of the entry's rated patterns (the skill that limits the solve).
    Limitation: S is today's rating, not the one at the time of the attempt (in-sample fit)."""
    out = []
    for e in entries:
        if e["ts"] < baseline_ts or e.get("kind") not in NEW_KINDS:
            continue
        r = rating_of(e)
        rs = [ratings[p] for p in patterns_of(e) if p in ratings]
        if r is None or not rs:
            continue
        out.append((min(rs), float(r), bool(e.get("solved"))))
    return out


def interview_weight(pattern: str, freq: Freq | None = None) -> float:
    """1 + min(frequency, 20)/20, frequency in % from `freq` (heat.effective_frequency: big-tech,
    recency-weighted) or the static PATTERN_FREQUENCY when None. Capped so an untested catch-all
    tag (Arrays & hashing) can't outrank a pattern with a demonstrated gap (e.g. union-find after
    6 straight misses)."""
    table = PATTERN_FREQUENCY if freq is None else freq
    return 1.0 + min(table.get(pattern, 0), FREQ_CAP) / 20.0


def rate_patterns(entries: list[dict], baseline_ts: int, band: list[int], today: date,
                  cfg: SkillConfig = SKILL, freq: Freq | None = None,
                  estimated: Callable[[dict], tuple[float, float] | None] | None = None,
                  patterns_of: Callable[[dict], list[str]] | None = None,
                  missing: dict[str, list[str]] | None = None,
                  imported: list[tuple[float, int | None, list[str]]] | None = None) -> dict[str, PatternSkill]:
    """Rate every pattern (all keys except "other") for `band`. Pure.

    Entries before `baseline_ts` count with history_weight; redo/drill with redo_weight.
    Patterns with no attempts get the prior rating (band low) and are never passing.
    An entry without a rating uses `estimated(entry)` → (rating, weight) for problems with an estimated rating (estimate.py; the
    weight reflects the measured estimate error); otherwise the band midpoint, as before.
    `patterns_of(entry)` gives the attempt's patterns (Coach.attempt_patterns: your subpattern
    topic > the problem's classification > your plain topics); default: the logged topics only.
    Scores are time-aware (outcome_score with the problem's rating).
    `missing` = pattern → key subpatterns not covered (coverage.py): such a pattern isn't passing,
    and its focus priority uses ≥ coverage_gap_per_sub points per missing subpattern.
    `imported` = (rating, solved ts | None, patterns) per LeetCode solve NOT in the log
    (lc_profile.py): light evidence (SkillConfig.import_*), capped per pattern, never counted
    in `attempts`, so it can lift an untested pattern off the prior but can't make it pass.
    """
    missing = missing or {}
    low, high = band
    mid = (low + high) / 2
    samples: dict[str, list[tuple[float, float, float]]] = {p: [] for p in PATTERNS if p != "other"}
    counts = {p: 0 for p in samples}
    for e in entries:
        w = recency_weight(e, today)
        if e["kind"] in REDO_KINDS:
            w *= cfg.redo_weight
        if e["ts"] < baseline_ts:
            w *= cfg.history_weight
        r = e["rating"]
        if r is None:
            est = estimated(e) if estimated else None
            if est is not None:
                r, w = est[0], w * est[1]
            else:
                r = mid
        sc = outcome_score(e, cfg, float(r))
        for p in (patterns_of or patterns_for_entry)(e):
            if p in samples:
                samples[p].append((w, float(r), sc))
                counts[p] += 1
    logged = {p: list(smp) for p, smp in samples.items()}  # stats below use logged attempts only
    imp: dict[str, list[tuple[float, float, float]]] = {}
    for r, ts, pats in imported or []:
        age = ((today - datetime.fromtimestamp(ts / 1000).date()).days if ts else cfg.import_undated_age_days)
        w = cfg.import_weight * 0.5 ** (max(0, age) / cfg.import_half_life_days)
        for p in pats:
            if p in samples:
                imp.setdefault(p, []).append((w, float(r), cfg.import_score))
    for p, smp in imp.items():
        total = sum(w for w, _, _ in smp)
        scale = min(1.0, cfg.import_cap / total) if total else 0.0
        samples[p].extend((w * scale, r, sc) for w, r, sc in smp)
    out: dict[str, PatternSkill] = {}
    for p, smp in samples.items():
        rating = solve_rating(smp, float(low), cfg)
        wn = sum(w for w, _, _ in logged[p])
        fail = (sum(w * (1 - sc) for w, _, sc in logged[p]) / wn) if wn else None
        miss = list(missing.get(p, []))
        passing = rating >= high and counts[p] >= cfg.min_attempts and not miss
        gap = 0.0 if passing else max(0.0, high - rating)
        # an under-sampled pattern already rated above the bar still needs attempts: a minimal
        # priority (1 point) so it isn't ignored; missing key subpatterns count as a gap too
        need = max(gap, cfg.coverage_gap_per_sub * len(miss), 1.0)
        priority = 0.0 if passing else need * interview_weight(p, freq)
        out[p] = PatternSkill(p, rating, counts[p], wn, fail, passing, gap, priority, miss)
    return out


@dataclass
class FocusChoice:
    chosen: str
    previous: str
    switched: bool
    why: str


def choose_focus(skills: dict[str, PatternSkill], current: str | None,
                 core: list[str] = CORE_PATTERNS, freq: Freq | None = None,
                 gains: dict[str, float] | None = None, block_done: str | None = None) -> FocusChoice:
    """Sticky focus selection over `core` (patterns.core_patterns(band)).

    - current focus is a core pattern that isn't passing → keep it, unless `block_done` (the
      focus block hit its attempt/day limit, decisions._block_done): then rotate to the best OTHER
      pattern so one hard-to-serve pattern can't hold the focus forever
    - else, with `gains` (expected.py: how much practising a pattern would raise your expected
      clean rate on recent big-tech questions) → the non-passing core pattern with the largest gain
    - without gains (no big-tech data / classification yet) → the highest priority
      (gap × interview weight); ties → more interview-frequent, then name
    - every core pattern passing → keep current (the band raise handles moving forward)
    """
    cur = current if current in core else None
    if cur and not skills[cur].passing and not block_done:
        s = skills[cur]
        fail = f", {s.fail_rate:.0%} not clean" if s.fail_rate is not None else ""
        return FocusChoice(cur, cur, False,
                           f"stays the focus until it passes or the block ends (10 attempts / 7 days) · {s.attempts} attempts{fail}")
    cands = [skills[p] for p in core if not skills[p].passing and not (block_done and p == cur)]
    if not cands:
        keep = cur or core[0]
        return FocusChoice(keep, current or "", False, "every core pattern is passing")
    table = PATTERN_FREQUENCY if freq is None else freq
    if gains and any(gains.get(s.pattern, 0) > 0 for s in cands):
        best = max(cands, key=lambda s: (gains.get(s.pattern, 0.0), s.priority, s.pattern))
        why = (f"raises your expected clean rate on recent big-tech questions the most "
               f"(+{gains[best.pattern] * 100:.1f} points from the next block)")
    else:
        best = max(cands, key=lambda s: (s.priority, table.get(s.pattern, 0), s.pattern))
        why = (f"largest interview-weighted gap: {round(best.gap)} below the bar × "
               f"{interview_weight(best.pattern, freq):.1f} interview weight")
    if cur and skills[cur].passing:
        why = f"{PATTERNS[cur]} is now passing; next: " + why
    elif cur and block_done:
        why = f"{PATTERNS[cur]} block done ({block_done}); next: " + why
    return FocusChoice(best.pattern, current or "", best.pattern != current, why)
