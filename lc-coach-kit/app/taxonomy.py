"""Subpattern taxonomy: the variants of each pattern that big-tech interviews ask.

Why (user decision 2026-12-08): a pattern rating alone lets "Heap" pass without ever doing two
heaps or k-way merge. Each pattern is split into subpatterns and each problem is classified into
(pattern, subpattern) by the Claude CLI (classify.py). Since 2026-12-19 the table seeds the coverage
checklist (checklist.py), the contest tag picker and the explore suggestion.

Subpattern ids are "<pattern>/<name>". The label doubles as a log topic: typing or picking
"Two heaps" in the Log form records that subpattern (and its pattern) without a schema change.
Changing this table changes TAXONOMY_VERSION, which makes classify.py re-classify everything.
"""

from __future__ import annotations

import hashlib
import json

# pattern → [(subpattern name, label)]
TAXONOMY: dict[str, list[tuple[str, str]]] = {
    "arrays_hashing": [("frequency_map", "Frequency map"), ("complement_lookup", "Complement lookup"),
                       ("index_marking", "In-place index marking / cyclic sort"),
                       ("matrix", "Matrix traversal / rotation"), ("string_build", "String parsing / building"),
                       ("custom_sort", "Custom sort")],
    "two_pointers": [("opposite_ends", "Opposite-ends pointers"), ("read_write", "Fast/slow read-write in place"),
                     ("merge_sorted", "Merge two sorted"), ("k_sum", "Sort + k-sum")],
    "sliding_window": [("variable", "Variable window"), ("fixed", "Fixed window"),
                       ("exactly_k", "Exactly-k via at-most-k"), ("freq_window", "Window + frequency map")],
    "prefix_difference_array": [("prefix_hash", "Prefix sum + hash map"), ("prefix_2d", "2D prefix sum"),
                                ("difference_array", "Difference array"), ("prefix_suffix", "Prefix/suffix aggregates")],
    "binary_search_on_answer": [("boundaries", "Binary search boundaries"), ("rotated_peak", "Rotated / peak search"),
                                ("on_answer", "Binary search on answer"), ("kth_counting", "K-th via counting")],
    "stack_monotonic": [("parsing", "Stack parsing / parentheses"), ("next_greater", "Next greater/smaller"),
                        ("contribution", "Monotonic stack contribution"), ("deque_window", "Monotonic deque"),
                        ("stack_sim", "Stack simulation")],
    "heap": [("top_k", "Top-k / k-th"), ("two_heaps", "Two heaps"), ("k_way_merge", "K-way merge"),
             ("scheduling", "Heap scheduling"), ("lazy_deletion", "Heap lazy deletion")],
    "intervals_sweep": [("merge_insert", "Merge / insert intervals"), ("overlap_count", "Overlap count / rooms"),
                        ("scheduling", "Interval scheduling"), ("sweep_heap", "Sweep line + heap"),
                        ("booking", "Booking / calendar")],
    "linked_list": [("reversal", "List reversal"), ("fast_slow", "Fast/slow pointers"),
                    ("merge_sort", "Merge / sort lists"), ("surgery", "Pointer surgery / copy")],
    "tree_dfs": [("dfs_return", "Tree DFS returning values"), ("bfs_levels", "Tree BFS / levels"),
                 ("bst", "BST properties"), ("construct", "Construct / serialize tree"),
                 ("lca_paths", "LCA / tree paths"), ("tree_dp", "Tree DP")],
    "tries": [("prefix", "Trie prefix lookup"), ("trie_backtrack", "Trie + backtracking"),
              ("bitwise", "Bitwise trie")],
    "graph_bfs_dfs": [("grid_fill", "Grid flood fill"), ("multi_source", "Multi-source BFS"),
                      ("state_bfs", "BFS on state space"), ("cycle_color", "Cycle / bipartite / coloring"),
                      ("components", "Graph components")],
    "shortest_path": [("dijkstra", "Dijkstra"), ("zero_one_bfs", "0-1 BFS"), ("bellman_k", "Bellman-Ford / k stops"),
                      ("floyd", "Floyd-Warshall"), ("state_dijkstra", "Dijkstra on state")],
    "union_find": [("connectivity", "Union-find connectivity"), ("offline_kruskal", "Offline edges / Kruskal"),
                   ("grouping", "Union-find grouping")],
    "topo_sort": [("kahn", "Kahn ordering"), ("dag_dp", "DP on DAG order"),
                  ("constraints_graph", "Graph from constraints")],
    "backtracking": [("subsets", "Subsets / combinations"), ("permutations", "Permutations"),
                     ("placement", "Constraint placement"), ("grid_path", "Grid path search"),
                     ("partition", "Backtracking partition")],
    "dp_general": [("linear_1d", "1D DP"), ("grid", "Grid DP"), ("string", "String DP"),
                   ("state_machine", "State-machine DP"), ("counting", "Counting DP")],
    "dp_knapsack": [("zero_one", "0-1 knapsack"), ("unbounded", "Unbounded knapsack")],
    "dp_subsequence_LIS": [("lis", "LIS n log n"), ("lis_2d", "2D LIS / chains")],
    "dp_interval": [("interval_split", "Interval split DP")],
    "dp_bitmask": [("assignment", "Bitmask assignment DP")],
    "greedy_exchange": [("exchange", "Sort + exchange argument"), ("two_pass", "Two-pass greedy"),
                        ("reach", "Reach / jump greedy"), ("regret_heap", "Regret greedy with heap"),
                        ("digit_string", "Digit / string greedy")],
    "bit_manipulation": [("xor", "XOR tricks"), ("masks", "Bit counting / masks"),
                         ("subset_enum", "Subset enumeration")],
    "design_lld": [("cache", "LRU / LFU cache"), ("composite_ds", "Hash map + heap/list design"),
                   ("iterator_stream", "Iterator / stream design"), ("time_snapshot", "Time-based / snapshot design")],
    "adhoc_observation": [("invariant_parity", "Invariant / parity"), ("contribution", "Contribution counting"),
                          ("constructive", "Constructive"), ("reduce_sort_count", "Reduce to sort/count"),
                          ("sim_shortcut", "Simulation shortcut / cycle"), ("math_lite", "Math-lite")],
}

SUBPATTERNS: dict[str, str] = {f"{p}/{n}": label for p, subs in TAXONOMY.items() for n, label in subs}
LABEL_TO_SUB: dict[str, str] = {label.lower(): sid for sid, label in SUBPATTERNS.items()}
TAXONOMY_VERSION = hashlib.sha1(json.dumps(TAXONOMY, sort_keys=True).encode()).hexdigest()[:10]

Pair = tuple[str, str | None]  # (pattern, subpattern id or None)


def pattern_of(sub_id: str) -> str:
    return sub_id.split("/", 1)[0]


def sub_from_topic(topic: str) -> str | None:
    """A log topic that names a subpattern ("Two heaps", case-insensitive) → its id, else None."""
    return LABEL_TO_SUB.get(topic.strip().lower())


def explicit_pairs(entry: dict) -> list[Pair]:
    """Subpatterns the user recorded in the entry's topics (they override any classification)."""
    out: list[Pair] = []
    for t in entry.get("topics") or []:
        sid = sub_from_topic(t)
        if sid and (pattern_of(sid), sid) not in out:
            out.append((pattern_of(sid), sid))
    return out


def valid_pairs(raw: list[dict]) -> list[Pair]:
    """Classifier output → validated (pattern, sub) pairs; unknown ids are dropped; max 2."""
    out: list[Pair] = []
    for item in raw or []:
        sid = item.get("subpattern") if isinstance(item, dict) else None
        if sid in SUBPATTERNS and (pattern_of(sid), sid) not in out:
            out.append((pattern_of(sid), sid))
    return out[:2]
