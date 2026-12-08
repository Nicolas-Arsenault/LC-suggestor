# Architecture & decisions

Governing rules come from the (private) kit spec: compute all stats locally, append to the
existing `lc-log.json` schema without inventing fields, and never send the whole log to the LLM.

## Modules
| Module | Purpose |
|---|---|
| `app/config.py` | `DataPaths` (all file locations rooted at one data dir, so tests use tmp dirs); tunables. |
| `app/store.py` | Load/validate/save `lc-log.json`; atomic writes; daily backup; merge-import. |
| `app/patterns.py` | Ratings index, `normalize_slug`, topic → pattern mapping. |

## `store.py`
- **Schema validation** (`validate_entry`/`validate_log`): exact 15-key set, `kind` ∈ core/stretch/redo/drill,
  `reason` ∈ ""/bugs/pattern/state/slow, list `topics`, int ≥ 0 `wrong` (bools rejected — `True` is an `int` in Python), bool `solved`/`hint`, unique ids,
  `version == 1`. `rating`/`time` may be null (unrated classics, untimed attempts).
- **Atomic write:** temp file in the same dir → fsync → `os.replace`. On any failure the temp file
  is removed and the original is untouched. The target's file permissions are preserved
  (`mkstemp` would otherwise leave it `0600`). `save_log` validates first, so invalid data is never written.
- **Backup:** `ensure_backup` copies the log to `backups/lc-log.<YYYY-MM-DD>.json` once per calendar day; a missing log raises `StoreError`.
- **Failure mode:** missing/unparsable files raise `StoreError`; callers must not write after a failed load.

### Decision: merge-import conflict policy
Re-importing an updated copy de-dupes by `id`. When the same id differs, **the incoming entry wins**
(the user hands over an updated copy deliberately). Imports never delete ids that exist only locally.
Result is sorted by `ts`. Returns `{added, updated, unchanged}` so the UI can report what happened.
Trade-off: a local edit made after the copy was exported is overwritten by the older imported version.

## `patterns.py`
- **`normalize_slug(name, url, index)`** → `(slug, matched)`. Order: leetcode.com/problems URL in `url`
  or `name` → title after a `"<n>. "` prefix (found anywhere, so pasted noise like
  `"Code Testcase … Leet 1358. Title"` works) looked up case-insensitively in zerotrac → slugified title.
  `matched=False` means synthesized (e.g. unrated classics). On the real log: 58/62 match; the 4 misses
  are unrated classics whose synthesized slugs are still correct.
- **Topic → pattern:** `TOPIC_TO_PATTERN` explicitly maps every topic in the seed log (22) plus aliases
  to pattern keys aligned with `pattern_status` keys. Unknown → `other`.
  - Judgement calls (edit the table to change): `Sorting` → arrays_hashing; `Binary search` →
    binary_search_on_answer; `Floyd Warshall` → graph_bfs_dfs; `Simulation`, `Math / combinatorics` → other.
  - **Limitation:** the seed log tags tree problems `Graph BFS/DFS`, so they count as `graph_bfs_dfs`.
    Use the `Tree` topic going forward to separate them.

## Testing
`pytest` from `lc-coach-kit/`. Synthetic fixtures (`tests/conftest.py`); real-data sanity tests copy
the private files into a tmp dir and skip when absent, so a public clone passes.
