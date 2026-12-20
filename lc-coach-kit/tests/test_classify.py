"""taxonomy.py, classify.py and how attempts use the classification. CLI always faked."""

import json

import pytest

from app import classify as K
from app import taxonomy as T
from app.config import DataPaths
from app.patterns import PATTERNS, core_patterns, topic_to_pattern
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
    e = make_entry(topics=["Greedy", "Two heaps"])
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




# ------------------------------------------------------------------ service

@pytest.fixture
def coach(tmp_path):
    from app.service import Coach
    p = DataPaths(tmp_path)
    p.log.write_text(json.dumps(make_log([])))
    p.ratings.write_text(json.dumps(SAMPLE_RATINGS))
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


def test_classify_targets_order_and_view(coach):
    c, p = coach
    c.add_entry({"name": "Some Unrated Classic", "topics": ["Heap"], "solved": True})
    targets = [t["slug"] for t in c.classify_targets()]
    assert targets[0] == "some-unrated-classic"                    # logged problems first
    assert "happy-students" in targets and "grid-game" not in targets   # rated within level (1500) ± 200 after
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
