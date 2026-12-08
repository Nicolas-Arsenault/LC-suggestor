# LC Suggestor — local LeetCode coaching tool

A local, single-user tool that picks weakness-weighted LeetCode practice batches, tracks
patterns, schedules spaced re-solves, and runs AI debriefs via the Claude Code CLI.
It is being built in small milestones — see **Status** below.

## Privacy: what is (not) in this repo
The repo is public. Personal data and the original coaching-kit prompts are **git-ignored**
and live only on your machine (see `.gitignore`):
- `lc-coach-kit/data/*.json` (your tracker `lc-log.json`, `lc-coach-log.json`, the ratings dump),
  except the blank template `lc-coach-kit/data/lc-log.example.json`
- `lc-coach-kit/data/*.md`, `SPEC.md`, `build_prompt.md`, the kit `README.md`
- `lc-coach-kit/data/backups/`

To start fresh, copy the template: `cp lc-coach-kit/data/lc-log.example.json lc-coach-kit/data/lc-log.json`.

## Run
```bash
cd lc-coach-kit
./run.sh            # creates .venv on first run, installs deps, serves http://127.0.0.1:8000
./run.sh 9000       # another port
LC_DATA_DIR=/path/to/copy ./run.sh   # run against a copy of the data instead of ./data
```
**Claude Code CLI:** free-text logging and focus picks shell out to `claude -p` (your subscription, no API key).
Without the CLI the app still works (form + random picks). Optional: `LC_CLAUDE_MODEL=<model> ./run.sh` to use a cheaper model.

**Topic tags (optional, external):** Progress → *Fetch topic tags* pulls LeetCode tags for problems near your
band (1 req/s, background, cached in `data/tags_cache.json`). It makes focus picks precise and filters exotic topics.

Open the URL: **Today** → *Start today's batch* → solve → **Log** → **Progress**.

## Setup & tests
```bash
cd lc-coach-kit
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/pytest -q
```
Tests use synthetic fixtures in a temp dir and never touch `data/`. A few "real-data sanity"
tests run against a temp *copy* of your private `data/` files and are skipped when absent.

**CI:** `.github/workflows/ci.yml` runs `pytest` on Python 3.12 and 3.14 for every pull request
and every push to `main`. The private data isn't in the repo, so the real-data tests are skipped in CI.
There is no CD step: this is a local app with no deploy target.

## Where state lives
- `lc-coach-kit/data/lc-log.json` — **canonical history** (schema: version 1, `settings`, `entries`).
  Written atomically; backed up once per day to `data/backups/lc-log.<date>.json` before writes.
- `settings.statsSinceTs` (optional, epoch ms) in `lc-log.json`: entries before it are **history** (used for
  spaced re-solves and no-repeats only); stats and decisions count only entries from then on.
- `lc-coach-kit/data/lc-coach-log.json` — derived cache; if it disagrees with `lc-log.json`, the log wins.

## Status
All 10 milestones are built:
1. storage + import
2. stats
3. decisions
4. re-solve queue
5. batches
6. API + UI
7. Claude CLI
8. debrief
9. topic tags
10. readiness + markdown mirror
11. pattern ratings (replace "graduated": continuous, interview-weighted focus)

## Daily use
1. **Today** → *Start today's batch*: 6 new problems (4 focus + 2 mixed, no topics shown) plus up to 2 due re-solves.
2. Solve cold, using the pre-code gate and the trace ritual (shown under the batch).
3. **Log** from a batch row. Describe it in plain words (the CLI fills the form) or *enter manually*, then **Save**.
   On a miss the re-solve is scheduled (3d → 7d → 16d).
4. Stuck? **Debrief**: paste your code and where you got stuck. Optionally add the new reframe to your library.
5. **Progress**: readiness checklist, pattern ratings, weaknesses, queue, entries (edit/delete),
   and topic tags (optional fetch).

**How focus and band move.** Every pattern has a rating on the problem-rating scale, from your results
(harder problems and recent attempts count more; old pre-app history counts half). A pattern *passes* the band
when it's rated at the band's top with ≥ 5 attempts.
- Focus = the pattern where improving pays off most in interviews (gap to the bar × how often it's asked).
  It stays until it passes; focus problems are served at that pattern's own level.
- Patterns can slip below the bar again and come back into focus. Nothing is ever "done".
- When every core pattern passes (and you've done 10 cold problems at this band), the band rises by 100.
  It drops by 100 if fewer than 35% of your last 12 cold attempts are clean.
Decisions apply automatically and always show why.
Tick **Timed mock** when logging a mock interview.

Design details, decisions and failure modes: [`lc-coach-kit/docs/ARCHITECTURE.md`](lc-coach-kit/docs/ARCHITECTURE.md).
