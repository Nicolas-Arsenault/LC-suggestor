# Architecture & decisions

Governing rules come from the (private) kit spec: compute all stats locally, append to the
existing `lc-log.json` schema without inventing fields, and never send the whole log to the LLM.

## Modules
| Module | Purpose |
|---|---|
| `app/config.py` | `DataPaths` (all file locations rooted at one data dir, so tests use tmp dirs); tunables. |
| `app/store.py` | Load/validate/save `lc-log.json`; atomic writes; daily backup; merge-import. |
| `app/patterns.py` | Ratings index, `normalize_slug`, topic → pattern mapping. |
| `app/state.py` | Coach state that can't be derived from the log (band, focus, histories, served slots), stored in `lc-coach-log.json` → `app_state`. |
| `app/skill.py` | Per-pattern skill ratings for the current band + the interview-weighted, sticky focus choice. |
| `app/decisions.py` | Band raise (band solve rate ≥ 50% across patterns) / lower (median pattern rating) / hold + focus hold/switch; pure `evaluate` and `apply`. |
| `app/queue.py` | Spaced re-solve queue over ALL entries (history + live): 3d → 7d → 16d → converted. |
| `app/batch.py` | Batch generation: band → interview-class filter → focus / tail / contest slots → due re-solves → no repeats, no labels. |
| `app/contests.py` | Contest log for the Knight push (`data/contests.json`): validation, next-day re-solve seed, rating summary. |
| `app/service.py` | `Coach`: the only read-modify-write path (lock → load → validate → save → re-decide → save state). |
| `app/main.py` | FastAPI routes (thin) + static UI; `create_app(paths)`; `LC_DATA_DIR` env. |
| `static/` | Plain HTML/CSS/JS UI (hash routes: today, batch, log, progress, entries, contest). |
| `app/llm.py` | Claude Code CLI wrapper (`claude -p … --output-format json --json-schema`), bounded digest, free-text parsing, focus picker. |
| `app/tags.py` | Automatic, rate-limited background fetch of LeetCode topic tags → `data/tags_cache.json`. |
| `app/readiness.py` | SPEC's 5 big-tech-ready criteria with current numbers. |
| `app/catalog.py` | LeetCode problem list (difficulty, acceptance, premium, tags) in ~42 paged requests. |
| `app/estimate.py` | Estimated ratings for unrated hot problems: data fit + background Claude CLI refinement. |
| `app/taxonomy.py` | Pattern → subpattern table (the variants big tech asks); subpattern labels double as log topics. |
| `app/classify.py` | Claude CLI classifies problems into (pattern, subpattern), cached; background job. |
| `app/coverage.py` | Key subpatterns (by heat), coverage from cold-clean on-time solves, focus targets, maintenance. |
| `app/expected.py` | Expected readiness (share of recent big-tech questions you'd clean-solve) and per-pattern gains that drive focus. |
| `app/runner.py` | Runs a LeetCode-style Python solution against hidden tests in a subprocess (mock reports only). |
| `app/lld.py` | OOD problem bank: downloads awesome-low-level-design (GPL-3.0) into git-ignored `data/lld_bank.json`. |
| `app/speech.py` | Local speech-to-text for mocks: ffmpeg + whisper.cpp; audio stays on the Mac. |
| `app/lc_profile.py` | Imports the problems you've solved on LeetCode (session cookie, never stored) into `data/lc_solved.json`, as light rating evidence. |
| `app/heat.py` | Big-tech "heat": recency-weighted company frequencies → per-problem batch boost + per-pattern frequency table. |
| `app/dashboard_md.py` | Regenerates `data/lc-coach-log.md` after every change. |
| `app/bootstrap.py` | First-run setup for `./run.sh`: creates missing data files, downloads public ratings once. |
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
  `statsSinceTs` was set to that moment, so all 72 are history: they count at half weight in pattern
  ratings and the queue, but never in the band-lower rule or readiness. Backups are in `data/backups/` (one per step).

## `state.py`
- **Storage:** stored in `lc-coach-log.json` under a new `app_state` key. Every other key in that file is preserved,
  and writes are atomic.
- **Fields:** band, band_since_ts, focus, focus_since_ts, band_history, focus_history, served, plus `last_batch`
  (legacy, now always empty: the batch lives in `data/current_batch.json`).
- **Seeding:** when `app_state` is absent: band = `meta.band`; focus = `skill.choose_focus` on ratings computed from
  the log. Band and focus windows start at the stats baseline. The coach's free-text statuses are no longer used
  (2026-12-07 redesign: everything is computed from data).
- **Legacy states:** `pattern_status`, `focus_rating_offset` and `roadmap` (removed fields) are dropped on load,
  so an `app_state` saved by an older version still loads.
- **Validation:** a malformed state (bad band, unknown field) raises `StoreError`. Nothing is guessed.
- **`make_slot_of`:** `served` is keyed by slug. Entries are normalized to their slug before the lookup.

## Goal: interview problems up to 1800–2000 (user, 2026-12-08)
Some big-tech loops go as far as 1800–2000 difficulty, so the app keeps climbing past "big-tech ready"
(1700–1800), but **only on interview-type problems**:
- **Core patterns grow with the band** (`patterns.core_patterns`). The 19 base patterns apply at every band. Once the
  bar reaches 1850 (the band holds 1800+ problems), five interview patterns of the hard end join: DP knapsack,
  DP subsequence/LIS, interval DP, bitmask DP and **shortest paths** (Dijkstra / 0-1 BFS / Floyd–Warshall, its own
  pattern now, no longer inside graphs).
- **Competitive-only topics are filtered out** (`batch.DROP_TAGS`): segment tree, Fenwick tree, string matching,
  rolling hash / hash function, suffix array, SCC / biconnected components, Eulerian circuits, interactive and
  randomized. They make up much of the 1800+ pool but are rarely asked at big tech (user decision).
- **Goal display:** `config.GoalConfig` (1800–2000). Today shows "Goal 1800–2000 · N to go", where N = 2000 − bar.
  The goal is reached when the passing bar is ≥ 2000. The readiness checklist stays as the milestone on the way.

## Knight push (`config.KnightConfig`, `contests.py`; user decision 2026-12-17)
**Why:** the user wants LeetCode's Knight badge quickly, without dropping interview prep. Their log showed that pace
and contests were the gap, not difficulty. So the push adds volume, timing and contests, and leaves the band rules alone.
- **Batch** (`PUSH_BATCH`, sized for ~2 h a day): 1 focus + 1 tail + 1 contest problem + 2 re-solves.
  - The **contest slot** draws evenly (no big-tech heat) from the top 100 points of the band. Real contest ratings
    only, no estimates. Number theory and combinatorics are allowed there and nowhere else. They're ~3–4% of problems
    rated 1600–1900, so they show up rarely.
  - Nothing fits → the slot becomes a tail slot, with a note.
- **Why the top of the band and not above it:** the plan was band top to +100 (1750–1850). `tools/simulate.py`
  (3 problems a day, 120 days, 60 paired seeds) compared readiness gains with the 4 + 2 batch:

  | Contest slot | Learner starts at 1500 | 1600 | 1700 |
  |---|---|---|---|
  | 1750–1850 (planned) | −0.49 ± 0.08 | −0.16 ± 0.08 | +0.23 ± 0.09 |
  | **1650–1750 (used)** | +0.41 ± 0.06 | +0.33 ± 0.08 | +0.29 ± 0.09 |
  | no contest slot, 1 focus + 2 tail | +0.38 ± 0.07 | +0.38 ± 0.08 | +0.26 ± 0.10 |

  Values are percentage points ± standard error. The gain comes from the smaller, more varied batch; the contest slot
  itself is neutral on readiness. The learner model is invented and has no clock, so it says nothing about contest
  speed. Problems far above a learner's level teach almost nothing in it **by construction**.
- **Re-solve order:** replaced on 2026-12-19 by value triage (`queue.triage`, see *`queue.py`*). Unsolved contest
  questions still come first.
- **Contest log** (`data/contests.json`, git-ignored): date, name, live/virtual, rating after, and per question the link,
  solved, minutes, wrong attempts and reason.
  - The first unsolved question is due the next day (a `build_queue` seed with source `contest`). Its link is
    required. A log entry on or after the contest date takes over from the seed; an older one doesn't.
  - Linked questions are marked served, so they never return as new problems, even if the contest is deleted.
  - Contest results **don't** change pattern ratings, the band or readiness: fresh questions have no published rating.
    Logging the re-solve afterwards counts like any other `redo`.
  - Invalid input or an unreadable file → 422, and nothing is written.
- **Today** shows the rating against `target_rating` and a reminder after `remind_days` without a live contest.
  **1850 is approximate:** Knight is the top 25% of contest ratings, so the cutoff moves.
- **Log form:** minutes are required for new problems (`core`/`stretch`), not for re-solves, edits or the API.
- **Turn it off:** `KnightConfig.enabled = False` restores the 6-problem batch and the old re-solve order.

## `skill.py` — pattern ratings (replaces "graduated")
**Why:** the old rule A marked a pattern `graduated` once and never looked at it again. The app is meant to be
continuous, so every pattern now has a rating that rises and falls with your results (user decision 2026-12-07).

**Rating.** For each pattern, an Elo-style *performance rating* `S` on the same scale as problem ratings:
```
Σ_i w_i·(score_i − E(S, R_i)) + w0·(0.5 − E(S, R0)) = 0        E(S, R) = 1 / (1 + 10^((R − S)/400))
```
| Term | Meaning (config: `SkillConfig`) |
|---|---|
| `R_i` | the problem's rating (band midpoint if unknown). Misses on hard problems cost less; clean solves of hard problems count more. |
| `score_i` | clean 1 · solved-messy (wrong subs, hint or a fail tag) 0.5 · miss 0 |
| `w_i` | recency (28-day half-life) × 0.5 for redo/drill × 0.5 for pre-baseline history |
| prior | `w0` = 2 pseudo-attempts scoring 0.5 at `R0` = band low: a pattern with little data stays near the floor |

The left side decreases in `S`, so the root is unique; bisection over [600, 3600]. An entry counts for every
pattern its topics map to (`Mock` is not a pattern).
- **Passing** = rating ≥ band top **and** ≥ 5 attempts. **Gap** = band top − rating.
- **P(solve) fit** (`skill.fit_solve_offset`, `solve_samples`; user decision 2026-12-19): the pattern rating
  predicts a *clean* solve, while δ says how much likelier *any* solve is: P(solve) = E(S + δ, R).
  - **Fit:** penalized maximum likelihood on live, rated new problems (`core`/`stretch` since the baseline;
    history is failure-biased). S is the weakest of the entry's rated patterns.
  - **Prior:** 20 pseudo-attempts at δ0 = 100, clamped to [0, 250], grid search in 1-point steps.
  - **Limitation:** S is today's rating, not the one at attempt time (an in-sample fit).
  - **Real data, 2026-12-19:** δ = 118 from 8 problems, mostly prior. Those 8 were solved 75% of the time,
    a median 18 *below* their pattern rating, so the old picker was serving easier than the 50% target.
  - **Where it shows:** Progress, behind the Pattern ratings `why`.
- **UI state:** passing (green) · near = within 100 of the bar (amber) · below (red) · probe = < 5 attempts (grey).
- **History is included at half weight** (user choice), even though it's failure-biased; recency decay fades it out.

**Focus (interview-optimizing).** Candidates are the band's core patterns (`patterns.core_patterns(band)`) that aren't passing.
- **Priority** = gap × interview weight, weight = `1 + min(freq, 20)/20`, `freq` from the big-tech table
  (`heat.effective_frequency`, see *Big-tech heat*) or the static `PATTERN_FREQUENCY` without the dataset
  (Arrays & hashing 2.0, DP 1.75, graphs 1.6, greedy 1.45, union-find 1.15, tries 1.1).
  - **Cap at 20%:** Arrays & hashing (53%) is a catch-all tag; uncapped, an *untested* arrays pattern outranked
    union-find after 6 straight misses.
  - An under-sampled pattern already above the bar gets priority = 1 × weight, so it still gets probed.
- **Sticky:** the current focus stays until it passes, so focus doesn't flip-flop after every solve. Then the
  highest-priority candidate takes over.
- **Decay:** a passing pattern that slips below the bar becomes a candidate again.
- **Worked example (real data, 2026-12-07, band 1600–1750):** Intervals/sweep 1496 (3 attempts, 80% fail)
  → gap 254 × 1.3 = 330, the top priority; then Sliding window 277, Graphs 254, Union-find 246, Greedy 224.
  Binary search 1697 (near) is last at 77.

## `decisions.py`
`evaluate(state, entries, baseline_ts, today)` is pure and returns every number used plus a one-line message.
`apply` returns a new state and records *why* in `band_history` / `focus_history`. Thresholds: `DecisionConfig`.
- **Raise (+100)** (user decision 2026-12-08: "my recent band solve rate ≥ 50% throughout the patterns, weighted").
  It replaced "≥ 85% of core patterns passing, none more than 100 below" (**breaking change**: the raise no longer
  needs every pattern to pass). `band_solve_rate` looks at:
  - **Attempts:** live cold attempts since the band change, in the last 30 days, on problems rated ≥ the band's
    low end (zerotrac or estimated; unrated ones are skipped). At most the newest 60.
  - **Rate:** each attempt scores `skill.outcome_score`: clean on time 1, over time 0.75, messy 0.5, miss 0,
    × how it felt (hard 0.9, struggled 0.8). Per-pattern means are averaged, weighted by interview frequency.
    It must be **≥ 50%**.
  - **Breadth:** core patterns with ≥ 2 such attempts must hold ≥ 60% of the interview weight. You can't raise by
    grinding a single pattern.
  - **Samples:** ≥ 15 such attempts. Only attempts since the change count, so the same data can't raise twice.
  - **No landing in the lower zone:** the median core-pattern rating must be ≥ the new band's low end − 50. Without
    this guard, the simulation showed the band going 1600 → 1700 → 1600 within two days.
  - Pattern passing and coverage still pick the **focus**, so weak patterns keep getting attacked. They just no
    longer block the bar.
  - The band message shows every number, e.g. "Holding 1600–1750 · 42% band solve rate over 11 patterns
    (need 50%), breadth 55% (need 60%), 60/15 attempts".
- **Lower (−100):** ≥ 10 live cold entries since the last band change, and the **median core-pattern rating is more
  than 50 below the band's low end**.
  - This replaced rule C (trailing-12 cold-clean < 35%) on 2026-12-08, by user decision after the simulation.
  - Rule C was wrong for this coach: it serves problems you clean-solve ~36–50% of the time on purpose, so rule C
    fired constantly. In simulation it dropped the band from 1600 to 1100 and kept it there for 105 of 120 days.
  - Ratings already account for difficulty, so practising at your edge never lowers the band.
- **Focus blocks** (user decision 2026-12-08): the focus switches when it passes, **or** after 10 attempts on it
  or 7 days in the block (`DecisionConfig.focus_block_*`). It then goes to the best *other* pattern.
  - In simulation, a sticky focus on a pattern with almost no problems at its rating (linked list) held the focus
    for 106 of 120 days without the pattern ever being practised.
  - Batch focus slots the focus pattern can't fill go to the next-best patterns (`focus_fallback`, by gain)
    before any random problem.
- **Hold:** otherwise. Message: `Holding 1600–1750 · 4/19 patterns passing · next: Greedy / exchange 1596`.
- **Focus:** `hold` while the focus isn't passing; `switch` (with the reason) when it passes.
- **One band change per evaluation;** the band window restarts on a change.
- **Removed:** rule A (fast-track / stuck guard / graduate / unlabeled encounters), the 8-of-12 raise, the roadmap
  and the combined roadmap/rate focus rule.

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
- **Triage (user decision 2026-12-19).** The queue grew faster than 2 re-solves a batch could clear it: on
  2026-12-19 there were 41 queued, 35 stuck at stage 0, and the oldest was due 2026-11-08.
  - **Bug chain:** a *solved* miss tagged `bugs` (the idea was right, only the execution slipped) uses
    `intervals_bugs` = (7,). One clean re-solve after 7 days converts it. An unsolved `bugs` miss keeps the full
    chain. `QueueItem.chain` says which.
  - **Value** (`queue.value`): big-tech boost × (1 + weakest pattern gap / 100) × 1.5 if the lesson is at most
    7 days old × reason factor (pattern/state 1.3, slow 1.1, bugs 1.0).
  - **Order** (`queue.triage`): unsolved contest questions first, then value, highest first. This replaces
    `push_order`.
  - **Archive** (`queue.to_archive`): a due item at least 30 days overdue *and* worth less than the median due item
    moves to `state.archived` when a batch is made.
    - Contest questions are never archived.
    - Archived items are kept, not deleted, and never served as new.
    - An item comes back when its pattern becomes the focus.
    - Progress lists them behind the re-solve `why`.
  - **Effect on real data (2026-12-19):**
    - 4 items moved to the bug chain and 3 were archived, so 37 due became 34 active.
    - Over the last 4 weeks, 16 misses came in and 9 clean re-solves went out, so the queue still grows.
    - Archiving is the safety valve; `tools/diagnose.py` tracks the flow.
- **Real data (2026-12-07):** 36 queued, 29 due. The backlog is expected because most of the history is unconverted
  misses. Batches (milestone 5) surface only a few due items per day, most overdue first.

## `batch.py`
`generate_batch(state, entries, index, due, rng, tags, coach, focus_picker)` is pure and deterministic per rng.
It returns `Batch.items` (public: title, rating, url, resolve flag only — **never a topic**) plus `served`
(slug → focus/tail/resolve, kept server-side).
- **Shape while the Knight push is on** (`config.PUSH_BATCH`, see *Knight push*): 3 new problems = 1 focus + 1 tail +
  1 contest, plus up to 2 due re-solves.
- **Default shape** (`config.BATCH`): 6 new problems = 4 focus + 2 tail, plus up to 2 due re-solves
  (most overdue first) listed on top. New problems are shuffled, so their position doesn't reveal the slot.
- **Difficulty (`BatchConfig.targeting = "solve"`, user decision 2026-12-19):** every focus, tail, weakness and
  maintenance pick aims at a **predicted solve chance of 50%** (`target_solve`).
  - **Prediction:** P(solve) = E(S + δ, R).
    - S is the focus rating for focus slots, and the problem's **own** weakest pattern rating for the others
      (the band midpoint when its pattern is unknown).
    - δ is fitted to your results (*P(solve) fit* below).
  - **Weight:** big-tech boost × exp(−((R − R*)/50)²), with R* = S + δ + 400·log10(1/0.5 − 1) = S + δ.
    Candidates further than about 3σ from R* are skipped.
  - **Unchanged:** the weakness slot keeps its window (`coverage.weakness_target`, easier on purpose); probes and
    contest slots keep their band-top windows.
  - **Batch notes:** they give the predicted solve chance and the week's source mix.
  - **Legacy `targeting = "edge"`:** the previous picker. Focus slots came from `[S, S+100]` and tail slots from the
    band, with 70% of picks from the top 70 of the window. It's kept only so `tools/simulate.py` can compare
    against it.
- **Sources (`BatchConfig.source_mix`, user decision 2026-12-19):** per rolling 7 days, about 50% `big_tech`,
  25% `contest` and 25% `report`.
  - **Definitions** (`batch.source_of`):
    - `report`: asked in a mined LeetCode Discuss interview report
    - `big_tech`: on the company-frequency lists, or rating-estimated
    - `contest`: a real contest rating, on neither list
  - **Picking:** each pick comes from the most under-quota source with a candidate near its target. An empty source
    falls through to the next. Contest slots count as `contest`.
  - **Storage:** sources and dates are stored in `state.served_src`.
  - **Why:** before this, practically every pick came from the big-tech lists (630 of the 835 problems in
    1550–1850, boosted up to 4×), and the user wanted variety.
- **Tail weighting:** 1 + asked-topic frequency, ×2 for patterns that aren't passing (re-tests decayed or untested ones).
- **Heat boost:** every focus and tail draw is also weighted × `heat.boost(slug)` (1 to 4), so big tech's recent asks
  win at equal rating. The dataset's topics fill in tags the tag cache lacks (the cache wins).
- **No repeats:** everything attempted (any name variant), everything previously served, plus the coach log's
  `problems` and `still_open_proposed`.
- **Interview-class filter:** default KEEP. DROP when cached LeetCode tags include an exotic topic (game theory,
  brainteaser, probability, number theory, combinatorics, geometry, …) or a competitive-only technique (segment/Fenwick
  tree, string matching, rolling hash, suffix array, SCC, Euler, …; see the Goal section), or the title says Nim/Probability.
  The KEEP-OVERRIDE classics always stay.
  - **Limitation:** contest-specific one-offs can't be detected offline. Focus picks made by the CLI (M7) get the rubric.
- **Focus pattern knowledge:** zerotrac has no tags, so focus slots use, in order:
  1. cached tags (M9)
  2. the `focus_picker` (Claude CLI, M7), which chooses from ≤ 40 untagged candidates
  3. an edge-biased in-band fallback
  `focus_tagged` and `notes` report honestly how many focus picks are real.
- **Tail:** full spectrum. Weighted by asked-topic frequency when tags are known; neutral weight when unknown.
- **`record_served`:** merges slots without overwriting. A problem served in the tail keeps "tail" even when it
  comes back as a re-solve, so the original cold attempt keeps its unlabeled credit.

## API (`app/main.py` → `app/service.py`)
| Method | Path | Does |
|---|---|---|
| GET | `/api/today` | band, decision message (`band_message`) and its short form (`band_headline`), focus, `focus_rating` vs `focus_bar`, `focus_why`, due count, readiness X/5, `knight` (contest summary incl. `history`) |
| GET | `/api/progress` | pattern ratings (`rating`, `attempts`, `fail_rate`, `state`, `priority`; weakest first), `bar`, `focus`, buckets (live and history), trailing rate, histories, recent 10, queue (due items in triage order, then not-yet-due), `archived` re-solves, `solve_model` (`delta`, `n`) |
| GET / POST | `/api/batch` | current batch with per-item `done`, `done_count`, `complete` / generate a new one (`?seed=` for determinism). **409** while the current batch has unlogged problems (`?force=true` overrides; API only). |
| GET / POST | `/api/entries` | list (newest first) / add. The server sets `id`, `ts`, and defaults (`date`=today, cap 30, …); `rating`/`url` come from zerotrac when the name resolves. |
| PUT / DELETE | `/api/entries/{id}` | edit (editable fields only) / delete. 404 for an unknown id. |
| GET / POST | `/api/contests` | Knight summary (incl. `history`: `[{date, rating}]` per live contest with a rating, oldest first) + contest history / log a contest |
| PUT | `/api/contests/{id}/rating` | set the rating once LeetCode publishes it. 404 for an unknown id. |
| DELETE | `/api/contests/{id}` | remove a contest and its queued question. 404 for an unknown id. |
| POST | `/api/import` | merge an updated `lc-log.json` copy (de-dupe by id, incoming wins). The baseline is kept. |

- **Errors:** `StoreError` → 422 with a message; nothing is written. Unknown fields are rejected.
- **After every add/edit/delete/import:** decisions are re-evaluated (ratings over the whole log, band-lower on live entries), then fired decisions are
  applied and saved to `app_state` with their reason. The response carries the band/focus messages and, for a
  non-clean entry, the scheduled re-solve date.
- **Startup:** fails fast on a broken log. Makes a daily backup of `lc-log.json` and `lc-coach-log.json`.
- **Caching:** UI responses get `Cache-Control: no-cache` (ETag revalidation), so an upgrade never runs stale JS.

## UI (`static/`)
Follows ui_prompt.md: one 640px column, system font, light/dark via `prefers-color-scheme`, and color used only for
status. Each screen has one primary action.
- **Less text (user decision 2026-12-19):** the user found the screens wordy. Each line now shows one short fact;
  the explanation sits behind a collapsed toggle (`why(...)` in `app.js`, or `more(label, ...)` for a standalone
  line such as the batch "notes"). Nothing was removed, only folded. The band uses `BandDecision.headline`
  (`46% solve rate · need 50%`, `collecting data · 4/15`, `Raised to …`, `Lowered to …`); the full
  `message` stays for the toggle, the save notice and the markdown tracker.
- **Colour (2026-12-19):** the accent is warm orange (`#c2410c` light, `#fb923c` dark; dark buttons use dark text
  for contrast), replacing blue. The "near" status became yellow (`#a16207` text, `#eab308` bar fill) so it never
  reads as the accent.
- **Today:** band and its headline, focus `rating → bar`, readiness X/5 and ≈ clean %, Knight with a sparkline
  (2+ rated live contests), due count, then **Start today's batch**, or **Continue batch · x/N logged** while one
  is open.
- **Batch:** title · rating · LeetCode link. A re-solve marker is the only label. A **Log** link prefills the Log form
  (kind `redo` for re-solves); once logged, the row is struck through as "✓ logged". After saving, *Back to batch*
  returns here.
- **Log:** the structured form, primary action **Save**. M7 adds the free-text box on top.
- **Progress:** read-only.
  - **Activity** heatmap: the last 16 weeks (Monday-first columns), 5-step accent ramp by entries a day; built
    client-side from `/api/entries`. It makes gaps in practice visible.
  - pattern rating **bars**: sorted by rating, coloured by state, a dashed marker at the bar, focus in bold; the axis
    runs from 50 under the weakest (not below 1400) to 100 over the bar or the best pattern
  - weakness buckets (live, or history when there are no live entries yet)
  - trailing rate, band history, the first 10 of the queue, recent 10
  - a link to **Entries** (edit/delete)
  - **Over time** charts, then a collapsed **Data** section (history import, topic tags)
- **Charts (`charts.js`, inline SVG, no library; user: "not stick graphs"):** monotone cubic curves (Fritsch–Carlson,
  so a curve never shows a peak or dip the data doesn't have). One series → soft area fill and its latest value at
  the line's end; several series (mock rubric axes) → lines without fill. Hover: a crosshair snaps to the nearest
  date and one tooltip lists every series. A "Table" toggle keeps the numbers readable without hovering.
  - **Contest page:** rating after each live contest, with a dashed "Knight ~target" line; under 2 rated contests,
    a one-line placeholder instead.
- **Safety:** all data is inserted with `textContent`, never `innerHTML`, because notes are free text.
- **Dates:** the log form defaults to the *local* date. `toISOString()` would give the UTC date and mis-date evening solves.

## `llm.py` (Claude Code CLI, no API key)
- **Call:** `claude -p <prompt> --output-format json --json-schema <schema> --tools "" --no-session-persistence
  [--model $LC_CLAUDE_MODEL]`.
  - Run from the system temp dir, so no project CLAUDE.md is loaded. No tools are enabled.
  - The answer is read from the envelope's `structured_output`, with a fallback that parses `result`.
  - Flags were verified against `claude --help` (v2.1.339) and one real probe call, since Context7 wasn't available.
  - **Not `--bare`:** it disables OAuth/keychain auth, i.e. the subscription.
- **Env:** `LC_CLAUDE_BIN` (default `claude`), `LC_CLAUDE_MODEL` (default: the CLI's default model; set a cheaper
  model to cut cost), `LC_CLAUDE_TIMEOUT` (default 120s).
- **Bounded context:** `build_digest` sends band/focus, the 8 weakest pattern ratings vs the bar, live fail-rates, the last 15
  attempts as one-liners and the top 5 due re-solves, hard-capped at 4,000 chars (~1.8k on the real log).
  Tasks add only their own inputs: the user's text, or ≤40 candidate titles plus the filter rubric.
- **Free-text logging:** `POST /api/parse-log {text, prefill}` returns a **draft** and never saves.
  - The output is sanitized: enums coerced, ints clamped, topics capped at 3, extra keys dropped. Prefilled
    name/kind/rating/url are kept.
  - The UI shows the filled form, and the user confirms with **Save**.
- **Focus picker:** batches ask the CLI to choose focus problems among untagged in-band candidates, using
  `interview_class_filter.md` as the rubric (with a short built-in fallback when the private file is absent).
  Slugs outside the candidate list are ignored.
- **Degradation:** any failure (CLI missing, timeout, non-zero exit, `is_error`, bad JSON) → `LLMError` → HTTP 503.
  - The Log screen falls back to the form and keeps the text as the note.
  - Batches fall back to random in-band picks and say so in their notes.
  - `GET /api/llm` reports availability.
- **Cost note:** one call measured ~4–7s. The CLI's default model was used; `LC_CLAUDE_MODEL` overrides it.

## Debrief (removed 2026-12-08)
The paste-code debrief (`POST /api/debrief`, `POST /api/reframe`, `library.py`, the Debrief tab and the log digest
it used) was removed at the user's request: "it's useless". The private `coaching_method.md` and
`recognition_library.md` files in `data/` are untouched; nothing in the app reads them any more.

## Topic tags (`tags.py`)
- **External call:** automatic (user decision 2026-12-08; it was opt-in before). `Coach.auto_fetch_tags()` starts
  a background fetch of uncached candidates at server start and after every batch and every log change (a band
  move brings new candidates).
  - **Off switch:** `LC_AUTO_TAGS=0 ./run.sh`. Then Progress shows a *Fetch topic tags* button (manual mode).
  - **No retry after a block:** if LeetCode answers 403/429, auto mode doesn't restart in the same session.
    Progress then shows a *Retry* button.
  - **Tests:** `Coach(auto_tags=False)` is the default, so tests never touch the network. Only `create_app()`'s
    default coach turns it on.
  - Request: `POST https://leetcode.com/graphql` with `question(titleSlug){ topicTags { slug name } }`.
  - Only the public problem slug is sent, with a generic User-Agent and the problem page as Referer.
  - Verified against the live endpoint once (car-fleet → array, stack, sorting, monotonic-stack).
- **What gets fetched:** up to `limit` (auto: 1000; manual default 150, max 1000) unattempted, unserved problems within ±100 of
  the band, nearest to the band's top edge first.
- **How it runs:** in a background thread. `POST /api/tags/fetch` returns immediately (409 if a job is already
  running), and `GET /api/tags/status` reports progress. The UI polls every 2s.
- **Rate limit:** 1 request/second (`TagFetcher.delay`). HTTP 403/429 **stop the job**, so a blocked or
  rate-limited client doesn't keep hammering. Other errors are counted and skipped.
- **Cache:** `data/tags_cache.json` (git-ignored), `{slug: [tag-slug]}`. Merged and written atomically every
  10 results and at the end, so progress survives a stop.
  - A `null` question (unknown slug) is not cached, so it never looks like "known, no tags".
- **Effect on batches:** focus slots draw from problems tagged with the focus pattern. DROP tags filter out
  exotic topics. The tail is weighted by asked-topic frequency. Tag → pattern mapping is `batch.TAG_TO_PATTERN`.

## Big-tech heat (`heat.py`)
**Why:** the user's goal is to be ready for what big tech asks *now* (user decision 2026-12-08: no single target
company, the combined big-tech signal, recency-weighted). The static `PATTERN_FREQUENCY` table knew neither.
- **Sources** (`HeatConfig.sources`, user decision 2026-12-08: blend two, to cut single-source risk):
  - `liquidslr/leetcode-company-wise-problems`, last update 2026-10-20. Files `<Company>/<n>. <Window>.csv` with
    `Difficulty, Title, Frequency (0–100, relative within the file), Acceptance Rate, Link, Topics`.
  - `snehasishroy/leetcode-companywise-interview-questions`, data as of 2026-07-12 (commit 2026-08-15). Files
    `<company>/<window>.csv` (lower-case) with `ID, URL, Title, Difficulty, Acceptance %, Frequency %`, and no
    topics. 10 of its 80 big-tech lists don't exist (404, recorded in `missing`).
  - Both have the same 30-day / 3-month / 6-month / older windows. One parser reads both layouts.
  - **No license on either:** the data is downloaded for personal use into the git-ignored data dir and is never
    committed.
- **Blend**, per company + window: the weighted mean of the sources that *have that file*. A problem missing from
  a file that exists counts as 0 there, so one source can't inflate a problem on its own. Difficulty and topics
  come from the first source that has them (liquidslr).
  - **Source weight:** 1, or `stale_weight` 0.5 when the source's as-of date (its latest commit, from one GitHub
    API call) is more than `stale_gap_days` 90 days older than the newest source's. If that date can't be
    read, the source counts as fresh. On 2026-12-08 both sources weigh 1: snehasishroy's commit is 67 days older.
    (The age of its data, from 12 July, is 101 days, but the commit date is the only machine-readable date.)
  - **Failure:** a source that fails to download, or has fewer than `min_problems`, is left out with a warning.
    Only when every source fails does the refresh fail.
  - **Effect, measured on 2026-12-08:** 3,027 problems (was 2,517), and pattern shares move by at most 1.4
    points. 425 hot MEDIUM/HARD problems come only from snehasishroy and have no topics. They hold 0.8% of the
    heat, and they get tags from the tag fetcher like any other problem.
- **Rejected sources** (checked 2026-12-08):
  - 1point3acres: its terms ban crawlers, AI agents and compiling question banks.
  - InterviewDB: behind a Cloudflare bot challenge.
  - GothamLoop's paid bank: its terms ban harvesting.
  - LeetCode Discuss and live Premium company tags: LeetCode's terms ban scraping.
  - A shared Google Sheet of company lists: last scraped 2025-01-18, all-time lists with no frequencies.
  - Hugging Face "AskedBefore": its company mapping is inferred, not real asks.
- **Companies** (`HeatConfig.companies`, equal weight): Google, Meta, Amazon, Microsoft, Apple, Uber, Bloomberg,
  LinkedIn, Airbnb, Netflix, ByteDance, TikTok, DoorDash, Stripe, Databricks, Snowflake, Nvidia, Salesforce,
  Oracle, Adobe.
- **Heat** = Σ company × Σ window `window_weight × freq/100`, with windows 30d 1.0 · 3mo 0.6 · 6mo 0.35 · older 0.1.
  The windows overlap, so a recent ask counts in several of them: that adds to the recency boost on purpose.
- **Per-pattern frequency** = heat share of MEDIUM/HARD problems whose topics map to the pattern (EASY ones like
  Two Sum top every list but say little about 1600–2000).
  - Patterns the tags can't see (intervals, knapsack, LIS, interval DP) keep their static value
    (`heat.effective_frequency`).
  - Real data, 2026-12-08: arrays 82%, DP 20%, graphs 15.5%, binary search 14%, greedy 11.6%, stack 11.5%,
    two pointers 11.4%, heap 8.8%, … The 20% cap in `interview_weight` still applies.
- **Batch boost:** `1 + 3 × min(1, heat / P90)`. Problems big tech never asked keep × 1, so they become less likely
  but are never excluded.
- **Cache:** `data/company_freq.json` keeps the blended raw frequencies per company and window, so the company and window
  weights in `HeatConfig` can be retuned without a new download. Changing the source weights needs `--force`.
  The `sources` block records each source's as-of date, weight, list count and problem count. The service reloads it when the file's mtime changes.
- **Refresh:** `./run.sh` (bootstrap) downloads it when missing or older than 30 days: 160 GETs to
  `raw.githubusercontent.com` plus 2 to `api.github.com`, with a generic User-Agent, and no user data is sent.
  Refresh by hand with `python -m app.heat data --force`, which also prints each source and the pattern table.
- **Failure:** a failed download (every source failing) only warns. An older copy is kept; with no copy, the static table is used.
  A 404 (company without a list for a window) is skipped and recorded in `missing`.
- **Tag fetching:** problems whose topics the dataset already gives are skipped by the LeetCode tag fetcher.
- **Unrated classics:** zerotrac rates only contest problems (#746 onward). Only 43 of the 200 hottest MEDIUM/HARD
  problems are rated. *Estimated ratings* (below) fixed this.
- **UI:** Progress says whether ratings are weighted by big-tech data (count and date) or by the built-in table.

## Classification (`taxonomy.py`, `classify.py`) — what each attempt drilled
**Why (user, 2026-12-08):** pattern ratings came only from the topics you typed, so a missing or wrong topic skewed
them. LeetCode tags can't see intervals, ad-hoc observations or any subpattern either.
- **Taxonomy:** every pattern has 1–6 subpatterns (ids `pattern/name`), ~100 in total.
  - New pattern **Ad-hoc / observation**: invariant/parity, contribution counting, constructive, reduce to
    sort/count, simulation shortcut, math-lite.
  - It's core from bar 1750, with a static frequency of 8 (≈ greedy), because no LeetCode tag measures it.
  - The label of a subpattern is also a valid log topic ("Two heaps" → heap).
  - Changing the table changes `TAXONOMY_VERSION`, which re-classifies everything.
- **Classifier:** `llm.classify_problems`, 30 problems per call, ~19 s per call.
  - Input: slug, title, difficulty and LeetCode tags.
  - Output: 1–2 subpattern ids, constrained by a JSON-schema enum. The prompt says to classify by the core
    insight, use ad-hoc only when no named technique applies, and put intervals under intervals even when
    tagged array/sorting.
- **Background job:** the `Classifier` saves after every chunk and stops after 3 failed calls in a row. It starts
  with the server and after every log change. Off switch: `LC_AUTO_CLASSIFY=0`.
- **Targets, in order:** every logged problem (by slug, or by title for unrated classics), then the problems
  big tech asked (hottest first), then candidates within ±150 of the band. That was 2,196 problems
  (~74 calls) on 2026-12-08. After that, only new candidates.
- **Cache:** `data/classifications.json` holds `{_version, items: {slug: [{subpattern}]}}`. Invalid ids are dropped,
  and an outdated version counts as empty.
- **Real check:** a 30-problem sample of hot problems was all plausible: Meeting Rooms II → overlap count, Find
  Median → two heaps, Sliding Window Maximum → monotonic deque, Koko → binary search on answer.
  `python -m app.classify --check` reports agreement with LeetCode tags, ignoring the catch-all array tag.
- **Attempts:** `Coach.attempt_pairs(entry)` decides what an attempt drilled, in this order:
  1. a subpattern you picked or typed in the Log form
  2. the problem's classification
  3. your plain topics, while the problem isn't classified yet
  - Pattern ratings and decisions use it (`rate_patterns(patterns_of=…)`).
  - **Breaking change:** your old topics no longer decide the pattern of a classified problem. You can still
    override it by picking a subpattern.
  - Not changed: the LLM digest's live fail-rates (`stats.pattern_stats`) still use logged topics.
- **Batches:** a problem's patterns come from its classification first, then its tags
  (`batch.patterns_of(slug, tags, classes)`). That fixes focus slots for intervals and ad-hoc, which have no
  LeetCode tag.
- **Log form:** "What it drilled" shows the classification (`GET /api/classification?name=&url=`) and a subpattern
  picker grouped by pattern. A pick is saved as a topic; the schema is unchanged.

## Time-aware scoring (`skill.outcome_score`)
**Why (user, 2026-12-08):** a clean 40-minute solve counted the same as a clean 15-minute one.
- **Score:** clean and on time = 1 · clean but over time = 0.75 · solved but messy = 0.5 · miss = 0.
- **On time:** ≤ 20 min below 1800, ≤ 30 min from 1800 (`SkillConfig.target_minutes_*`). The problem's rating is
  the logged one, else the estimate. An entry with no time counts as on time.
- **Breaking change:** clean but slow solves now raise a pattern's rating less.
- **How it felt** (entry field `felt`, user decision 2026-12-08): easy / ok / hard / struggled. The score is ×0.9
  for hard and ×0.8 for struggled (`SkillConfig.felt_factor`); empty or absent counts ×1. A struggled clean solve
  scores 0.8, and a struggled messy one 0.4. Shaky solves therefore move the rating, and the band solve rate,
  less. The log form has a 4-button row, and the free-text parser fills it in ("barely got it" → struggled).

## Subpattern coverage (`coverage.py`)
**Why (user, 2026-12-08):** a pattern could pass without its harder variants, e.g. Heap without two heaps.
- **Key subpatterns:** a pattern's hottest subpatterns, taken in order until they hold ≥ 80% of its big-tech heat.
  The heat comes from classified problems with heat > 0; a problem with 2 subpatterns splits its heat.
  A pattern with no classified hot problems has no key subpatterns, so coverage can't block it before the
  classifier has run.
- **Covered:** a cold (core/stretch), clean, on-time solve of a problem in that subpattern within the last 45 days,
  not marked "struggled". Re-solves don't cover, because they repeat a known problem.
- **Weakness slot** (`weakness_target`, user decision 2026-12-08): one tail slot goes to your newest weak spot.
  - **Weak spot:** a cold attempt in the last 14 days that wasn't clean, or felt "struggled", and whose subpattern
    you haven't solved clean since.
  - **What's served:** a *new* problem of the same subpattern. Re-solving the same problem stays with the re-solve
    queue.
    - Didn't recognise it (`pattern`, a miss with no reason, or struggled): 50–100 below the failed problem
      (recognition reps).
    - `bugs` / `state` / `slow` / wrong submissions / hint: ±50 around it (execution reps). For `slow`, the batch
      note says to keep every solve within interview time.
  - No labels are shown. If nothing fits, it's a normal tail slot. Config: `CoverageConfig.weak_*`.
- **Passing:** rating ≥ bar, ≥ 5 attempts, **and** no key subpattern missing (`PatternSkill.missing`).
  - A pattern blocked only by coverage keeps a focus priority of ≥ 25 points per missing key subpattern ×
    interview weight.
  - The focus line says what is left, e.g. "1780 ≥ 1750, still to cover: Two heaps".
- **Batches:**
  - Focus slot *i* aims at the *i*-th focus target: uncovered key subpatterns (hottest first), then covered key
    ones (oldest first), then the rest. It falls back to any problem of the focus pattern, still within the
    focus pattern's edge window `[S, S+100]`.
  - **Maintenance:** when a passing core pattern hasn't been touched in ≥ 21 days, one tail slot goes to a band
    problem of that pattern (the longest-untouched pattern first). The batch notes say a maintenance problem
    is included, without saying which one.
- **Progress:** a *Subpattern coverage* section lists each pattern's subpatterns with ⭐ for key ones, ✓/○ with the
  date, and the share of asks. The focus pattern is expanded.
- **Config:** `CoverageConfig` (`key_share` 0.8, `window_days` 45, `maintenance_days` 21);
  `SkillConfig.coverage_gap_per_sub` 25.

## Expected readiness drives focus (`expected.py`)
**Why (user goal, 2026-12-08):** "increase my level across the patterns, weighted by how often they are asked".
This turns that goal into one number, and focus picks the pattern that raises it most.
- **Readiness** = Σ heat × P(clean) / Σ heat over the hot big-tech problems rated (zerotrac or estimated)
  1600–2000.
  - P(clean) = E(S_pattern, R) (the Elo expectation from `skill.py`) × 0.7 if the problem's subpattern isn't
    covered.
  - A problem's pattern is its primary classification, else its first non-array tag pattern.
- **Today** shows "≈ X% of recent big-tech questions (1600–2000) you'd solve clean". Progress gets the same value.
- **Gain of a pattern:** how much readiness would rise if the next focus block raised that pattern's rating by +100
  *and* covered its key subpatterns.
- **Focus:** when the current focus passes, the next one is the non-passing core pattern with the largest gain,
  replacing gap × frequency. The current focus still stays until it passes.
  - Without big-tech data or ratings in range, all gains are 0 and focus falls back to gap × interview weight.
  - The focus line says "raises your expected clean rate on recent big-tech questions the most (+N points)".
- **Config:** `ExpectedConfig` (`low` 1600, `high` 2000, `uncovered_factor` 0.7, `step` 100).

## Coach loop: fit → aim → review (2026-12-19)
- **Fit:** every batch refits δ (P(solve)) and the pattern ratings from your log.
- **Aim:** new problems target a 50% predicted solve chance across a 50/25/25 source mix. Re-solves go by value.
- **Review** (`.venv/bin/python -m tools.diagnose`, read-only, weekly and at the 6-contest checkpoint):
  - δ and its sample size
  - calibration (predicted vs actual solve rate)
  - solve rate by slot and by source
  - the median rating offset of new problems
  - re-solve flow (misses in vs clean re-solves out, last 4 weeks)
- **When to act:** if the actual solve rate stays outside 40–60% over 15+ problems, or calibration is off by more
  than 10 points, the model is wrong. Report it, don't hand-tune it.

## Simulation (`tools/simulate.py`) — does it work?
`.venv/bin/python -m tools.simulate [days] [seeds] [per_day] [strategy ...]` needs the real data files. `coach_push` is
the Knight-push batch (results in *Knight push*).
- **Setup:** a synthetic learner with a **hidden** skill per subpattern (start 1500 ± 80) solves 6 problems a day.
  - Estimated problems have a true rating = estimate + N(0, 130), the measured error. The coach only sees the
    estimate.
  - Problems not yet classified get a subpattern drawn from their tag pattern.
- **Learner model (assumptions):**
  - P(clean) = E(θ, R).
  - Learning per attempt peaks at R ≈ θ + 50.
  - 30% of the learning transfers within the pattern.
  - A subpattern untouched for 14 days decays by 0.5 per day.
- **Metric:** TRUE readiness = heat-weighted E(θ, R_true) over hot problems rated 1600–2000.
- **Results (120 days, 5 seeds, 2026-12-08, re-run with 1,650 problems classified):**
  | Strategy | Start | Day 30 | Day 60 | Day 90 | Day 120 |
  |---|---|---|---|---|---|
  | coach before felt/raise/weakness (main) | 20.9% | 23.6% | 25.7% | 26.4% | 25.9% |
  | **coach now** | 20.9% | 24.2% | 26.4% | 26.7% | 25.6% |
  | random hot problems (by heat) | 20.9% | 22.7% | 24.0% | 25.2% | 26.6% |
  | random hot at your TRUE level (oracle) | 20.9% | 24.2% | 27.3% | 27.0% | 25.7% |
  | fixed topic list (25 per pattern) | 20.9% | 22.7% | 22.6% | 22.6% | 25.5% |
  - **Correction:** an earlier run (750 problems classified) had the coach ending best at 28.3%. With fuller
    classification it doesn't. It leads until about day 90, then random hot problems catch up.
  - **Ablations:** without felt, 25.5% at day 120; without the weakness slot, 26.1%. The new raise rule alone
    changes little.
  - **Rating accuracy:** at day 120 the coach's pattern ratings are within a median +7 of the learner's true skill
    (most patterns ±50), so estimation isn't the issue.
  - **What is:** late in the run, problems sit a median 61 *below* the true level of the subpatterns being
    practised.
    - Part of that is the weakness slot's deliberately easier recognition reps.
    - The rest isn't diagnosed. Suspects are thinned-out edge pools and focus on low subpatterns.
- **Re-run 2026-12-19 (the real routine):**
  - **What changed in the simulator:**
    - Coach strategies make **one batch a day**: 3 new + up to 2 due re-solves from the app's own queue.
    - A re-solve is an attempt at the problem's rating − 150 (familiarity), and it refreshes the subpattern.
    - The learner's P(solved) = E(θ + 100, R), the app's prior, instead of +150. The user's live log has only
      8 rated new problems.
    - `SIM_LEARNER_DELTA` varies it. Paired differences are printed with standard errors.
  - **Results (30 seeds, 120 days, 5 problems a day):**

    | Strategy | Day 60 | Day 120 | vs current, day 120 |
    |---|---|---|---|
    | current engine (`coach_push`: edge, no mix, most overdue first) | 25.9% | 30.1% | — |
    | **new engine** (`coach_v2`: solve targeting 55%, source mix, triage) | 25.8% | 30.3% | +0.18 ± 0.15 |
    | new engine without the source mix | 25.9% | 30.4% | +0.31 ± 0.16 |
    | random hot problems | 23.2% | 25.0% | −5.08 ± 0.14 |
    | random hot at your true level (oracle) | 25.8% | 25.4% | −4.66 ± 0.15 |
  - **Readings:**
    - **Coach vs random:** in the real routine (re-solves included), both coach versions beat random hot problems
      by about 5 points. The earlier "random catches up" result came from 6 new a day with no re-solves.
    - **New vs current: no measurable difference.** It misses the plan's "> 2 SE" bar at learner δ = 40, 100 and
      160 alike (day 120: −0.23 ± 0.14, +0.18 ± 0.15, +0.24 ± 0.15).
    - **Shipped anyway, by the user's choice:** equal in simulation, it adapts δ to the real user, and it enables
      the source mix.
    - **Target sweep:** 0.45, 0.5 and 0.55 tie (30.3% each at day 120). 0.6 gives 29.9% and 0.7 gives 29.1%.
      Default 0.5.
    - **Source mix:** costs about 0.1 point, within noise.
    - **`focus_share`:** sweeping it is meaningless in the push batch: 2 non-contest slots always round to
      1 focus slot.
  - **Simulator limit:** learning per attempt is a wide bump around θ + 50 (σ 150), so aiming ±50 differently
    barely changes the result. The simulator can't tell close aims apart.
- **Limits:**
  - The learner model is made up. Only the ordering of the strategies is meaningful, not the absolute numbers.
  - The coach serves problems ~+106 above the true level at the start. Its pattern ratings start at the band
    floor and only learn the real level from your results.
## Mock interviews (`mock.py`, `mock_service.py`, `reports.py`, `lcdataset.py`, `runner.py`, `speech.py`)
User decisions 2026-12-08:
- **Cadence:** 2 mocks per week, **optional** (a suggestion, never a requirement; a week can be skipped). Mocks done
  with a person count too.
- **Rubric:** the standard big-tech rubric (`docs/mock_rubric.md`).
- **Speech:** local Whisper; audio never leaves the Mac.
- **Phases:** structured.
- **Language:** Python.
- **Code:** never run during the mock, like a real round. Hidden tests run after submit, only for the report.
- **Problems:** real past interview questions plus their follow-ups. They come from company frequency, boosted by
  recent interview reports.
- **Company:** optional; one company can be chosen, otherwise all big tech.

**Flow** (page `#mock`, `static/mock.js`; ≈ 45 min, `MockConfig.minutes`):
1. **Start.** `POST /api/mock/start {company}`: the problem is picked (below), the statement shown, the interviewer
   intro read aloud by the browser's `speechSynthesis`, and the timer started.
2. **Clarify.** Push-to-talk clips go to `/clip?purpose=clarify` and are transcribed by Whisper. The CLI
   interviewer answers with facts about the problem, never hints (`llm.interviewer_reply`), and the answer is spoken.
3. **Solve.** *I'm ready* (`/begin`) starts the recording. MediaRecorder uploads 10 s chunks to `/chunk`. A page
   reload starts a new recording *part* stamped with the mock time, so earlier audio stays intact and timestamps
   stay right. The code is snapshotted every 30 s (`/snapshot`) and saved in localStorage. *Submit* or the timer
   ends the phase (`/submit`).
4. **Follow-ups.** There are `MockConfig.followups` (2) spoken questions (`llm.mock_followups`). Sources, in order:
   follow-ups reported in real interviews for this problem (that company's first), the standard follow-ups Claude
   knows, then the app's data (sibling subpatterns, LeetCode similar questions, your uncovered key subpatterns).
   You answer by push-to-talk.
5. **Report** (`/finish`, background, about 1–3 min; the page polls `GET /api/mock/<id>`):
   - Whisper transcribes the parts, then the audio is deleted (`keep_audio` False).
   - Hidden tests run, and local **signals** are measured: first code, silences ≥ 60 s, talk share, solve time.
   - `llm.score_mock` scores the 4 axes 1–4. Each axis needs quoted evidence, and the measured facts can't be
     contradicted.
   - The verdict is computed locally from the rubric thresholds (`mock.verdict`).
   - *Log this mock* prefills the Log: topic `Mock` + the subpattern; solved = all tests pass; reason = the CLI's
     fail reason.

**Problem choice** (`mock.choose_problem`, candidates from `MockMixin._mock_candidates`):
- **Pool:** the same problems batches draw from: every rated problem big tech asked (heat) or that an interview
  report names. That includes **premium** problems (the user has LeetCode Premium) and **design** problems.
  - Until 2026-12-08 the pool was limited to LeetCodeDataset, which silently dropped 14.3% of the in-band
    interview weight: 8.4% design (LRU Cache, Find Median from Data Stream, Serialize/Deserialize, …) and 2.5%
    premium.
- **Excluded:**
  - problems already attempted, served, imported, or used in a finished mock (an abandoned mock frees its problem)
  - problems that aren't interview-class
- **Difficulty:** MEDIUM, or HARD once the band top is ≥ 1850.
- **Rating:** inside the band; it widens by 100 twice if empty.
- **Patterns:** none from the last 4 finished mocks. An unclassified past mock blocks nothing.
- **Weight:** heat × 2 if reported in the last 180 days × 2 if the pattern isn't passing × 2 if the subpattern is
  an uncovered key one.
  - Heat covers all big tech, or only the chosen company (`heat.compute` with that one company).
  - Reports also count only that company's when one is chosen.
- **Measured 2026-12-08:** about 1,730 candidates. 6–8% of picks fall outside the dataset and 3–6% are premium.

**Statement and tests by problem:**
- **In LeetCodeDataset** (`lcdataset.py`, `data/lc_dataset.json`, 37 MB, git-ignored): the statement, the Python
  starter and verified hidden tests.
  - **Source:** [newfacade/LeetCodeDataset](https://huggingface.co/datasets/newfacade/LeetCodeDataset)
    (Apache-2.0): 2,869 problems up to 2025-03. We keep ≤ 60 asserts.
  - **Covers:** 85.7% of the in-band heat, but no design problems.
  - **Setup:** `python -m app.lcdataset`. It's optional: without it, mocks run with no hidden tests.
  - **Check:** all 150 sampled references pass their own asserts. Their headers import `sortedcontainers`.
- **Otherwise** (`statement.py`): LeetCode's public `question(titleSlug){content codeSnippets}` supplies the
  statement (HTML → text) and the python3 starter.
  - **Premium:** returns nothing without a login, and the session cookie is never stored or sent. The Mock page
    links to the problem for you to read on LeetCode, and every CLI prompt names the exact problem for Claude to
    recall (`MockMixin._cli_statement`).
- **No hidden tests:** the report says so, and `score_mock` is told to judge correctness by reading the code
  (trace the examples and edge cases, never assume it passes). The log prefill then follows Claude's fail reason.

**Mocks with a person** (`POST /api/mock/human`, `mock.human_record`; user, 2026-12-08):
- **Recorded:** date, company, problem (title, link), the interviewer's optional 1–4 scores per axis, their verdict
  (computed from the scores when all 4 are given and no verdict is) and notes.
- **Effect:** saved like an AI mock (`kind: "human"`), so it counts toward the weekly mocks, the history and the
  score graph. Naming a problem offers a log prefill with the `Mock` topic.
- **Skip a week:** `POST /api/mock/skip-week` (`data/mocks/skipped_weeks.json`) hides that ISO week's suggestion.

**Interview reports** (`reports.py`, `data/interview_reports.json`):
- **Source:** LeetCode Discuss (`ugcArticleDiscussionArticles`, newest first). One listing caps at 3,000 posts, so
  the miner reads:
  - the `interview` tag (≈ 7.5 months back);
  - every company's own tag (`reports.COMPANY_TAGS`). `google` reaches 2024-05 and `facebook` 2022; the `meta` tag
    returns contest posts, so Meta uses `facebook`.
  - It keeps posts ≤ 365 days old, deduped by topic id.
- **Company filter:** done client-side. A post is kept when a `HeatConfig.companies` name appears as a word in its
  tags or title.
- **Content:** each post (≤ 4,000 chars) is fetched at 1 request/s.
- **Extraction:** `llm.extract_reports` reads chunks of 8 and returns per post the coding problems asked, the
  LeetCode slug only when confident (checked against the catalog), and the reported follow-ups.
- **Refresh:** weekly at server start, or whenever extraction is unfinished (`LC_AUTO_REPORTS=0` turns it off;
  `POST /api/reports/mine` by hand). Each listing stops at its first page that has stored posts and nothing new.
- **Saving:** merges into the file as it is on disk, so the app's job and a manual run can't erase each other's
  posts or extractions.
- **Stops:** after 3 failed CLI calls in a row, on HTTP 403/429, or on a network error. The reason is shown, and
  stored posts are kept for the next run.
- **Checkpointing:** extraction saves after every batch of 8 posts (atomic write), so stopping at any time loses at
  most the batch in flight. A post with `extracted: null` is unread, and the next run (`./run.sh` at start, or
  `python -m app.reports` in the foreground, Ctrl-C safe) picks up exactly those.
- **Finished (2026-12-09):** the first full extraction was paused at 1,268 of 2,034 posts on 2026-12-08, then
  resumed by `./run.sh` and completed: all 2,035 posts read.
- **Quality** (`reports.quality`, on the Mock page): posts, posts read, coding questions, matched to LeetCode,
  distinct problems, posts with follow-ups, per company.
- **2026-12-09 (all 2,035 posts read):** 12 months of posts (Amazon 574, Google 526, Microsoft 290, Salesforce
  179, …).
  - 596 posts (29%) contain a coding question, 1,503 questions in all.
  - 571 questions match a LeetCode problem, covering 303 distinct problems.
  - 316 questions come with follow-ups.
  - Most of the other posts are OA prep, chances or behavioral rounds.
  - At 1,268 posts the numbers were 407 posts, 1,039 questions, 400 matched (226 distinct) and 217 with follow-ups.
- **OOD pass (2026-12-09):** 281 posts mention an LLD/OOD round, all read.
  - 179 OOD questions; 49 match a bank problem.
  - 47 come with follow-ups.

**Runner** (`runner.run_asserts`):
- **How it runs:** the dataset header, then your code, then `candidate = eval(entry)`, then each assert with its own
  `setitimer` timeout (10 s, `MockConfig.test_timeout`; 120 s in total).
- **Process:** a `python3 -I` process with no environment variables, in a fresh temp dir.
- **Results:** written to an unguessable file there, not stdout, so a solution's prints can't forge a pass.
- **Timeout:** the per-test timeout is a `BaseException`, so a solution's `except Exception` can't swallow it.
- **Limits:** this guards against hangs and accidents, but it is **not** a security sandbox. Only your own code and
  the dataset's code run.
- **Older path:** `run_tests` (JSON args + `ListNode`/`TreeNode` conversion) remains for problems without asserts.

**Speech** (`speech.py`):
- **Pipeline:** `ffmpeg` (webm → 16 kHz mono wav), then `whisper-cli -m data/models/ggml-small.en.bin -oj`, giving
  timestamped segments.
- **Setup:** `brew install whisper-cpp`, then `python -m app.speech --install-model` (466 MB). The Mock page lists
  whatever is missing (Whisper, model, dataset, CLI) and won't start until it's there.
- **Model choice:** `small.en` over `base.en`, for better recognition of technical words.

**Storage:** `data/mocks/<id>/mock.json` (git-ignored) holds the problem, Q&A, snapshots, transcript, follow-ups
and report. The reference solution and asserts are never sent to the browser (`mock.public`). Ids are generated
server-side and checked, so a path can't escape the folder.

**Twice a week** (`mock.due`): a mock is due when fewer than 2 are finished this ISO week and the last one is ≥ 2
days old. Today shows a card (`static/charts.js`).

**Progress graphs** (`GET /api/progress/history`, `static/charts.js`, inline SVG):
- **Readiness %:** expected readiness replayed weekly. Each point uses only the attempts logged by that date, with
  that date as "today". Imports, the heat/estimate data and the band are today's, so early points are approximate.
- **Mock scores:** the 4 rubric axes per finished mock.
- **Accessibility:** a legend plus a table view for each chart. The colors are dataviz reference slots 1–4,
  validated for light and dark mode.

**Limits:**
- Interviewer replies take about 10–20 s (one CLI call), so there are no interruptions mid-solve.
- Rubric scores are Claude's judgement anchored to quoted evidence; tests and timings are facts.
- Whisper can mishear code terms, so the transcript is shown with the report.
- Mock scores don't move ratings until you log the mock.

**Review (2026-12-08): failure modes found and fixed**, each with a regression test that fails on the old code:
- **Readiness graph:** the replay swapped the shared clock, so a request served meanwhile saw a past date. It now
  passes `today` explicitly through `_state`, `_evaluate` and `_coverage`.
- **Logging a mock:** the free-text parse dropped the `Mock` topic, so readiness criterion 5 never counted a mock.
  The mock prefill now opens the form directly, and `parse_free_text` keeps meta topics.
- **Stuck scoring:** a server restart mid-scoring left the mock in "scoring" forever, blocking new mocks. The next
  poll now resumes it.
- **Recording overlaps:** the solve recording heard push-to-talk questions twice and the interviewer's spoken
  replies. Those windows are now dropped, talk share counts overlapping speech once, and only the candidate's speech
  counts.
- **Clips:** start times were their arrival time; they're now corrected. Clips are only accepted in their phase.
- **Runner:** see Runner above (timeouts can't be swallowed, results can't be forged).
- **Log prefill without tests:** it said "unsolved, bugs"; it now follows Claude's verdict.
- **UI:** the timer and a click could both submit.

## OOD / low-level design mocks (`lld.py`, `mock.py`, `mock_service.py`, `reports.py`)
**Why (user, 2026-12-08):** some loops include an object-oriented design (LLD / "machine coding") round, Amazon
most of all. 281 of 2,034 mined Discuss posts mention one: Amazon 113, Microsoft 46, Salesforce 44, Uber 23,
Google 21.

**Decisions (user):**
- You write Python classes. Nothing runs, and the code is parsed for facts.
- 1 OOD mock a week, optional and separate from the 2 coding mocks.
- Optional company, local Whisper, and human mocks count, as with coding mocks.

**Reuse:** mock records get `type: "coding" | "ood"`. A record without `type` is coding. The voice pipeline is
shared unchanged: push-to-talk clips, solve-recording parts, quiet windows, snapshots, follow-ups, scoring resume,
human mocks and history.

**Problem bank (`lld.py`):**
- **Source:** [ashishps1/awesome-low-level-design](https://github.com/ashishps1/awesome-low-level-design).
- **Licence:** **GPL-3.0**, so it is downloaded at runtime into git-ignored `data/lld_bank.json` and never
  committed or redistributed, the same rule as `company_freq.json`.
- **Fetch:** one GitHub API call (the recursive git tree) plus raw downloads, which the 60-requests-per-hour
  unauthenticated limit doesn't count.
- **Parsing:** each `problems/*.md` gives the title, the "Requirements" list (the interviewer's hidden spec), the
  class breakdown, the patterns used and its Python solution, linked from "Python Implementation". The solution is
  concatenated with demo files last and capped at 12,000 chars; it is the reference design.
- **Bad input:** a problem without requirements is skipped, and one bad file never sinks the bank.
- **When it runs:** `bootstrap` builds the bank when it's missing. `python -m app.lld --force` rebuilds it.
- **Count:** 33 problems (2026-12-08). 2 have no Python reference.

**OOD questions from interview reports (`reports.py` second pass, `llm.extract_lld_reports`):**
- **Which posts:** those matching `LLD_RE` (LLD, low-level design, OOD, object-oriented design, machine coding,
  "design a … system/lot/game…").
- **What it records:** per post, `lld: [{title, bank_id, requirements, follow_ups, round}]`. `lld: null` means the
  post hasn't been read yet, and a bank id not in the bank becomes `""`.
- **Checkpointing:** same as the coding pass: chunks of 8, saved per chunk, stops after 3 failed CLI calls in a row.
- **Concurrent saves:** `_save` merges per result key (`RESULT_KEYS`), so a concurrent writer's older copy never
  erases either pass.
- **Quality:** `quality()` reports `lld` counts, shown on the Mock page.

**Pick (`mock.ood_candidates`, `choose_ood`):**
- **Candidates:** every bank problem, plus report questions outside the bank that are named in at least
  `ood_min_reports` (2) reports. Titles are grouped by `norm_title`, which drops "design", "a", "system" and the
  like.
- **Weight:** 1 + the reports within 365 days, with reports from the last 180 days counting twice. When you pick a
  company, only its reports count.
- **Excluded:** problems from finished OOD mocks.
- **Placeholders skipped:** titles like "LLD (problem not specified)" or "own project" are never candidates.
- **Questions outside the bank:** Claude writes a hidden spec of 5–8 one-line requirements at start
  (`llm.ood_spec`), grounded in the requirements the reports give. They have no reference design.
- **Long bank specs:** two bank problems list a whole product (LinkedIn 17 requirements, one other 18, with scale and
  real-time delivery). Specs longer than `ood_max_requirements` (8) are trimmed to a 50-minute core by
  `llm.ood_trim`.
  - Claude returns **indices** into the bank list, so it can only choose, never rewrite. The first live version
    asked for copied text and Claude rewrote and expanded it.
  - Fewer than 3 valid indices → the first 8 are used.

**The round (`MockConfig.ood_minutes` = 50):**
- **On screen:** only the one-line prompt, plus a note that the requirements are vague on purpose.
- **Interviewer:** `llm.ood_interviewer_reply` gets the hidden spec. It answers only what was asked, never lists
  requirements, and never suggests classes or patterns.
- **Hidden from the browser:** `public()` hides `requirements` and `reference_design` until the mock is done.
- **Follow-ups:** `llm.ood_followups` uses reported follow-ups first (the company's own first), then standard ones
  (a new variant, concurrency, swapping a policy, persistence/API), referring to your class names.

**Report (`_score_ood`):**
- **Facts:** `mock.ood_facts` uses `ast` and runs nothing. It records whether the code parses (a syntax error is a
  fact, not a crash), the classes with their bases, methods, abstract methods and enum flag, which other classes
  each uses, and the line count. The usual timing signals are added (first code, talk share, silences).
- **Scoring:** `llm.score_ood` scores 5 axes 1–4 by [`docs/ood_rubric.md`](ood_rubric.md): requirements, modeling,
  design, code, communication. Each axis cites evidence.
- **Requirement coverage:** each hidden requirement is marked covered, partial or missed. An invalid status is
  stored as missed.
- **Verdict:** `mock.verdict(scores, OOD_AXES)` uses the same thresholds as coding.
- **Reference design:** revealed only now, as "one reference design". It is also given to the scorer for
  calibration only.
- **No log prefill:** an OOD round isn't a LeetCode problem, so it never counts toward coding readiness
  criterion 5.

**Cadence:**
- `mock.due(..., kind)` counts each type separately: coding `per_week` = 2, OOD `ood_per_week` = 1. AI and human
  mocks of that type both count.
- **Skip weeks:** stored in the same file. Coding uses the bare ISO week, as before, and OOD uses `ood:<week>`.
- **Today:** shows a card for each type that is due.
- **Progress:** draws a separate OOD chart with 5 series. Palette slot 5 (magenta `#ee7fac` / `#e24d8b`) was
  validated with slots 1–4 for adjacent pairs in both modes. In light mode some slots fall below 3:1 contrast, so
  the legend and table view carry the values.

**API:**
- `POST /api/mock/start {"type": "ood"}`, `POST /api/mock/skip-week {"type": "ood"}`, and
  `POST /api/mock/human {"type": "ood", …}`. An unknown type → 422.
- `/api/mock/status` adds `due_ood`, `ood_minutes`, `ood_axes` and `ood_bank`.

**Live check (2026-12-09, real CLI):**
- **Interviewer:** answered "who are the users?" from the spec without listing it.
- **Follow-ups:** referred to the submitted class names.
- **Scoring:**
  - a parking-lot sample with no exit/ticket flow and a 20-minute silence scored 2/3/2/3/2 → lean no hire,
    with accurate per-requirement coverage;
  - a deliberately wrong design (parking lot for a LinkedIn prompt) scored all 1s, and the summary named the
    mismatch.
- **Trim:** LinkedIn 17 → 8 core requirements, copied verbatim.

**Limits:**
- The bank's requirement lists are the author's, not any company's, and some are broader than a 50-minute round.
  Coverage is judged against them anyway, so "missed" can mean "out of scope you agreed".
- Report-only questions depend on the LLD extraction. Their hidden spec is Claude's, so it is less grounded than a
  bank problem's.
- Nothing runs, so code correctness is Claude's reading of it, anchored on the parse facts.

**Tests:** `tests/test_lld.py` covers:
- bank parsing and failure;
- the LLD pass: filter, checkpoint, merge, quality;
- candidate weighting and company filter, report-only grouping, exclusion;
- `ood_facts` on valid code and on syntax errors;
- per-type due and skip;
- the full OOD flow with the spec hidden until done and no prefill;
- the report-only spec, human OOD mocks, and the API.

## LeetCode history import (`lc_profile.py`)
**Why (user, 2026-12-08):** the log only covers practice since the app. Earlier LeetCode solves show which patterns
you've already touched.
- **Endpoint:** LeetCode has no official API docs; this is what leetcode.com/progress uses.
  - `POST https://leetcode.com/graphql` with
    `userProgressQuestionList(filters: {skip, limit: 100, questionStatus: SOLVED})` →
    `{totalNum, questions {titleSlug title difficulty lastSubmittedAt}}`.
  - Checked 2026-12-08: the schema accepts these fields, and returns `null` without a login.
  - The format of `lastSubmittedAt` isn't confirmed yet. `parse_ts` accepts epoch seconds/ms or ISO; anything
    else counts as undated.
  - The older `GET /api/problems/all/` returns 403 to scripts, so there's no fallback.
- **Credentials:** you paste `LEETCODE_SESSION` and `csrftoken` on Progress → *Import LeetCode history*.
  - They're sent as cookies plus an `x-csrftoken` header, **only** to leetcode.com.
  - They live only as arguments of the background job: never written to disk, status, error messages, logs or the
    API response. The form clears them.
  - Unexpected errors report only the exception type. 401/403/429 or a `null` result → "session expired or
    blocked".
- **File:** `data/lc_solved.json` = `{fetched, solved: {slug: {ts}}}`, git-ignored.
  - One record per slug, the newest `ts` wins. A re-import merges with the file.
  - 1 request/second, 100 per page.
- **Duplicates vs the log:** an imported slug that's also in your log is ignored; the log wins.
- **Weighting** (user decision "light evidence", `SkillConfig.import_*`):
  - Each other imported solve with a rating (zerotrac or estimate) and known patterns (classification, else tags)
    adds a sample to its patterns' ratings.
  - Score 0.75 (solved, cleanliness unknown); weight 0.2 × 0.5^(age / 365 days). Undated counts as 2 years old.
  - A pattern's imports are capped at 3 pseudo-attempts in total, so 800 old solves can't outweigh 15 logged
    attempts.
  - Imports **don't** count as attempts (passing still needs 5 logged ones), and don't show in the fail rate or
    weighted count.
  - They never count toward coverage, the band solve rate, the weakness slot, re-solves or batch exclusions.
    Previously solved problems may still be served (user decision).
- **Classification:** imported slugs are classified right after your logged problems. The importer starts the
  classifier when it finishes (auto mode).
- **Progress:** "Imported N solved problems (M already in your log; K weighed lightly in your ratings)". The
  subpattern checklist shows "seen before ×N" on subpatterns you haven't covered.
- **API:** `POST /api/import-profile {session, csrf}` starts the import (409 while one runs, 422 if a cookie is
  missing). `GET /api/import-profile` returns the counts and status.

## LeetCode catalog (`catalog.py`)
- **What:** LeetCode's problem-list GraphQL query (`questionList`, 100 per page, 1 request/second, ~42 requests).
  It returns slug, title, number, difficulty, acceptance rate, premium flag and topic tags for every public
  problem (4,138 on 2026-12-08). Same endpoint, User-Agent and privacy rules as `tags.py`.
- **Cache:** `data/lc_catalog.json` (git-ignored). `./run.sh` refreshes it when missing or older than 30 days.
  Refresh by hand: `python -m app.catalog data --force`.
- **Failure:** any error (403/429 included) stops the download and writes nothing. Bootstrap only warns and keeps
  an older copy.
- **Tags:** catalog tags are merged under the per-problem tag cache (the cache wins). The tag fetcher skips catalog
  problems, so it now has almost nothing left to fetch.

## Estimated ratings (`estimate.py`)
**Why:** the user chose "data + Claude CLI" (2026-12-08), so the hottest interview problems can be served.
- **Targets:** problems with no zerotrac rating, MEDIUM/HARD, that big tech asked (heat > 0): 618 on 2026-12-08.
- **1. Data estimate:** per difficulty, `rating = a + b·logit(acceptance)`, least squares over the 2,656 rated
  problems.
  - 2026-12-08 fit: MEDIUM 1711 − 168·logit, MAE 174; HARD 2252 − 158·logit, MAE 205.
  - Weak on its own. Classics are extrapolated.
- **2. CLI refinement** (background thread, `EstimateRefiner`):
  - Each call sends 25 problems plus 16 calibration anchors: the hottest rated problem in each of 16 rating bins
    from 1200 to 2600 (Rotting Oranges 1433, Koko 1766, …). ~11 s per call, ~25 calls in total.
  - The answer is clamped to data ± 400 and to [800, 3200]. The file is saved after every chunk.
  - Three failed calls in a row stop the job.
  - It starts with the server when the CLI is available. Off switch: `LC_AUTO_ESTIMATES=0`.
- **Real check (2026-12-08):** the CLI put most classics 100–400 *below* the data estimate. For example, Number
  of Islands 1603 → 1450, Trapping Rain Water 2129 → 1860, Merge k Sorted Lists 2181 → 1781. LRU Cache stayed
  at 1720.
  - The prompt says only that the data estimate is least reliable for classics, without suggesting a direction.
- **Measured accuracy (2026-12-08, `python -m app.estimate --benchmark`):**
  - **No better source exists.** zerotrac, clist.by and their forks all derive ratings from contest results.
    No public dataset rates non-contest problems.
  - **Richer data model, rejected.** Likes/dislikes, submission count, problem age, tag/hint count and the mean
    rating of LeetCode's "similar questions" were tried as ridge-regression features, using a temporal holdout
    (train #1300+, test #746–1299). None beat acceptance-rate-only for MEDIUM (MAE 165–256 vs 172). Age-based
    models extrapolate badly. The catalog still stores those fields (`likes`, `dislikes`, `submissions`,
    `hints`, `similar`) for later use.
  - **CLI benchmark:** 120 held-out rated problems, asked 3× each, with fit and anchors excluding all of them.
    | Set | data | CLI | CLI median-of-3 | blend |
    |---|---|---|---|---|
    | 60 oldest rated | 168 | **7** | 6 | — |
    | 60 newest rated | 154 | 151 | 149 | **130** |
  - **The CLI memorized** published zerotrac ratings of old problems (±7), so the old set can't measure it.
    The newest set can't be memorized, so calibration uses only that set.
    - Repeats agree closely (mean spread 24), so production asks once.
    - Both sources rate problems too high: bias −39 for MEDIUM, −109 for HARD.
  - **Production:** `rating = 0.8·CLI + 0.2·data + bias[difficulty]`, accurate to about ±130
    (`EstimateConfig.calib_*`, overridden by `data/estimate_calibration.json` from a new benchmark run).
    An attempt on an estimated problem counts × `1/(1 + (mae/200)²)` = 0.70 in pattern ratings.
  - **Decision rule:** the plan said to keep estimated problems out of the band probe above ±150. ±130 is below
    that, so they serve normally. Classics can't be checked directly, so ±130 is the best available measure.
- **File:** `data/estimated_ratings.json` holds `{fit, items: {slug: {title, difficulty, rating, data, source}}}`.
  - `Coach` recomputes the data estimates at startup and keeps CLI values already obtained (re-clamped).
- **Use:**
  - `Coach.index` merges the estimates into the zerotrac index, flagged `estimated`; zerotrac always wins. The
    index reloads when the file changes, while the refiner runs.
  - Batches serve estimated problems like rated ones. The UI shows `~1720`.
  - **The log stores real ratings only:** a logged estimated problem keeps `rating: null`. The batch's Log link
    doesn't pre-fill the estimate either.
  - Pattern ratings look the estimate up: `skill.rate_patterns(estimated=…)` returns (rating, weight), and the
    weight comes from the measured error. The outcome is real, but the difficulty is uncertain.
- **Premium:** `BatchConfig.serve_premium = True`, because the user has LeetCode Premium. Set it to `False` to skip
  premium-only problems (catalog `paid` flag).
- **Progress** shows `N contest-rated + M estimated (~), K refined by Claude`, plus the refinement progress.

**Why the gap can't be closed with existing data (investigated 2026-12-08).** 66.8% of the 1600–2000 interview
weight relies on these estimates. Every public LeetCode rating (zerotrac, clist.by, and the apps built on them) is
derived from contest results. Unrated Medium/Hard interview weight by problem number:
- **#1–389, 78%** (LRU Cache, Number of Islands, …): these predate LeetCode's rated contests (Aug 2016). No rating
  exists for them anywhere.
- **#390–745, 20%:** partly 2016–2017 contest problems that zerotrac skips.
- **#746+, 3%.**

Claude is off by about 7 on older rated problems, but only because it memorized zerotrac. On problems newer than
its training it's off by ±151, which is the honest proxy for the classics.

**Possible improvements (measured, not built; user: "for now it's ok", 2026-12-08):**
1. **Richer data model.**
   - Today the model is `a + b·logit(acceptance)` per difficulty.
   - Adding tags, log submissions, likes, like ratio and premium status (ridge regression) cut the 5-fold
     cross-validated error from ±157 to **±141**, and from ±160 to ±144 on the oldest rated problems (#< 1300).
   - The ratings of each problem's "similar" problems added nothing beyond tags, since only 31% of unrated
     problems have a rated similar one.
   - The 60-problem calibration needs re-running (~60 CLI calls) to measure the new blend, which should beat ±130.
   - The experiment needs numpy; the app doesn't depend on it, so the fit would be written in pure Python.
2. **clist.by contest ratings for #390–745** (up to 20% of the unrated weight). This needs a free clist.by account
   and API key (env var, never committed). Unverified: how many of those problems clist actually rates.
3. **Learn from your results.** Nudge an estimated problem's rating, Elo-style and small, after each attempt. This
   only sharpens problems you actually do.


## Readiness (`readiness.py`) — SPEC finish line
Only live entries count. Thresholds are in `config.ReadinessConfig`.
| # | Criterion | Met when |
|---|---|---|
| 1 | Band | band low ≥ 1700 **and** ≥ 8 of the trailing 12 cold attempts rated ≥ 1700 are cold-clean |
| 2 | Coverage | every core pattern for the band (`patterns.core_patterns`; 19, or 24 past 1800) is passing (rated ≥ band top, ≥ 5 attempts) |
| 3 | Mixed recognition | ≥ 70% cold-clean over mixed-tail cold attempts in the window, with **≥ 10** of them |
| 4 | Leaks | < 15% of in-window cold misses are execution/reading, with **≥ 10** cold attempts in the window |
| 5 | Mocks | ≥ 5 clean entries with the `Mock` topic (the Log form's "Timed mock" checkbox) |

- **Decision:** the minimum sample sizes in 3 and 4 are ours (the SPEC gives none). They follow decision_rules.md's
  "never decide on too little data".
- **`Mock`** is a meta topic (`patterns.META_TOPICS`): it marks *how* an attempt was done, so pattern stats skip it.
- **Display:** shown on Progress as a checklist with the current numbers and the target on hover. Today shows "X/5".

## Markdown mirror (`dashboard_md.py`)
`data/lc-coach-log.md` is regenerated after every log, edit, delete, import or batch.
- **Contents:** where you are, the readiness checklist, the pattern ratings table (rating, attempts,
  fail %, state; weakest for interviews first), the first 10 of the queue, decision history and recent attempts.
- **Your original text:** the coach's hand-written version is kept by the startup backup
  (`backups/lc-coach-log.<date>.md`). `ensure_backup` now keeps each file's own extension.
- **Writes:** atomic.

## `lc-coach-log.json` as a cache
The app's live state is `app_state`. The coach's original keys (`pattern_status`, `resolve_queue`, `problems`,
`still_open_proposed`, …) are kept unchanged.
- They're used as **seed and exclusion inputs**: `meta.band` seeds the band once, `resolve_queue` items fill gaps
  in the log-derived queue, and `problems`/`still_open_proposed` are never served.
- They're not rewritten, so the original assessment stays intact. If they disagree with the log,
  `lc-log.json` wins.

## Current batch (`data/current_batch.json`)
**Why:** a batch should stay on screen until you've worked through it (user request 2026-12-08). Before, it was
replaced by every click on *Start today's batch*, and "attempted" was only a checkbox in the browser.
- **Storage:** `{date, created_ts, items, notes, reminder}` in `data/current_batch.json` (git-ignored, atomic write).
- **Done = logged:** an item is done once an entry for the same problem (any name variant, via `normalize_slug`)
  is logged at or after `created_ts`. Earlier attempts (for example the miss that made it a re-solve) don't count.
- **Lifecycle:** while any item isn't logged, `POST /api/batch` returns 409. Today shows *Continue batch · x/N logged*.
  When all are logged, Today shows *Start next batch*.
- **Migration:** a batch saved by an older version in `app_state.last_batch` is picked up once, with
  `created_ts` = start of its date.

## First-run setup (`bootstrap.py`)
`./run.sh` runs `python -m app.bootstrap <data dir>` before starting the server, so a fresh clone works with
one command. It creates **only missing** files and never overwrites:
| File | Created as |
|---|---|
| `lc-log.json` | a copy of `lc-log.example.json` (empty log, `startLow` 1600) |
| `lc-coach-log.json` | `{"meta": {"band": [startLow, startLow+150]}}`; focus is then seeded from pattern ratings |
| `zerotrac_ratings.json` | downloaded once from the public zerotrac dataset (`data.json`), converted to `[{rating, title, slug}]` |
| `lc_catalog.json` | LeetCode problem list (`catalog.py`); re-downloaded when older than 30 days; failure only warns |
| `company_freq.json` | big-tech frequencies blended from 2 GitHub repos (`heat.py`); re-downloaded when older than 30 days; failure only warns |
| `lld_bank.json` | OOD problem bank (`lld.py`, GPL-3.0 source, local only); built once when missing; failure only warns (OOD mocks then use report questions) |
- **External call:** one GET to `raw.githubusercontent.com` with a generic User-Agent; no user data is sent.
- **Failure:** a failed download, or one with < 500 problems, stops `run.sh` with a clear message and writes no
  ratings file. Rerun when online.

## Logo
`static/logo.svg` (a rising step line toward a target dot) is used as the nav brand and the favicon.

## Testing
`pytest` from `lc-coach-kit/`. Synthetic fixtures (`tests/conftest.py`); real-data sanity tests copy
the private files into a tmp dir and skip when absent, so a public clone passes.
