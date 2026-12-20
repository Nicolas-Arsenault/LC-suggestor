"""Problem filters (app/problems.py): suggestion eligibility and tag → pattern mapping."""
import pytest

from app import problems as P


@pytest.mark.parametrize("slug, title, tags, keep", [
    ("x", "Grid Game", {}, True),                                  # default KEEP
    ("x", "Nim Game", {}, False),                                  # title marker
    ("x", "Whatever", {"x": ["game-theory", "array"]}, False),     # exotic tag
    ("candy", "Candy", {"candy": ["brainteaser"]}, True),          # KEEP-OVERRIDE wins
])
def test_interview_class_filter(slug, title, tags, keep):
    assert P.is_interview_class(slug, title, tags) is keep


@pytest.mark.parametrize("tag", ["segment-tree", "binary-indexed-tree", "string-matching", "rolling-hash"])
def test_competitive_only_topics_are_dropped(tag):
    assert not P.is_interview_class("x", "Some Problem", {"x": ["array", tag]})
    assert P.is_interview_class("y", "Some Problem", {"y": ["array", "dynamic-programming"]})
    assert P.is_interview_class("x", "Some Problem", {"x": ["array", tag]}, allow=(tag,))


def test_patterns_of_prefers_the_classification():
    classes = {"p7": [("intervals_sweep", "intervals_sweep/merge_insert")]}
    tags = {"p7": ["array", "sorting"]}                             # LeetCode tags miss the pattern
    assert P.patterns_of("p7", tags) == {"arrays_hashing"}
    assert P.patterns_of("p7", tags, classes) == {"intervals_sweep"}
    assert P.patterns_of("zz", tags) is None
    assert P.TAG_TO_PATTERN["shortest-path"] == "shortest_path"
