"""Expected readiness: the share of recent big-tech questions (1600–2000) you'd clean-solve.

Why (user goal, 2026-12-08): "increase my level across the patterns weighted on how often they are
asked". This turns that goal into one number and lets focus pick the pattern that raises it most.

    readiness = Σ_i heat_i · P_i / Σ_i heat_i
    P_i = E(S_pattern(i), R_i) × (uncovered_factor if the problem's subpattern isn't covered)

over the hot problems (heat > 0) with a rating (zerotrac or estimated) in [low, high]. pattern(i)
is the problem's primary classified pattern (else its first tag pattern); E is the same Elo
expectation as skill.py. Problems whose pattern can't be determined are skipped.

Gain of a pattern = how much readiness would rise if a focus block raised its rating by
ExpectedConfig.step AND covered its key subpatterns: the marginal value of practising it now.
Pure: the service builds the problem list (Coach._readiness_problems).
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import EXPECTED, ExpectedConfig
from .skill import expected


@dataclass(frozen=True)
class Problem:
    slug: str
    weight: float          # heat
    rating: float
    pattern: str
    sub: str | None        # subpattern id when classified


def _p(prob: Problem, rating: float, covered: bool, cfg: ExpectedConfig) -> float:
    return expected(rating, prob.rating) * (1.0 if covered or prob.sub is None else cfg.uncovered_factor)


def readiness(problems: list[Problem], ratings: dict[str, float], covered: set[str],
              cfg: ExpectedConfig = EXPECTED) -> float | None:
    """Heat-weighted expected clean rate in [0, 1]; None without problems."""
    total = sum(p.weight for p in problems if p.pattern in ratings)
    if total <= 0:
        return None
    return sum(p.weight * _p(p, ratings[p.pattern], p.sub in covered, cfg)
               for p in problems if p.pattern in ratings) / total


def gains(problems: list[Problem], ratings: dict[str, float], covered: set[str],
          key: dict[str, list[str]], cfg: ExpectedConfig = EXPECTED) -> dict[str, float]:
    """pattern → readiness increase (absolute, 0–1) from +step rating and its key subpatterns covered."""
    total = sum(p.weight for p in problems if p.pattern in ratings)
    out: dict[str, float] = {}
    if total <= 0:
        return out
    for prob in problems:
        s = ratings.get(prob.pattern)
        if s is None:
            continue
        cov_now = prob.sub in covered
        cov_after = cov_now or prob.sub in key.get(prob.pattern, [])
        delta = _p(prob, s + cfg.step, cov_after, cfg) - _p(prob, s, cov_now, cfg)
        out[prob.pattern] = out.get(prob.pattern, 0.0) + prob.weight * delta / total
    return out
