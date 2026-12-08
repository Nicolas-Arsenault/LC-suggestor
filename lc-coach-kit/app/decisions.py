"""Band and focus decisions, driven by per-pattern skill ratings (app/skill.py).

Redesign (user decision 2026-12-07) — replaces rule A ("graduated") and the 8-of-12 raise:
- FOCUS: upskill the current focus pattern until its rating passes the band (≥ band top with
  ≥ 5 attempts), then switch to the core pattern with the largest interview-weighted gap.
  Patterns can decay below the bar and become focus again — practice never "finishes".
- BAND RAISE (+100): ≥ 85% of the core patterns are passing for the current band, none is more
  than 100 below the bar, AND there are ≥ band_min_samples live cold entries since the last band
  change (so the same old data can't raise the band twice in a row). Core = patterns.core_patterns
  (band): the 19 base patterns, plus DP variants and shortest paths once the band passes 1800.
- BAND LOWER (−100): rule C — ≥ band_min_samples LIVE cold entries since the last band change
  and the trailing-12 cold-clean rate < lower_rate. Live only: history is failure-biased.
- One band change per evaluation; the band window restarts on a change.

Contract
- `evaluate(state, entries, baseline_ts, today)` is PURE and returns every number used.
- `apply(state, ev, now_ts)` returns a NEW state with fired decisions applied and the reason
  recorded in band_history / focus_history ("apply automatically but always show why").
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import date
from typing import Callable

from .config import DECISIONS, SKILL, STATS, DecisionConfig, SkillConfig, StatsConfig
import math

from .patterns import PATTERNS, core_patterns
from .skill import FocusChoice, PatternSkill, choose_focus, rate_patterns
from .state import CoachState
from .stats import is_cold, is_cold_clean, newest_first

SlotOf = Callable[[dict], "str | None"]   # entry → batch slot it was served in (readiness.py)
LEAK_BUCKETS = frozenset({"execution", "reading"})


@dataclass
class BandDecision:
    action: str            # raise | lower | hold
    passing: int           # core patterns passing
    core: int              # number of core patterns
    samples: int           # live cold entries since the last band change (rule C)
    clean: int = 0         # cold-clean in the trailing window (rule C)
    trailing: int = 0
    new_band: list[int] | None = None
    message: str = ""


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


def _fmt_band(band: list[int]) -> str:
    return f"{band[0]}–{band[1]}"


def evaluate_band(state: CoachState, live: list[dict], skills: dict[str, PatternSkill],
                  next_label: str, cfg: DecisionConfig = DECISIONS,
                  scfg: StatsConfig = STATS) -> BandDecision:
    core_keys = core_patterns(state.band)
    passing = sum(skills[p].passing for p in core_keys)
    core = len(core_keys)
    need = math.ceil(cfg.raise_pass_share * core)
    far = [skills[p] for p in core_keys if skills[p].gap > cfg.raise_max_gap]
    ready = passing >= need and not far
    cold = [e for e in newest_first(live) if is_cold(e) and e["ts"] >= state.band_since_ts]
    window = cold[: scfg.trailing_n]
    clean = sum(is_cold_clean(e) for e in window)
    base = dict(passing=passing, core=core, samples=len(cold), clean=clean, trailing=len(window))
    if ready and len(cold) >= cfg.band_min_samples:
        nb = [state.band[0] + cfg.band_step, state.band[1] + cfg.band_step]
        return BandDecision("raise", new_band=nb, **base, message=(
            f"Raised to {_fmt_band(nb)} · {passing}/{core} patterns ≥ {state.band[1]}, "
            f"none more than {cfg.raise_max_gap} below"))
    if len(cold) >= cfg.band_min_samples and clean / len(window) < cfg.lower_rate:
        nb = [state.band[0] - cfg.band_step, state.band[1] - cfg.band_step]
        return BandDecision("lower", new_band=nb, **base, message=(
            f"Lowered to {_fmt_band(nb)} · {clean}/{len(window)} cold-clean (< {cfg.lower_rate:.0%})"))
    if ready:
        return BandDecision("hold", **base, message=(
            f"Holding {_fmt_band(state.band)} · {passing}/{core} patterns passing · "
            f"{len(cold)}/{cfg.band_min_samples} cold attempts at this band before raising"))
    return BandDecision("hold", **base, message=(
        f"Holding {_fmt_band(state.band)} · {passing}/{core} patterns passing "
        f"(need {need}, none > {cfg.raise_max_gap} below) · next: {next_label}"))


def evaluate(state: CoachState, entries: list[dict], baseline_ts: int, today: date,
             cfg: DecisionConfig = DECISIONS, scfg: StatsConfig = STATS,
             kcfg: SkillConfig = SKILL, freq: dict[str, float] | None = None,
             estimated: Callable[[dict], tuple[float, float] | None] | None = None,
             patterns_of: Callable[[dict], list[str]] | None = None,
             missing: dict[str, list[str]] | None = None,
             gains_of: Callable[[dict[str, PatternSkill]], dict[str, float]] | None = None) -> Evaluation:
    """`entries` = the whole log (history is down-weighted inside the rating, never dropped).
    `freq` = pattern frequency table for the focus priority (heat.effective_frequency); None →
    the static table. `estimated(entry)` gives (estimated rating, weight) for unrated problems
    (skill.rate_patterns). `gains_of(skills)` → pattern → expected-readiness gain (expected.py);
    focus picks the largest one when given."""
    live = [e for e in entries if e["ts"] >= baseline_ts]
    skills = rate_patterns(entries, baseline_ts, state.band, today, kcfg, freq, estimated, patterns_of, missing)
    gains = gains_of(skills) if gains_of else None
    choice = choose_focus(skills, state.focus, core_patterns(state.band), freq, gains)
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
    band = evaluate_band(state, live, skills, next_label, cfg, scfg)
    return Evaluation(band, focus, choice, skills)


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
