"""Time-aware scoring (skill.py) and subpattern coverage (coverage.py) + their effect on passing/batches."""

import random
from datetime import date

import pytest

from app import coverage as V
from app.batch import generate_batch
from app.heat import Heat
from app.patterns import RatingsIndex
from app.skill import on_time, outcome_score, rate_patterns, target_minutes
from app.state import CoachState
from tests.conftest import make_entry

TODAY = date(2026, 12, 20)


# ------------------------------------------------------------------ time

def test_time_targets_and_scores():
    assert target_minutes(1700) == 20 and target_minutes(1850) == 30 and target_minutes(None) == 30
    clean = make_entry(time=25)
    assert not on_time(clean, 1700) and on_time(clean, 1900) and on_time(make_entry(time=None), 1700)
    assert outcome_score(clean, rating=1700) == 0.75                 # clean but over 20 min
    assert outcome_score(clean, rating=1900) == 1.0
    assert outcome_score(clean) == 1.0                               # no rating → no time check
    assert outcome_score(make_entry(time=60, solved=True, wrong=1), rating=1700) == 0.5
    assert outcome_score(make_entry(solved=False, reason="pattern"), rating=1700) == 0.0


def test_slow_clean_solves_rate_lower_than_fast_ones():
    fast = [make_entry(id=f"f{i}", ts=5000 + i, time=15, rating=1700) for i in range(6)]
    slow = [make_entry(id=f"s{i}", ts=5000 + i, time=40, rating=1700) for i in range(6)]
    rf = rate_patterns(fast, 0, [1600, 1750], TODAY)["greedy_exchange"].rating
    rs = rate_patterns(slow, 0, [1600, 1750], TODAY)["greedy_exchange"].rating
    assert rf > rs


# ------------------------------------------------------------------ coverage

CLASSES = {
    "a": [("heap", "heap/top_k")], "b": [("heap", "heap/top_k")], "c": [("heap", "heap/two_heaps")],
    "d": [("heap", "heap/k_way_merge"), ("linked_list", "linked_list/merge_sort")],
    "e": [("heap", "heap/lazy_deletion")],
}
HEAT = Heat({"a": 5.0, "b": 3.0, "c": 3.0, "d": 2.0, "e": 0.0}, {}, {}, 1.0)


def test_key_subpatterns_hold_80_percent_of_heat():
    key, share = V.key_subpatterns(CLASSES, HEAT)
    # heap heat: top_k 8, two_heaps 3, k_way_merge 1 (d splits its 2) → 8/12 = .67 < .8 → add two_heaps
    assert key["heap"] == ["heap/top_k", "heap/two_heaps"]
    assert share["heap/top_k"] == pytest.approx(8 / 12, abs=0.001)
    assert "heap/lazy_deletion" not in share                         # never asked → not key


def pairs_of(e):
    return {"x1": [("heap", "heap/top_k")], "x2": [("heap", "heap/two_heaps")]}.get(e["name"], [])


def test_covered_needs_cold_clean_on_time_and_recent():
    key, share = V.key_subpatterns(CLASSES, HEAT)
    entries = [
        make_entry(id="1", name="x1", date="2026-12-10", time=15),                 # covers top_k
        make_entry(id="2", name="x2", date="2026-12-10", time=35),                 # too slow
        make_entry(id="3", name="x2", date="2026-12-11", kind="redo", time=10),    # re-solve: no
        make_entry(id="4", name="x2", date="2026-10-01", time=10),                 # > 45 days ago
    ]
    cov = V.compute(entries, pairs_of, lambda e: 1700, TODAY, key, share)
    assert set(cov.covered) == {"heap/top_k"} and cov.missing("heap") == ["heap/two_heaps"]
    assert cov.last_seen["heap"] == date(2026, 12, 11)
    assert V.focus_targets(cov, "heap")[:2] == ["heap/two_heaps", "heap/top_k"]


def test_missing_key_subpattern_blocks_passing_and_keeps_priority():
    entries = [make_entry(id=f"x{i}", ts=5000 + i, rating=2000, topics=["Heap"]) for i in range(6)]
    ok = rate_patterns(entries, 0, [1600, 1750], TODAY)["heap"]
    blocked = rate_patterns(entries, 0, [1600, 1750], TODAY, missing={"heap": ["heap/two_heaps"]})["heap"]
    assert ok.passing and not blocked.passing and blocked.missing == ["heap/two_heaps"]
    assert blocked.priority >= 25                                    # coverage gap counts for focus


def test_maintenance_patterns():
    cov = V.Coverage(last_seen={"heap": date(2026, 11, 1), "tries": date(2026, 12, 15), "graph": date(2026, 10, 1)})
    assert V.maintenance_patterns(cov, ["heap", "tries", "graph"], TODAY) == ["graph", "heap"]


def test_batch_aims_focus_at_target_subpattern_and_adds_maintenance():
    ratings = [{"rating": 1650, "title": f"P{i}", "slug": f"p{i}"} for i in range(40)]
    idx = RatingsIndex.from_list(ratings)
    classes = {f"p{i}": [("heap", "heap/top_k")] for i in range(10)}
    classes["p20"] = [("heap", "heap/two_heaps")]
    classes["p30"] = [("tries", "tries/prefix")]
    st = CoachState(band=[1600, 1750], band_since_ts=0, focus="heap", focus_since_ts=0)
    hits = maint = 0
    for seed in range(50):
        b = generate_batch(st, [], idx, [], random.Random(seed), classes=classes, focus_rating=1600,
                           focus_subs=["heap/two_heaps"], maintenance=["tries"])
        hits += b.served.get("p20") == "focus"
        maint += b.served.get("p30") == "tail"
    assert hits == 50 and maint == 50
