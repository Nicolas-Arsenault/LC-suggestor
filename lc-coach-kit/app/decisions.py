"""decision_rules.md, executable: switch focus (A), raise band (B), lower band (C), hold (D),
plus the combined focus-selection rule. Thresholds: config.DecisionConfig.

Contract
- `evaluate(state, live, today, slot_of)` is PURE: it reads the state + live entries (after the
  stats baseline) and returns an Evaluation with every triggering number and a one-line message.
  It never decides below the minimum samples — it returns "collecting" with X/N instead.
- `apply(state, ev, now_ts)` returns a NEW state with the fired decisions applied and the reason
  recorded in band_history / focus_history. "Apply automatically but always show why."

Interpretations (documented in docs/ARCHITECTURE.md)
- "Cold solves in the current band since the last band change" = cold entries with
  ts >= state.band_since_ts (any rating). Misses count; they are attempts.
- Raise needs an absolute count: >= raise_min_clean (8) cold-clean among the trailing <=12.
- "Leak" misses for the raise gate = non-clean entries whose reason maps to execution (bugs)
  or reading (state).
- A focus attempt = a cold entry since focus_since_ts whose topics map to the focus pattern.
  It is "unlabeled" when slot_of(entry) == "tail" (served in the mixed tail).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from .config import DECISIONS, STATS, DecisionConfig, StatsConfig
from .patterns import PATTERN_FREQUENCY, PATTERNS, patterns_for_entry
from .state import CoachState
from .stats import REASON_TO_BUCKET, is_cold, is_cold_clean, newest_first, pattern_stats

SlotOf = Callable[[dict], "str | None"]
LEAK_BUCKETS = frozenset({"execution", "reading"})


@dataclass
class BandDecision:
    action: str            # collecting | raise | lower | hold
    samples: int           # cold entries since band change
    needed: int
    clean: int = 0         # cold-clean in trailing window
    trailing: int = 0      # size of trailing window (<= 12)
    leaks: int = 0         # execution/reading misses in trailing window
    new_band: list[int] | None = None
    message: str = ""


@dataclass
class FocusDecision:
    action: str            # collecting | graduate | fast_track | stuck | hold
    pattern: str
    attempts: int
    clean: int
    unlabeled: int
    unlabeled_clean: int
    message: str = ""


@dataclass
class FocusChoice:
    """Combined rule: roadmap order by default; rate-based override only with enough data."""

    chosen: str
    roadmap_pick: str
    rate_pick: str | None      # best rate candidate with >= min attempts (may equal roadmap pick)
    why: str


@dataclass
class Evaluation:
    band: BandDecision
    focus: FocusDecision
    next_focus: FocusChoice | None = None   # set only when the focus graduates
    suggestion: FocusChoice | None = None   # always: what the combined rule would pick now
    notes: list[str] = field(default_factory=list)


def _fmt_band(band: list[int]) -> str:
    return f"{band[0]}–{band[1]}"


def evaluate_band(state: CoachState, live: list[dict],
                  cfg: DecisionConfig = DECISIONS, scfg: StatsConfig = STATS) -> BandDecision:
    """Rules B/C/D with the min-sample gate and the one-change-at-a-time guardrail."""
    cold = [e for e in newest_first(live) if is_cold(e) and e["ts"] >= state.band_since_ts]
    n = len(cold)
    if n < cfg.band_min_samples:
        return BandDecision("collecting", n, cfg.band_min_samples,
                            message=f"collecting data: {n}/{cfg.band_min_samples}")
    window = cold[: scfg.trailing_n]
    clean = sum(is_cold_clean(e) for e in window)
    leaks = sum(1 for e in window if not is_cold_clean(e)
                and REASON_TO_BUCKET.get(e["reason"]) in LEAK_BUCKETS)
    t = len(window)
    base = dict(samples=n, needed=cfg.band_min_samples, clean=clean, trailing=t, leaks=leaks)
    if clean >= cfg.raise_min_clean and leaks <= cfg.raise_max_leaks:
        nb = [state.band[0] + cfg.band_step, state.band[1] + cfg.band_step]
        return BandDecision("raise", new_band=nb, **base, message=(
            f"Raised to {_fmt_band(nb)} · {clean}/{t} cold-clean, {leaks} execution/reading misses"))
    if clean / t < cfg.lower_rate:
        nb = [state.band[0] - cfg.band_step, state.band[1] - cfg.band_step]
        return BandDecision("lower", new_band=nb, **base, message=(
            f"Lowered to {_fmt_band(nb)} · {clean}/{t} cold-clean (< {cfg.lower_rate:.0%})"))
    return BandDecision("hold", **base, message=(
        f"Holding {_fmt_band(state.band)} · {clean}/{t} cold-clean, {leaks} execution/reading misses"))


def evaluate_focus(state: CoachState, live: list[dict], slot_of: SlotOf,
                   cfg: DecisionConfig = DECISIONS) -> FocusDecision:
    """Rule A: fast-track, graduate, stuck guard, or keep collecting/holding."""
    p = state.focus
    attempts = [e for e in sorted(live, key=lambda e: e["ts"])  # oldest first ("first 3")
                if is_cold(e) and e["ts"] >= state.focus_since_ts and p in patterns_for_entry(e)]
    n = len(attempts)
    clean = sum(is_cold_clean(e) for e in attempts)
    tail = [e for e in attempts if slot_of(e) == "tail"]
    tail_clean = sum(is_cold_clean(e) for e in tail)
    d = dict(pattern=p, attempts=n, clean=clean, unlabeled=len(tail), unlabeled_clean=tail_clean)
    label = PATTERNS.get(p, p)

    if n >= cfg.fast_track_n and all(is_cold_clean(e) for e in attempts[: cfg.fast_track_n]):
        return FocusDecision("fast_track", **d, message=(
            f"{label} graduated (fast-track): first {cfg.fast_track_n} cold attempts clean"))
    if n >= cfg.stuck_after and clean / n < cfg.stuck_rate:
        return FocusDecision("stuck", **d, message=(
            f"{label} stuck · {clean}/{n} clean (< {cfg.stuck_rate:.0%}) — easing difficulty "
            f"by {cfg.stuck_rating_drop}"))
    if n < cfg.focus_min_attempts or len(tail) < cfg.focus_min_unlabeled:
        return FocusDecision("collecting", **d, message=(
            f"collecting data: {n}/{cfg.focus_min_attempts} cold, "
            f"{len(tail)}/{cfg.focus_min_unlabeled} unlabeled"))
    if clean / n >= cfg.focus_graduate_rate and tail_clean >= 1:
        return FocusDecision("graduate", **d, message=(
            f"{label} graduated · {clean}/{n} cold-clean, {tail_clean} clean unlabeled"))
    return FocusDecision("hold", **d, message=(
        f"Focus {label} · {clean}/{n} cold-clean, {tail_clean}/{len(tail)} unlabeled clean"))


def choose_focus(state: CoachState, live: list[dict], today: date,
                 exclude: set[str] = frozenset(), cfg: DecisionConfig = DECISIONS,
                 scfg: StatsConfig = STATS) -> FocusChoice:
    """Combined focus rule (user decision): roadmap order, overridden by a clearly weaker pattern.

    Candidates = non-graduated, non-excluded patterns (excluding "other").
    roadmap_pick = earliest such roadmap item (fallback: highest-frequency candidate).
    rate_pick    = highest weighted fail-rate among candidates with >= min_attempts in-window
                   attempts; ties → interview frequency.
    Override only if the roadmap pick ALSO has a trusted rate and rate_pick beats it by
    >= focus_override_margin. Untrusted roadmap rate → roadmap wins.
    """
    def ok(p: str) -> bool:
        return p != "other" and p not in exclude and state.status(p) != "graduated"

    stats = pattern_stats(live, today, scfg)
    candidates = [p for p in PATTERNS if ok(p)]
    if not candidates:
        return FocusChoice(state.focus, state.focus, None,
                           "every pattern graduated — focus stays for maintenance")
    roadmap_pick = next((p for p in state.roadmap if ok(p)),
                        max(candidates, key=lambda p: PATTERN_FREQUENCY.get(p, 0)))
    trusted = [stats[p] for p in candidates if p in stats and not stats[p].needs_probe]
    rate_pick = None
    if trusted:
        best = max(trusted, key=lambda s: (s.weighted_fail_rate, PATTERN_FREQUENCY.get(s.pattern, 0)))
        rate_pick = best.pattern
    rp = stats.get(roadmap_pick)
    if rate_pick and rate_pick != roadmap_pick and rp is not None and not rp.needs_probe:
        gap = stats[rate_pick].weighted_fail_rate - rp.weighted_fail_rate
        if gap >= cfg.focus_override_margin:
            return FocusChoice(rate_pick, roadmap_pick, rate_pick, (
                f"{PATTERNS[rate_pick]} fail-rate {stats[rate_pick].weighted_fail_rate:.0%} beats "
                f"roadmap pick {PATTERNS[roadmap_pick]} ({rp.weighted_fail_rate:.0%}) by ≥ "
                f"{cfg.focus_override_margin:.0%}"))
    why = "next on roadmap"
    if rate_pick and rate_pick != roadmap_pick:
        why += (f"; {PATTERNS[rate_pick]} is weakest by rate but the gap isn't decisive"
                if rp is not None and not rp.needs_probe
                else f"; {PATTERNS[rate_pick]} is weakest by rate but the roadmap pick has too little data to compare")
    return FocusChoice(roadmap_pick, roadmap_pick, rate_pick, why)


def evaluate(state: CoachState, live: list[dict], today: date, slot_of: SlotOf,
             cfg: DecisionConfig = DECISIONS, scfg: StatsConfig = STATS) -> Evaluation:
    """Run all rules. `live` must already be filtered to entries after the stats baseline."""
    band = evaluate_band(state, live, cfg, scfg)
    focus = evaluate_focus(state, live, slot_of, cfg)
    ev = Evaluation(band=band, focus=focus)
    if focus.action in ("graduate", "fast_track"):
        ev.next_focus = choose_focus(state, live, today, exclude={state.focus}, cfg=cfg, scfg=scfg)
    ev.suggestion = choose_focus(state, live, today, cfg=cfg, scfg=scfg)
    return ev


def apply(state: CoachState, ev: Evaluation, now_ts: int,
          cfg: DecisionConfig = DECISIONS) -> CoachState:
    """Return a new state with fired decisions applied (input is not mutated).

    - raise/lower: band moves one step; band window restarts at now_ts (fresh 10-sample window).
    - graduate/fast_track: pattern → graduated; focus → ev.next_focus; focus block restarts.
    - stuck: pattern → stuck; focus difficulty offset set once (not compounded).
    - edge: when the last pattern graduates there is no next focus; it's marked graduated once
      and the focus stays (no repeated history entries).
    """
    s = copy.deepcopy(state)
    if ev.band.action in ("raise", "lower") and ev.band.new_band:
        s.band = list(ev.band.new_band)
        s.band_since_ts = now_ts
        s.band_history.append({"ts": now_ts, "band": s.band, "why": ev.band.message})
    graduating = ev.focus.action in ("graduate", "fast_track") and ev.next_focus
    if graduating and ev.next_focus.chosen == state.focus:
        # Nothing left to switch to (every pattern graduated): record it once, don't loop.
        if state.status(state.focus) != "graduated":
            s.pattern_status[state.focus] = "graduated"
            s.focus_history.append({"ts": now_ts, "focus": s.focus, "why": ev.next_focus.why})
    elif graduating:
        s.pattern_status[state.focus] = "graduated"
        s.focus = ev.next_focus.chosen
        s.focus_since_ts = now_ts
        s.focus_rating_offset = 0
        if s.status(s.focus) == "todo":
            s.pattern_status[s.focus] = "acquiring"
        s.focus_history.append({"ts": now_ts, "focus": s.focus,
                                "why": f"{ev.focus.message}; next: {ev.next_focus.why}"})
    elif ev.focus.action == "stuck" and state.status(state.focus) != "stuck":
        s.pattern_status[state.focus] = "stuck"
        s.focus_rating_offset = -cfg.stuck_rating_drop
        s.focus_history.append({"ts": now_ts, "focus": s.focus, "why": ev.focus.message})
    return s
