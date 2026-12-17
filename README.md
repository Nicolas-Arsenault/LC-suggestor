<p align="center"><img src="lc-coach-kit/static/logo.svg" width="64" height="64" alt="LC Coach logo"></p>

<h1 align="center">LC Coach</h1>
<p align="center">A local LeetCode coach that tells you what to practice next for big-tech interviews.</p>

## Quick start
```bash
git clone https://github.com/Nicolas-Arsenault/LC-suggestor.git && cd LC-suggestor/lc-coach-kit && ./run.sh
```
Then open **http://127.0.0.1:8000**. Needs Python 3.12+.

The first run sets up a virtualenv, installs dependencies, creates an empty practice log and downloads public
LeetCode problem ratings ([zerotrac](https://github.com/zerotrac/leetcode_problem_rating)) once.
It also downloads big-tech company question frequencies
([liquidslr/leetcode-company-wise-problems](https://github.com/liquidslr/leetcode-company-wise-problems) and
[snehasishroy/leetcode-companywise-interview-questions](https://github.com/snehasishroy/leetcode-companywise-interview-questions),
blended) and refreshes them monthly, together with LeetCode's public problem list. Everything stays on your machine.

| Today | Batch | Progress |
|---|---|---|
| ![Today](lc-coach-kit/docs/screenshots/today.png) | ![Batch](lc-coach-kit/docs/screenshots/batch.png) | ![Progress](lc-coach-kit/docs/screenshots/progress.png) |

<sub>Screenshots use made-up demo data.</sub>

**What it does:**
- picks daily batches of problems
- rates each pattern and keeps you on the one that matters most for interviews
- schedules spaced re-solves of your misses
- parses your plain-words solve reports into log entries (optional, via the Claude Code CLI)
- pushes toward LeetCode's Knight badge: shorter daily batches, timed solves and a contest log

## Privacy: what is (not) in this repo
The repo is public. Personal data and the original coaching-kit prompts are **git-ignored**
and live only on your machine (see `.gitignore`):
- `lc-coach-kit/data/*.json` (your tracker `lc-log.json`, `lc-coach-log.json`, the ratings dump),
  except the blank template `lc-coach-kit/data/lc-log.example.json`.
  This includes the downloaded big-tech frequencies `company_freq.json`, which are never redistributed.
- `lc-coach-kit/data/*.md`, `SPEC.md`, `build_prompt.md`, the kit `README.md`
- `lc-coach-kit/data/backups/`

`./run.sh` creates missing data files on first run (`app/bootstrap.py`) and never overwrites existing ones.

## More run options
```bash
cd lc-coach-kit
./run.sh            # creates .venv on first run, installs deps, serves http://127.0.0.1:8000
./run.sh 9000       # another port
LC_DATA_DIR=/path/to/copy ./run.sh   # run against a copy of the data instead of ./data
```
**Claude Code CLI:** free-text logging and focus picks shell out to `claude -p` (your subscription, no API key).
Without the CLI the app still works (form + random picks). Optional: `LC_CLAUDE_MODEL=<model> ./run.sh` to use a cheaper model.

**Topic tags (automatic, external):** the app fetches LeetCode topic tags for problems near your band in the
background (1 request/second, cached in `data/tags_cache.json`; stops if LeetCode rate-limits it). Tags make focus
picks precise and filter exotic topics. Turn it off with `LC_AUTO_TAGS=0 ./run.sh`.

**Big-tech frequencies (automatic, external):** `./run.sh` downloads which problems Google, Meta, Amazon, Microsoft
and 16 other big-tech companies asked, by recency (last 30 days counts most). It does this when the copy is missing or
older than 30 days, and caches it in `data/company_freq.json`. Two public repos are blended, and a much older one
counts half, so one stale or wrong source can't skew it. If one of them fails, the other is used. Batches prefer problems big tech asked recently, and the
focus choice uses how often each pattern is asked. If the download fails, the built-in frequencies are used.
Refresh by hand: `.venv/bin/python -m app.heat data --force`.

**Classic problems get estimated ratings:** zerotrac rates contest problems only, so classics like LRU Cache had no
rating and were never served. The app estimates a rating for the ~600 unrated problems big tech asks. It starts from
difficulty + acceptance rate, then the Claude CLI refines it in the background (turn that off with
`LC_AUTO_ESTIMATES=0`). The final rating blends both, and is accurate to about ±130, measured on problems Claude
can't have memorized (`.venv/bin/python -m app.estimate --benchmark` re-measures it). Estimated ratings show as
`~1720`. They never go into your log, and attempts on them count at 0.7 weight in pattern ratings.

**Every problem is classified (Claude CLI, background):** into a pattern and one of ~100 subpatterns (e.g. Heap ›
Two heaps). Your ratings follow what each problem actually drills, not the topics you happened to type. The Log
form shows the classification and lets you correct it. There's a new pattern, *Ad-hoc / observation*, for problems
with no named technique (core from band top 1750). Turn the classifier off with `LC_AUTO_CLASSIFY=0`.

**Speed counts:** a clean solve over the interview time budget (20 min below 1800, 30 min from 1800) scores 0.75
instead of 1. Log your minutes.

**Coverage:** a pattern passes only when its key subpatterns (the variants big tech asks most, covering 80% of its
asks) each have a clean, on-time cold solve in the last 45 days. Focus problems aim at the missing ones first, and a
pattern you haven't touched in 3 weeks gets a maintenance problem. Progress shows the checklist.

**One number for readiness:** Today shows ≈ how many recent big-tech questions rated 1600–2000 you'd solve clean.
It's computed from your pattern ratings and coverage, weighted by how often and how recently each question was
asked. When a focus pattern passes, or after 10 attempts / 7 days on it, the next focus is the one whose practice
would raise that number most.

**The bar (band):**
- **Moves up** when your recent solve rate on problems at the band's level is ≥ 50%. It's weighted by how often each
  pattern is asked and spread over most patterns: at least 15 attempts, partial credit for messy or slow solves.
- **Drops** only when your pattern ratings say so (median more than 50 below the band). Missing problems at your
  edge is expected and never lowers it.

**Tell it how it felt:** easy / ok / hard / struggled. A struggled solve counts less and doesn't tick off the
subpattern. Each batch also includes one new problem from your newest weak spot (a recent miss or struggle):
easier if you didn't recognise the pattern, the same level if it was bugs or speed.

**Import your LeetCode history:** on Progress → *Import LeetCode history*, paste your `LEETCODE_SESSION` and
`csrftoken` cookies (DevTools → Application → Cookies → leetcode.com). They're your login, so they're used for that
import only and never saved. Every problem you've solved counts as light evidence: it gives untested patterns a
starting rating instead of the band floor, but never counts as an attempt, coverage or toward the bar. Duplicates
of logged problems are ignored.

**Does it work?** `tools/simulate.py` runs a synthetic learner for 120 days. The coach leads simpler strategies for
the first ~90 days, then random hot problems catch up (25.6% vs 26.6% at day 120). Details and caveats are in
ARCHITECTURE.md. Premium-only problems are served (`BatchConfig.serve_premium`).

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
All milestones so far are built:
1. storage + import
2. stats
3. decisions
4. re-solve queue
5. batches
6. API + UI
7. Claude CLI
8. debrief (removed 2026-12-08)
9. topic tags
10. readiness + markdown mirror
11. pattern ratings (replace "graduated": continuous, interview-weighted focus)
12. one-command setup + logo
13. batch stays until logged; automatic tags
14. goal 1800–2000, interview-type only
15. big-tech heat: recency-weighted company frequencies drive batches and focus
16. LeetCode catalog + estimated ratings: classic interview problems can be served
17. measured, calibrated estimates (±130)
18. subpattern taxonomy + CLI classification drive ratings and focus picks
19. time-aware scoring + subpattern coverage gate passing; maintenance slot
20. expected readiness (% of big-tech questions you'd clean-solve) drives focus
21. simulation; rating-based band lowering; focus blocks
22. band raises on recent solve rate; "felt" field; weakness slot
23. import LeetCode solved history (light evidence)
24. Knight push: 3 + 2 daily batch, contest log, required minutes

## Daily use
1. **Today** → *Start today's batch*: 3 new problems (focus, mixed and contest, no topics shown) plus up to 2 due
   re-solves, about 2 hours.
   The batch stays (saved in `data/current_batch.json`) until you've logged every problem in it; then *Start next batch*.
2. Solve cold, using the pre-code gate and the trace ritual (shown under the batch).
3. **Log** from a batch row. Describe it in plain words (the CLI fills the form) or *enter manually*, then **Save**.
   On a miss the re-solve is scheduled (3d → 7d → 16d). Minutes are required for new problems.
4. **Progress**: readiness checklist, pattern ratings, weaknesses, queue, entries (edit/delete),
   and topic tag status.

**Knight push (on by default).** LeetCode's Knight badge goes to the top 25% of contest ratings, roughly 1850, and only
live contests move that rating.
- **Contest days:** do the contest instead of the batch, then log it on **Contest**: which questions you solved,
  minutes, wrong attempts, and your new rating (you can add it later).
- **The next day** starts with the first question you didn't solve.
- **Today** shows your rating against the approximate cutoff and reminds you after 7 days without a live contest.
- Contest results don't change your pattern ratings or band.
- To go back to 6-problem interview batches, set `KnightConfig.enabled = False` in `app/config.py`. Your starting
  rating and the cutoff are set there too.

**How focus and band move.** Every pattern has a rating on the problem-rating scale, from your results
(harder problems and recent attempts count more; old pre-app history counts half). A pattern *passes* the band
when it's rated at the band's top with ≥ 5 attempts and its most-asked subpatterns are covered.
- Focus = the pattern whose practice would raise your expected big-tech readiness most. It stays until it passes
  or for 10 attempts / 7 days; focus problems are served at that pattern's own level.
- Patterns can slip below the bar again and come back into focus. Nothing is ever "done".
- The band rises by 100 when your recent solve rate at the band's level is ≥ 50%. That's weighted by interview
  frequency, over patterns holding ≥ 60% of that weight, with ≥ 15 attempts since the last change. It never rises
  into a band where it would immediately drop again.
  It drops by 100 when your median pattern rating is more than 50 below the band.
Decisions apply automatically and always show why.

**Goal: interview problems up to 1800–2000.** Past big-tech ready (1700–1800) the band keeps climbing, on interview-type
problems only: DP variants and shortest paths join the core patterns once the band passes 1800, while
competitive-only topics (segment/Fenwick trees, string algorithms, …) are filtered out.
Tick **Timed mock** when logging a mock interview.

**Mock interviews (twice a week, optional).** Open **Mock**, optionally pick a company, and *Start mock*.
- **The round:** ask clarifying questions out loud, talk through your approach, then code while thinking out loud.
  Nothing runs, as in a real round. Then answer 2 spoken follow-ups.
- **Problems:** real past interview questions, picked by recent company frequency and boosted by interview reports
  mined from LeetCode Discuss, at your band and aimed at your weak patterns. The follow-ups come from those reports
  first. They come from the same problem pool as batches, premium and design problems included. A premium
  statement opens on LeetCode, and problems without hidden tests are judged by reading your code.
- **Did a mock with a person?** *Log it* on the Mock page. It counts toward the 2 a week, and you can *Skip this
  week*.
- **The report:** hidden tests, timings, a 1–4 score on Communication / Problem solving / Coding / Verification with
  quoted evidence, a verdict, and 3 fixes. Then *Log this mock*. Progress graphs readiness % over time and your mock
  scores.
- **One-time setup:**
  ```bash
  brew install whisper-cpp ffmpeg
  .venv/bin/python -m app.speech --install-model   # 466 MB speech model, local only
  .venv/bin/python -m app.lcdataset                # problem statements + hidden tests (37 MB)
  ```
- **Interview reports:** all 2,035 posts read (2026-12-09). `./run.sh` refreshes them weekly, or run
  `.venv/bin/python -m app.reports` (safe to stop and rerun; progress is saved every 8 posts).
- **Privacy:** audio stays on your Mac and is deleted after transcription. `LC_AUTO_REPORTS=0` stops the weekly
  Discuss refresh.

**OOD / low-level design mocks (once a week, optional).** On **Mock**, switch to *OOD / low-level design* (Amazon,
Microsoft, Uber and Salesforce run these rounds).
- **The round (50 min):** you get one line, e.g. "Design a parking lot.", and the requirements are vague on purpose.
  Ask about actors, use cases and constraints out loud. The interviewer answers from a hidden spec but never
  volunteers it. Then write the core classes in Python while explaining your choices, and answer 2 follow-ups about
  extending the design.
- **Problems:** 33 classic problems from
  [awesome-low-level-design](https://github.com/ashishps1/awesome-low-level-design), plus questions that LeetCode
  Discuss interview reports name at least twice. Picks are weighted by how often reports mention them (for your
  company, if you picked one).
- **The report:** whether your code parses and which classes and relationships it has (nothing runs). Each of your
  interviewer's requirements is marked covered, partial or missed. A 1–4 score on Requirements / Object modeling /
  Design quality / Code / Communication ([rubric](lc-coach-kit/docs/ood_rubric.md)), then one reference design to
  compare with. OOD scores have their own Progress chart and don't count toward coding readiness.
- **Setup:** none. `./run.sh` downloads the problem bank (GPL-3.0, kept local in git-ignored `data/`, never
  committed). Rebuild it with `.venv/bin/python -m app.lld --force`.

Design details, decisions and failure modes: [`lc-coach-kit/docs/ARCHITECTURE.md`](lc-coach-kit/docs/ARCHITECTURE.md).
