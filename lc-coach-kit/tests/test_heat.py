"""heat.py: dataset parsing, heat weighting, pattern frequency, refresh policy, batch boost.
Network is never touched: downloads use a fake fetch."""

import json
import random
from datetime import date

import pytest

from app import heat as H
from app.batch import TAG_TO_PATTERN, generate_batch
from app.config import DataPaths, HeatConfig
from app.patterns import PATTERN_FREQUENCY, RatingsIndex
from app.state import CoachState

HEADER = "Difficulty,Title,Frequency,Acceptance Rate,Link,Topics\n"
CFG = HeatConfig(companies=("Google", "Meta"), window_files=(("30d", "a.csv"), ("older", "b.csv")),
                 window_weights=(("30d", 1.0), ("older", 0.1)), min_problems=2)


def csv_of(*rows):
    return (HEADER + "".join(f'{d},T,{f},0.5,https://leetcode.com/problems/{s},"{t}"\n'
                             for d, s, f, t in rows)).encode()


FILES = {
    "Google/a.csv": csv_of(("MEDIUM", "hot-greedy", 100, "Array, Greedy"), ("EASY", "two-sum", 100, "Array, Hash Table")),
    "Google/b.csv": csv_of(("HARD", "old-dp", 50, "Dynamic Programming")),
    "Meta/a.csv": csv_of(("MEDIUM", "hot-greedy", 50, "Array, Greedy")),
    # Meta/b.csv missing → 404
}


def fake_fetch(url):
    key = "/".join(url.split("/")[-2:]).replace("%20", " ")
    if key not in FILES:
        raise H.NotFound(url)
    return FILES[key]


def test_parse_csv_slug_topics_and_bad_rows():
    rows = H.parse_csv(HEADER + 'MEDIUM,X,42.5,0.1,https://leetcode.com/problems/lru-cache,"Hash Table, Heap (Priority Queue)"\n'
                       'MEDIUM,Y,notanumber,0.1,https://leetcode.com/problems/y,Array\n'
                       'MEDIUM,Z,10,0.1,https://example.com/z,Array\n')
    assert rows == [{"slug": "lru-cache", "difficulty": "MEDIUM", "freq": 42.5,
                     "topics": ["hash-table", "heap-priority-queue"]}]


def test_download_merges_companies_and_records_missing():
    data = H.download(fake_fetch, date(2026, 12, 8), CFG, log=lambda *_: None)
    assert data["files"] == 3 and data["missing"] == ["Meta/b.csv"]
    assert data["problems"]["hot-greedy"]["freq"] == {"Google": {"30d": 100}, "Meta": {"30d": 50}}
    assert data["fetched"] == "2026-12-08"


def test_download_too_small_or_network_error_raises():
    with pytest.raises(H.HeatError, match="looks wrong"):
        H.download(fake_fetch, cfg=HeatConfig(companies=("Meta",), window_files=CFG.window_files,
                                             min_problems=5), log=lambda *_: None)
    def boom(_):
        raise OSError("offline")
    with pytest.raises(H.HeatError, match="offline"):
        H.download(boom, cfg=CFG, log=lambda *_: None)


def test_heat_is_recency_weighted_and_boost_is_bounded():
    h = H.compute(H.download(fake_fetch, cfg=CFG, log=lambda *_: None), CFG)
    assert h.heat["hot-greedy"] == pytest.approx(1.0 + 0.5)       # Google 30d 100% + Meta 30d 50%
    assert h.heat["old-dp"] == pytest.approx(0.1 * 0.5)           # older window weighs 0.1
    assert h.boost("never-asked", CFG) == 1.0
    assert 1.0 < h.boost("old-dp", CFG) < h.boost("hot-greedy", CFG) <= 1.0 + CFG.batch_boost


def test_pattern_frequency_ignores_easy_and_falls_back_to_static():
    h = H.compute(H.download(fake_fetch, cfg=CFG, log=lambda *_: None), CFG)
    f = H.pattern_frequency(h, TAG_TO_PATTERN, CFG)
    total = 1.5 + 0.05                                           # two-sum (EASY) is left out
    assert f["greedy_exchange"] == pytest.approx(100 * 1.5 / total, abs=0.01)
    assert f["dp_general"] == pytest.approx(100 * 0.05 / total, abs=0.01)
    eff = H.effective_frequency(h, TAG_TO_PATTERN)
    assert eff["intervals_sweep"] == PATTERN_FREQUENCY["intervals_sweep"]  # no tag → static
    assert H.pattern_frequency(H.EMPTY, TAG_TO_PATTERN) is None
    assert H.effective_frequency(H.EMPTY, TAG_TO_PATTERN) == PATTERN_FREQUENCY


def test_ensure_heat_refresh_policy(tmp_path):
    p = DataPaths(tmp_path)
    say = lambda *_: None  # noqa: E731
    assert H.ensure_heat(p, lambda _: (_ for _ in ()).throw(OSError("x")), date(2026, 12, 8), CFG, say) == "unavailable"
    assert not p.company_freq.exists()
    assert H.ensure_heat(p, fake_fetch, date(2026, 12, 8), CFG, say) == "downloaded"
    assert H.ensure_heat(p, lambda _: pytest.fail("no download"), date(2026, 12, 20), CFG, say) == "fresh"
    before = p.company_freq.read_text()
    def boom(_):
        raise OSError("offline")
    assert H.ensure_heat(p, boom, date(2027, 2, 1), CFG, say) == "kept-stale"   # stale, refresh fails
    assert p.company_freq.read_text() == before
    assert H.ensure_heat(p, fake_fetch, date(2026, 12, 9), CFG, say, force=True) == "downloaded"


def test_load_missing_or_broken_file_is_empty(tmp_path):
    assert not H.load(tmp_path / "nope.json").available
    (tmp_path / "bad.json").write_text("{not json")
    assert not H.load(tmp_path / "bad.json").available


def test_batch_prefers_hot_problems_and_uses_dataset_topics():
    ratings = [{"rating": 1650, "title": f"P{i}", "slug": f"p{i}"} for i in range(40)]
    idx = RatingsIndex.from_list(ratings)
    data = {"fetched": "2026-12-08", "problems": {
        "p0": {"difficulty": "MEDIUM", "topics": ["greedy"], "freq": {"Google": {"30d": 100}}},
        "p1": {"difficulty": "MEDIUM", "topics": ["greedy"], "freq": {"Google": {"older": 1}}},
    }}
    h = H.compute(data)
    st = CoachState(band=[1600, 1750], band_since_ts=0, focus="greedy_exchange", focus_since_ts=0)
    hits = 0
    for seed in range(200):
        b = generate_batch(st, [], idx, [], random.Random(seed), heat=h, focus_rating=1600)
        assert b.focus_tagged >= 1                     # dataset topics tag p0/p1 as greedy
        hits += "p0" in b.served and b.served["p0"] == "focus"
    assert hits > 150                                  # hot p0 wins most of the 2-way focus draws


def test_heat_frequency_changes_focus_weighting(tmp_path):
    """Service wiring: with the dataset present, the focus priority uses its frequency table."""
    from app.service import Coach
    from tests.conftest import SAMPLE_RATINGS, make_log
    p = DataPaths(tmp_path)
    p.log.write_text(json.dumps(make_log([])))
    p.ratings.write_text(json.dumps(SAMPLE_RATINGS))
    p.coach_log.write_text(json.dumps({"meta": {"band": [1600, 1750]}}))
    c = Coach(p)
    assert c.progress_view()["heat"]["available"] is False
    p.company_freq.write_text(json.dumps({"fetched": "2026-12-08", "problems": {
        f"t{i}": {"difficulty": "MEDIUM", "topics": ["trie"], "freq": {"Google": {"30d": 100}}}
        for i in range(3)}}))
    view = c.progress_view()
    assert view["heat"] == {"available": True, "fetched": "2026-12-08", "problems": 3}
    tries = next(x for x in view["patterns"] if x["pattern"] == "tries")
    assert tries["priority"] == pytest.approx(150 * 2.0)   # tries = 100% of asks → max weight
