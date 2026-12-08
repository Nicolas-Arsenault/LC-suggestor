"""taxonomy.py, classify.py and how attempts/batches use the classification. CLI always faked."""

import json
import random
from datetime import date

import pytest

from app import classify as K
from app import taxonomy as T
from app.batch import generate_batch, patterns_of
from app.config import DataPaths
from app.patterns import PATTERNS, RatingsIndex, core_patterns, topic_to_pattern
from app.state import CoachState
from tests.conftest import SAMPLE_RATINGS, make_entry, make_log


def test_taxonomy_covers_every_pattern_and_labels_are_unique():
    assert set(T.TAXONOMY) == set(PATTERNS) - {"other"}
    labels = [l.lower() for l in T.SUBPATTERNS.values()]
    assert len(labels) == len(set(labels))
    assert T.sub_from_topic("  two HEAPS ") == "heap/two_heaps"
    assert topic_to_pattern("Two heaps") == "heap"                  # a subpattern topic maps to its pattern


def test_adhoc_is_core_from_bar_1750():
    assert "adhoc_observation" not in core_patterns([1500, 1650])
    assert "adhoc_observation" in core_patterns([1600, 1750])


def test_valid_pairs_and_explicit_pairs():
    assert T.valid_pairs([{"subpattern": "heap/top_k"}, {"subpattern": "nope/x"}, "junk",
                          {"subpattern": "heap/top_k"}, {"subpattern": "greedy_exchange/reach"},
                          {"subpattern": "tries/prefix"}]) == [("heap", "heap/top_k"),
                                                               ("greedy_exchange", "greedy_exchange/reach")]
    e = make_entry(topics=["Greedy", "Two heaps", "Mock"])
    assert T.explicit_pairs(e) == [("heap", "heap/two_heaps")]


def test_classifier_caches_validates_and_versions(tmp_path):
    path = tmp_path / "c.json"
    k = K.Classifier(path, chunk=2)
    items = [{"slug": f"s{i}", "title": f"S{i}"} for i in range(3)]
    calls = []

    def fn(chunk):
        calls.append([c["slug"] for c in chunk])
        return {c["slug"]: [{"subpattern": "heap/top_k"}] for c in chunk} | {"s2": [{"subpattern": "bad"}]}
    assert k.start(items, fn, background=False)
    assert calls == [["s0", "s1"], ["s2"]]
    assert K.load(path) == {"s0": [("heap", "heap/top_k")], "s1": [("heap", "heap/top_k")]}
    assert k.start(items, fn, background=False)                    # s2 (invalid answer) is retried
    assert calls[-1] == ["s2"]
    data = json.loads(path.read_text())
    data["_version"] = "old"
    path.write_text(json.dumps(data))
    assert K.load(path) == {}                                       # taxonomy changed → re-classify


def test_classifier_stops_after_consecutive_errors(tmp_path):
    k = K.Classifier(tmp_path / "c.json", chunk=1, max_errors=2)
    def boom(_):
        raise RuntimeError("cli down")
    k.start([{"slug": "a", "title": "A"}, {"slug": "b", "title": "B"}, {"slug": "c", "title": "C"}], boom,
            background=False)
    assert k.status.errors == 2 and "cli down" in k.status.stopped_reason


def test_agreement_ignores_catch_all_tags():
    classes = {"a": [("heap", "heap/top_k")], "b": [("tries", "tries/prefix")], "c": [("heap", "heap/top_k")]}
    tags = {"a": {"heap", "arrays_hashing"}, "b": {"graph_bfs_dfs"}, "c": {"arrays_hashing"}}
    assert K.agreement(classes, tags) == {"n": 2, "agree": 0.5}


def test_batch_focus_uses_classification_where_tags_cannot_see():
    ratings = [{"rating": 1650, "title": f"P{i}", "slug": f"p{i}"} for i in range(30)]
    idx = RatingsIndex.from_list(ratings)
    classes = {"p7": [("intervals_sweep", "intervals_sweep/merge_insert")]}
    tags = {"p7": ["array", "sorting"]}                             # LeetCode tags miss the pattern
    assert patterns_of("p7", tags) == {"arrays_hashing"}
    assert patterns_of("p7", tags, classes) == {"intervals_sweep"}
    st = CoachState(band=[1600, 1750], band_since_ts=0, focus="intervals_sweep", focus_since_ts=0)
    b = generate_batch(st, [], idx, [], random.Random(3), tags=tags, classes=classes, focus_rating=1600)
    assert b.served.get("p7") == "focus" and b.focus_tagged >= 1


# ------------------------------------------------------------------ service

@pytest.fixture
def coach(tmp_path):
    from app.service import Coach
    p = DataPaths(tmp_path)
    p.log.write_text(json.dumps(make_log([])))
    p.ratings.write_text(json.dumps(SAMPLE_RATINGS))
    p.coach_log.write_text(json.dumps({"meta": {"band": [1600, 1750]}}))
    return Coach(p), p


def write_classes(p, items):
    p.classifications.write_text(json.dumps({"_version": T.TAXONOMY_VERSION, "items": items}))


def test_attempt_pairs_priority(coach):
    c, p = coach
    e = make_entry(name="2860. Happy Students", topics=["Greedy"])
    assert c.attempt_pairs(e) == [("greedy_exchange", None)]                  # 3. plain topics
    write_classes(p, {"happy-students": [{"subpattern": "adhoc_observation/reduce_sort_count"}]})
    assert c.attempt_pairs(e) == [("adhoc_observation", "adhoc_observation/reduce_sort_count")]  # 2.
    e2 = make_entry(name="2860. Happy Students", topics=["Greedy", "Sort + exchange argument"])
    assert c.attempt_pairs(e2) == [("greedy_exchange", "greedy_exchange/exchange")]  # 1. your pick wins


def test_ratings_follow_the_classification(coach):
    c, p = coach
    c.add_entry({"name": "2860. Happy Students", "topics": ["Greedy"], "solved": True, "rating": 1625})
    before = {x["pattern"]: x["attempts"] for x in c.progress_view()["patterns"]}
    assert before["greedy_exchange"] == 1 and before["adhoc_observation"] == 0
    write_classes(p, {"happy-students": [{"subpattern": "adhoc_observation/reduce_sort_count"}]})
    after = {x["pattern"]: x["attempts"] for x in c.progress_view()["patterns"]}
    assert after["greedy_exchange"] == 0 and after["adhoc_observation"] == 1


def test_classify_targets_order_and_view(coach):
    c, p = coach
    c.add_entry({"name": "Some Unrated Classic", "topics": ["Heap"], "solved": True})
    targets = [t["slug"] for t in c.classify_targets()]
    assert targets[0] == "some-unrated-classic"                    # logged problems first
    assert "grid-game" in targets                                  # band candidates after
    v = c.classification_view("Some Unrated Classic")
    assert v["classified"] == [] and any(g["pattern"] == "heap" and "Two heaps" in g["subpatterns"] for g in v["menu"])
    assert c.progress_view()["classify"]["classified"] == 0


def test_auto_classify_runs_only_with_cli_and_flag(coach):
    c, _ = coach
    assert c.auto_classify_problems() is False                     # no CLI, flag off


def test_api_classification_route(coach):
    from fastapi.testclient import TestClient
    from app.main import create_app
    c, p = coach
    write_classes(p, {"grid-game": [{"subpattern": "prefix_difference_array/prefix_suffix"}]})
    r = TestClient(create_app(coach=c)).get("/api/classification", params={"name": "2017. Grid Game"}).json()
    assert r["classified"][0]["label"] == "Prefix/suffix aggregates"
