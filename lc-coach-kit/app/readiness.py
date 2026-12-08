"""SPEC finish line: the five "big-tech ready" criteria, each with its current numbers.

Pure: (state, live entries, slot_of, today, pattern skills) → list of Criterion. Shown as a checklist on
Progress and summarized ("2/5 ready") on Today. Thresholds: config.ReadinessConfig.
Only LIVE entries (after the stats baseline) count — history is failure-biased.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date

from .config import READINESS, STATS, ReadinessConfig, StatsConfig
from .decisions import LEAK_BUCKETS, SlotOf
from .patterns import CORE_PATTERNS, is_mock
from .skill import PatternSkill
from .state import CoachState
from .stats import REASON_TO_BUCKET, decision_window, is_clean, is_cold, is_cold_clean, newest_first


@dataclass
class Criterion:
    key: str
    label: str
    met: bool
    value: str     # the current numbers, e.g. "5/12 cold-clean at 1700+"
    target: str    # what "met" requires

    def to_dict(self) -> dict:
        return asdict(self)


def evaluate(state: CoachState, live: list[dict], slot_of: SlotOf, today: date,
             skills: dict[str, PatternSkill], cfg: ReadinessConfig = READINESS, scfg: StatsConfig = STATS) -> list[Criterion]:
    out: list[Criterion] = []

    # 1. Band: sustaining 1700+ with >= 8/12 cold-clean at that level.
    hi_cold = [e for e in newest_first(live) if is_cold(e) and (e["rating"] or 0) >= cfg.ready_band_low]
    window = hi_cold[: scfg.trailing_n]
    clean = sum(is_cold_clean(e) for e in window)
    band_ok = state.band[0] >= cfg.ready_band_low
    out.append(Criterion(
        "band", "Band 1700–1800 sustained",
        band_ok and len(window) == scfg.trailing_n and clean >= cfg.band_clean_min,
        f"band {state.band[0]}–{state.band[1]} · {clean}/{len(window)} cold-clean at {cfg.ready_band_low}+",
        f"band ≥ {cfg.ready_band_low} and ≥ {cfg.band_clean_min}/{scfg.trailing_n} cold-clean"))

    # 2. Coverage: every core pattern rated at the band's bar (skill.py "passing").
    passing = [p for p in CORE_PATTERNS if skills[p].passing]
    weakest = sorted((skills[p] for p in CORE_PATTERNS if not skills[p].passing), key=lambda s: -s.priority)
    out.append(Criterion(
        "coverage", "All core patterns passing", not weakest,
        f"{len(passing)}/{len(CORE_PATTERNS)} rated ≥ {state.band[1]}"
        + (" · weakest: " + ", ".join(f"{s.label} {round(s.rating)}" for s in weakest[:3]) if weakest else ""),
        f"{len(CORE_PATTERNS)}/{len(CORE_PATTERNS)} rated ≥ band top, ≥ 5 attempts each"))

    # 3. Cross-pattern cold recognition in the mixed tail.
    win = decision_window(live, today, scfg)
    tail = [e for e in win if slot_of(e) == "tail"]
    tail_clean = sum(is_cold_clean(e) for e in tail)
    out.append(Criterion(
        "mixed", "Cold recognition in mixed batches",
        len(tail) >= cfg.mixed_min_samples and tail_clean / len(tail) >= cfg.mixed_rate,
        f"{tail_clean}/{len(tail)} clean" + (f" (collecting: {len(tail)}/{cfg.mixed_min_samples})"
                                             if len(tail) < cfg.mixed_min_samples else ""),
        f"≥ {cfg.mixed_rate:.0%} over ≥ {cfg.mixed_min_samples} mixed-tail problems"))

    # 4. Leaks closed: execution/reading share of recent misses.
    misses = [e for e in win if not is_cold_clean(e)]
    leaks = sum(1 for e in misses if REASON_TO_BUCKET.get(e["reason"]) in LEAK_BUCKETS)
    share = leaks / len(misses) if misses else 0.0
    out.append(Criterion(
        "leaks", "Leaks closed (execution/reading)",
        len(win) >= cfg.leak_min_cold and share < cfg.leak_rate,
        f"{leaks}/{len(misses)} misses are leaks ({share:.0%})" + (f" (collecting: {len(win)}/{cfg.leak_min_cold})"
                                                                     if len(win) < cfg.leak_min_cold else ""),
        f"< {cfg.leak_rate:.0%} of misses, over ≥ {cfg.leak_min_cold} cold attempts"))

    # 5. Performance: clean timed talk-aloud mocks.
    mocks = sum(1 for e in live if is_mock(e) and is_clean(e))
    out.append(Criterion(
        "mocks", "Clean timed talk-aloud mocks", mocks >= cfg.mocks_needed,
        f"{mocks}/{cfg.mocks_needed}", f"≥ {cfg.mocks_needed} logged with topic 'Mock'"))
    return out
