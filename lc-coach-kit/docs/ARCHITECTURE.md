# Architecture & decisions

Governing rules come from the (private) kit spec: compute all stats locally, append to the
existing `lc-log.json` schema without inventing fields, and never send the whole log to the LLM.

## Modules
| Module | Purpose |
|---|---|
| `app/config.py` | `DataPaths` (all file locations rooted at one data dir, so tests use tmp dirs); tunables. |
| `app/store.py` | Load/validate/save `lc-log.json`; atomic writes; daily backup; merge-import. |
| `app/patterns.py` | Ratings index, `normalize_slug`, topic → pattern mapping. |
| `app/stats.py` | History/live split at the baseline; pure local stats: cold/cold-clean, decision window, trailing rate, per-pattern weighted fail-rate, buckets, per-topic rates. |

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

## `stats.py`
All functions are pure (entries + `today` in, plain data out); thresholds live in `config.StatsConfig`.
- **cold** = kind core/stretch. **cold-clean** = cold ∧ solved ∧ wrong==0 ∧ ¬hint ∧ reason=="".
  A **fail** = a cold attempt that isn't cold-clean, so solved-but-messy counts as a fail.
- **Decision window:** cold entries from the last 56 days OR the last 40 cold entries, whichever covers more.
- **Trailing rate:** cold-clean over the newest 12 cold entries. Returns `clean/total`, and `rate=None` when
  there is no data, so the UI can show "X/N".
- **Pattern weakness:** recency-weighted fail RATE, `Σw·fail / Σw` with `w = 0.5^(age/28d)`. An entry counts
  once per distinct pattern. `needs_probe` is set when there are fewer than 5 in-window attempts.
- **Buckets:** `reason` maps to bugs→execution, pattern→recognition, state→reading, slow→complexity, over all
  non-clean entries of any kind. A non-clean entry with an empty reason → `untagged`. Optionally recency-weighted.
- **Per-topic clean-rate:** cold entries only, keyed by the raw topic string.

### Decisions
- **Cold-only weakness:** redo/drill entries are excluded from weakness rates (they re-practice known problems).
  They still count toward buckets and, from milestone 4, the re-solve queue.
- **Half-life 28 days:** decision_rules.md only says "recent attempts weigh more", so this value is our choice.
  Tune it in `StatsConfig`.

### Baseline: history vs live (`settings.statsSinceTs`)
The pre-app log mostly recorded **failures**: clean solves weren't logged, because the log existed for spaced
repetition. Its rates are therefore not representative. The user chose to **start stats fresh while keeping those
problems for spaced repetition**.
- `settings.statsSinceTs` is optional, in epoch ms. It's a settings key, and the entry schema is unchanged.
  Entries with `ts < statsSinceTs` are **history**. Entries with `ts >= statsSinceTs` are **live**.
- History feeds the re-solve queue (milestone 4) and no-repeats only. Stats and decisions use
  `stats.live_entries(log)` only. With no key set, everything is live.
- The key must be an int when present; `validate_log` rejects anything else.
- Set on 2026-12-07 for the real log. All 71 existing entries are now history, and the decision rules will show
  "collecting data: 0/N" until new solves are logged.
- Before this, 9 problems that existed only in `lc-coach-log.json` were imported into `lc-log.json` (ids
  `import-<slug>`, user-approved). Backups: `data/backups/lc-log.2026-12-07.json` (before the import) and
  `…pre-baseline.json` (before the baseline was set).

## Testing
`pytest` from `lc-coach-kit/`. Synthetic fixtures (`tests/conftest.py`); real-data sanity tests copy
the private files into a tmp dir and skip when absent, so a public clone passes.
