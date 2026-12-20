"""Problem metadata helpers shared by classification and suggestions (moved from batch.py on 2026-12-19,
when the daily batch engine was removed).

- TAG_TO_PATTERN: LeetCode topic-tag slug → our pattern key (classify.py's agreement check; patterns_of).
- DROP_TAGS / DROP_TITLE / KEEP_OVERRIDE + is_interview_class: which problems may be SUGGESTED (explore).
  Contest-only techniques (segment tree, Fenwick tree, string hashing, …) and exotic topics are dropped
  (user decisions 2026-12-08 and 2026-12-19: "keep filtered for now").
Pure; no I/O.
"""

from __future__ import annotations

import re

Tags = dict[str, list[str]]
Classes = dict[str, list[tuple[str, str | None]]]  # slug → [(pattern, subpattern)] (classify.py)

# LeetCode topic-tag slug → our pattern key (for cached GraphQL tags).
TAG_TO_PATTERN = {
    "array": "arrays_hashing", "hash-table": "arrays_hashing", "string": "arrays_hashing",
    "sorting": "arrays_hashing", "counting": "arrays_hashing", "matrix": "arrays_hashing",
    "simulation": "arrays_hashing",
    "two-pointers": "two_pointers", "sliding-window": "sliding_window",
    "prefix-sum": "prefix_difference_array", "binary-search": "binary_search_on_answer",
    "stack": "stack_monotonic", "monotonic-stack": "stack_monotonic", "monotonic-queue": "stack_monotonic",
    "heap-priority-queue": "heap", "line-sweep": "intervals_sweep", "linked-list": "linked_list",
    "tree": "tree_dfs", "binary-tree": "tree_dfs", "binary-search-tree": "tree_dfs", "trie": "tries",
    "graph": "graph_bfs_dfs", "depth-first-search": "graph_bfs_dfs", "breadth-first-search": "graph_bfs_dfs",
    "shortest-path": "shortest_path", "union-find": "union_find", "topological-sort": "topo_sort",
    "backtracking": "backtracking", "dynamic-programming": "dp_general", "memoization": "dp_general",
    "bitmask": "dp_bitmask", "greedy": "greedy_exchange", "bit-manipulation": "bit_manipulation",
    "design": "design_lld",
}
# interview_class_filter.md DROP: exotic topics (~1% each) and non-algorithm categories,
# plus competitive-programming-only techniques that dominate the 1800+ pool but are rarely
# asked at big tech (user decision 2026-12-08: segment/Fenwick trees and string algorithms out).
DROP_TAGS = frozenset({
    "game-theory", "brainteaser", "probability-and-statistics", "number-theory", "combinatorics",
    "geometry", "reservoir-sampling", "rejection-sampling", "database", "shell", "concurrency",
    "segment-tree", "binary-indexed-tree", "string-matching", "rolling-hash", "hash-function",
    "suffix-array", "strongly-connected-component", "biconnected-component", "eulerian-circuit",
    "interactive", "randomized",
})
# Title fallback for untagged problems: only unambiguous markers (titles like "Grid Game" are KEEP).
DROP_TITLE = re.compile(r"\b(nim|probability)\b", re.IGNORECASE)
# KEEP-OVERRIDE classics (beat every DROP rule).
KEEP_OVERRIDE = frozenset({
    "gas-station", "candy", "trapping-rain-water", "jump-game", "majority-element", "single-number",
    "first-missing-positive", "find-the-duplicate-number", "product-of-array-except-self",
})


def patterns_of(slug: str, tags: Tags, classes: Classes | None = None) -> set[str] | None:
    """Pattern keys for a problem: its CLI classification when there is one (it sees intervals,
    ad-hoc and the real technique), else its LeetCode tags; None when neither knows it."""
    if classes and slug in classes:
        return {p for p, _ in classes[slug]}
    if slug not in tags:
        return None
    return {TAG_TO_PATTERN[t] for t in tags[slug] if t in TAG_TO_PATTERN}


def is_interview_class(slug: str, title: str, tags: Tags, allow: tuple[str, ...] = ()) -> bool:
    """interview_class_filter.md: default KEEP; DROP exotic tags; KEEP-OVERRIDE classics win.
    `allow` = DROP tags to accept anyway (contest slots).

    Limitation: "contest-specific one-off" problems can't be detected offline.
    """
    if slug in KEEP_OVERRIDE:
        return True
    if slug in tags and (DROP_TAGS - set(allow)) & set(tags[slug]):
        return False
    return not DROP_TITLE.search(title)
