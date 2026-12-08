# Architecture & decisions

Governing rules come from the (private) kit spec: compute all stats locally, append to the
existing `lc-log.json` schema without inventing fields, and never send the whole log to the LLM.

## Modules
| Module | Purpose |
|---|---|
| `app/config.py` | `DataPaths` (all file locations rooted at one data dir, so tests use tmp dirs); tunables. |
| `app/store.py` | Load/validate/save `lc-log.json`; atomic writes; daily backup; merge-import. |
| `app/patterns.py` | Ratings index, `normalize_slug`, topic → pattern mapping. |
| `app/state.py` | Coach state that can't be derived from the log (band, focus, statuses, roadmap, histories, served slots), stored in `lc-coach-log.json` → `app_state`. |
| `app/decisions.py` | decision_rules.md A–D + the combined focus rule; pure `evaluate` and `apply`. |
| `app/queue.py` | Spaced re-solve queue over ALL entries (history + live): 3d → 7d → 16d → converted. |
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
- Real log on 2026-12-07: the live file was replaced by a user-supplied merged history (72 entries = the original 62
  + 10 accurate recent entries). This replaced an earlier stop-gap import of 9 entries rebuilt from `lc-coach-log.json`.
  `statsSinceTs` was set to that moment, so all 72 are history, and the decision rules show
  "collecting data: 0/N" until new solves are logged. Backups are in `data/backups/` (one per step).

## `state.py`
- **Storage:** stored in `lc-coach-log.json` under a new `app_state` key. Every other key in that file is preserved,
  and writes are atomic.
- **Seeding:** when `app_state` is absent, the state is seeded from the coach's assessment in that file. This is a
  user decision (2026-12-07): start from the coach's statuses instead of resetting them.
  - band = `meta.band`; band and focus windows start at the stats baseline
  - statuses map to graduated/acquiring/weak/stuck/todo: `graduated-maintenance`→graduated;
    `acquired`/`ok`/`mostly-good`/`mechanics-solid`→acquiring; `weak-*`/`recognition-gap`→weak; `to-drill`/`to-practice`→todo
  - roadmap: the free-text `acquisition_roadmap` translated to keys in `DEFAULT_ROADMAP` (intervals → stack → greedy →
    DP knapsack/LIS/interval/bitmask → topo sort, union-find → design, tries)
- **Validation:** a malformed state (bad band, unknown status or field) raises `StoreError`. Nothing is guessed.
- **`make_slot_of`:** `served` is keyed by slug. Entries are normalized to their slug before the lookup.

## `decisions.py`
`evaluate` is pure and returns every triggering number plus a one-line message. `apply` returns a new state and
records *why* in `band_history` / `focus_history`. Thresholds live in `config.DecisionConfig`.
- **Band (B/C/D):** uses cold entries since `band_since_ts`, of any rating, misses included. Below 10 →
  "collecting data: X/10". On the trailing ≤12: **raise** when ≥8 are cold-clean (an absolute count) and ≤1 miss is a
  leak (bugs→execution, state→reading). **Lower** when clean/trailing < 35%. Otherwise **hold**. A move shifts both ends
  by 100 and restarts the window, so the next 10 samples come fresh (one change at a time).
- **Focus (A):** counts cold entries since `focus_since_ts` whose topics map to the focus pattern, oldest first.
  Rules are checked in this order:
  1. **fast-track** if the first 3 are clean.
  2. **stuck** if n ≥ 8 and the clean rate is < 50%. This sets status `stuck` and a −50 focus rating offset, once.
  3. **collecting** until n ≥ 5 with ≥ 2 unlabeled (served in the mixed tail).
  4. **graduate** at ≥ 70% clean with ≥ 1 clean unlabeled attempt; otherwise **hold**.
- **Combined focus rule** (user decision): the default is the earliest non-graduated roadmap item. A rate pick (the
  highest weighted fail-rate among patterns with ≥5 attempts; ties go to interview frequency in
  `patterns.PATTERN_FREQUENCY`) overrides it only if the roadmap pick also has ≥5 attempts and the gap is ≥ 0.20.
  `FocusChoice.why` says which rule won and why.
- **Real data right now:** everything is history, so the state shows "collecting data: 0/10", focus
  intervals/sweep is "collecting data: 0/5 cold, 0/2 unlabeled", and the suggestion is "next on roadmap".

## `queue.py`
`build_queue(entries, index, coach_seed)` is pure. It groups attempts by slug, so name variants and URLs merge,
then replays each problem's attempts oldest first:

| Current state | Attempt | Result |
|---|---|---|
| not queued | clean | stays out |
| not queued | not clean | stage 0, due +3d |
| stage k < last | clean | stage k+1, due +7d / +16d |
| last stage (16d) | clean | **converted**, leaves the queue |
| any stage | not clean | reset to stage 0, due +3d |

- **Clean** = `stats.is_clean` (solved, 0 wrong, no hint, no tag). The attempt's kind doesn't matter.
- **Decision:** a solved-but-messy re-solve **resets** the chain, because SPEC counts a problem as done only when it's
  re-solved cold and *clean*. An untagged messy first solve (wrong > 0, reason "") is queued too.
- **History counts here:** pre-baseline entries feed the queue. Those failures are exactly what needs converting.
- **Coach seed:** a `resolve_queue` item in `lc-coach-log.json` is added only when its slug has no lc-log entry.
  When it has one, the log wins. Malformed seed items are skipped.
- **Order:** due date, then most misses, then slug. `due_items(queue, today)` returns items with due ≤ today.
  Spacing is set in `config.QueueConfig.intervals_days`.
- **Real data (2026-12-07):** 36 queued, 29 due. The backlog is expected because most of the history is unconverted
  misses. Batches (milestone 5) surface only a few due items per day, most overdue first.

## Testing
`pytest` from `lc-coach-kit/`. Synthetic fixtures (`tests/conftest.py`); real-data sanity tests copy
the private files into a tmp dir and skip when absent, so a public clone passes.
