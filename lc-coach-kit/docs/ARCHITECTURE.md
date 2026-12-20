# Architecture & decisions

Governing rules come from the (private) kit spec: compute all stats locally, append to the
existing `lc-log.json` schema without inventing fields, and never send the whole log to the LLM.

## Modules
| Module | Purpose |
|---|---|
| `app/config.py` | `DataPaths` (all file locations rooted at one data dir, so tests use tmp dirs); tunables. |
| `app/store.py` | Load/validate/save `lc-log.json`; atomic writes; daily backup; merge-import. |
| `app/patterns.py` | Ratings index, `normalize_slug`, topic → pattern mapping. |
| `app/state.py` | App state that can't be derived from the log (served problems, archived re-solves, this week's explore), stored in `lc-coach-log.json` → `app_state`. |
| `app/settings.py` | Your settings (`data/settings.json`): level, biweekly date, virtual skip; the effective level. |
| `app/queue.py` | Spaced re-solve queue over ALL entries (history + live): 3d → 7d → 16d → converted; value triage and archive. |
| `app/checklist.py` | Coverage checklist (`data/checklist.json`): seeded from the taxonomy, editable, never / once / practised per subpattern. |
| `app/explore.py` | Explore suggestion: one checklist item a week (contest misses → never → once), one problem at a time at your level. |
| `app/plan.py` | Weekly plan: Saturday weekly + biweekly, Wednesday virtual, 48 h upsolve, ticked from the contest log. |
| `app/problems.py` | Problem filters: contest-only tags out, tag → pattern map, a problem's patterns. |
| `app/contests.py` | Contest log v2 (`data/contests.json`): validation, v1→v2 migration, re-solve seeds for every unsolved question, upsolve status, subpattern tags, monthly summary, Knight summary. |
| `app/service.py` | `Coach`: the only read-modify-write path (lock → load → validate → save → re-decide → save state). |
| `app/main.py` | FastAPI routes (thin) + static UI; `create_app(paths)`; `LC_DATA_DIR` env. |
| `static/` | Plain HTML/CSS/JS UI (hash routes: today, log, progress, entries, contest). |
| `app/llm.py` | Claude Code CLI wrapper (`claude -p … --output-format json --json-schema`), free-text parsing, classification. |
| `app/tags.py` | Automatic, rate-limited background fetch of LeetCode topic tags → `data/tags_cache.json`. |
| `app/catalog.py` | LeetCode problem list (difficulty, acceptance, premium, tags) in ~42 paged requests. |
| `app/taxonomy.py` | Pattern → subpattern table (the variants big tech asks); subpattern labels double as log topics. |
| `app/classify.py` | Claude CLI classifies problems into (pattern, subpattern), cached; background job. |
| `app/lc_profile.py` | Imports the problems you've solved on LeetCode (session cookie, never stored) into `data/lc_solved.json`. |
| `app/dashboard_md.py` | Regenerates `data/lc-coach-log.md` after every change. |
| `app/bootstrap.py` | First-run setup for `./run.sh`: creates missing data files, downloads public ratings once. |
| `app/stats.py` | History/live split at the baseline; pure local stats: cold/cold-clean, trailing rate, buckets, per-topic rates. |

## Scope since 2026-12-19: log + spaced repetition + contests (user decision)
The user narrowed the app: *"I just want to keep the logging + spaced repetition and suggestion on problems based on
unexplored patterns once in a while with a little problem suggestion"* and *"I manage which problems I solve, but for
the problems you suggest it should be around my level"*. Big-tech frequency data: *"Remove it"*.

**Kept:** the problem log, the spaced re-solve queue, the contest log (v2), topic tags, classification, the LeetCode
catalog, the history import, the free-text log parser and the Markdown mirror.

**Removed on 2026-12-19 (PR "remove the suggestion engine"):**
| Removed | What it did |
|---|---|
| `batch.py`, `/api/batch`, the Batch page, `data/current_batch.json` | daily batches: focus / tail / contest slots aimed at a fitted 50% solve chance, source mix |
| `decisions.py`, band and focus in `state.py` | band raise / lower / hold and the sticky focus pattern |
| `skill.py`, `expected.py`, `readiness.py`, `coverage.py` | pattern ratings, expected readiness, the 4 big-tech readiness checks, key-subpattern coverage |
| `heat.py`, `data/company_freq.json` | big-tech frequency data and its batch boost |
| `estimate.py`, `data/estimated_ratings.json`, `data/estimate_calibration.json` | estimated ratings for unrated problems |
| `reports.py`, `data/interview_reports.json` | mined interview reports as a batch source |
| `tools/simulate.py`, `tools/diagnose.py`, `/api/progress/history` | the learner simulation, queue-flow diagnosis, readiness over time |
| `llm.pick_focus`, `llm.estimate_ratings`, `llm.extract_reports` | the CLI calls those features used |

- **Data:** nothing is deleted. The files above stay on disk, unread; delete them by hand if you like. Old
  `app_state` keys (band, focus, histories, `last_batch`) are ignored on load and kept on save.
- **What replaces the batch:** you pick your own problems. Today shows the contest rating, the upsolve list and
  the 3 most valuable due re-solves. Today also shows the week's plan, one explore suggestion and the coverage totals; the checklist is on Progress.
- **The problem filters** (`DROP_TAGS`, `KEEP_OVERRIDE`, `TAG_TO_PATTERN`, `patterns_of`, `is_interview_class`)
  moved from `batch.py` to `problems.py`, for the explore suggestion.

## Coverage checklist (`checklist.py`, `data/checklist.json`; user decision 2026-12-19)
**Why:** the "upgrade prompt" asked for a subpattern checklist so no topic is missed: never / once / practised.
- **File:** `{version: 1, items: [{id, pattern, label, hidden}]}`, git-ignored, written atomically.
  - Missing → the 100 taxonomy subpatterns (`checklist.seed`); nothing is written until your first edit.
  - Subpatterns added to the taxonomy later are appended on load (`checklist.sync`); a clash with one of your
    labels gets " (taxonomy)". Items are never dropped.
- **Edits** (`POST /api/checklist`, one at a time): **add** your own item (id `custom/<slug of label>`, under a
  pattern or "Your own"), **rename** any item, **hide / unhide** any item. Labels are unique, case-insensitive,
  at most 60 characters. There's no delete: hiding keeps the history readable.
- **Counting** (`Coach.checklist_inputs`, then the pure `checklist.status`):
  - **solved** = distinct problems: solved log entries (any solve, clean or not; misses don't count) by their
    subpatterns (`attempt_pairs`: your picked topic, else the classification), plus any topic typed exactly as an
    item's label (this is how renamed and custom items count), plus questions solved *in* a contest, by their tags.
  - **state:** 0 → never, 1–3 → once, 4+ → practised (`ChecklistConfig.practised_at` = 4, the prompt's "4+").
  - **missed_in_contest:** contest names where a question tagged with the item is unsolved and not upsolved
    (`contests.upsolve_status`). It clears as soon as the re-solve is logged or ticked.
  - Hidden items are listed (dimmed) but left out of every count.
- **Real data (2026-12-19):** 2 practised, 29 once, 69 never: most subpatterns are untouched, which is what the
  coming explore suggestion targets.
- **Limitation:** solves of unclassified problems with only plain topics ("Heap") count for no item until the
  classifier reaches them.

## Explore suggestion (`explore.py`; user decision 2026-12-19)
**Why:** the user picks their own problems, but wants "suggestion on problems based on unexplored patterns once in
a while with a little problem suggestion", "around my level". This is the only suggestion the app makes.
- **The week's item** (chosen the first time Today or `/api/explore` is opened in a week, Monday start):
  1. checklist items with a contest miss (`missed_in_contest`): "missed in Weekly Contest 530"
  2. items never practised: "never practised"
  3. items practised once (1–3 solved): "practised once · 2 solved"
  - Checklist order within a tier. Hidden and practised items are skipped, and so are items without candidates
    (custom items never have any: they aren't classified).
  - Items picked in the last `cooldown_weeks` = 4 weeks go last, so weeks rotate even when you skip.
- **One problem at a time, up to `per_week` = 4 a week.** The next appears once the current one is logged (an
  entry for that problem dated on or after the suggestion). *Skip* marks it skipped: it never returns and doesn't
  count. When the item runs out mid-week, the next ranked item takes over (`explore.tried`).
- **Candidates:** classified into the item's subpattern; contest rating within level ± 100 (`window`), else ± 200
  once (`wide_window`); never attempted (not in your log, not in your imported LeetCode solves, never shown before);
  `problems.is_interview_class` (contest-only topics such as segment trees out); likes / (likes + dislikes) ≥ 0.5
  from the catalog when it has votes (the prompt's "bad descriptions" filter). Premium problems are allowed (the
  user has Premium). Order: nearest to your level, then better liked, then slug.
- **State:** `app_state.explore` (see *`state.py`*). Shown problems go into `served` as `explore`.
- **After logging:** the problem is a normal log entry; a miss enters the re-solve queue like any other.
- **Real data (2026-12-19, level 1500):** the first pick was "In-place index marking" (one candidate at ±200);
  after skipping it, "Matrix traversal" gave Rotating the Box (1537) and others. About 5 ms a call.

## Weekly plan (`plan.py`; user decision 2026-12-19)
**Why:** the prompt asked for a weekly plan around 2 contests a week and upsolving within 48 hours.
- **Days** (Monday → Sunday, `PlanConfig`; weekday numbers Monday = 0):
  - **Saturday:** weekly contest; also the biweekly every 14 days from the anchor. In the Americas both happen on
    Saturday (weekly Sunday 02:30 UTC, biweekly Saturday 14:30 UTC).
  - **Wednesday:** a virtual contest, so the week has 2 contests. Dropped on biweekly weeks while
    `skip_virtual_on_biweekly` (setting, default true).
  - **Saturday + `upsolve_days` (Monday):** "Upsolve Sat's contest(s)".
  - Other days: "Re-solves + your practice".
- **Biweekly anchor**, in order: `settings.biweekly_anchor` → the latest logged biweekly contest →
  `PlanConfig.biweekly_anchor` = 2023-03-18 (Biweekly Contest 100). **That default date is from memory and not
  verified**; Today's `why` says when it's in use. Log one biweekly contest, or set the date on Progress → Data,
  to fix it for good.
- **Done ticks** (from `contests.json`): a weekly/biweekly logged on the plan date or the day after
  (`contest_slack_days` = 1, a Saturday-night contest logged on Sunday); a virtual logged any day of that week; an
  upsolve once that Saturday's logged contests have no open question (no logged contest → not done).

## Your level (`settings.py`, `data/settings.json`)
The level is what suggestions aim at. The app never estimates it (user: "you don't manage that").
- **Effective level:** the value you set on Progress → Data → *Your level*; else the latest live contest
  `rating_after`; else `KnightConfig.start_rating` (1500). `GET /api/settings` returns
  `{settings, effective_level: {level, source: you|contest|start, stored}}`.
- **Setting it:** `PUT /api/settings {"level": int | null}`. Allowed range 800–3500 (`settings.LEVEL_RANGE`);
  `null` follows your contest rating again. Unknown keys, booleans and out-of-range values → 422; nothing is written.
- **Effect:** topic tags and classification fetch problems within ±200 of the level (`service.NEAR_LEVEL`).
  A level change starts both background jobs.
- **File:** `data/settings.json` = `{level, biweekly_anchor, skip_virtual_on_biweekly}` (the last two are for
  the weekly plan; anchor must be a real `YYYY-MM-DD` date or null, skip a boolean), written atomically; a missing
  file means the defaults.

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
- History feeds the re-solve queue (milestone 4) only. Stats use
  `stats.live_entries(log)` only. With no key set, everything is live.
- The key must be an int when present; `validate_log` rejects anything else.
- Real log on 2026-12-07: the live file was replaced by a user-supplied merged history (72 entries = the original 62
  + 10 accurate recent entries). This replaced an earlier stop-gap import of 9 entries rebuilt from `lc-coach-log.json`.
  `statsSinceTs` was set to that moment, so all 72 are history: they feed the queue, not the stats. Backups are in `data/backups/` (one per step).

## `state.py`
- **Storage:** `lc-coach-log.json` → `app_state`. Every other key in that file is preserved, and writes are atomic.
- **Fields (since 2026-12-19):** `served` (slug → where it came from, e.g. `contest`; served problems are never
  suggested as new) and `archived` (slug → `{date}`, low-value re-solves set aside; see *`queue.py`*).
- **Old files:** keys of earlier versions (band, focus, histories, `last_batch`, …) are ignored on load and kept
  on save, so nothing on disk is lost and an older app version could still read the file.
- **Missing file or key:** an empty state. Wrong types (`served`/`archived` not objects) raise `StoreError`.

## Contests (`config.KnightConfig`, `contests.py`; Knight goal since 2026-12-17)
**Why:** the user wants LeetCode's Knight badge (rating ~1850) at ~2 h a day with 2 contests a week plus upsolving.
- **Contest log v2** (`data/contests.json`, git-ignored; user decision 2026-12-19, from the "upgrade prompt"):
  - **Per contest:** date, name, type `weekly | biweekly | virtual` (weekly/biweekly = live, rated), rating before and
    after (live only). Rating before left empty → the previous live contest's rating after.
  - **Per question (Q1–Q4):** link, solved in the contest, minutes, wrong attempts, miss reason, up to 3 subpattern
    tags (taxonomy ids), and upsolved (+ date).
  - **Every** unsolved question needs its link and is due the next day as a re-solve (`contests.seed_items`, source
    `contest`). Before v2 only the first unsolved one was. A log entry on or after the contest date takes over from
    the seed; an older one doesn't.
  - **Upsolved** = ticked by hand (`PATCH /api/contests/{id}/questions/{n}`), or a solved lc-log entry for the
    question on/after the contest date (`contests.upsolve_status`, derived at view time, so logging the re-solve is
    enough). The upsolve list shows each open question with its deadline, contest date + `KnightConfig.upsolve_days`
    (2, the prompt's "within 48 hours").
  - **Tags:** `POST /api/contests/suggest-tags {url}` returns the problem's classification from the cache, else one
    Claude CLI call (`llm.classify_problems`). Nothing is saved until the user confirms in the form. Without the CLI
    the endpoint answers 503 and tags are picked by hand.
  - **Monthly summary** (`contests.monthly`): contests (rated), average rating change over live contests with both
    ratings, and Q3 / Q4 solve rates over all of the month's contests, virtual included (same questions).
  - **Migration:** v1 files (kind live/virtual, no tags/upsolve) are upgraded at app start: live → biweekly when the
    name says so, else weekly. The old file is copied to `data/backups/contests.<date>.json` first. An unreadable
    file is left untouched and contest requests answer 422.
  - Linked questions are marked served, so they never return as new problems, even if the contest is deleted.
  - Logging the re-solve afterwards counts like any other `redo` in the queue.
  - Invalid input → 422, and nothing is written.
- **Today** shows the rating against `target_rating` and a reminder after `remind_days` without a live contest.
  **1850 is approximate:** Knight is the top 25% of contest ratings, so the cutoff moves.
- **Log form:** minutes are required for new problems (`core`/`stretch`), not for re-solves, edits or the API.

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
- **Triage (user decision 2026-12-19).** The queue grew faster than it was cleared: on 2026-12-19 there were 41
  queued, 35 stuck at stage 0, and the oldest was due 2026-11-08.
  - **Bug chain:** a *solved* miss tagged `bugs` (the idea was right, only the execution slipped) uses
    `intervals_bugs` = (7,). One clean re-solve after 7 days converts it. An unsolved `bugs` miss keeps the full
    chain. `QueueItem.chain` says which.
  - **Value** (`queue.value`, simplified when the engine was removed): `freshness` (1.5 if the lesson is at most
    `fresh_days` = 7 days old) × reason factor (pattern/state 1.3, slow 1.1, bugs 1.0) × (1 + days overdue /
    `overdue_scale` 30). Big-tech frequency and pattern gaps are gone with the data behind them.
  - **Order** (`queue.triage`): unsolved contest questions first, then value, highest first.
  - **Today shows `QueueConfig.daily_reviews` = 3** (the "3 + 3" decision), the top of that order. Log one and the
    next appears; Progress lists the whole queue.
  - **Archive** (`queue.to_archive`): a due item at least `archive_after_days` = 30 overdue *and* worth less than
    the median due item moves to `state.archived` when Today is built.
    - Contest questions are never archived.
    - Archived items are kept, not deleted, and listed on Progress with a **Restore** button
      (`POST /api/queue/{slug}/restore`; 404 if it isn't archived).
    - Logging the problem again after its archive date also brings it back.
- **Real data (2026-12-07):** 36 queued, 29 due. The backlog is expected because most of the history is unconverted
  misses. Today surfaces 3 due items a day, most valuable first.

## API (`app/main.py` → `app/service.py`)
| Method | Path | Does |
|---|---|---|
| GET | `/api/today` | `knight` (contest summary incl. `history`), `plan` (as `/api/plan`), `explore` (as `/api/explore`), `coverage` (checklist summary), `level` (`{level, source, stored}`), `reviews` (the top `daily_reviews` due re-solves in triage order: `slug, name, url, rating, due, source`), `due_count`, `daily_reviews`, `upsolve` (open contest questions with deadlines) |
| GET | `/api/progress` | buckets (live and history), trailing rate, recent 10, `queue` (due items in triage order, then not-yet-due), `archived` (`slug, name, url, date`), classification status, imported counts, `level`, `settings`, history/live counts |
| GET / PUT | `/api/settings` | `{settings, effective_level}` / `{"level": int \| null}` (see *Your level*); 422 on bad input |
| POST | `/api/queue/{slug}/restore` | bring an archived re-solve back into the queue; 404 if it isn't archived |
| GET / POST | `/api/entries` | list (newest first) / add. The server sets `id`, `ts`, and defaults (`date`=today, cap 30, …); `rating`/`url` come from zerotrac when the name resolves. Returns `{entry, scheduled}`. |
| PUT / DELETE | `/api/entries/{id}` | edit (editable fields only) / delete. 404 for an unknown id. |
| GET / POST | `/api/contests` | Knight summary (incl. `history`), `monthly`, `upsolve` (open questions with deadlines) and the history, each question with derived `upsolved`, `upsolved_date`, `upsolved_by_hand` / log a contest |
| PATCH | `/api/contests/{id}/questions/{n}` | `{upsolved?, upsolved_date?, subpatterns?}` for Q`n`. 404 for an unknown id or n. |
| POST | `/api/contests/suggest-tags` | `{url}` → `{slug, subpatterns, source: cache\|claude}`; 503 without the CLI. Nothing saved. |
| GET / POST | `/api/checklist` | the checklist view (`summary`, `practised_at`, `groups` → `items` with `solved`, `state`, `missed_in_contest`) / one edit: `{op: add, label, pattern}`, `{op: rename, id, label}`, `{op: hide, id, hidden}`. 422 on bad input, 404 for an unknown id; nothing written on error. |
| GET | `/api/explore` | this week's suggestion `{subpattern, label, reason, logged, per_week, problem: {slug, title, rating, url, window} \| null, message}`; advances the weekly state |
| POST | `/api/explore/skip` | skip the open suggestion (it never returns; doesn't count toward the week); 404 when none |
| GET | `/api/plan?week=YYYY-MM-DD` | the plan for that date's week (default: this week); 422 on a bad date |
| GET | `/api/subpatterns` | the taxonomy with ids, for the tag picker |
| PUT | `/api/contests/{id}/rating` | `{rating_after, rating_before?}`: set ratings once LeetCode publishes them (rating_before changes only when sent). 404 for an unknown id. |
| DELETE | `/api/contests/{id}` | remove a contest and its queued questions. 404 for an unknown id. |
| POST | `/api/import` | merge an updated `lc-log.json` copy (de-dupe by id, incoming wins). The baseline is kept. |

Unchanged and documented in their sections: `/api/llm`, `/api/parse-log`, `/api/tags/*`, `/api/classification`,
`/api/import-profile`. Removed 2026-12-19: `/api/batch`, `/api/progress/history`, `/api/reports/mine`.

- **Errors:** `StoreError` → 422 with a message; nothing is written. Unknown fields are rejected.
- **After every add/edit/delete/import:** the Markdown mirror is rewritten and the background classifier starts.
  The response carries, for a non-clean entry, the scheduled re-solve date.
- **Startup:** fails fast on a broken log. Makes a daily backup of `lc-log.json` and `lc-coach-log.json`, and
  migrates `contests.json` to v2 (a broken contests file doesn't stop the app).
- **Caching:** UI responses get `Cache-Control: no-cache` (ETag revalidation), so an upgrade never runs stale JS.

## UI (`static/`)
Follows ui_prompt.md: one 640px column, system font, light/dark via `prefers-color-scheme`, and color used only for
status. Each screen has one primary action.
- **Less text (user decision 2026-12-19):** each line shows one short fact; the explanation sits behind a
  collapsed toggle (`why(...)` in `app.js`, or `more(label, ...)` for a standalone line).
- **Colour (2026-12-19):** the accent is warm orange (`#c2410c` light, `#fb923c` dark; dark buttons use dark text
  for contrast). Green / red / grey are status colours.
- **Today (since 2026-12-19):** Knight (rating → ~target, sparkline once 2+ rated live contests, a reminder after
  `remind_days` without one), the **week strip** (7 day cells, today outlined, ✓ done / ○ to do), the **Upsolve**
  list (only when something is open), **Re-solves**: the 3 most valuable due ones, each with its LeetCode link and
  a **Log** link that prefills the Log form (kind `redo`; "3 of N due shown" when more are due), **Explore**: one
  problem with its reason, `x/4 this week` and *skip*, then the coverage totals and *Log a solve*.
- **Log:** the free-text box (when the Claude CLI is available) → the structured form, primary action **Save**.
- **Progress:**
  - **Activity** heatmap: the last 16 weeks (Monday-first columns), 5-step accent ramp by entries a day; built
    client-side from `/api/entries`. It makes gaps in practice visible.
  - the **Coverage checklist** first: `● practised · ◐ once · ○ never` totals, one collapsed group per pattern
    (`practised/total`, a red "contest miss" when one applies), per item *rename* / *hide*, and an *Add* row
  - weakness buckets (live, or history when there are no live entries yet), trailing cold clean-rate
  - the first 15 of the queue, then the **archived** re-solves with a **Restore** button each
  - recent 10, and a link to **Entries** (edit/delete)
  - a collapsed **Data** section: *Your level* (number input; empty = follow the contest rating), *Weekly plan*
    (biweekly date, skip-virtual checkbox), history import, topic tags
  - Removed 2026-12-19: readiness, pattern rating bars, subpattern coverage, band history, the readiness chart.
- **Charts (`charts.js`, inline SVG, no library; user: "not stick graphs"):** monotone cubic curves (Fritsch–Carlson,
  so a curve never shows a peak or dip the data doesn't have). One series → soft area fill and its latest value at
  the line's end; several series → lines without fill. Hover: a crosshair snaps to the nearest
  date and one tooltip lists every series. A "Table" toggle keeps the numbers readable without hovering.
  - **Contest page:** rating after each live contest, with a dashed "Knight ~target" line; under 2 rated contests,
    a one-line placeholder instead. Below it: the monthly table, the upsolve list, the log form (type, ratings before
    and after, per question a tag picker with "Suggest tags"), and the history with per-question status, "Mark
    upsolved" / "Undo upsolve" and "Tags".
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
- **Bounded context:** each task sends only its own inputs: the user's free text, or up to 30 problems (slug,
  title, difficulty, tags) to classify. Never the log.
- **Free-text logging:** `POST /api/parse-log {text, prefill}` returns a **draft** and never saves.
  - The output is sanitized: enums coerced, ints clamped, topics capped at 3, extra keys dropped. Prefilled
    name/kind/rating/url are kept.
  - The UI shows the filled form, and the user confirms with **Save**.
- **Degradation:** any failure (CLI missing, timeout, non-zero exit, `is_error`, bad JSON) → `LLMError` → HTTP 503.
  - The Log screen falls back to the form and keeps the text as the note.
  - Contest tag suggestions answer 503 and tags are picked by hand.
  - `GET /api/llm` reports availability.
- **Cost note:** one call measured ~4–7s. The CLI's default model was used; `LC_CLAUDE_MODEL` overrides it.

## Debrief (removed 2026-12-08)
The paste-code debrief (`POST /api/debrief`, `POST /api/reframe`, `library.py`, the Debrief tab and the log digest
it used) was removed at the user's request: "it's useless". The private `coaching_method.md` and
`recognition_library.md` files in `data/` are untouched; nothing in the app reads them any more.

## Topic tags (`tags.py`)
- **External call:** automatic (user decision 2026-12-08; it was opt-in before). `Coach.auto_fetch_tags()` starts
  a background fetch of uncached candidates at server start, after every log change and after a level change.
  - **Off switch:** `LC_AUTO_TAGS=0 ./run.sh`. Then Progress shows a *Fetch topic tags* button (manual mode).
  - **No retry after a block:** if LeetCode answers 403/429, auto mode doesn't restart in the same session.
    Progress then shows a *Retry* button.
  - **Tests:** `Coach(auto_tags=False)` is the default, so tests never touch the network. Only `create_app()`'s
    default coach turns it on.
  - Request: `POST https://leetcode.com/graphql` with `question(titleSlug){ topicTags { slug name } }`.
  - Only the public problem slug is sent, with a generic User-Agent and the problem page as Referer.
  - Verified against the live endpoint once (car-fleet → array, stack, sorting, monotonic-stack).
- **What gets fetched:** up to `limit` (auto: 1000; manual default 150, max 1000) unattempted, unserved problems within ±200 of
  your level (see *Your level*), nearest first.
- **How it runs:** in a background thread. `POST /api/tags/fetch` returns immediately (409 if a job is already
  running), and `GET /api/tags/status` reports progress. The UI polls every 2s.
- **Rate limit:** 1 request/second (`TagFetcher.delay`). HTTP 403/429 **stop the job**, so a blocked or
  rate-limited client doesn't keep hammering. Other errors are counted and skipped.
- **Cache:** `data/tags_cache.json` (git-ignored), `{slug: [tag-slug]}`. Merged and written atomically every
  10 results and at the end, so progress survives a stop.
  - A `null` question (unknown slug) is not cached, so it never looks like "known, no tags".
- **Use:** a problem's patterns (`problems.patterns_of`) and the contest-only filter (`problems.DROP_TAGS`), for
  the explore suggestion. Tag → pattern mapping is `problems.TAG_TO_PATTERN`.

## Classification (`taxonomy.py`, `classify.py`) — what each attempt drilled
**Why (user, 2026-12-08):** pattern ratings came only from the topics you typed, so a missing or wrong topic skewed
them. LeetCode tags can't see intervals, ad-hoc observations or any subpattern either.
- **Taxonomy:** every pattern has 1–6 subpatterns (ids `pattern/name`), ~100 in total.
  - New pattern **Ad-hoc / observation**: invariant/parity, contribution counting, constructive, reduce to
    sort/count, simulation shortcut, math-lite.
  - The label of a subpattern is also a valid log topic ("Two heaps" → heap).
  - Changing the table changes `TAXONOMY_VERSION`, which re-classifies everything.
- **Classifier:** `llm.classify_problems`, 30 problems per call, ~19 s per call.
  - Input: slug, title, difficulty and LeetCode tags.
  - Output: 1–2 subpattern ids, constrained by a JSON-schema enum. The prompt says to classify by the core
    insight, use ad-hoc only when no named technique applies, and put intervals under intervals even when
    tagged array/sorting.
- **Background job:** the `Classifier` saves after every chunk and stops after 3 failed calls in a row. It starts
  with the server and after every log change. Off switch: `LC_AUTO_CLASSIFY=0`.
- **Targets, in order:** every logged problem (by slug, or by title for unrated classics), contest questions,
  your imported LeetCode solves, then rated problems within ±200 of your level, nearest first. The cache held
  2,287 problems on 2026-12-19, so only new candidates cost calls.
- **Cache:** `data/classifications.json` holds `{_version, items: {slug: [{subpattern}]}}`. Invalid ids are dropped,
  and an outdated version counts as empty.
- **Real check:** a 30-problem sample of hot problems was all plausible: Meeting Rooms II → overlap count, Find
  Median → two heaps, Sliding Window Maximum → monotonic deque, Koko → binary search on answer.
  `python -m app.classify --check` reports agreement with LeetCode tags, ignoring the catch-all array tag.
- **Attempts:** `Coach.attempt_pairs(entry)` decides what an attempt drilled, in this order:
  1. a subpattern you picked or typed in the Log form
  2. the problem's classification
  3. your plain topics, while the problem isn't classified yet
  - Your old topics don't decide the pattern of a classified problem. You can still override it by picking a
    subpattern.
- **Problems:** a problem's patterns come from its classification first, then its tags
  (`problems.patterns_of(slug, tags, classes)`). That covers intervals and ad-hoc, which have no LeetCode tag.
- **Log form:** "What it drilled" shows the classification (`GET /api/classification?name=&url=`) and a subpattern
  picker grouped by pattern. A pick is saved as a topic; the schema is unchanged.

## Mock interviews (removed 2026-12-19)
**What was removed:** voice coding mocks and OOD / low-level design mocks (`mock.py`, `mock_service.py`), local
speech-to-text (`speech.py`, whisper.cpp), the hidden-test runner (`runner.py`), the LeetCodeDataset and LLD bank
loaders (`lcdataset.py`, `lld.py`), the statement fetcher (`statement.py`), the Mock page (`static/mock.js`),
`/api/mock/*`, `MockConfig`, the rubrics (`docs/mock_rubric.md`, `docs/ood_rubric.md`), the mock score charts, the
"Timed mock" checkbox and the `Mock` meta topic, and readiness criterion 5.

**Why:** user decision: the app's scope is LeetCode only, aimed at Knight and at clearing OAs and coding
interviews. (Batches were removed the same day too; see *Scope since 2026-12-19*.)

**Data:** nothing was lost: no mock was ever finished (`data/mocks` was empty) and no log entry had the `Mock` topic.
A `Mock` topic typed into the log now maps to pattern `other`, like any unknown topic. The local files
`data/models/` (Whisper, ~465 MB), `data/lc_dataset.json`, `data/lld_bank.json` and `data/mocks/` are no longer
read and can be deleted. The design is in git history (before commit "Remove mock interviews").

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
- **Use (since 2026-12-19):** imported slugs are classified, so the coming checklist can show which subpatterns
  you've seen before. They no longer feed ratings (pattern ratings were removed with the engine).
- **Classification:** imported slugs are classified right after your logged problems. The importer starts the
  classifier when it finishes (auto mode).
- **Progress → Data:** "Imported N solved problems (M already in your log)".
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

## Markdown mirror (`dashboard_md.py`)
`data/lc-coach-log.md` is regenerated after every log, edit, delete, import or contest.
- **Contents (since 2026-12-19):** contest rating vs Knight, contests logged, re-solves due, the first 10 of the
  queue and recent attempts. Readiness, pattern ratings and decision history went with the engine.
- **Your original text:** the coach's hand-written version is kept by the startup backup
  (`backups/lc-coach-log.<date>.md`). `ensure_backup` now keeps each file's own extension.
- **Writes:** atomic.

## `lc-coach-log.json` as a cache
The app's live state is `app_state`. The coach's original keys (`pattern_status`, `resolve_queue`, `problems`,
`still_open_proposed`, …) are kept unchanged.
- They're used as **seed and exclusion inputs**: `resolve_queue` items fill gaps in the log-derived queue.
- They're not rewritten, so the original assessment stays intact. If they disagree with the log,
  `lc-log.json` wins.

## First-run setup (`bootstrap.py`)
`./run.sh` runs `python -m app.bootstrap <data dir>` before starting the server, so a fresh clone works with
one command. It creates **only missing** files and never overwrites (`lc-coach-log.json` is no longer created since 2026-12-19; the app runs without it):
| File | Created as |
|---|---|
| `lc-log.json` | a copy of `lc-log.example.json` (empty log, `startLow` 1600) |
| `zerotrac_ratings.json` | downloaded once from the public zerotrac dataset (`data.json`), converted to `[{rating, title, slug}]` |
| `lc_catalog.json` | LeetCode problem list (`catalog.py`); re-downloaded when older than 30 days; failure only warns |
- **External call:** one GET to `raw.githubusercontent.com` with a generic User-Agent; no user data is sent.
- **Failure:** a failed download, or one with < 500 problems, stops `run.sh` with a clear message and writes no
  ratings file. Rerun when online.

## Logo
`static/logo.svg` (a rising step line toward a target dot) is used as the nav brand and the favicon.

## Testing
`pytest` from `lc-coach-kit/`. Synthetic fixtures (`tests/conftest.py`); real-data sanity tests copy
the private files into a tmp dir and skip when absent, so a public clone passes.
