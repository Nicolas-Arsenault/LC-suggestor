"""Does the coach actually raise big-tech readiness faster than simpler ways to practise?

Usage: .venv/bin/python -m tools.simulate [days=120] [seeds=5] [per_day=6] [strategy ...]   (from
lc-coach-kit/, needs the real data files: zerotrac ratings, catalog, company frequencies;
classifications are used where present). No strategy named → all of them.

A synthetic learner with a HIDDEN skill per subpattern solves `per_day` problems a day:
- coach          : the app's own logic (decisions.evaluate/apply + batch.generate_batch, pure functions),
                   6-problem batches; a new batch is made once the current one is finished
- coach_push     : the same with the Knight-push batch (config.PUSH_BATCH: 1 focus + 1 tail + 1 contest)
- random_hot     : problems sampled by big-tech heat, any rating 1300–2100
- random_hot_edge: sampled by heat, within [true average skill, +150] (an oracle knowing your level)
- topic_list     : NeetCode-style fixed order: 25 problems per pattern, easiest first, then repeat

Truth vs what the coach sees: problem ratings are the zerotrac ones; for estimated problems the
coach sees the estimate while the TRUE rating = estimate + N(0, 130) (the measured error).
Unclassified problems get a subpattern drawn from their tag pattern (as if the classifier had run).

Learner model (assumptions, documented because they drive the result):
- P(clean) = E(θ_sub, R_true); P(solved) = E(θ_sub + 150, R_true) (the rest is a miss)
- learning per attempt: Δθ_sub = rate × exp(−((R − θ_sub − 50)/150)²), rate 14 if clean, 10 if
  messy, 7 if missed; 30% of it transfers to the pattern's other subpatterns
- forgetting: a subpattern untouched for 14+ days loses 0.5 per day (floor: its starting skill − 100)
- start: θ = 1500 + N(0, 80) per subpattern (≈ the user's 1600–1750 band with weak spots)

Metric (TRUE readiness): Σ heat × E(θ_sub, R_true) / Σ heat over hot problems rated 1600–2000,
the same population as the app's readiness number but with hidden truth instead of estimates.
"skill" is the learner's mean TRUE skill over all subpatterns at the end (contest strength isn't
modelled: no clock, no contest pressure).
"""

from __future__ import annotations

import math
import random
import statistics as st
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import batch as B  # noqa: E402
from app import catalog, classify, coverage, decisions, estimate, expected, heat as H  # noqa: E402
from app.config import BATCH, PUSH_BATCH, DataPaths  # noqa: E402
from app.patterns import RatingsIndex, core_patterns  # noqa: E402
from app.skill import expected as elo  # noqa: E402
from app.state import CoachState  # noqa: E402
from app.taxonomy import TAXONOMY  # noqa: E402
from app.service import Coach  # noqa: E402

START = date(2027, 1, 1)
PER_DAY = 6
STRATEGIES = ["coach", "coach_push", "random_hot", "random_hot_edge", "topic_list"]


def load_world(rng: random.Random):
    p = DataPaths(ROOT / "data")
    base = RatingsIndex.load(p.ratings)
    index = estimate.merged_index(base, estimate.load(p.estimates))
    heat = H.load(p.company_freq)
    cat = catalog.load(p.catalog)
    classes = dict(classify.load(p.classifications))
    tags = {s: q["tags"] for s, q in cat.items()}
    for s in index.by_slug:  # unclassified → a subpattern of its tag pattern
        if s in classes:
            continue
        pats = [B.TAG_TO_PATTERN[t] for t in tags.get(s, []) if t in B.TAG_TO_PATTERN]
        pat = next((x for x in pats if x != "arrays_hashing"), pats[0] if pats else "arrays_hashing")
        name = rng.choice(TAXONOMY[pat])[0]
        classes[s] = [(pat, f"{pat}/{name}")]
    truth = {}
    for s, x in index.by_slug.items():
        truth[s] = x["rating"] + (rng.gauss(0, 130) if x.get("estimated") else 0.0)
    return index, heat, cat, tags, classes, truth


class Learner:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self.theta = {f"{p}/{n}": 1500 + rng.gauss(0, 80) for p, subs in TAXONOMY.items() for n, _ in subs}
        self.start = dict(self.theta)
        self.last = {s: START for s in self.theta}

    def attempt(self, sub: str, r_true: float, day: date) -> str:
        th = self.theta[sub]
        u = self.rng.random()
        self.p_clean = elo(th, r_true)   # felt: "struggled" when a solve was a long shot (< 0.35)
        out = "clean" if u < self.p_clean else ("messy" if u < elo(th + 150, r_true) else "miss")
        gain = {"clean": 14, "messy": 10, "miss": 7}[out] * math.exp(-(((r_true - th - 50) / 150) ** 2))
        self.theta[sub] += gain
        pat = sub.split("/")[0]
        for n, _ in TAXONOMY[pat]:
            other = f"{pat}/{n}"
            if other != sub:
                self.theta[other] += 0.3 * gain
        self.last[sub] = day
        return out

    def forget(self, day: date) -> None:
        for s, last in self.last.items():
            if (day - last).days >= 14:
                self.theta[s] = max(self.start[s] - 100, self.theta[s] - 0.5)


def true_readiness(learner: Learner, hot: list[tuple[str, float, str]], truth: dict[str, float]) -> float:
    total = sum(w for _, w, _ in hot)
    return sum(w * elo(learner.theta[sub], truth[s]) for s, w, sub in hot) / total


def ms(day: date, i: int = 0) -> int:
    return int(datetime(day.year, day.month, day.day, 12).timestamp() * 1000) + i


def entry(slug: str, out: str, rating, day: date, i: int, felt: str = "") -> dict:
    return {"id": f"e{i}", "ts": ms(day, i), "date": day.isoformat(), "name": slug,
            "url": f"https://leetcode.com/problems/{slug}/", "rating": rating, "kind": "core", "topics": [],
            "time": 15 if out == "clean" else 35, "cap": 30, "wrong": 0 if out == "clean" else 1,
            "solved": out != "miss", "hint": False, "reason": "" if out != "miss" else "pattern", "note": "",
            "felt": felt}


def run(strategy: str, days: int, seed: int, per_day: int = PER_DAY) -> tuple[list[float], float, list[int]]:
    """One learner: (true readiness per day, final mean true skill, final band)."""
    rng = random.Random(seed)
    index, heat, cat, tags, classes, truth = load_world(rng)
    learner = Learner(random.Random(seed + 1000))
    hot = [(s, w, classes[s][0][1]) for s, w in heat.heat.items()
           if w > 0 and s in index.by_slug and 1600 <= truth[s] <= 2000]
    freq = H.effective_frequency(heat, B.TAG_TO_PATTERN)
    state = CoachState(band=[1600, 1750], band_since_ts=0, focus="", focus_since_ts=0)
    entries: list[dict] = []
    done: set[str] = set()
    est_fn = lambda e: ((index.by_slug[e["name"]]["rating"], 0.7)  # noqa: E731
                        if index.by_slug.get(e["name"], {}).get("estimated") else None)
    pairs_fn = lambda e: classes.get(e["name"], [])  # noqa: E731
    rating_fn = lambda e: e["rating"] if e["rating"] is not None else index.by_slug[e["name"]]["rating"]  # noqa: E731
    readiness_problems = [expected.Problem(s, w, float(index.by_slug[s]["rating"]), sub.split("/")[0], sub)
                          for s, w, sub in hot]
    order = [p for p in core_patterns([1600, 1850]) if p in TAXONOMY]
    topic_queue: list[str] = []
    pending: list[str] = []   # coach: served but not solved yet
    curve = [true_readiness(learner, hot, truth)]
    for d in range(days):
        day = START + timedelta(days=d)
        learner.forget(day)
        if strategy in ("coach", "coach_push"):
            key, share = coverage.key_subpatterns(classes, heat)
            cov = coverage.compute(entries, pairs_fn, rating_fn, day, key, share)
            ev = decisions.evaluate(
                state, entries, 0, day, freq=freq, estimated=est_fn,
                patterns_of=lambda e: [p for p, _ in pairs_fn(e)],
                missing={p: cov.missing(p) for p in cov.key},
                gains_of=lambda sk: expected.gains(readiness_problems, {p: s.rating for p, s in sk.items()},
                                                   set(cov.covered), cov.key))
            state = decisions.apply(state, ev, ms(day))
            fs = ev.skills.get(state.focus)
            passing = [p for p in core_patterns(state.band) if ev.skills[p].passing]
            while len(pending) < per_day:
                b = B.generate_batch(state, entries, index, [], rng, tags=tags, heat=heat, freq=freq, classes=classes,
                                     focus_rating=fs.rating if fs else None,
                                     unsettled={p for p, s in ev.skills.items() if not s.passing},
                                     focus_subs=coverage.focus_targets(cov, state.focus),
                                     maintenance=coverage.maintenance_patterns(cov, passing, day),
                                     focus_fallback=Coach._fallback_patterns(state, ev),
                                     weakness=coverage.weakness_target(entries, pairs_fn, rating_fn, day),
                                     cfg=PUSH_BATCH if strategy == "coach_push" else BATCH)
                B.record_served(state, b)
                if not b.items:
                    break
                pending += [i.slug for i in b.items]
            picks, pending = pending[:per_day], pending[per_day:]
        else:
            avail = [s for s in index.by_slug if s not in done]
            if strategy == "random_hot":
                cands = [s for s in avail if 1300 <= index.by_slug[s]["rating"] <= 2100 and heat.heat.get(s, 0) > 0]
            elif strategy == "random_hot_edge":
                lvl = st.mean(learner.theta.values())
                cands = [s for s in avail if lvl <= truth[s] <= lvl + 150 and heat.heat.get(s, 0) > 0]
            else:  # topic_list
                if not topic_queue:
                    for p in order:
                        ps = sorted((s for s in avail if classes[s][0][0] == p and 1300 <= index.by_slug[s]["rating"] <= 2100),
                                    key=lambda s: index.by_slug[s]["rating"])
                        topic_queue += ps[:25]
                cands = []
                picks = []
                while topic_queue and len(picks) < per_day:
                    s = topic_queue.pop(0)
                    if s not in done:
                        picks.append(s)
            if strategy != "topic_list":
                picks = []
                pool = list(cands)
                while pool and len(picks) < per_day:
                    s = rng.choices(pool, weights=[heat.heat.get(x, 0) + 1e-6 for x in pool])[0]
                    pool.remove(s)
                    picks.append(s)
        for s in picks:
            out = learner.attempt(classes[s][0][1], truth[s], day)
            x = index.by_slug[s]
            felt = "struggled" if out != "miss" and learner.p_clean < 0.35 else ""
            entries.append(entry(s, out, None if x.get("estimated") else round(x["rating"]), day, len(entries), felt))
            done.add(s)
        curve.append(true_readiness(learner, hot, truth))
    return curve, st.mean(learner.theta.values()), state.band


def main(argv: list[str]) -> int:
    days = int(argv[1]) if len(argv) > 1 else 120
    seeds = int(argv[2]) if len(argv) > 2 else 5
    per_day = int(argv[3]) if len(argv) > 3 else PER_DAY
    strategies = argv[4:] or STRATEGIES
    unknown = set(strategies) - set(STRATEGIES)
    if unknown:
        print(f"unknown strategy {sorted(unknown)}; pick from {STRATEGIES}", file=sys.stderr)
        return 2
    print(f"TRUE readiness (% of hot big-tech questions 1600–2000 clean-solved), {days} days, {seeds} seeds, "
          f"{per_day} problems a day")
    print(f"{'strategy':16} {'start':>6} {'day 30':>7} {'day 60':>7} {'day 90':>7} {'end':>6} {'skill':>6}  end per seed · bands")
    for s in strategies:
        runs = [run(s, days, seed, per_day) for seed in range(seeds)]
        curves = [c for c, _, _ in runs]
        avg = [st.mean(c[i] for c in curves) * 100 for i in range(days + 1)]
        pts = [avg[0]] + [avg[min(i, days)] for i in (30, 60, 90)] + [avg[-1]]
        print(f"{s:16} " + " ".join(f"{v:6.1f}%" for v in pts) + f" {st.mean(t for _, t, _ in runs):6.0f}  "
              + " ".join(f"{c[-1] * 100:.1f}" for c in curves) + " · " + " ".join(str(b[0]) for _, _, b in runs), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
