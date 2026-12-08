"""expected.py: heat-weighted expected clean rate and the focus gain built on it."""

import json

import pytest

from app import expected as X
from app.config import DataPaths
from app.skill import PatternSkill, choose_focus, expected
from app.taxonomy import TAXONOMY_VERSION
from tests.conftest import make_log

P = [X.Problem("a", 3.0, 1700, "heap", "heap/top_k"), X.Problem("b", 1.0, 1700, "tries", None),
     X.Problem("c", 1.0, 1700, "graph_bfs_dfs", "graph_bfs_dfs/grid_fill")]


def test_readiness_is_heat_weighted_and_discounts_uncovered():
    r = {"heap": 1700, "tries": 1700, "graph_bfs_dfs": 1700}
    assert X.readiness(P, r, set()) == pytest.approx((3 * .5 * .7 + 1 * .5 + 1 * .5 * .7) / 5)
    assert X.readiness(P, r, {"heap/top_k", "graph_bfs_dfs/grid_fill"}) == pytest.approx(0.5)
    assert X.readiness([], r, set()) is None


def test_gain_prefers_hot_patterns_and_counts_coverage():
    r = {"heap": 1700, "tries": 1700, "graph_bfs_dfs": 1700}
    g = X.gains(P, r, set(), {"heap": ["heap/top_k"]})
    assert g["heap"] > g["tries"] > 0                     # 3× the asks
    up = expected(1800, 1700) - .5
    assert g["tries"] == pytest.approx(up / 5)
    assert g["heap"] == pytest.approx(3 * (expected(1800, 1700) - .5 * .7) / 5)   # +rating and covered


def sk(p, rating=1600, passing=False):
    return PatternSkill(p, rating, 6, 6.0, 0.5, passing, max(0, 1750 - rating), max(0, 1750 - rating) * 1.5)


def test_choose_focus_uses_gains_when_given():
    skills = {"heap": sk("heap", 1700), "tries": sk("tries", 1400)}
    core = ["heap", "tries"]
    assert choose_focus(skills, None, core).chosen == "tries"                         # biggest gap
    c = choose_focus(skills, None, core, gains={"heap": 0.03, "tries": 0.001})
    assert c.chosen == "heap" and "expected clean rate" in c.why
    assert choose_focus(skills, None, core, gains={"heap": 0, "tries": 0}).chosen == "tries"  # no data → gap


def test_service_reports_expected_readiness(tmp_path):
    from app.service import Coach
    p = DataPaths(tmp_path)
    p.log.write_text(json.dumps(make_log([])))
    p.ratings.write_text(json.dumps([{"rating": 1700, "title": "Heap One", "slug": "h1"},
                                     {"rating": 2500, "title": "Too Hard", "slug": "h2"}]))
    p.coach_log.write_text(json.dumps({"meta": {"band": [1600, 1750]}}))
    p.company_freq.write_text(json.dumps({"fetched": "2026-12-08", "problems": {
        s: {"difficulty": "MEDIUM", "topics": ["heap-priority-queue"], "freq": {"Google": {"30d": 100}}}
        for s in ("h1", "h2")}}))
    p.classifications.write_text(json.dumps({"_version": TAXONOMY_VERSION,
                                             "items": {"h1": [{"subpattern": "heap/two_heaps"}]}}))
    c = Coach(p)
    e = c.today_view()["expected"]
    assert e["problems"] == 1 and e["range"] == [1600, 2000]          # h2 is outside the goal range
    assert e["value"] == round(100 * expected(1600, 1700) * 0.7)      # prior 1600, two heaps uncovered
    log = c._log()
    ev = c._evaluate(log, c._state(log).__class__(band=[1600, 1750], band_since_ts=0, focus="", focus_since_ts=0))
    assert ev.choice.chosen == "heap" and "expected clean rate" in ev.choice.why   # only heap is asked here
