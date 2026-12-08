"""Problem identity (name → slug), the ratings index, and topic → pattern mapping.

Why this exists
- `lc-log.json` `name` is free text: "1829. Title", a full URL, a bare title, or pasted noise
  ("Code Testcase ... Leet 1358. Title"). No-repeats, the re-solve queue and de-duping need
  one stable key per problem: the LeetCode slug.
- `topics` are free-text tags ("Greedy", "2D DP"), while coaching decisions are made per
  *pattern* (the ~15 core patterns in `recognition_library.md`, keyed like `pattern_status`
  in `lc-coach-log.json`). TOPIC_TO_PATTERN is the explicit, editable bridge.

Known limitation: the seed log tags tree problems as "Graph BFS/DFS", so they map to
`graph_bfs_dfs`, not `tree_dfs`. New logs can use the "Tree" topic to separate them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .store import load_json
from .taxonomy import pattern_of, sub_from_topic

# Canonical pattern keys (match lc-coach-log.json pattern_status where one exists) → label.
PATTERNS: dict[str, str] = {
    "arrays_hashing": "Arrays & hashing",
    "two_pointers": "Two pointers",
    "sliding_window": "Sliding window",
    "prefix_difference_array": "Prefix sum / difference array",
    "binary_search_on_answer": "Binary search (+ on answer)",
    "stack_monotonic": "Stack / monotonic stack",
    "heap": "Heap",
    "intervals_sweep": "Intervals / sweep",
    "linked_list": "Linked list",
    "tree_dfs": "Trees",
    "tries": "Tries",
    "graph_bfs_dfs": "Graphs BFS/DFS",
    "shortest_path": "Shortest paths",
    "union_find": "Union-find",
    "topo_sort": "Topological sort",
    "backtracking": "Backtracking",
    "dp_general": "DP (general)",
    "dp_knapsack": "DP: knapsack",
    "dp_subsequence_LIS": "DP: subsequence / LIS",
    "dp_interval": "DP: interval",
    "dp_bitmask": "DP: bitmask",
    "greedy_exchange": "Greedy / exchange",
    "bit_manipulation": "Bit manipulation",
    "design_lld": "Design",
    "adhoc_observation": "Ad-hoc / observation",
    "other": "Other",
}

# Approximate big-tech asked-topic frequency (%) per pattern, from interview_class_filter.md.
# Used for the focus priority (skill.interview_weight), tie-breaks and tail weighting.
# Intervals/sweep isn't listed in the filter doc; 6 puts it with sliding window/heap.
# Patterns the filter doesn't list get small values.
PATTERN_FREQUENCY: dict[str, float] = {
    "arrays_hashing": 53, "dp_general": 15, "intervals_sweep": 6, "graph_bfs_dfs": 12,
    "binary_search_on_answer": 9, "greedy_exchange": 9, "tree_dfs": 9, "two_pointers": 9,
    "stack_monotonic": 7, "heap": 6, "sliding_window": 6, "prefix_difference_array": 5,
    "bit_manipulation": 5, "design_lld": 4, "union_find": 3, "backtracking": 3,
    "linked_list": 3, "topo_sort": 2, "tries": 2, "dp_knapsack": 2, "dp_subsequence_LIS": 2,
    "dp_interval": 1, "dp_bitmask": 1, "shortest_path": 3, "other": 0,
    # no LeetCode tag measures it; Google/Meta lean on greedy/ad-hoc (user, 2026-12-08), so ≈ greedy
    "adhoc_observation": 8,
}

# Lower-cased free-text topic → pattern key. Covers all 22 topics in the seed log plus
# common aliases. Anything not listed maps to "other" (see topic_to_pattern).
TOPIC_TO_PATTERN: dict[str, str] = {
    # seed-log topics
    "greedy": "greedy_exchange",
    "graph bfs/dfs": "graph_bfs_dfs",
    "2d dp": "dp_general",
    "1d dp": "dp_general",
    "union-find": "union_find",
    "arrays & hashing": "arrays_hashing",
    "binary search": "binary_search_on_answer",
    "binary search on answer": "binary_search_on_answer",
    "sorting": "arrays_hashing",
    "prefix sum": "prefix_difference_array",
    "difference array": "prefix_difference_array",
    "linked list": "linked_list",
    "backtracking": "backtracking",
    "stack": "stack_monotonic",
    "sliding window": "sliding_window",
    "sweep": "intervals_sweep",
    "intervals": "intervals_sweep",
    "bit manipulation": "bit_manipulation",
    "floyd warshall": "shortest_path",
    "topological sort": "topo_sort",
    "simulation": "other",
    "math / combinatorics": "other",
    # aliases for future logs
    "hash table": "arrays_hashing",
    "array": "arrays_hashing",
    "string": "arrays_hashing",
    "two pointers": "two_pointers",
    "monotonic stack": "stack_monotonic",
    "heap": "heap",
    "priority queue": "heap",
    "tree": "tree_dfs",
    "binary tree": "tree_dfs",
    "bst": "tree_dfs",
    "trie": "tries",
    "graph": "graph_bfs_dfs",
    "bfs": "graph_bfs_dfs",
    "dfs": "graph_bfs_dfs",
    "dijkstra": "shortest_path",
    "shortest path": "shortest_path",
    "shortest paths": "shortest_path",
    "0-1 bfs": "shortest_path",
    "bellman-ford": "shortest_path",
    "union find": "union_find",
    "topo sort": "topo_sort",
    "dp": "dp_general",
    "dynamic programming": "dp_general",
    "knapsack": "dp_knapsack",
    "lis": "dp_subsequence_LIS",
    "interval dp": "dp_interval",
    "bitmask dp": "dp_bitmask",
    "design": "design_lld",
    "bit manip": "bit_manipulation",
    "ad-hoc": "adhoc_observation",
    "adhoc": "adhoc_observation",
    "observation": "adhoc_observation",
    "constructive": "adhoc_observation",
}


# The ~15 core interview patterns (recognition_library.md acquisition checklist) as pattern keys.
# "Graduate all of these" is readiness criterion 2. DP is represented by its general key.
CORE_PATTERNS = [
    "arrays_hashing", "two_pointers", "sliding_window", "prefix_difference_array",
    "binary_search_on_answer", "stack_monotonic", "heap", "intervals_sweep", "linked_list",
    "tree_dfs", "tries", "graph_bfs_dfs", "union_find", "topo_sort", "backtracking",
    "dp_general", "greedy_exchange", "bit_manipulation", "design_lld",
]

# Interview patterns that only become "core" once the band reaches past 1800 (user goal
# 2026-12-08: big-tech hard end, 1800–2000, interview-type only). Asked at the hard end of
# big-tech loops; competitive-only topics (segment trees, string algorithms, …) are instead
# DROPPED by the interview filter (batch.DROP_TAGS).
ADVANCED_PATTERNS = ["dp_knapsack", "dp_subsequence_LIS", "dp_interval", "dp_bitmask", "shortest_path"]
ADVANCED_FROM_BAR = 1850  # band top ≥ this (band contains 1800+ problems) → advanced patterns are core
# Ad-hoc / observation problems (no named technique) are what Google/Meta increasingly ask; they
# become core once the bar reaches 1750, where they start to appear in numbers (user plan 2026-12-08).
ADHOC_FROM_BAR = 1750


def core_patterns(band: list[int]) -> list[str]:
    """Core pattern keys for a band: the 19 base patterns, + adhoc_observation from bar 1750,
    + ADVANCED_PATTERNS from bar 1850."""
    out = list(CORE_PATTERNS)
    if band[1] >= ADHOC_FROM_BAR:
        out.append("adhoc_observation")
    if band[1] >= ADVANCED_FROM_BAR:
        out += ADVANCED_PATTERNS
    return out

# Meta topics mark HOW an attempt was done, not WHAT pattern it drilled — skipped by pattern stats.
# "Mock" = a timed talk-aloud mock interview (readiness criterion 5).
META_TOPICS = {"mock"}


def is_mock(entry: dict) -> bool:
    return any(t.strip().lower() in META_TOPICS for t in entry.get("topics") or [])


def topic_to_pattern(topic: str) -> str:
    """Map one free-text topic to a pattern key (case/whitespace-insensitive). A subpattern label
    ("Two heaps", taxonomy.py) maps to its parent pattern. Unknown → 'other'."""
    sid = sub_from_topic(topic)
    if sid:
        return pattern_of(sid)
    return TOPIC_TO_PATTERN.get(topic.strip().lower(), "other")


def patterns_for_entry(entry: dict) -> list[str]:
    """Distinct pattern keys for an entry's topics, in topic order. Empty topics → ['other']."""
    out: list[str] = []
    for topic in entry.get("topics") or []:
        if topic.strip().lower() in META_TOPICS:
            continue
        key = topic_to_pattern(topic)
        if key not in out:
            out.append(key)
    return out or ["other"]


def slugify(text: str) -> str:
    """'Two Sum II!' → 'two-sum-ii' (lowercase, non-alphanumerics collapse to single dashes)."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


@dataclass
class RatingsIndex:
    """Lookup over zerotrac_ratings.json (list of {rating, title, slug})."""

    by_slug: dict[str, dict] = field(default_factory=dict)
    by_title: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def from_list(cls, items: list[dict]) -> "RatingsIndex":
        idx = cls()
        for item in items:
            idx.by_slug[item["slug"]] = item
            idx.by_title[item["title"].strip().lower()] = item
        return idx

    @classmethod
    def load(cls, path: Path) -> "RatingsIndex":
        return cls.from_list(load_json(path))

    def rating(self, slug: str) -> int | None:
        item = self.by_slug.get(slug)
        return round(item["rating"]) if item else None


_URL_SLUG = re.compile(r"leetcode\.com/problems/([a-z0-9-]+)", re.IGNORECASE)
# "<number>. <title>" anywhere in the string (handles pasted prefixes like "...Leet 1358. Title").
_NUMBERED_TITLE = re.compile(r"(?:^|\s)\d+\.\s+(.+)$")


def normalize_slug(name: str, url: str = "", index: RatingsIndex | None = None) -> tuple[str, bool]:
    """Resolve a log entry's name/url to a LeetCode slug.

    Order: (1) a leetcode.com/problems/<slug> URL in `url` or `name`; (2) the title after a
    "<n>. " prefix, else the whole name, looked up case-insensitively in the ratings index;
    (3) slugify that title.

    Returns (slug, matched) where matched=True means the slug was confirmed by the URL or the
    ratings index; False means it was synthesized (still stable, may not be a real slug —
    e.g. classics like "merge intervals" that zerotrac doesn't rate).
    """
    for source in (url or "", name or ""):
        m = _URL_SLUG.search(source)
        if m:
            return m.group(1).lower(), True
    raw = (name or "").strip()
    m = _NUMBERED_TITLE.search(raw)
    title = (m.group(1) if m else raw).strip()
    if index is not None:
        hit = index.by_title.get(title.lower())
        if hit:
            return hit["slug"], True
        if slugify(title) in index.by_slug:
            return slugify(title), True
    return slugify(title), False
