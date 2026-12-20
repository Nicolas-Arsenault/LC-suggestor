import pytest

from app import store
from app.patterns import (PATTERNS, TOPIC_TO_PATTERN, RatingsIndex, normalize_slug,
                          patterns_for_entry, slugify, topic_to_pattern)
from conftest import SAMPLE_RATINGS, make_entry

IDX = RatingsIndex.from_list(SAMPLE_RATINGS)


@pytest.mark.parametrize("name, url, expected", [
    ("2860. Happy Students", "", ("happy-students", True)),
    ("https://leetcode.com/problems/grid-game/submissions/123/", "", ("grid-game", True)),
    ("whatever", "https://leetcode.com/problems/happy-students/", ("happy-students", True)),
    ("Code Testcase Testcase Test Result Leet 1358. Number of Substrings Containing All Three Characters",
     "", ("number-of-substrings-containing-all-three-characters", True)),
    # wrong number prefix, title still resolves
    ("79. Distribute Coins in Binary Tree", "", ("distribute-coins-in-binary-tree", True)),
    ("grid game", "", ("grid-game", True)),           # bare title, case-insensitive
    ("merge intervals", "", ("merge-intervals", False)),  # unrated classic → synthesized
])
def test_normalize_slug(name, url, expected):
    assert normalize_slug(name, url, IDX) == expected


def test_normalize_slug_without_index_still_stable():
    assert normalize_slug("2017. Grid Game") == ("grid-game", False)


def test_slugify():
    assert slugify("  Two Sum II!  ") == "two-sum-ii"


def test_rating_lookup_rounds_and_handles_unknown():
    assert IDX.rating("happy-students") == 1625
    assert IDX.rating("nope") is None


def test_topic_mapping_case_insensitive_and_unknown_is_other():
    assert topic_to_pattern("  GREEDY ") == "greedy_exchange"
    assert topic_to_pattern("Quantum") == "other"


def test_every_mapped_pattern_is_a_known_pattern():
    assert set(TOPIC_TO_PATTERN.values()) <= set(PATTERNS)


def test_patterns_for_entry_dedupes_and_defaults_to_other():
    assert patterns_for_entry(make_entry(topics=["Sweep", "Intervals", "Greedy"])) == [
        "intervals_sweep", "greedy_exchange"]
    assert patterns_for_entry(make_entry(topics=[])) == ["other"]


# --- real-data sanity (skipped on a public clone) ---

def test_all_real_topics_are_explicitly_mapped(real_data_dir):
    log = store.load_log(real_data_dir.log)
    topics = {t.strip().lower() for e in log["entries"] for t in e["topics"]}
    assert topics <= set(TOPIC_TO_PATTERN), topics - set(TOPIC_TO_PATTERN)


def test_real_names_mostly_resolve_to_rated_slugs(real_data_dir):
    log = store.load_log(real_data_dir.log)
    idx = RatingsIndex.load(real_data_dir.ratings)
    results = [normalize_slug(e["name"], e["url"], idx) for e in log["entries"]]
    matched = sum(ok for _, ok in results)
    # Unrated classics (e.g. "merge intervals") legitimately don't match.
    assert matched / len(results) >= 0.85


def test_shortest_path_topics_and_tag():
    from app.patterns import topic_to_pattern
    from app.problems import TAG_TO_PATTERN
    for t in ("Dijkstra", "Shortest path", "0-1 BFS", "Floyd Warshall"):
        assert topic_to_pattern(t) == "shortest_path"
    assert TAG_TO_PATTERN["shortest-path"] == "shortest_path"
