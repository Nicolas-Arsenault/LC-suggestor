"""Band and focus decisions, driven by per-pattern skill ratings (app/skill.py).

Redesign (user decision 2026-12-07) — replaces rule A ("graduated") and the 8-of-12 raise:
- FOCUS: practise the current focus pattern until it passes the band (≥ band top, ≥ 5 attempts,
  key subpatterns covered) OR its block ends (10 attempts / 7 days, user decision 2026-12-08), then
  switch to the core pattern with the largest expected-readiness gain (expected.py).
  Patterns can decay below the bar and become focus again — practice never "finishes".
- BAND RAISE (+100), user decision 2026-12-08: the recent band solve rate (band_solve_rate:
  interview-weighted mean of per-pattern outcome scores, attempts rated ≥ band low since the band
  change, last 30 days / 40 attempts) ≥ 50%, spread over patterns holding ≥ 60% of the interview
  weight, with ≥ 15 such attempts. Only attempts since the change count, so the same data can't
  raise twice. Core = patterns.core_patterns(band).
- BAND LOWER (−100): ≥ band_min_samples LIVE cold entries since the last band change and the
  median core-pattern rating is > 50 below the band's low end (replaced rule C on 2026-12-08, see
  DecisionConfig).
- One band change per evaluation; the band window restarts on a change.

Contract
- `evaluate(state, entries, baseline_ts, today)` is PURE and returns every number used.
- `apply(state, ev, now_ts)` returns a NEW state with fired decisions applied and the reason
  recorded in band_history / focus_history ("apply automatically but always show why").
"""

from __future__ import annotations

import copy
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable

from .config import DECISIONS, SKILL, STATS, DecisionConfig, SkillConfig, StatsConfig

from .patterns import PATTERNS, core_patterns, patterns_for_entry
from .skill import FocusChoice, PatternSkill, choose_focus, interview_weight, outcome_score, rate_patterns
from .state import CoachState
from .stats import entry_date, is_cold, newest_first

SlotOf = Callable[[dict], "str | None"]   # entry → batch slot it was served in (readiness.py)
LEAK_BUCKETS = frozenset({"execution", "reading"})


@dataclass(frozen=True)
class BandRate:
    """The raise criterion (user decision 2026-12-08). rate = interview-weighted mean of the
    per-pattern mean outcome scores; breadth = weight share of core patterns with >= raise_min_per_pattern
    attempts; samples = attempts in the window; patterns = how many patterns have any."""
    rate: float | None
    breadth: float
    samples: int
    patterns: int


@dataclass
class BandDecision:
    action: str            # raise | lower | hold
    passing: int           # core patterns passing
    core: int              # number of core patterns
    samples: int           # live cold entries since the last band change (lower rule)
    rate: BandRate | None = None   # the raise criterion (band_solve_rate)
    new_band: list[int] | None = None
    message: str = ""
    # One short fact for the Today screen (UI cleanup 2026-12-19); `message` keeps the full detail.
    headline: str = ""


@dataclass
class FocusDecision:
    action: str            # hold | switch
    pattern: str
    rating: int
    bar: int
    attempts: int
    message: str = ""


@dataclass
class Evaluation:
    band: BandDecision
    focus: FocusDecision
    choice: FocusChoice
    skills: dict[str, PatternSkill]
    gains: dict[str, float] = field(default_factory=dict)  # expected-readiness gain per pattern


def _fmt_band(band: list[int]) -> str:
    return f"{band[0]}–{band[1]}"


def band_solve_rate(state: CoachState, live: list[dict], today: date,
                    rating_of: Callable[[dict], float | None],
                    patterns_of: Callable[[dict], list[str]], freq: dict[str, float] | None,
                    cfg: DecisionConfig = DECISIONS, kcfg: SkillConfig = SKILL) -> BandRate:
    """Recent solve rate at band level, across the core patterns, weighted by how often they're asked.

    Window: live cold entries since the band started, within raise_window_days, on problems rated
    >= band low (zerotrac or estimated; unrated ones are skipped), newest raise_window_n.
    Each attempt scores skill.outcome_score (clean on time 1, over time 0.75, messy 0.5, miss 0,
    × felt) and counts for every core pattern it drilled."""
    core = core_patterns(state.band)
    window = []
    for e in newest_first(live):
        if len(window) >= cfg.raise_window_n:
            break
        if not is_cold(e) or e["ts"] < state.band_since_ts or (today - entry_date(e)).days > cfg.raise_window_days:
            continue
        r = rating_of(e)
        if r is not None and r >= state.band[0]:
            window.append((e, r))
    scores: dict[str, list[float]] = {}
    for e, r in window:
        for p in patterns_of(e):
            if p in core:
                scores.setdefault(p, []).append(outcome_score(e, kcfg, float(r)))
    w = {p: interview_weight(p, freq) for p in core}
    wsum = sum(w[p] for p in scores)
    rate = sum(w[p] * statistics.mean(v) for p, v in scores.items()) / wsum if wsum else None
    broad = sum(w[p] for p, v in scores.items() if len(v) >= cfg.raise_min_per_pattern)
    return BandRate(rate, broad / sum(w.values()), len(window), len(scores))


def evaluate_band(state: CoachState, live: list[dict], skills: dict[str, PatternSkill],
                  next_label: str, rate: BandRate, cfg: DecisionConfig = DECISIONS) -> BandDecision:
    """RAISE: band solve rate >= raise_rate, breadth >= raise_breadth, >= raise_min_samples attempts
    in the window, and the median core-pattern rating isn't in the NEW band's lower zone. LOWER: median core-pattern rating > lower_margin below the band low (with
    >= band_min_samples live cold entries since the band change). Else hold, saying what's missing."""
    core_keys = core_patterns(state.band)
    passing = sum(skills[p].passing for p in core_keys)
    cold = [e for e in live if is_cold(e) and e["ts"] >= state.band_since_ts]
    base = dict(passing=passing, core=len(core_keys), samples=len(cold), rate=rate)
    pct = "–" if rate.rate is None else f"{rate.rate:.0%}"
    summary = (f"{pct} band solve rate over {rate.patterns} patterns (need {cfg.raise_rate:.0%}), "
               f"breadth {rate.breadth:.0%} (need {cfg.raise_breadth:.0%}), "
               f"{rate.samples}/{cfg.raise_min_samples} attempts")
    median = statistics.median(skills[p].rating for p in core_keys)
    # hysteresis: never raise into a band whose lower rule would fire right away (in simulation the
    # band went 1600 → 1700 → 1600 within two days without it)
    lands_low = median < state.band[0] + cfg.band_step - cfg.lower_margin
    if lands_low:
        summary += f" · median pattern rating {round(median)} must reach {state.band[0] + cfg.band_step - cfg.lower_margin}"
    if (rate.rate is not None and rate.rate >= cfg.raise_rate and rate.breadth >= cfg.raise_breadth
            and rate.samples >= cfg.raise_min_samples and not lands_low):
        nb = [state.band[0] + cfg.band_step, state.band[1] + cfg.band_step]
        return BandDecision("raise", new_band=nb, **base, message=f"Raised to {_fmt_band(nb)} · {summary}",
                            headline=f"Raised to {_fmt_band(nb)}")
    if len(cold) >= cfg.band_min_samples and median < state.band[0] - cfg.lower_margin:
        nb = [state.band[0] - cfg.band_step, state.band[1] - cfg.band_step]
        return BandDecision("lower", new_band=nb, **base, message=(
            f"Lowered to {_fmt_band(nb)} · median pattern rating {round(median)} is more than "
            f"{cfg.lower_margin} below {state.band[0]}"), headline=f"Lowered to {_fmt_band(nb)}")
    # hold headline: the raise rate vs what's needed, or the sample count while it's still collecting
    headline = (f"collecting data · {rate.samples}/{cfg.raise_min_samples}" if rate.rate is None
                else f"{pct} solve rate · need {cfg.raise_rate:.0%}")
    return BandDecision("hold", **base, message=(
        f"Holding {_fmt_band(state.band)} · {summary} · next: {next_label}"), headline=headline)


def _block_done(state: CoachState, entries: list[dict], today: date,
                patterns_of: Callable[[dict], list[str]] | None, cfg: DecisionConfig) -> str | None:
    """Why the current focus block is over (attempts or days), or None while it's running."""
    if not state.focus:
        return None
    pats = patterns_of or patterns_for_entry
    n = sum(1 for e in entries if e["ts"] >= state.focus_since_ts and state.focus in pats(e))
    if n >= cfg.focus_block_attempts:
        return f"{n} attempts on it in this block"
    started = datetime.fromtimestamp(state.focus_since_ts / 1000).date() if state.focus_since_ts else None
    if started and (today - started).days >= cfg.focus_block_days:
        return f"{(today - started).days} days on it"
    return None


def evaluate(state: CoachState, entries: list[dict], baseline_ts: int, today: date,
             cfg: DecisionConfig = DECISIONS, scfg: StatsConfig = STATS,
             kcfg: SkillConfig = SKILL, freq: dict[str, float] | None = None,
             estimated: Callable[[dict], tuple[float, float] | None] | None = None,
             patterns_of: Callable[[dict], list[str]] | None = None,
             missing: dict[str, list[str]] | None = None,
             gains_of: Callable[[dict[str, PatternSkill]], dict[str, float]] | None = None,
             imported: list[tuple[float, int | None, list[str]]] | None = None) -> Evaluation:
    """`entries` = the whole log (history is down-weighted inside the rating, never dropped).
    `freq` = pattern frequency table for the focus priority (heat.effective_frequency); None →
    the static table. `estimated(entry)` gives (estimated rating, weight) for unrated problems
    (skill.rate_patterns). `imported` = LeetCode solves not in the log, as light rating evidence
    only (lc_profile.py; never band/coverage evidence). `gains_of(skills)` → pattern → expected-readiness gain (expected.py);
    focus picks the largest one when given."""
    live = [e for e in entries if e["ts"] >= baseline_ts]
    skills = rate_patterns(entries, baseline_ts, state.band, today, kcfg, freq, estimated, patterns_of, missing,
                           imported)
    gains = gains_of(skills) if gains_of else None
    choice = choose_focus(skills, state.focus, core_patterns(state.band), freq, gains,
                          block_done=_block_done(state, entries, today, patterns_of, cfg))
    s = skills[choice.chosen]
    bar = state.band[1]
    label = PATTERNS.get(choice.chosen, choice.chosen)
    if s.passing:
        progress = "passing"
    elif s.rating >= bar and s.missing:
        from .taxonomy import SUBPATTERNS
        progress = f"{round(s.rating)} ≥ {bar}, still to cover: " + ", ".join(SUBPATTERNS.get(m, m) for m in s.missing)
    else:
        progress = f"{round(s.rating)} → {bar} to pass"
    focus = FocusDecision("switch" if choice.switched else "hold", choice.chosen, round(s.rating), bar,
                          s.attempts, f"{label} · {progress} · {s.attempts} attempts")
    if choice.switched:
        focus.message = f"Focus → {focus.message} ({choice.why})"
    next_label = f"{label} {round(s.rating)}"
    def rating_of(e: dict) -> float | None:
        if e["rating"] is not None:
            return float(e["rating"])
        est = estimated(e) if estimated else None
        return float(est[0]) if est else None
    rate = band_solve_rate(state, live, today, rating_of, patterns_of or patterns_for_entry, freq, cfg, kcfg)
    band = evaluate_band(state, live, skills, next_label, rate, cfg)
    return Evaluation(band, focus, choice, skills, gains or {})


def apply(state: CoachState, ev: Evaluation, now_ts: int) -> CoachState:
    """Return a new state with fired decisions applied (input is not mutated).

    - raise/lower: band moves one step; the band window restarts at now_ts.
    - switch: focus → ev.focus.pattern; focus block restarts at now_ts.
    A band change doesn't force a focus switch: the next evaluation rates against the new bar.
    """
    s = copy.deepcopy(state)
    if ev.band.action in ("raise", "lower") and ev.band.new_band:
        s.band = list(ev.band.new_band)
        s.band_since_ts = now_ts
        s.band_history.append({"ts": now_ts, "band": s.band, "why": ev.band.message})
    if ev.focus.action == "switch" and ev.focus.pattern != state.focus:
        s.focus = ev.focus.pattern
        s.focus_since_ts = now_ts
        s.focus_history.append({"ts": now_ts, "focus": s.focus, "why": ev.choice.why})
    return s
