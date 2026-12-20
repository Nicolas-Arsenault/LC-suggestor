"""Batch generation (batch_prompt.md): band → interview-class filter → ~70% focus + ~30% mixed
tail → due re-solves → no repeats → output WITHOUT topic labels (cold).

Pure: everything (state, entries, ratings, tags, rng, focus rating) is passed in; the API layer
persists the returned `served` slots into CoachState so readiness can tell mixed-tail attempts apart.

Difficulty (2026-12-19): every pick aims at a predicted 50% solve chance, P(solve) = E(S + δ, R) with
δ fitted to the user's results (skill.fit_solve_offset) and S the focus rating (focus slots) or the
problem's own pattern rating (others). Sources: a rolling 50/25/25 mix of big-tech-list, contest and
interview-report problems (BatchConfig.source_mix). The previous window + edge-bias picker survives as
targeting="edge" for the simulator only.

Pattern knowledge: zerotrac has no tags. If `tags` (data/tags_cache.json: slug → LeetCode topic
tag slugs, milestone 9) knows a problem, it's used to (a) find focus problems, (b) DROP exotic
topics, (c) weight the tail by asked-topic frequency. Problems with no cached tags are "unknown":
they can fill any slot, and an optional `focus_picker` (the Claude CLI, milestone 7) may choose
focus problems among them. Without tags or picker, focus slots fall back to edge-biased random
problems in the focus window and the batch reports `focus_tagged < focus_slots` honestly.
"""

from __future__ import annotations

import math
import random
from datetime import date
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from .config import BATCH, HEAT, SKILL, BatchConfig, HeatConfig, SkillConfig
from .heat import EMPTY as NO_HEAT, Heat
from .patterns import PATTERN_FREQUENCY, RatingsIndex, normalize_slug
from .queue import QueueItem
from .skill import expected
from .state import CoachState

if TYPE_CHECKING:
    from .coverage import Weakness

# LeetCode topic-tag slug → our pattern key (for cached GraphQL tags).
TAG_TO_PATTERN = {
    "array": "arrays_hashing", "hash-table": "arrays_hashing", "string": "arrays_hashing",
    "sorting": "arrays_hashing", "counting": "arrays_hashing", "matrix": "arrays_hashing",
    "simulation": "arrays_hashing",
    "two-pointers": "two_pointers", "sliding-window": "sliding_window",
    "prefix-sum": "prefix_difference_array", "binary-search": "binary_search_on_answer",
    "stack": "stack_monotonic", "monotonic-stack": "stack_monotonic", "monotonic-queue": "stack_monotonic",
    "heap-priority-queue": "heap", "line-sweep": "intervals_sweep", "linked-list": "linked_list",
    "tree": "tree_dfs", "binary-tree": "tree_dfs", "binary-search-tree": "tree_dfs", "trie": "tries",
    "graph": "graph_bfs_dfs", "depth-first-search": "graph_bfs_dfs", "breadth-first-search": "graph_bfs_dfs",
    "shortest-path": "shortest_path", "union-find": "union_find", "topological-sort": "topo_sort",
    "backtracking": "backtracking", "dynamic-programming": "dp_general", "memoization": "dp_general",
    "bitmask": "dp_bitmask", "greedy": "greedy_exchange", "bit-manipulation": "bit_manipulation",
    "design": "design_lld",
}
# interview_class_filter.md DROP: exotic topics (~1% each) and non-algorithm categories,
# plus competitive-programming-only techniques that dominate the 1800+ pool but are rarely
# asked at big tech (user decision 2026-12-08: segment/Fenwick trees and string algorithms out).
DROP_TAGS = frozenset({
    "game-theory", "brainteaser", "probability-and-statistics", "number-theory", "combinatorics",
    "geometry", "reservoir-sampling", "rejection-sampling", "database", "shell", "concurrency",
    "segment-tree", "binary-indexed-tree", "string-matching", "rolling-hash", "hash-function",
    "suffix-array", "strongly-connected-component", "biconnected-component", "eulerian-circuit",
    "interactive", "randomized",
})
# Title fallback for untagged problems: only unambiguous markers (titles like "Grid Game" are KEEP).
DROP_TITLE = re.compile(r"\b(nim|probability)\b", re.IGNORECASE)
# KEEP-OVERRIDE classics (beat every DROP rule).
KEEP_OVERRIDE = frozenset({
    "gas-station", "candy", "trapping-rain-water", "jump-game", "majority-element", "single-number",
    "first-missing-positive", "find-the-duplicate-number", "product-of-array-except-self",
})

REPORT_REMINDER = (
    "Before coding: 2-min model-read (restate on a 2-element example) + complexity check. "
    "Before submitting: trace the code on n=1, a degenerate case, and an adversarial case. "
    "Report: complexity, rules/invariants, output, intuition, outcome, fail tag."
)

Tags = dict[str, list[str]]
FocusPicker = Callable[[list[dict], str, int], list[str]]  # (candidates, focus, k) → slugs


@dataclass
class BatchItem:
    slug: str
    title: str
    rating: int | None
    url: str
    resolve: bool = False
    estimated: bool = False   # rating is an estimate (estimate.py) → the UI shows "~"

    def public(self) -> dict:
        """What the UI may show: title · rating · link (+ re-solve marker). Never a topic."""
        return {"slug": self.slug, "title": self.title, "rating": self.rating,
                "url": self.url, "resolve": self.resolve, "estimated": self.estimated}


@dataclass
class Batch:
    items: list[BatchItem]
    served: dict[str, str]                 # slug → focus | tail | contest | resolve (server-side only)
    focus: str
    focus_slots: int
    focus_tagged: int                      # focus slots confirmed by tags or the picker
    notes: list[str] = field(default_factory=list)
    reminder: str = REPORT_REMINDER
    sources: dict[str, str] = field(default_factory=dict)   # slug → big_tech | contest | report (new problems)


Classes = dict[str, list[tuple[str, str | None]]]  # slug → [(pattern, subpattern)] (classify.py)


def patterns_of(slug: str, tags: Tags, classes: Classes | None = None) -> set[str] | None:
    """Pattern keys for a problem: its CLI classification when there is one (it sees intervals,
    ad-hoc and the real technique), else its LeetCode tags; None when neither knows it."""
    if classes and slug in classes:
        return {p for p, _ in classes[slug]}
    if slug not in tags:
        return None
    return {TAG_TO_PATTERN[t] for t in tags[slug] if t in TAG_TO_PATTERN}


def is_interview_class(slug: str, title: str, tags: Tags, allow: tuple[str, ...] = ()) -> bool:
    """interview_class_filter.md: default KEEP; DROP exotic tags; KEEP-OVERRIDE classics win.
    `allow` = DROP tags to accept anyway (contest slots).

    Limitation: "contest-specific one-off" can't be detected offline; the CLI picker (M7) is
    given the full rubric for focus picks.
    """
    if slug in KEEP_OVERRIDE:
        return True
    if slug in tags and (DROP_TAGS - set(allow)) & set(tags[slug]):
        return False
    return not DROP_TITLE.search(title)


def excluded_slugs(entries: list[dict], state: CoachState, coach: dict | None,
                   index: RatingsIndex | None) -> set[str]:
    """No repeats ever: every attempted problem, every problem already served, and the coach
    log's `problems` + `still_open_proposed`."""
    out = {normalize_slug(e["name"], e["url"], index)[0] for e in entries}
    out |= set(state.served)
    for key in ("problems", "still_open_proposed"):
        out |= {p["slug"] for p in (coach or {}).get(key, []) if p.get("slug")}
    return out


def _window(cands: list[dict], lo: int, hi: int) -> list[dict]:
    return [c for c in cands if lo <= c["rating"] <= hi]


SOURCES = ("big_tech", "contest", "report")


def target_rating(skill: float, delta: float, p: float) -> float:
    """Rating R* at which P(solve) = E(skill + delta, R*) equals p (0 < p < 1)."""
    return skill + delta + 400.0 * math.log10(1.0 / p - 1.0)


def source_of(item: dict, heat: Heat, report_slugs: set[str]) -> str:
    """Where a problem comes from (BatchConfig.source_mix): a real interview report wins, then the
    big-tech lists (estimated ratings only exist for big-tech problems), else a contest problem."""
    if item["slug"] in report_slugs:
        return "report"
    if heat.heat.get(item["slug"], 0) > 0 or item.get("estimated"):
        return "big_tech"
    return "contest"


def generate_batch(state: CoachState, entries: list[dict], index: RatingsIndex,
                   due: list[QueueItem], rng: random.Random, tags: Tags | None = None,
                   coach: dict | None = None, focus_picker: FocusPicker | None = None,
                   focus_rating: float | None = None, unsettled: set[str] | None = None,
                   heat: Heat | None = None, freq: dict[str, float] | None = None,
                   premium: set[str] | None = None, classes: Classes | None = None,
                   focus_subs: list[str] | None = None, maintenance: list[str] | None = None,
                   focus_fallback: list[str] | None = None, weakness: "Weakness | None" = None,
                   ratings: dict[str, float] | None = None, solve_delta: float | None = None,
                   report_slugs: set[str] | None = None, recent_sources: dict[str, int] | None = None,
                   cfg: BatchConfig = BATCH, kcfg: SkillConfig = SKILL, hcfg: HeatConfig = HEAT) -> Batch:
    """Compose one batch. Raises nothing for thin data: it returns fewer items plus a note.

    Slots (unchanged by the 2026-12-19 targeting change): focus slots drill the focus pattern
    (subpattern targets first, then the CLI picker for untagged problems, then the `focus_fallback`
    patterns, then anything); contest slots; a weakness slot; a maintenance slot; probes; the tail.

    Difficulty, cfg.targeting == "solve" (default): every pick is weighted by
    big-tech boost × exp(−((R − R*)/sigma)²) with R* = target_rating(S, δ, target_solve):
    - S = `focus_rating` for focus slots; for other slots the candidate's OWN pattern rating
      (weakest of its patterns in `ratings`), the band midpoint when its pattern is unknown;
    - δ = `solve_delta` (skill.fit_solve_offset), SkillConfig.solve_delta_prior when None.
    The weakness slot keeps its own window (coverage.weakness_target: easier on purpose) and is
    weighted the same way inside it. Contest slots and probes keep their band-top windows.
    cfg.targeting == "edge": the previous behaviour (windows + edge bias), for the simulator only.

    Sources (cfg.source_mix, user decision 2026-12-19): each non-contest pick comes from the most
    under-quota source (counts = `recent_sources` over the last source_days + this batch); a source
    with no candidate falls through to the next. Contest slots count as "contest".

    Other inputs: `unsettled` (edge mode tail weight), `freq` (asked-topic frequency, edge mode),
    `premium` (skipped unless cfg.serve_premium), `report_slugs` (problems asked in interview
    reports), `heat` (big-tech boost; the dataset's topics fill in missing tags).

    Order of the returned items: due re-solves first (in the order given), then new problems in a
    shuffled order (so slot position doesn't leak which is which).
    """
    heat = heat or NO_HEAT
    tags = {**heat.topics, **(tags or {})}
    freq = PATTERN_FREQUENCY if freq is None else freq
    solve_mode = cfg.targeting == "solve"
    ratings = ratings or {}
    delta = kcfg.solve_delta_prior if solve_delta is None else solve_delta
    report_slugs = report_slugs or set()

    def hot(c: dict) -> float:
        return heat.boost(c["slug"], hcfg)

    notes: list[str] = []
    excluded = excluded_slugs(entries, state, coach, index)
    low, high = state.band
    mid = (low + high) / 2
    unsettled = unsettled or set()
    f_lo = round(focus_rating) if focus_rating is not None else low
    f_hi = f_lo + kcfg.focus_window

    skip_premium = set() if cfg.serve_premium else (premium or set())
    pool = [x for x in index.by_slug.values()
            if x["slug"] not in excluded and x["slug"] not in skip_premium
            and is_interview_class(x["slug"], x["title"], tags)]
    band_pool = [x for x in pool if low <= x["rating"] <= high]
    focus_pool = pool if solve_mode else [x for x in pool if f_lo <= x["rating"] <= f_hi]
    tail_pool = pool if solve_mode else band_pool

    n_focus = round((cfg.size - cfg.contest_slots) * cfg.focus_share)
    n_tail = cfg.size - cfg.contest_slots - n_focus
    taken: set[str] = set()
    chosen: list[tuple[dict, str]] = []  # (problem, slot)

    # --- source quota bookkeeping ---
    mix = dict(cfg.source_mix) if solve_mode else {}
    counts = {k: (recent_sources or {}).get(k, 0) for k in SOURCES}

    def src(c: dict) -> str:
        return source_of(c, heat, report_slugs)

    def source_order() -> list[str | None]:
        if not mix:
            return [None]
        total = sum(counts.values()) + 1
        return sorted(mix, key=lambda k: (-(mix[k] * total - counts[k]), k))

    def own_skill(c: dict) -> float:
        rs = [ratings[p] for p in (patterns_of(c["slug"], tags, classes) or ()) if p in ratings]
        return min(rs) if rs else mid

    def aim(c: dict, skill: float) -> float:
        return math.exp(-(((c["rating"] - target_rating(skill, delta, cfg.target_solve)) / cfg.sigma) ** 2))

    def take(pick: dict, slot: str) -> None:
        taken.add(pick["slug"])
        chosen.append((pick, slot))
        counts[src(pick)] = counts.get(src(pick), 0) + 1

    def draw(cands: list[dict], k: int, slot: str, weight=None) -> int:
        got = 0
        avail = [c for c in cands if c["slug"] not in taken]
        while got < k and avail:
            pick = rng.choices(avail, weights=[weight(c) for c in avail])[0] if weight else rng.choice(avail)
            avail.remove(pick)
            take(pick, slot)
            got += 1
        return got

    def aimed(cands: list[dict], k: int, slot: str, skill_of) -> int:
        """Solve mode: k picks weighted by big-tech boost × aim, from the most under-quota source
        that has a candidate within 3 sigma of its target."""
        got = 0
        for _ in range(k):
            for source in source_order():
                avail = [c for c in cands if c["slug"] not in taken and (source is None or src(c) == source)]
                ws = [(c, hot(c) * aim(c, skill_of(c))) for c in avail]
                ws = [(c, w) for c, w in ws if w > 1.2e-4]          # within ~3 sigma of R*
                if ws:
                    take(rng.choices([c for c, _ in ws], weights=[w for _, w in ws])[0], slot)
                    got += 1
                    break
            else:
                break
        return got

    def edge_first(cands: list[dict], lo: int, hi: int, k: int, slot: str, weight=None) -> int:
        """Edge mode: draw k, each from the edge window with prob edge_bias, else the full range."""
        got = 0
        for _ in range(k):
            edge = _window(cands, hi - cfg.edge_width, hi)
            src_ = edge if (edge and rng.random() < cfg.edge_bias) else cands
            if draw(src_, 1, slot, weight) == 0 and draw(cands, 1, slot, weight) == 0:
                break
            got += 1
        return got

    def pick(cands: list[dict], lo: int, hi: int, k: int, slot: str, skill_of, edge_weight=None) -> int:
        if solve_mode:
            return aimed(cands, k, slot, skill_of)
        return edge_first(cands, lo, hi, k, slot, edge_weight)

    focus_skill = (lambda c: float(f_lo))
    # --- focus slots: at the focus pattern's own level ---
    focus = state.focus
    tagged_focus = [c for c in focus_pool if focus in (patterns_of(c["slug"], tags, classes) or set())]
    remaining = n_focus
    k = 0
    for target in (focus_subs or [])[:n_focus]:
        in_sub = [c for c in tagged_focus if any(s == target for _, s in (classes or {}).get(c["slug"], []))]
        k += pick(in_sub, f_lo, f_hi, 1, "focus", focus_skill, hot)
    k += pick(tagged_focus, f_lo, f_hi, remaining - k, "focus", focus_skill, hot)
    focus_tagged = k
    remaining -= k
    if remaining and focus_picker:
        unknown = [c for c in focus_pool if patterns_of(c["slug"], tags, classes) is None and c["slug"] not in taken]
        if solve_mode:   # the CLI chooses among problems near the focus target
            unknown = [c for c in unknown if aim(c, f_lo) > 0.1]
        sample = rng.sample(unknown, min(len(unknown), 40))
        try:
            picked = [s for s in focus_picker(sample, focus, remaining) if s in {c["slug"] for c in sample}]
        except Exception as exc:  # picker is best-effort (CLI may be missing/slow)
            picked = []
            notes.append(f"focus picker unavailable: {exc}")
        for s in picked[:remaining]:
            take(index.by_slug[s], "focus")
        focus_tagged += min(len(picked), remaining)
        remaining -= min(len(picked), remaining)
    # not enough focus-pattern problems: the next-best patterns (by gain) before anything random
    for p2 in focus_fallback or []:
        if not remaining:
            break
        cands = [c for c in tail_pool if p2 in (patterns_of(c["slug"], tags, classes) or set())]
        p2_skill = (lambda c, p2=p2: ratings.get(p2, mid))
        remaining -= pick(cands, low, high, remaining, "focus", p2_skill, hot)
    if remaining:
        remaining -= pick(focus_pool, f_lo, f_hi, remaining, "focus", focus_skill, hot)
        notes.append(f"not enough problems tagged with the focus pattern near its level: some focus "
                     f"slots are untagged picks (some patterns, like intervals, have no LeetCode tag)")

    # --- mixed tail (edge mode weight: asked-topic frequency, ×2 unsettled) ---
    def tail_weight(c: dict) -> float:
        pats = patterns_of(c["slug"], tags, classes)
        if not pats:
            return 5.0 * hot(c)  # unknown → neutral weight
        w = (1.0 + max(freq.get(p, 0) for p in pats)) * hot(c)
        return w * 2 if pats & unsettled else w

    tail_k = n_tail + remaining
    # contest slots (Knight push): top of the band, real contest ratings only
    if cfg.contest_slots:
        cands = [x for x in index.by_slug.values()
                 if high - cfg.contest_width <= x["rating"] <= high and not x.get("estimated")
                 and x["slug"] not in excluded and x["slug"] not in skip_premium
                 and is_interview_class(x["slug"], x["title"], tags, cfg.contest_allow_tags)]
        before = dict(counts)
        short = cfg.contest_slots - draw(cands, cfg.contest_slots, "contest")
        counts.clear(); counts.update(before)            # contest slots count as "contest", whatever the list
        counts["contest"] = counts.get("contest", 0) + cfg.contest_slots - short
        if short:
            tail_k += short
            notes.append(f"no contest problem left in {high - cfg.contest_width}–{high}: used a mixed one instead")
    # weakness slot: attack the most recent unresolved weak spot (same subpattern, new problem)
    if weakness and tail_k:
        cands = [c for c in pool if weakness.lo <= c["rating"] <= weakness.hi
                 and any(s == weakness.sub for _, s in (classes or {}).get(c["slug"], []))]
        got = (aimed(cands, 1, "tail", own_skill) or draw(cands, 1, "tail", hot)) if solve_mode \
            else draw(cands, 1, "tail", hot)
        if got:
            tail_k -= 1
            notes.append("includes one problem aimed at a recent weak spot" +
                         (" — keep every solve within the interview time (20 min, 30 from 1800)"
                          if weakness.kind == "speed" else ""))
    # maintenance slot: a passing pattern you haven't touched lately (keeps coverage from expiring)
    if maintenance and tail_k:
        p0 = maintenance[0]
        cands = [c for c in tail_pool if p0 in (patterns_of(c["slug"], tags, classes) or set())]
        if pick(cands, low, high, 1, "tail", own_skill, hot):
            tail_k -= 1
            notes.append(f"includes one maintenance problem for a pattern you haven't practised lately")
    # probe slot(s): very top of the band — a cross-pattern readiness check
    tail_k -= draw(_window(band_pool, high - cfg.probe_width, high), min(cfg.probes, tail_k), "tail", tail_weight)
    pick(tail_pool, low, high, tail_k, "tail", own_skill, tail_weight)

    if len(chosen) < cfg.size:
        notes.append(f"only {len(chosen)} new problems available (band {low}–{high}, focus {f_lo}–{f_hi})")
    if solve_mode:
        fresh = [c for c, slot in chosen if slot != "contest"]
        if fresh:
            p_avg = sum(expected((focus_rating if slot == "focus" and focus_rating is not None else own_skill(c))
                                 + delta, c["rating"]) for c, slot in chosen if slot != "contest") / len(fresh)
            notes.append(f"predicted chance to solve each new problem ≈ {round(p_avg * 100)}% "
                         f"(target {round(cfg.target_solve * 100)}%; contest problem harder on purpose)")
        if mix:
            notes.append("this week: " + " · ".join(f"{counts.get(k, 0)} {LABELS[k]}" for k in SOURCES))

    rng.shuffle(chosen)
    items = [BatchItem(i.slug, i.name, i.rating, i.url, resolve=True) for i in due[: cfg.max_resolves]]
    items += [BatchItem(c["slug"], c["title"], round(c["rating"]),
                        f"https://leetcode.com/problems/{c['slug']}/", estimated=bool(c.get("estimated")))
              for c, _ in chosen]
    served = {i.slug: "resolve" for i in items if i.resolve}
    served.update({c["slug"]: slot for c, slot in chosen})
    return Batch(items, served, focus, n_focus, focus_tagged, notes,
                 sources={c["slug"]: ("contest" if slot == "contest" else src(c)) for c, slot in chosen})


LABELS = {"big_tech": "big-tech", "contest": "contest", "report": "interview-report"}


def record_served(state: CoachState, batch: Batch, today: date | None = None) -> CoachState:
    """Merge a batch's slots into state.served WITHOUT overwriting existing slots.

    A problem first served in the tail keeps "tail" even when it later returns as a re-solve —
    otherwise the original cold attempt would lose its mixed-batch credit (readiness criterion 3).
    Mutates and returns `state`.
    """
    for slug, slot in batch.served.items():
        state.served.setdefault(slug, slot)
    for slug, source in batch.sources.items():
        state.served_src.setdefault(slug, [source, today.isoformat() if today else ""])
    return state


def recent_sources(state: CoachState, today: date, days: int) -> dict[str, int]:
    """Count of new problems per source served in the last `days` days (source quota window)."""
    out = {k: 0 for k in SOURCES}
    for source, served in state.served_src.values():
        if served and (today - date.fromisoformat(served)).days < days:
            out[source] = out.get(source, 0) + 1
    return out
