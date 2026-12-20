"""Application service: the only place that reads-modifies-writes the data files.

Every mutating operation runs under one lock (single user, but the browser may fire two
requests) and follows: load → validate → change → save (atomic) → re-evaluate decisions →
apply + save state. HTTP concerns live in main.py; this module is plain Python so it is
directly testable.

Failure modes: StoreError (invalid input / unreadable files) and KeyError (unknown entry id)
propagate to the API layer, which maps them to 422 / 404. Nothing is written on failure.
"""

from __future__ import annotations

import random
import secrets
import string
import threading
from datetime import date, datetime, timedelta
from typing import Callable

from . import batch as batch_mod
from . import reports as reports_mod
from . import catalog, classify, contests, coverage, dashboard_md, expected, lc_profile, decisions, estimate, heat, llm, queue, readiness, stats, store, tags
from . import config as config_mod
from . import skill as skill_mod
from .config import GOAL, DataPaths
from .patterns import PATTERNS, RatingsIndex, core_patterns, normalize_slug, patterns_for_entry
from .taxonomy import SUBPATTERNS, TAXONOMY, explicit_pairs
from .state import CoachState, load_state, make_slot_of, save_state

Clock = Callable[[], datetime]
_ID_ALPHABET = string.ascii_lowercase + string.digits
EDITABLE_FIELDS = ("date", "name", "url", "rating", "kind", "topics", "time", "cap",
                   "wrong", "solved", "hint", "reason", "note", "felt")


class BatchInProgress(Exception):
    """POST /api/batch while the current batch still has unlogged problems (→ HTTP 409)."""


def new_id() -> str:
    """16-char lowercase base36 id, the same shape as the seed log's ids."""
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(16))


class Coach:
    def __init__(self, paths: DataPaths, clock: Clock = datetime.now,
                 focus_picker: batch_mod.FocusPicker | None = None,
                 cli: llm.ClaudeCLI | None = None, tag_fetcher: tags.TagFetcher | None = None,
                 auto_tags: bool = False, auto_estimates: bool = False, auto_classify: bool = False):
        """cli=None disables every LLM feature (tests, or no CLI installed). When a cli is given
        and no explicit focus_picker, batches ask the CLI to pick focus problems.
        auto_tags=True fetches LeetCode topic tags in the background automatically (see
        auto_fetch_tags); off by default so tests never touch the network.
        auto_estimates=True refines estimated ratings with the CLI in the background
        (auto_refine_estimates); off by default so tests never call the CLI."""
        self.auto_tags = auto_tags
        self.auto_estimates = auto_estimates
        self.auto_classify = auto_classify  # background CLI classification (auto_classify_problems)
        self.paths = paths
        self.clock = clock
        self.cli = cli
        self.focus_picker = focus_picker or (self._cli_focus_picker if cli else None)
        self.tag_fetcher = tag_fetcher or tags.TagFetcher(paths.data_dir / "tags_cache.json")
        self.lock = threading.Lock()
        self._heat_cache: tuple[float | None, heat.Heat, dict[str, float]] | None = None
        self._mtime_cache: dict[str, tuple[float | None, object]] = {}
        self.base_index = RatingsIndex.load(paths.ratings)  # zerotrac only
        self.refiner = estimate.EstimateRefiner(paths.estimates)
        self.classifier = classify.Classifier(paths.classifications)
        self.report_miner = reports_mod.ReportMiner(paths.interview_reports, config_mod.HEAT.companies,
                                                    today=self.today)
        self.importer = lc_profile.ProfileImporter(paths.solved, today=self.today,
                                                   on_done=self.auto_classify_problems)
        self.refresh_estimates()
        store.load_log(paths.log)  # fail fast on a broken log before anything else
        store.ensure_backup(paths.log, paths.backups, self.today())
        try:
            contests.migrate_file(paths.contests, paths.backups, self.today())   # v1 → v2, backup first
        except store.StoreError:
            pass   # unreadable contests file: left untouched; contest requests report it (422)
        for extra in (paths.coach_log, self.md_path):
            if extra.exists():  # the md backup keeps the coach's hand-written version
                store.ensure_backup(extra, paths.backups, self.today())

    # ---------- helpers ----------
    @property
    def md_path(self):
        return self.paths.data_dir / "lc-coach-log.md"

    def today(self) -> date:
        return self.clock().date()

    def now_ms(self) -> int:
        return int(self.clock().timestamp() * 1000)

    def _log(self) -> dict:
        return store.load_log(self.paths.log)

    def _baseline(self, log: dict) -> int:
        return log["settings"].get(store.STATS_SINCE_KEY, 0)

    def _coach(self) -> dict:
        return store.load_json(self.paths.coach_log) if self.paths.coach_log.exists() else {}

    def _heat(self) -> tuple[heat.Heat, dict[str, float]]:
        """Big-tech heat + the effective pattern frequency table (heat.py). Reloaded when
        data/company_freq.json changes (mtime); absent file → no boost and the static table."""
        f = self.paths.company_freq
        mtime = f.stat().st_mtime if f.exists() else None
        if self._heat_cache is None or self._heat_cache[0] != mtime:
            h = heat.load(f)
            self._heat_cache = (mtime, h, heat.effective_frequency(h, batch_mod.TAG_TO_PATTERN))
        return self._heat_cache[1], self._heat_cache[2]

    def _freq(self) -> dict[str, float]:
        return self._heat()[1]

    def _cached(self, path, loader):
        """loader(path), re-run only when the file's mtime changes (files written in background)."""
        mtime = path.stat().st_mtime if path.exists() else None
        hit = self._mtime_cache.get(str(path))
        if hit is None or hit[0] != mtime:
            hit = (mtime, loader(path))
            self._mtime_cache[str(path)] = hit
        return hit[1]

    def _catalog(self) -> dict[str, dict]:
        return self._cached(self.paths.catalog, catalog.load)

    def _classes(self) -> dict:
        """slug → [(pattern, subpattern)] from data/classifications.json (classify.py)."""
        return self._cached(self.paths.classifications, classify.load)

    def _slug(self, entry: dict) -> str:
        return normalize_slug(entry["name"], entry["url"], self.index)[0]

    def attempt_pairs(self, entry: dict) -> list[tuple[str, str | None]]:
        """What an attempt drilled, in priority order (user decision 2026-12-08):
        1. a subpattern you typed or picked in the Log form (a taxonomy label topic, e.g. "Two heaps")
        2. the problem's CLI classification
        3. your plain topics (subpattern unknown), while the problem isn't classified yet
        """
        return (explicit_pairs(entry) or self._classes().get(self._slug(entry))
                or [(p, None) for p in patterns_for_entry(entry)])

    def _solved_doc(self) -> dict:
        return self._cached(self.paths.solved, lc_profile.load)

    def _imported(self, log: dict) -> list[tuple[str, float, int | None, list[tuple[str, str | None]]]]:
        """Imported LeetCode solves NOT in the log (the log wins on duplicates), with a rating
        (zerotrac or estimate) and known patterns: (slug, rating, ts, pairs). Unrated or
        unclassifiable/untagged ones are skipped (they can't be weighed)."""
        logged = {self._slug(e) for e in log["entries"]}
        classes, tags_, index = self._classes(), self._tags(), self.index
        out = []
        for slug, rec in self._solved_doc()["solved"].items():
            item = index.by_slug.get(slug)
            if slug in logged or not item:
                continue
            pairs = classes.get(slug) or [(p, None) for p in sorted(batch_mod.patterns_of(slug, tags_, classes) or [])]
            if pairs:
                out.append((slug, float(item["rating"]), rec.get("ts"), pairs))
        return out

    def _rating_of(self, entry: dict) -> float | None:
        """The problem's rating for the time target: logged (zerotrac) rating, else the estimate."""
        if entry["rating"] is not None:
            return float(entry["rating"])
        est = self._estimated_rating(entry)
        return est[0] if est else None

    def _coverage(self, log: dict, today: date | None = None) -> coverage.Coverage:
        """Subpattern coverage over the whole log (coverage.py); key subpatterns from the
        classified big-tech problems' heat. `today` overrides the clock (readiness replay)."""
        key, share = coverage.key_subpatterns(self._classes(), self._heat()[0])
        return coverage.compute(log["entries"], self.attempt_pairs, self._rating_of, today or self.today(), key, share)

    def attempt_patterns(self, entry: dict) -> list[str]:
        out: list[str] = []
        for p, _ in self.attempt_pairs(entry):
            if p not in out:
                out.append(p)
        return out

    def classify_targets(self) -> list[dict]:
        """Problems to classify, most important first: everything you logged, then your imported
        LeetCode solves, then problems big tech
        asked (hottest first), then candidates within ±150 of the band (nearest the bar first)."""
        cat, index = self._catalog(), self.index
        log = self._log()
        out: dict[str, dict] = {}

        def add(slug: str, title: str) -> None:
            if slug in out:
                return
            q = cat.get(slug) or {}
            out[slug] = {"slug": slug, "title": q.get("title") or title,
                         "difficulty": q.get("difficulty", ""), "tags": q.get("tags", [])}
        for e in log["entries"]:
            slug = self._slug(e)
            item = index.by_slug.get(slug)
            add(slug, item["title"] if item else str(e["name"]).split(". ", 1)[-1].strip())
        for s in self._solved_doc()["solved"]:  # imported LeetCode solves next (lc_profile.py)
            add(s, (index.by_slug.get(s) or {}).get("title", s))
        h = self._heat()[0]
        for s in sorted((s for s, q in cat.items() if h.heat.get(s, 0) > 0 and q["difficulty"] != "EASY"),
                        key=lambda s: -h.heat[s]):
            add(s, cat[s]["title"])
        try:
            state = self._state(log)
            lo, hi = state.band[0] - 150, state.band[1] + 150
            near = sorted((x for x in index.by_slug.values() if lo <= x["rating"] <= hi),
                          key=lambda x: abs(x["rating"] - state.band[1]))
            for x in near:
                add(x["slug"], x["title"])
        except store.StoreError:
            pass
        return list(out.values())

    def auto_classify_problems(self) -> bool:
        """Start the background CLI classification of unclassified targets (auto mode + CLI)."""
        if not self.auto_classify or not self.llm_available():
            return False
        return self.classifier.start(self.classify_targets(), lambda items: llm.classify_problems(self.cli, items))

    def classification_view(self, name: str, url: str = "") -> dict:
        """For the Log form: what the problem was classified as, plus the subpattern menu."""
        slug = normalize_slug(name, url, self.index)[0]
        pairs = self._classes().get(slug) or []
        return {"slug": slug, "classified": [{"pattern": p, "pattern_label": PATTERNS.get(p, p),
                                              "subpattern": s, "label": SUBPATTERNS.get(s, "")} for p, s in pairs],
                "menu": [{"pattern": p, "pattern_label": PATTERNS.get(p, p),
                          "subpatterns": [SUBPATTERNS[f"{p}/{n}"] for n, _ in subs]} for p, subs in TAXONOMY.items()]}

    def subpattern_menu(self) -> list[dict]:
        """Every taxonomy subpattern with its id, grouped by pattern (contest tag picker)."""
        return [{"pattern": p, "pattern_label": PATTERNS.get(p, p),
                 "subpatterns": [{"id": f"{p}/{n}", "label": SUBPATTERNS[f"{p}/{n}"]} for n, _ in subs]}
                for p, subs in TAXONOMY.items()]

    def classify_status(self) -> dict:
        return {"classified": len(self._classes()), **self.classifier.status.to_dict()}

    @property
    def index(self) -> RatingsIndex:
        """zerotrac ratings + estimated ratings (flagged "estimated"), see estimate.py."""
        return self._cached(self.paths.estimates,
                            lambda p: estimate.merged_index(self.base_index, estimate.load(p)))

    def refresh_estimates(self) -> bool:
        """Recompute data estimates from the catalog + heat (keeps CLI refinements). Needs the
        catalog; no-op (False) without it. Writes data/estimated_ratings.json only on change."""
        cat = self._catalog()
        if not cat:
            return False
        rated = {s: x["rating"] for s, x in self.base_index.by_slug.items()}
        old = estimate.load(self.paths.estimates)
        new = estimate.refresh(cat, rated, self._heat()[0], old, calibration=self._calibration())
        if new != old:
            store.save_json_atomic(self.paths.estimates, new)
        return True

    def _calibration(self) -> dict:
        return estimate.load_calibration(self.paths.estimate_calibration)

    def _estimated_rating(self, entry: dict) -> tuple[float, float] | None:
        """(estimated rating, attempt weight) of an entry's problem; None when zerotrac-rated or
        unknown. The weight comes from the measured estimate error (estimate.skill_weight)."""
        item = self.index.by_slug.get(normalize_slug(entry["name"], entry["url"], self.index)[0])
        if not item or not item.get("estimated"):
            return None
        return float(item["rating"]), estimate.skill_weight(self._calibration())

    def auto_refine_estimates(self) -> bool:
        """Start the background CLI refinement of data-only estimates (auto mode + CLI available)."""
        if not self.auto_estimates or not self.llm_available():
            return False
        titles = {s: x["title"] for s, x in self.base_index.by_slug.items()}
        rated = {s: x["rating"] for s, x in self.base_index.by_slug.items()}
        anchors = estimate.pick_anchors(rated, titles, self._heat()[0])
        return self.refiner.start(lambda items, anc: llm.estimate_ratings(self.cli, items, anc), anchors)

    def ratings_status(self) -> dict:
        c = estimate.counts(estimate.load(self.paths.estimates))
        cal = self._calibration()
        return {"rated": len(self.base_index.by_slug), **c, "refining": self.refiner.status.to_dict(),
                "accuracy": cal.get("mae"), "accuracy_note": cal.get("note", "")}

    def _state(self, log: dict, today: date | None = None) -> CoachState:
        if not self.paths.coach_log.exists():
            raise store.StoreError("lc-coach-log.json is required to seed band/focus")
        return load_state(self.paths.coach_log, self._baseline(log), log["entries"], today or self.today(),
                          self._freq())

    def _queue(self, log: dict) -> list[queue.QueueItem]:
        seeds = (self._coach().get("resolve_queue") or []) + contests.seed_items(contests.load(self.paths.contests))
        return queue.build_queue(log["entries"], self.index, seeds)

    def _evaluate(self, log: dict, state: CoachState, today: date | None = None) -> decisions.Evaluation:
        cov = self._coverage(log, today)
        problems = self._readiness_problems()
        covered = set(cov.covered)
        return decisions.evaluate(
            state, log["entries"], self._baseline(log), today or self.today(),
            freq=self._freq(), estimated=self._estimated_rating, patterns_of=self.attempt_patterns,
            missing={p: cov.missing(p) for p in cov.key},
            imported=[(r, ts, list(dict.fromkeys(p for p, _ in pairs))) for _, r, ts, pairs in self._imported(log)],
            gains_of=lambda skills: expected.gains(problems, {p: s.rating for p, s in skills.items()},
                                                   covered, cov.key))

    @staticmethod
    def _fallback_patterns(state: CoachState, ev: decisions.Evaluation) -> list[str]:
        """Non-passing core patterns other than the focus, best first (gain, else priority)."""
        cands = [p for p in core_patterns(state.band) if p != state.focus and not ev.skills[p].passing]
        return sorted(cands, key=lambda p: (-ev.gains.get(p, 0.0), -ev.skills[p].priority, p))

    def _readiness_problems(self) -> list[expected.Problem]:
        """Hot big-tech problems rated (zerotrac or estimated) in the goal range, with their primary
        pattern (classification, else LeetCode tags). Rebuilt when any input file changes."""
        files = (self.paths.classifications, self.paths.company_freq, self.paths.estimates, self.paths.catalog)
        stamp = tuple(f.stat().st_mtime if f.exists() else None for f in files)
        hit = self._mtime_cache.get("_readiness")
        if hit and hit[0] == stamp:
            return hit[1]
        h, classes, cat, index = self._heat()[0], self._classes(), self._catalog(), self.index
        lo, hi = expected.EXPECTED.low, expected.EXPECTED.high
        out = []
        for slug, w in h.heat.items():
            item = index.by_slug.get(slug)
            if w <= 0 or not item or not lo <= item["rating"] <= hi:
                continue
            pairs = classes.get(slug)
            if pairs:
                pattern, sub = pairs[0]
            else:
                tagp = [batch_mod.TAG_TO_PATTERN[t] for t in (cat.get(slug, {}).get("tags") or h.topics.get(slug, []))
                        if t in batch_mod.TAG_TO_PATTERN and batch_mod.TAG_TO_PATTERN[t] != "arrays_hashing"]
                if not tagp:
                    continue
                pattern, sub = tagp[0], None
            out.append(expected.Problem(slug, w, float(item["rating"]), pattern, sub))
        self._mtime_cache["_readiness"] = (stamp, out)
        return out

    def expected_readiness(self, log: dict, ev: decisions.Evaluation, today: date | None = None) -> dict:
        """Today/Progress: ≈ share of recent big-tech questions (goal range) you'd clean-solve."""
        problems = self._readiness_problems()
        r = expected.readiness(problems, {p: s.rating for p, s in ev.skills.items()},
                               set(self._coverage(log, today).covered))
        return {"value": None if r is None else round(r * 100), "problems": len(problems),
                "range": [expected.EXPECTED.low, expected.EXPECTED.high]}

    def readiness_history(self, step_days: int = 7) -> list[dict]:
        """Progress graph: expected readiness % replayed at weekly points (from the first logged
        attempt to today). Each point uses only the attempts logged up to that date and that
        date as "today" (recency, coverage windows); imports, ratings data and the band are
        today's, so early points are approximate. Cached until the log or data files change."""
        log = self._log()
        files = (self.paths.log, self.paths.classifications, self.paths.company_freq, self.paths.estimates,
                 self.paths.solved)
        stamp = (tuple(f.stat().st_mtime if f.exists() else None for f in files), self.today())
        hit = self._mtime_cache.get("_readiness_history")
        if hit and hit[0] == stamp:
            return hit[1]
        dates = sorted(e["date"] for e in log["entries"] if e.get("date"))
        out: list[dict] = []
        if dates:
            first, end = date.fromisoformat(dates[0]), self.today()
            points = [first + timedelta(days=i) for i in range(0, (end - first).days + 1, step_days)]
            if not points or points[-1] != end:
                points.append(end)
            # `today` is passed explicitly: never swap self.clock, which other requests and
            # background jobs read concurrently (a swapped clock could date a saved entry wrong).
            for d in points:
                sub_log = dict(log, entries=[e for e in log["entries"] if e.get("date", "") <= d.isoformat()])
                ev = self._evaluate(sub_log, self._state(sub_log, d), d)
                v = self.expected_readiness(sub_log, ev, d)["value"]
                if v is not None:
                    out.append({"date": d.isoformat(), "value": v, "attempts": len(sub_log["entries"])})
        self._mtime_cache["_readiness_history"] = (stamp, out)
        return out

    def _decide_and_save(self, log: dict) -> decisions.Evaluation:
        """Re-evaluate after a change, apply fired decisions, persist state, refresh the md mirror."""
        state = self._state(log)
        ev = self._evaluate(log, state)
        new_state = decisions.apply(state, ev, self.now_ms())
        save_state(self.paths.coach_log, new_state)
        self._write_md(log, new_state)
        self.auto_fetch_tags()        # a band change brings new untagged candidates
        self.auto_classify_problems()  # a new logged problem / band brings unclassified ones
        return ev

    def _readiness(self, log: dict, state: CoachState,
                   ev: decisions.Evaluation | None = None) -> list[readiness.Criterion]:
        ev = ev or self._evaluate(log, state)
        return readiness.evaluate(state, stats.live_entries(log), make_slot_of(state, self.index),
                                  self.today(), ev.skills)

    def _write_md(self, log: dict, state: CoachState) -> None:
        """Regenerate lc-coach-log.md (human-readable mirror)."""
        live = stats.live_entries(log)
        ev = self._evaluate(log, state)
        text = dashboard_md.render(self.today(), state, ev,
                                   stats.trailing_clean_rate(live), self._readiness(log, state, ev),
                                   self._queue(log), log["entries"])
        dashboard_md.write(self.md_path, text)

    # ---------- LLM (Claude Code CLI) ----------
    def llm_available(self) -> bool:
        return bool(self.cli and self.cli.available())

    def _require_cli(self) -> llm.ClaudeCLI:
        if not self.llm_available():
            raise llm.LLMError("Claude Code CLI not available — use the form.")
        return self.cli

    def _cli_focus_picker(self, candidates: list[dict], focus: str, k: int) -> list[str]:
        if not self.llm_available():
            return []
        doc = llm.read_kit_doc(self.paths.data_dir, "interview_class_filter.md", llm.FILTER_FALLBACK)
        return llm.pick_focus(self.cli, candidates, focus, k, doc)

    def parse_log(self, text: str, prefill: dict | None = None) -> dict:
        """Free text → draft entry fields for the user to confirm. Nothing is saved."""
        return llm.parse_free_text(self._require_cli(), text, prefill or {})

    # ---------- read views ----------
    def today_view(self) -> dict:
        log = self._log()
        state = self._state(log)
        ev = self._evaluate(log, state)
        due = [i for i in queue.due_items(self._queue(log), self.today()) if i.slug not in state.archived]
        ready = self._readiness(log, state, ev)
        fs = ev.skills.get(state.focus)
        return {
            "band": state.band,
            "band_message": ev.band.message,
            "band_headline": ev.band.headline,
            "band_action": ev.band.action,
            "goal": {"band": [GOAL.target_low, GOAL.target_high],
                     "to_go": max(0, GOAL.target_high - state.band[1])},
            "knight": contests.summary(contests.load(self.paths.contests), self.today(), config_mod.KNIGHT),
            "focus": state.focus,
            "focus_label": PATTERNS.get(state.focus, state.focus),
            "focus_message": ev.focus.message,
            "focus_rating": round(fs.rating) if fs else None,
            "focus_bar": state.band[1],
            "focus_why": ev.choice.why,
            "due_count": len(due),
            "resolves_per_batch": (config_mod.PUSH_BATCH if config_mod.KNIGHT.enabled else config_mod.BATCH).max_resolves,
            "batch": self._batch_summary(log, state),
            "expected": self.expected_readiness(log, ev),
            "readiness_met": sum(c.met for c in ready),
            "readiness_total": len(ready),
        }

    def heat_status(self) -> dict:
        """Whether big-tech frequencies are in use, and how fresh they are (shown on Progress)."""
        h, _ = self._heat()
        return {"available": h.available, "fetched": h.fetched, "problems": len(h.heat)}

    def _batch_summary(self, log: dict, state: CoachState) -> dict | None:
        b = self._batch_view(log, self._load_batch(state))
        return {"done": b["done_count"], "total": len(b["items"]), "complete": b["complete"]} if b else None

    def progress_view(self) -> dict:
        log = self._log()
        state = self._state(log)
        history, live = stats.split_by_baseline(log)
        trailing = stats.trailing_clean_rate(live)
        ev = self._evaluate(log, state)
        # weakest (highest interview-weighted gap) first; passing patterns last
        cov = self._coverage(log)
        patterns = [s.to_dict() | {"subs": coverage.subpattern_view(cov, s.pattern)}
                    for s in sorted(ev.skills.values(), key=lambda s: (-s.priority, s.label))]
        return {
            "patterns": patterns,
            "bar": state.band[1],
            "focus": state.focus,
            "buckets_live": stats.bucket_counts(live, self.today()),
            "buckets_history": stats.bucket_counts(history),
            "trailing": {"clean": trailing.clean, "total": trailing.total},
            "band": state.band,
            "band_history": state.band_history,
            "focus_history": state.focus_history,
            "recent": stats.newest_first(log["entries"])[:10],
            # due items in triage order (the order batches serve them), then the not-yet-due ones
            "queue": [{"slug": i.slug, "name": i.name, "due": i.due.isoformat(), "stage": i.stage,
                       "misses": i.misses, "url": i.url}
                      for i in self._triaged_due(log, state, ev)
                      + [q for q in self._queue(log) if q.due > self.today() and q.slug not in state.archived]],
            "archived": [{"slug": k, **v} for k, v in sorted(state.archived.items(), key=lambda kv: kv[1]["date"])],
            "solve_model": dict(zip(("delta", "n"), self.solve_offset(log, ev))),
            "readiness": [c.to_dict() for c in self._readiness(log, state, ev)],
            "heat": self.heat_status(),
            "ratings": self.ratings_status(),
            "classify": self.classify_status(),
            "expected": self.expected_readiness(log, ev),
            "imported": self.imported_view(log),
            "live_count": len(live),
            "history_count": len(history),
        }

    def entries(self) -> list[dict]:
        return stats.newest_first(self._log()["entries"])

    # ---------- contests (data/contests.json) ----------
    def _solved_on(self, log: dict | None = None) -> dict[str, str]:
        """slug → first solved date in lc-log.json (contests.upsolve_status)."""
        return contests.solved_on((log or self._log())["entries"], self._slug)

    def contests_view(self) -> dict:
        return contests.view(contests.load(self.paths.contests), self.today(), self._solved_on(),
                             config_mod.KNIGHT)

    def _find_contest(self, logged: list[dict], contest_id: str) -> dict:
        contest = next((c for c in logged if c["id"] == contest_id), None)
        if contest is None:
            raise KeyError(contest_id)
        return contest

    def patch_contest_question(self, contest_id: str, n: int, fields: dict) -> dict:
        """Tick/untick a question as upsolved (with its date) and/or set its subpattern tags."""
        with self.lock:
            logged = contests.load(self.paths.contests)
            try:
                contests.patch_question(self._find_contest(logged, contest_id), n, fields, self.today())
            except IndexError as exc:
                raise KeyError(f"Q{n}") from exc
            contests.save(self.paths.contests, logged)
            return self.contests_view()

    def suggest_contest_tags(self, url: str) -> dict:
        """Subpattern tags for a contest question: the classification cache when it has the problem,
        else one Claude CLI call (llm.classify_problems). Nothing is saved; the user confirms in the form.
        Raises StoreError for a link that isn't a LeetCode problem, LLMError when the CLI fails."""
        slug, matched = normalize_slug(str(url or ""), "", self.index)
        if not matched:
            raise store.StoreError("paste the question's LeetCode link")
        cached = [s for _, s in self._classes().get(slug, []) if s]
        if cached:
            return {"slug": slug, "subpatterns": cached, "source": "cache"}
        if not self.llm_available():
            raise llm.LLMError("the Claude Code CLI isn't available: pick the subpatterns yourself")
        hit = self.index.by_slug.get(slug) or {}
        cat = self._catalog().get(slug) or {}
        got = llm.classify_problems(self.cli, [{"slug": slug, "title": hit.get("title") or cat.get("title") or slug,
                                                "difficulty": cat.get("difficulty"), "tags": cat.get("tags") or []}])
        return {"slug": slug, "subpatterns": [x["subpattern"] for x in got.get(slug, [])], "source": "claude"}

    def add_contest(self, fields: dict) -> dict:
        """Log a contest. Its linked questions are marked served (never offered as new again) and every
        unsolved one joins the re-solve queue for the next day."""
        with self.lock:
            logged = contests.load(self.paths.contests)
            contest = contests.build(fields, logged, self.today(), self.now_ms(), new_id(), self.index)
            log = self._log()
            state = self._state(log)
            contests.save(self.paths.contests, logged + [contest])
            for slug in contests.slugs([contest]):
                state.served.setdefault(slug, "contest")
            save_state(self.paths.coach_log, state)
            self._write_md(log, state)
            return self.contests_view()

    def rate_contest(self, contest_id: str, rating: int | None, rating_before=contests.MISSING) -> dict:
        """Set the rating after (and optionally before) a logged contest: LeetCode publishes it later."""
        with self.lock:
            logged = contests.load(self.paths.contests)
            contest = self._find_contest(logged, contest_id)
            contest["rating_after"] = contests.check_rating(rating, contest["kind"], "rating after")
            if rating_before is not contests.MISSING:
                contest["rating_before"] = contests.check_rating(rating_before, contest["kind"], "rating before")
            contests.save(self.paths.contests, logged)
            return self.contests_view()

    def delete_contest(self, contest_id: str) -> dict:
        """Remove a contest and its queued questions. Its questions stay marked served: you've seen them."""
        with self.lock:
            logged = contests.load(self.paths.contests)
            kept = [c for c in logged if c["id"] != contest_id]
            if len(kept) == len(logged):
                raise KeyError(contest_id)
            contests.save(self.paths.contests, kept)
            log = self._log()
            self._write_md(log, self._state(log))
            return self.contests_view()

    # ---------- current batch (data/current_batch.json) ----------
    def _load_batch(self, state: CoachState) -> dict:
        """The stored batch, or {} if none. One-time migration: a batch saved by an older version
        in app_state.last_batch is picked up (created_ts = start of its date)."""
        if self.paths.current_batch.exists():
            return store.load_json(self.paths.current_batch)
        old = state.last_batch
        if old.get("items"):
            start = datetime.combine(date.fromisoformat(old["date"]), datetime.min.time())
            return {**old, "created_ts": int(start.timestamp() * 1000)}
        return {}

    def _batch_view(self, log: dict, batch: dict) -> dict:
        """Batch + per-item `done`: an item is done once an entry for the same problem (any name
        variant, via normalize_slug) was logged at/after the batch was created."""
        if not batch.get("items"):
            return {}
        since = batch.get("created_ts", 0)
        logged = {normalize_slug(e["name"], e["url"], self.index)[0]
                  for e in log["entries"] if e["ts"] >= since}
        items = [{**i, "done": i["slug"] in logged} for i in batch["items"]]
        done = sum(i["done"] for i in items)
        return {**batch, "items": items, "done_count": done, "complete": done == len(items)}

    def current_batch(self) -> dict:
        log = self._log()
        return self._batch_view(log, self._load_batch(self._state(log)))

    # ---------- mutations ----------
    def make_batch(self, seed: int | None = None, force: bool = False) -> dict:
        """Generate a batch, record served slots (without overwriting), persist, return its view.

        The current batch stays until every problem in it is logged: while some are unlogged this
        raises BatchInProgress (unless force=True — API only, not offered in the UI).
        Stored in data/current_batch.json (atomic write).
        """
        with self.lock:
            log = self._log()
            state = self._state(log)
            current = self._batch_view(log, self._load_batch(state))
            if current and not current["complete"] and not force:
                raise BatchInProgress(f"finish the current batch first ({current['done_count']}/"
                                      f"{len(current['items'])} logged)")
            push = config_mod.KNIGHT.enabled
            rng = random.Random(seed if seed is not None else self.now_ms())
            ev = self._evaluate(log, state)
            due = self._triaged_due(log, state, ev, archive=True)
            skills = ev.skills
            cov = self._coverage(log)
            fs = skills.get(state.focus)
            cfg = config_mod.PUSH_BATCH if push else config_mod.BATCH
            delta, _ = self.solve_offset(log, ev)
            out = batch_mod.generate_batch(state, log["entries"], self.index, due, rng,
                                           tags=self._tags(), coach=self._coach(),
                                           focus_picker=self.focus_picker,
                                           focus_rating=fs.rating if fs else None,
                                           unsettled={p for p, s in skills.items() if not s.passing},
                                           heat=self._heat()[0], freq=self._freq(),
                                           premium={s for s, q in self._catalog().items() if q.get("paid")},
                                           classes=self._classes(),
                                           focus_subs=coverage.focus_targets(cov, state.focus),
                                           focus_fallback=self._fallback_patterns(state, ev),
                                           weakness=coverage.weakness_target(
                                               log["entries"], self.attempt_pairs, self._rating_of, self.today()),
                                           maintenance=coverage.maintenance_patterns(
                                               cov, [p for p in core_patterns(state.band)
                                                     if skills.get(p) and skills[p].passing], self.today()),
                                           ratings={p: s.rating for p, s in skills.items()},
                                           solve_delta=delta, report_slugs=self._report_slugs(),
                                           recent_sources=batch_mod.recent_sources(state, self.today(),
                                                                                   cfg.source_days),
                                           cfg=cfg)
            batch_mod.record_served(state, out, self.today())
            batch = {"date": self.today().isoformat(), "created_ts": self.now_ms(),
                     "items": [i.public() for i in out.items],
                     "notes": out.notes, "reminder": out.reminder}
            store.save_json_atomic(self.paths.current_batch, batch)
            state.last_batch = {}  # superseded by current_batch.json
            save_state(self.paths.coach_log, state)
            self._write_md(log, state)
            self.auto_fetch_tags()
            return self._batch_view(log, batch)

    def _item_patterns(self, slug: str) -> set[str]:
        return batch_mod.patterns_of(slug, {**self._heat()[0].topics, **self._tags()}, self._classes()) or set()

    def _triaged_due(self, log: dict, state: CoachState, ev: decisions.Evaluation,
                     archive: bool = False) -> list[queue.QueueItem]:
        """Due re-solves in triage order (queue.triage), without archived ones.

        An archived item whose pattern is now the focus comes back. With archive=True (making a
        batch), low-value items 30+ days overdue are archived into `state` (the caller saves it).
        """
        today = self.today()
        heat_ = self._heat()[0]
        due = queue.due_items(self._queue(log), today)
        pats = {i.slug: self._item_patterns(i.slug) for i in due}
        for slug in [s for s in state.archived if state.focus in pats.get(s, set())]:
            del state.archived[slug]
        due = [i for i in due if i.slug not in state.archived]

        def gap(slug: str) -> float:
            gaps = [ev.skills[p].gap for p in pats.get(slug, ()) if p in ev.skills]
            return max(gaps) if gaps else 0.0
        values = {i.slug: queue.value(i, heat_.boost(i.slug), gap(i.slug), today) for i in due}
        if archive:
            for i in queue.to_archive(due, values, today):
                if state.focus not in pats.get(i.slug, set()):
                    state.archived[i.slug] = {"date": today.isoformat(), "reason": i.last_reason,
                                              "name": i.name, "url": i.url}
            due = [i for i in due if i.slug not in state.archived]
        return queue.triage(due, values)

    def solve_offset(self, log: dict, ev: decisions.Evaluation) -> tuple[float, int]:
        """δ in P(solve) = E(S + δ, R), fitted on the live log (skill.fit_solve_offset)."""
        samples = skill_mod.solve_samples(log["entries"], self._baseline(log),
                                          {p: s.rating for p, s in ev.skills.items()},
                                          self._rating_of, self.attempt_patterns)
        return skill_mod.fit_solve_offset(samples)

    # ---------- interview reports (feed the batch's "report" source) ----------
    def _reports_doc(self) -> dict:
        return self._cached(self.paths.interview_reports, reports_mod.load)

    def reports_status(self) -> dict:
        """Mining progress and quality stats for the Settings page."""
        doc = self._reports_doc()
        return {**reports_mod.quality(doc, self.today()), "fetched": doc.get("fetched"),
                "job": self.report_miner.status.to_dict()}

    def auto_mine_reports(self, max_age_days: int = 7) -> bool:
        """At server start: refresh the interview reports when missing, older than `max_age_days`,
        or when some fetched posts are not extracted yet. Returns True when a job started."""
        doc = self._reports_doc()
        fetched = doc.get("fetched")
        pending = any(p.get("extracted") is None for p in doc.get("posts", {}).values())
        if fetched and (self.today() - date.fromisoformat(fetched)).days < max_age_days and not pending:
            return False
        return self.start_report_mining()

    def start_report_mining(self) -> bool:
        """Fetch new interview reports and extract them with the CLI (background). Without the
        CLI posts are still fetched and wait, unread, for a later run."""
        extract = (lambda chunk: llm.extract_reports(self.cli, chunk)) if self.llm_available() else None
        return self.report_miner.start(extract, set(self._catalog()))

    def _report_slugs(self) -> set[str]:
        """Problems asked in mined LeetCode Discuss interview reports (reports.by_slug)."""
        return set(self._cached(self.paths.interview_reports,
                                lambda p: reports_mod.by_slug(reports_mod.load(p))))

    def _tags(self) -> dict:
        """Topic tags: the LeetCode catalog's, overridden by the per-problem tag cache."""
        cat = {s: q["tags"] for s, q in self._catalog().items()}
        return {**cat, **tags.load_cache(self.tag_fetcher.cache_path)}

    # ---------- topic tags (opt-in, external) ----------
    TAG_MARGIN = 100  # also cache problems ±100 around the band, so band moves are covered

    def tag_candidates(self) -> list[str]:
        """Unattempted, unserved problems around the band, nearest to the band's top edge first.
        Problems whose topics the big-tech dataset already gives (heat.py) are skipped: no need
        to ask LeetCode for them."""
        log = self._log()
        state = self._state(log)
        excluded = batch_mod.excluded_slugs(log["entries"], state, self._coach(), self.index)
        excluded |= set(self._heat()[0].topics) | set(self._catalog())
        lo, hi = state.band[0] - self.TAG_MARGIN, state.band[1] + self.TAG_MARGIN
        cands = [x for x in self.index.by_slug.values()
                 if lo <= x["rating"] <= hi and x["slug"] not in excluded]
        cands.sort(key=lambda x: abs(x["rating"] - state.band[1]))
        return [x["slug"] for x in cands]

    AUTO_TAG_LIMIT = 1000  # per background run; the band window holds ~600 candidates

    def auto_fetch_tags(self) -> bool:
        """Start a background tag fetch for uncached candidates if auto mode is on.

        Called at startup and after every batch / log change. No-op (returns False) when auto
        mode is off, a fetch is running, nothing is uncached, the state can't be read yet, or a
        previous run was stopped by LeetCode (403/429) — it does not retry a block in the same
        session; the UI's Retry (manual fetch) can. Never blocks the caller.
        """
        st = self.tag_fetcher.status
        if not self.auto_tags or st.running or st.stopped_reason:
            return False
        try:
            cache = self._tags()
            todo = [s for s in self.tag_candidates() if s not in cache][: self.AUTO_TAG_LIMIT]
        except store.StoreError:
            return False
        return bool(todo) and self.tag_fetcher.start(todo)

    def imported_view(self, log: dict | None = None) -> dict:
        """Progress: what the LeetCode import added. per_pattern / per_sub = how many imported solves
        (not in the log) drilled each pattern / subpattern: what you've seen before."""
        log = log or self._log()
        doc = self._solved_doc()
        logged = {self._slug(e) for e in log["entries"]}
        per_pattern: dict[str, int] = {}
        per_sub: dict[str, int] = {}
        used = self._imported(log)
        for _, _, _, pairs in used:
            for p in dict.fromkeys(p for p, _ in pairs):
                per_pattern[p] = per_pattern.get(p, 0) + 1
            for _, s in pairs:
                if s:
                    per_sub[s] = per_sub.get(s, 0) + 1
        return {"count": len(doc["solved"]), "in_log": sum(1 for s in doc["solved"] if s in logged),
                "weighed": len(used), "fetched": doc.get("fetched"),
                "per_pattern": per_pattern, "per_sub": per_sub, "status": self.importer.status.to_dict()}

    def start_profile_import(self, session: str, csrf: str) -> dict:
        """Start importing your solved problems with these cookies (never stored, lc_profile.py)."""
        try:
            started = self.importer.start(session, csrf)
        except lc_profile.ProfileImportError as exc:
            raise store.StoreError(str(exc)) from None
        return {"started": started, "status": self.importer.status.to_dict()}

    def tags_status(self) -> dict:
        st = self.tag_fetcher.status.to_dict()
        st["auto"] = self.auto_tags
        cache = self._tags()
        st["cached"] = len(cache)
        st["uncached_candidates"] = sum(1 for s in self.tag_candidates() if s not in cache)
        return st

    def start_tag_fetch(self, limit: int = 150) -> dict:
        """Start a background fetch of up to `limit` uncached candidates. Never blocks."""
        if limit < 1 or limit > 1000:
            raise store.StoreError("limit must be between 1 and 1000")
        cache = self._tags()
        todo = [s for s in self.tag_candidates() if s not in cache][:limit]
        started = self.tag_fetcher.start(todo)
        return {"started": started, "status": self.tags_status()}

    def _complete(self, fields: dict, base: dict | None = None) -> dict:
        """Merge editable fields onto `base` (or defaults); fill rating/url from the index."""
        entry = dict(base) if base else {
            "id": new_id(), "ts": self.now_ms(), "date": self.today().isoformat(), "name": "",
            "url": "", "rating": None, "kind": "core", "topics": [], "time": None, "cap": 30,
            "wrong": 0, "solved": False, "hint": False, "reason": "", "note": "", "felt": ""}
        unknown = set(fields) - set(EDITABLE_FIELDS)
        if unknown:
            raise store.StoreError(f"unknown fields {sorted(unknown)}")
        entry.update(fields)
        if not str(entry["name"]).strip():
            raise store.StoreError("name is required")
        slug, matched = normalize_slug(entry["name"], entry["url"], self.index)
        if matched and entry["rating"] is None and not self.index.by_slug.get(slug, {}).get("estimated"):
            entry["rating"] = self.index.rating(slug)  # the log stores real (zerotrac) ratings only
        if matched and not entry["url"]:
            entry["url"] = f"https://leetcode.com/problems/{slug}/"
        try:
            date.fromisoformat(entry["date"])
        except (TypeError, ValueError) as exc:
            raise store.StoreError(f"date must be YYYY-MM-DD, got {entry['date']!r}") from exc
        store.validate_entry(entry)
        return entry

    def _result(self, log: dict, entry: dict | None, ev: decisions.Evaluation) -> dict:
        out = {"entry": entry, "band_message": ev.band.message, "focus_message": ev.focus.message,
               "band_action": ev.band.action, "focus_action": ev.focus.action, "scheduled": None}
        if entry is not None:
            slug = normalize_slug(entry["name"], entry["url"], self.index)[0]
            item = next((i for i in self._queue(log) if i.slug == slug), None)
            if item:
                out["scheduled"] = item.due.isoformat()
        return out

    def add_entry(self, fields: dict) -> dict:
        with self.lock:
            log = self._log()
            entry = self._complete(fields)
            log["entries"].append(entry)
            store.save_log(self.paths.log, log)
            return self._result(log, entry, self._decide_and_save(log))

    def update_entry(self, entry_id: str, fields: dict) -> dict:
        with self.lock:
            log = self._log()
            idx = next((i for i, e in enumerate(log["entries"]) if e["id"] == entry_id), None)
            if idx is None:
                raise KeyError(entry_id)
            entry = self._complete(fields, base=log["entries"][idx])
            log["entries"][idx] = entry
            store.save_log(self.paths.log, log)
            return self._result(log, entry, self._decide_and_save(log))

    def delete_entry(self, entry_id: str) -> dict:
        with self.lock:
            log = self._log()
            kept = [e for e in log["entries"] if e["id"] != entry_id]
            if len(kept) == len(log["entries"]):
                raise KeyError(entry_id)
            log["entries"] = kept
            store.save_log(self.paths.log, log)
            return self._result(log, None, self._decide_and_save(log))

    def import_log(self, incoming: dict) -> dict:
        """Merge an updated lc-log.json copy (de-dupe by id; incoming wins). Keeps our baseline
        unless the incoming file sets its own."""
        with self.lock:
            log = self._log()
            merged, report = store.merge_import(log, incoming)
            store.save_log(self.paths.log, merged)
            self._decide_and_save(merged)
            return report

