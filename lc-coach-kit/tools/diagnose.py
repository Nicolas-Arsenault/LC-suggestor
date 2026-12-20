"""Weekly coach review: is the engine aiming right for YOU? Read-only.

Usage (from lc-coach-kit/):  .venv/bin/python -m tools.diagnose [data_dir=data]

Prints, from the live log (entries since the stats baseline; history is failure-biased, see
ARCHITECTURE "Baseline"):
- the fitted solve model δ (P(solve) = E(S + δ, R), skill.fit_solve_offset) and how many problems it uses
- calibration: predicted vs actual solve rate, by predicted bucket (with δ applied)
- solve rate per batch slot (focus / tail / contest / resolve) and per source (big-tech / contest / report)
- the median rating offset of new problems vs their pattern rating
- re-solve queue flow: misses in vs clean re-solves out over the last 4 weeks, active / archived size
What to look for: actual solve rate near the 50% target, calibration within ~10 points per bucket,
queue flow out ≥ in. Small samples are flagged; don't act on fewer than ~15 problems per row.
Failure modes: a missing coach log or broken lc-log.json raises the same errors the app does.
"""

from __future__ import annotations

import statistics as st
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import queue, skill, stats  # noqa: E402
from app.config import BATCH, DataPaths  # noqa: E402
from app.patterns import normalize_slug  # noqa: E402
from app.service import Coach  # noqa: E402


def pct(xs: list[bool]) -> str:
    return f"{100 * sum(xs) / len(xs):3.0f}% (n={len(xs)}{', small' if len(xs) < 15 else ''})" if xs else "—"


def main(argv: list[str]) -> int:
    c = Coach(DataPaths(Path(argv[1]) if len(argv) > 1 else ROOT / "data"))
    log = c._log()
    state = c._state(log)
    ev = c._evaluate(log, state)
    ratings = {p: s.rating for p, s in ev.skills.items()}
    base = c._baseline(log)
    delta, n = c.solve_offset(log, ev)
    print(f"Solve model: δ = {delta:.0f} from {n} live rated new problems "
          f"(prior 100; target solve {BATCH.target_solve:.0%})")

    rows = []   # (predicted, solved, slot, source, offset)
    for e in log["entries"]:
        if e["ts"] < base or e.get("kind") not in skill.NEW_KINDS:
            continue
        r = c._rating_of(e)
        rs = [ratings[p] for p in c.attempt_patterns(e) if p in ratings]
        if r is None or not rs:
            continue
        slug = normalize_slug(e["name"], e["url"], c.index)[0]
        src = (state.served_src.get(slug) or ["unserved"])[0]
        rows.append((skill.expected(min(rs) + delta, r), bool(e.get("solved")),
                     state.served.get(slug, "unserved"), src, r - min(rs)))
    print("\nCalibration (predicted solve → actual):")
    for lo, hi in ((0, .35), (.35, .5), (.5, .65), (.65, 1.01)):
        b = [x for x in rows if lo <= x[0] < hi]
        if b:
            print(f"  predicted {lo:.0%}–{min(hi, 1):.0%} (avg {st.mean(x[0] for x in b):.0%}): actual {pct([x[1] for x in b])}")
    print(f"  overall: actual {pct([x[1] for x in rows])}")
    print("\nSolve rate by slot:")
    for slot in ("focus", "tail", "contest", "unserved"):
        print(f"  {slot:9} {pct([x[1] for x in rows if x[2] == slot])}")
    print("Solve rate by source:")
    for src in ("big_tech", "contest", "report", "unserved"):
        print(f"  {src:9} {pct([x[1] for x in rows if x[3] == src])}")
    if rows:
        print(f"\nMedian offset of new problems vs their pattern rating: {st.median(x[4] for x in rows):+.0f}")

    today = c.today()
    since = today - timedelta(days=28)
    recent = [e for e in log["entries"] if stats.entry_date(e) >= since]
    misses_in = sum(1 for e in recent if not stats.is_clean(e) and e.get("kind") in skill.NEW_KINDS)
    clean_out = sum(1 for e in recent if stats.is_clean(e) and e.get("kind") in ("redo", "drill"))
    q = c._queue(log)
    due = [i for i in queue.due_items(q, today) if i.slug not in state.archived]
    print(f"\nRe-solve queue, last 4 weeks: {misses_in} new misses in · {clean_out} clean re-solves out "
          f"({'shrinking' if clean_out >= misses_in else 'growing'})")
    print(f"  queued {len(q)} · due now {len(due)} · archived {len(state.archived)} "
          f"· one-re-solve bug items {sum(1 for i in q if i.chain == 'bugs')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
