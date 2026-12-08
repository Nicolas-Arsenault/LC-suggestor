"""Subpattern coverage: a pattern passes only once you've shown its key variants recently.

Why (user, 2026-12-08): a pattern rating alone let "Heap" pass without ever doing two heaps or
k-way merge. Pure functions; the service feeds them the classification (classify.py) and heat.

- Key subpatterns of a pattern = its hottest subpatterns, taken in order until they hold
  ≥ CoverageConfig.key_share of the pattern's big-tech heat (classified problems with heat > 0;
  a problem with 2 subpatterns splits its heat). A pattern with no classified hot problems has no
  key subpatterns, so coverage never blocks it (e.g. before the classifier has run).
- Covered = a cold-clean, ON-TIME (skill.on_time) solve of a problem in that subpattern within the
  last window_days. Re-solves/drills don't cover (they repeat a known problem).
- Maintenance: a passing pattern you haven't touched in maintenance_days gets one tail slot.
- Weakness (weakness_target): the newest non-clean or "struggled" cold attempt in the last
  weak_days whose subpattern hasn't been solved clean (and not struggled) since → one batch slot
  of the same subpattern, rated by the failure: didn't recognise it ("pattern", a miss without a
  reason, or struggled) → 50–100 below that problem (recognition reps); bugs / state / slow /
  wrong submissions / hint → ±50 around it (execution reps).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from .config import COVERAGE, SKILL, CoverageConfig, SkillConfig
from .heat import Heat
from .skill import on_time
from .stats import entry_date, is_clean, is_cold, is_cold_clean
from .taxonomy import TAXONOMY, Pair

Classes = dict[str, list[Pair]]


@dataclass
class Coverage:
    key: dict[str, list[str]] = field(default_factory=dict)       # pattern → key sub ids, hottest first
    share: dict[str, float] = field(default_factory=dict)         # sub id → share of its pattern's heat
    covered: dict[str, date] = field(default_factory=dict)        # sub id → last covering solve (in window)
    last_seen: dict[str, date] = field(default_factory=dict)      # pattern → last attempt of any kind

    def missing(self, pattern: str) -> list[str]:
        return [s for s in self.key.get(pattern, []) if s not in self.covered]


def key_subpatterns(classes: Classes, heat: Heat,
                    cfg: CoverageConfig = COVERAGE) -> tuple[dict[str, list[str]], dict[str, float]]:
    acc: dict[str, dict[str, float]] = {}
    for slug, pairs in classes.items():
        h = heat.heat.get(slug, 0.0)
        subs = [s for _, s in pairs if s]
        if h <= 0 or not subs:
            continue
        for s in subs:
            p = s.split("/", 1)[0]
            acc.setdefault(p, {})
            acc[p][s] = acc[p].get(s, 0.0) + h / len(subs)
    key: dict[str, list[str]] = {}
    share: dict[str, float] = {}
    for p, subs in acc.items():
        total = sum(subs.values())
        if total <= 0:
            continue
        ranked = sorted(subs.items(), key=lambda kv: (-kv[1], kv[0]))
        cum, chosen = 0.0, []
        for s, v in ranked:
            share[s] = round(v / total, 3)
            if cum < cfg.key_share:
                chosen.append(s)
                cum += v / total
        key[p] = chosen
    return key, share


def compute(entries: list[dict], pairs_of: Callable[[dict], list[Pair]],
            rating_of: Callable[[dict], float | None], today: date, key: dict[str, list[str]],
            share: dict[str, float], cfg: CoverageConfig = COVERAGE, scfg: SkillConfig = SKILL) -> Coverage:
    cov = Coverage(key=key, share=share)
    for e in entries:
        d = entry_date(e)
        pairs = pairs_of(e)
        for p, _ in pairs:
            if p not in cov.last_seen or d > cov.last_seen[p]:
                cov.last_seen[p] = d
        if ((today - d).days > cfg.window_days or not is_cold_clean(e) or not on_time(e, rating_of(e), scfg)
                or e.get("felt") == "struggled"):   # a clean solve you struggled through isn't mastery
            continue
        for _, s in pairs:
            if s and (s not in cov.covered or d > cov.covered[s]):
                cov.covered[s] = d
    return cov


@dataclass(frozen=True)
class Weakness:
    sub: str
    lo: int
    hi: int
    kind: str          # "recognition" | "execution" | "speed"


def weakness_target(entries: list[dict], pairs_of: Callable[[dict], list[Pair]],
                    rating_of: Callable[[dict], float | None], today: date,
                    cfg: CoverageConfig = COVERAGE) -> Weakness | None:
    """The most recent unresolved weak spot (see module doc), or None.

    Edge cases: entries without a subpattern or a rating are skipped; a later clean solve of the
    SAME subpattern (any problem, not struggled) resolves it; re-solves/drills don't count either way."""
    fixed: set[str] = set()
    for e in sorted(entries, key=lambda e: e["ts"], reverse=True):
        if (today - entry_date(e)).days > cfg.weak_days:
            break
        if not is_cold(e):
            continue
        subs = [s for _, s in pairs_of(e) if s]
        good = is_clean(e) and e.get("felt") != "struggled"
        if good:
            fixed.update(subs)
            continue
        r = rating_of(e)
        target = next((s for s in subs if s not in fixed), None)
        if target is None or r is None:
            continue
        if e["reason"] == "pattern" or e.get("felt") == "struggled" or (not e["solved"] and not e["reason"]):
            kind, (a, b) = "recognition", cfg.weak_recognition
        else:
            kind, (a, b) = ("speed" if e["reason"] == "slow" else "execution"), cfg.weak_execution
        return Weakness(target, round(r + a), round(r + b), kind)
    return None


def focus_targets(cov: Coverage, pattern: str) -> list[str]:
    """Subpatterns to aim the focus slots at, in order: uncovered key ones (hottest first), then
    covered key ones (oldest coverage first), then the other subpatterns (hottest first)."""
    key = cov.key.get(pattern, [])
    uncovered = [s for s in key if s not in cov.covered]
    covered = sorted((s for s in key if s in cov.covered), key=lambda s: cov.covered[s])
    others = sorted((f"{pattern}/{n}" for n, _ in TAXONOMY.get(pattern, []) if f"{pattern}/{n}" not in key),
                    key=lambda s: -cov.share.get(s, 0.0))
    return uncovered + covered + others


def maintenance_patterns(cov: Coverage, passing: list[str], today: date,
                         cfg: CoverageConfig = COVERAGE) -> list[str]:
    """Passing patterns not touched for maintenance_days, longest-untouched first."""
    stale = [p for p in passing
             if p in cov.last_seen and (today - cov.last_seen[p]).days >= cfg.maintenance_days]
    return sorted(stale, key=lambda p: cov.last_seen[p])


def subpattern_view(cov: Coverage, pattern: str) -> list[dict]:
    """For Progress: every subpattern of `pattern` with key / covered / heat share."""
    from .taxonomy import SUBPATTERNS
    key = set(cov.key.get(pattern, []))
    out = []
    for n, _ in TAXONOMY.get(pattern, []):
        s = f"{pattern}/{n}"
        out.append({"id": s, "label": SUBPATTERNS[s], "key": s in key,
                    "covered": cov.covered[s].isoformat() if s in cov.covered else None,
                    "share": cov.share.get(s, 0.0)})
    return sorted(out, key=lambda x: (not x["key"], -x["share"]))
