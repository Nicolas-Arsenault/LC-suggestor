"""Application service: the only place that reads-modifies-writes the data files.

Scope since 2026-12-19 (user decision): a problem log, spaced re-solves, a contest log, and (PR C/D)
a coverage checklist, explore suggestions and a weekly plan. The suggestion engine (bands, focus,
batches, pattern ratings, readiness, big-tech data, interview reports, estimated ratings) was removed;
the user picks what to solve.

Every mutating operation runs under one lock (single user, but the browser may fire two requests) and
follows: load → validate → change → save (atomic) → refresh the markdown mirror. HTTP concerns live in
main.py; this module is plain Python so it is directly testable.

Failure modes: StoreError (invalid input / unreadable files) and KeyError (unknown id) propagate to the
API layer, which maps them to 422 / 404. Nothing is written on failure.
"""

from __future__ import annotations

import secrets
import string
import threading
from datetime import date, datetime
from typing import Callable

from . import (catalog, checklist, classify, contests, dashboard_md, explore, lc_profile, llm, plan, queue, settings,
               stats, store, tags)
from . import config as config_mod
from .config import DataPaths
from .patterns import PATTERNS, RatingsIndex, normalize_slug, patterns_for_entry
from .state import CoachState, load_state, save_state
from .taxonomy import SUBPATTERNS, TAXONOMY, explicit_pairs

Clock = Callable[[], datetime]
_ID_ALPHABET = string.ascii_lowercase + string.digits
EDITABLE_FIELDS = ("date", "name", "url", "rating", "kind", "topics", "time", "cap",
                   "wrong", "solved", "hint", "reason", "note", "felt")
NEAR_LEVEL = 200   # tags / classification are prepared for rated problems within ± this of your level


def new_id() -> str:
    """16-char lowercase base36 id, the same shape as the seed log's ids."""
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(16))


class Coach:
    def __init__(self, paths: DataPaths, clock: Clock = datetime.now,
                 cli: llm.ClaudeCLI | None = None, tag_fetcher: tags.TagFetcher | None = None,
                 auto_tags: bool = False, auto_classify: bool = False):
        """cli=None disables every LLM feature (tests, or no CLI installed).
        auto_tags=True fetches LeetCode topic tags in the background (auto_fetch_tags); auto_classify=True
        classifies problems with the CLI in the background. Both are off by default so tests never touch
        the network or the CLI."""
        self.auto_tags = auto_tags
        self.auto_classify = auto_classify
        self.paths = paths
        self.clock = clock
        self.cli = cli
        self.tag_fetcher = tag_fetcher or tags.TagFetcher(paths.data_dir / "tags_cache.json")
        self.lock = threading.Lock()
        self._mtime_cache: dict[str, tuple[float | None, object]] = {}
        self.index = RatingsIndex.load(paths.ratings)  # zerotrac ratings
        self.classifier = classify.Classifier(paths.classifications)
        self.importer = lc_profile.ProfileImporter(paths.solved, today=self.today,
                                                   on_done=self.auto_classify_problems)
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

    def _coach(self) -> dict:
        return store.load_json(self.paths.coach_log) if self.paths.coach_log.exists() else {}

    def _state(self) -> CoachState:
        return load_state(self.paths.coach_log)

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

    def _contests(self) -> list[dict]:
        return contests.load(self.paths.contests)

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

    def _tags(self) -> dict:
        """Topic tags: the LeetCode catalog's, overridden by the per-problem tag cache."""
        cat = {s: q["tags"] for s, q in self._catalog().items()}
        return {**cat, **tags.load_cache(self.tag_fetcher.cache_path)}

    def _queue(self, log: dict) -> list[queue.QueueItem]:
        seeds = (self._coach().get("resolve_queue") or []) + contests.seed_items(self._contests())
        return queue.build_queue(log["entries"], self.index, seeds)

    def _write_md(self, log: dict) -> None:
        """Regenerate lc-coach-log.md (human-readable mirror)."""
        text = dashboard_md.render(self.today(), self._queue(log), log["entries"],
                                   contests.summary(self._contests(), self.today(), config_mod.KNIGHT))
        dashboard_md.write(self.md_path, text)

    # ---------- level (settings.py) ----------
    def _settings(self) -> dict:
        return settings.load(self.paths.settings)

    def level(self) -> dict:
        """{level, source: you | contest | start, stored}: what explore suggestions aim at."""
        stored = self._settings()
        lv, src = settings.effective_level(stored, contests.latest_rating(self._contests()),
                                           config_mod.KNIGHT.start_rating)
        return {"level": lv, "source": src, "stored": stored["level"]}

    def settings_view(self) -> dict:
        return {**self._settings(), "effective_level": self.level()}

    def update_settings(self, fields: dict) -> dict:
        """Save settings; a new level brings new problems to tag and classify (background)."""
        with self.lock:
            settings.update(self.paths.settings, fields)
        self.auto_fetch_tags()
        self.auto_classify_problems()
        return self.settings_view()

    # ---------- re-solves (queue.py) ----------
    def _triaged_due(self, log: dict, state: CoachState, archive: bool = False) -> list[queue.QueueItem]:
        """Due re-solves in triage order (queue.triage), without archived ones.

        An archived item comes back when the problem was attempted after it was archived. With
        archive=True, low-value items 30+ days overdue are archived into `state` (the caller saves it).
        """
        today = self.today()
        due = queue.due_items(self._queue(log), today)
        for i in due:
            rec = state.archived.get(i.slug)
            if rec and i.last_attempt and i.last_attempt.isoformat() > rec["date"]:
                del state.archived[i.slug]
        due = [i for i in due if i.slug not in state.archived]
        values = {i.slug: queue.value(i, today) for i in due}
        if archive:
            for i in queue.to_archive(due, values, today):
                state.archived[i.slug] = {"date": today.isoformat(), "reason": i.last_reason,
                                          "name": i.name, "url": i.url}
            due = [i for i in due if i.slug not in state.archived]
        return queue.triage(due, values)

    def _reviews(self, log: dict) -> tuple[list[queue.QueueItem], int]:
        """(today's reviews: the top QueueConfig.daily_reviews due items, total due). Archives stale
        low-value items as a side effect (saved only when something changed)."""
        state = self._state()
        before = dict(state.archived)
        due = self._triaged_due(log, state, archive=True)
        if state.archived != before:
            save_state(self.paths.coach_log, state)
        return due[: config_mod.QUEUE.daily_reviews], len(due)

    @staticmethod
    def _item(i: queue.QueueItem) -> dict:
        return {"slug": i.slug, "name": i.name, "url": i.url, "rating": i.rating, "due": i.due.isoformat(),
                "stage": i.stage, "misses": i.misses, "source": i.source, "reason": i.last_reason}

    def restore_archived(self, slug: str) -> dict:
        """Put an archived re-solve back in the due list."""
        with self.lock:
            state = self._state()
            if slug not in state.archived:
                raise KeyError(slug)
            del state.archived[slug]
            save_state(self.paths.coach_log, state)
            return self.progress_view()

    # ---------- classification (Claude CLI, background) ----------
    def classify_targets(self) -> list[dict]:
        """Problems to classify, most important first: everything you logged, contest questions, your
        imported LeetCode solves, then rated problems within ± NEAR_LEVEL of your level (nearest first)."""
        cat, index = self._catalog(), self.index
        out: dict[str, dict] = {}

        def add(slug: str, title: str) -> None:
            if slug in out:
                return
            q = cat.get(slug) or {}
            out[slug] = {"slug": slug, "title": q.get("title") or title,
                         "difficulty": q.get("difficulty", ""), "tags": q.get("tags", [])}
        for e in self._log()["entries"]:
            slug = self._slug(e)
            item = index.by_slug.get(slug)
            add(slug, item["title"] if item else str(e["name"]).split(". ", 1)[-1].strip())
        for c in self._contests():
            for q in c["questions"]:
                if q["slug"]:
                    add(q["slug"], q["title"])
        for s in self._solved_doc()["solved"]:
            add(s, (index.by_slug.get(s) or {}).get("title", s))
        lv = self.level()["level"]
        for x in sorted((x for x in index.by_slug.values() if abs(x["rating"] - lv) <= NEAR_LEVEL),
                        key=lambda x: abs(x["rating"] - lv)):
            add(x["slug"], x["title"])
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

    # ---------- coverage checklist (checklist.py, data/checklist.json) ----------
    def _checklist(self) -> dict:
        return self._cached(self.paths.checklist, checklist.load)

    def checklist_inputs(self, doc: dict | None = None) -> tuple[dict[str, set[str]], dict[str, list[str]]]:
        """(solved, missed) for checklist.status:
        solved: item id → distinct slugs you solved for it: solved log entries (their subpatterns via
          attempt_pairs, plus topics typed as a checklist label, which covers renamed and custom items)
          and contest questions solved in the contest, by their tags.
        missed: item id → contest names with a question tagged with it, unsolved and not upsolved yet."""
        doc = doc or self._checklist()
        labels = checklist.label_index(doc)
        log = self._log()
        solved: dict[str, set[str]] = {}
        for e in log["entries"]:
            if not e["solved"]:
                continue
            slug = self._slug(e)
            ids = {sub for _, sub in self.attempt_pairs(e) if sub}
            ids |= {labels[t.strip().lower()] for t in e.get("topics") or [] if t.strip().lower() in labels}
            for sid in ids:
                solved.setdefault(sid, set()).add(slug)
        missed: dict[str, list[str]] = {}
        solved_on = self._solved_on(log)
        for c in self._contests():
            for n, q in enumerate(c["questions"], 1):
                key = q.get("slug") or f"{c['id']}#{n}"   # a solved question may have no link
                for sid in q.get("subpatterns") or []:
                    if q["solved"]:
                        solved.setdefault(sid, set()).add(key)
                    elif not contests.upsolve_status(c, q, solved_on)[0] and c["name"] not in missed.get(sid, []):
                        missed.setdefault(sid, []).append(c["name"])
        return solved, missed

    def checklist_view(self) -> dict:
        doc = self._checklist()
        solved, missed = self.checklist_inputs(doc)
        return checklist.status(doc, solved, missed)

    def edit_checklist(self, op: dict) -> dict:
        """Add / rename / hide one item (checklist.edit), save atomically, return the new view."""
        with self.lock:
            doc = checklist.load(self.paths.checklist)
            checklist.save(self.paths.checklist, checklist.edit(doc, op))
        return self.checklist_view()

    def classify_status(self) -> dict:
        return {"classified": len(self._classes()), **self.classifier.status.to_dict()}

    # ---------- LLM (Claude Code CLI) ----------
    def llm_available(self) -> bool:
        return bool(self.cli and self.cli.available())

    def _require_cli(self) -> llm.ClaudeCLI:
        if not self.llm_available():
            raise llm.LLMError("Claude Code CLI not available — use the form.")
        return self.cli

    def parse_log(self, text: str, prefill: dict | None = None) -> dict:
        """Free text → draft entry fields for the user to confirm. Nothing is saved."""
        return llm.parse_free_text(self._require_cli(), text, prefill or {})

    # ---------- explore suggestion (explore.py; state in app_state.explore) ----------
    def _explore_exclude(self, log: dict, state: CoachState) -> set[str]:
        """Never suggest: anything in your log, your imported LeetCode solves, or already shown by the app."""
        return ({self._slug(e) for e in log["entries"]} | set(self._solved_doc().get("solved", {}))
                | set(state.served))

    def _explore_find(self, sub_id: str, log: dict, state: CoachState) -> tuple[list[dict], int]:
        return explore.find(sub_id, self.level()["level"], list(self.index.by_slug.values()), self._classes(),
                            self._tags(), self._catalog(), self._explore_exclude(log, state))

    def _explore_refresh(self, log: dict, state: CoachState) -> bool:
        """Advance this week's explore state in place; True when it changed (the caller saves).
        New week → choose the item. Open pick logged → mark it. No open pick and fewer than per_week logged →
        add the best candidate (and mark it served, so it's never suggested twice). When the item has no
        candidate left mid-week, the next ranked item takes over (`tried` = items used this week)."""
        cfg, today = config_mod.EXPLORE, self.today()
        ex = state.explore
        week = explore.week_start(today).isoformat()
        changed = False
        def choose(tried: list[str]) -> None:
            """Set the week's item: the first ranked one, not tried this week, that has candidates."""
            history = list(state.explore.get("history") or [])
            ranked = [i for i in explore.rank_items(self.checklist_view(), history[-cfg.cooldown_weeks:])
                      if i["id"] not in tried]
            item = explore.choose_item(ranked, lambda sid: bool(self._explore_find(sid, log, state)[0]))
            if item:
                history = (history + [item["id"]])[-cfg.history_keep:]
                tried = tried + [item["id"]]
            state.explore.update({"subpattern": item["id"] if item else None,
                                  "label": item["label"] if item else None,
                                  "reason": explore.reason_for(item) if item else None,
                                  "history": history, "tried": tried})

        if ex.get("week") != week:
            ex = state.explore = {"week": week, "picks": [], "history": list(ex.get("history") or [])}
            choose([])
            changed = True
        attempted = {self._slug(e): e["date"] for e in log["entries"]}
        for pick in ex["picks"]:
            if pick["status"] == "open" and attempted.get(pick["slug"], "") >= pick["date"]:
                pick["status"], changed = "logged", True
        open_pick = any(p["status"] == "open" for p in ex["picks"])
        logged = sum(p["status"] == "logged" for p in ex["picks"])
        if ex["subpattern"] and not open_pick and logged < cfg.per_week:
            found, _ = self._explore_find(ex["subpattern"], log, state)
            if not found:                       # this item ran out: the next ranked one takes over
                choose(list(ex.get("tried") or [ex["subpattern"]]))
                changed = True
                found = self._explore_find(ex["subpattern"], log, state)[0] if ex["subpattern"] else []
            if found:
                ex["picks"].append({"slug": found[0]["slug"], "date": today.isoformat(), "status": "open"})
                state.served[found[0]["slug"]] = "explore"
                changed = True
        return changed

    def explore_view(self) -> dict:
        """{subpattern, label, reason, logged, per_week, problem: {slug, title, rating, url, window} | null,
        message}. Advances and saves the weekly state (see _explore_refresh)."""
        with self.lock:
            log, state = self._log(), self._state()
            if self._explore_refresh(log, state):
                save_state(self.paths.coach_log, state)
        ex, cfg = state.explore, config_mod.EXPLORE
        logged = sum(p["status"] == "logged" for p in ex["picks"])
        out = {"subpattern": ex["subpattern"], "label": ex["label"], "reason": ex["reason"],
               "logged": logged, "per_week": cfg.per_week, "problem": None, "message": None}
        open_pick = next((p for p in ex["picks"] if p["status"] == "open"), None)
        if open_pick:
            r = self.index.by_slug.get(open_pick["slug"]) or {}
            rating = r.get("rating")
            lv = self.level()["level"]
            out["problem"] = {"slug": open_pick["slug"], "title": r.get("title", open_pick["slug"]),
                              "rating": rating, "url": f"https://leetcode.com/problems/{open_pick['slug']}/",
                              "window": cfg.window if rating is None or abs(rating - lv) <= cfg.window
                              else cfg.wide_window}
        elif not ex["subpattern"]:
            out["message"] = "No problem found near your level for any unexplored subpattern."
        elif logged >= cfg.per_week:
            out["message"] = f"Done for this week: {logged} {ex['label']} problems."
        else:
            out["message"] = f"No more problems found for {ex['label']} near your level."
        return out

    def skip_explore(self) -> dict:
        """Skip the open suggestion (it stays served, so it won't come back) and return the next."""
        with self.lock:
            log, state = self._log(), self._state()
            self._explore_refresh(log, state)              # a new week may not be set up yet
            pick = next((p for p in state.explore.get("picks", []) if p["status"] == "open"), None)
            if pick is None:
                raise KeyError("no open explore suggestion")
            pick["status"] = "skipped"
            save_state(self.paths.coach_log, state)
        return self.explore_view()

    # ---------- weekly plan (plan.py) ----------
    def plan_view(self, day: date | None = None) -> dict:
        return plan.week(day or self.today(), self.today(), self._contests(), self._solved_on(), self._settings(),
                         config_mod.PLAN, config_mod.KNIGHT)

    # ---------- read views ----------
    def today_view(self) -> dict:
        log = self._log()
        reviews, due_total = self._reviews(log)
        cs = self._contests()
        return {
            "knight": contests.summary(cs, self.today(), config_mod.KNIGHT),
            "level": self.level(),
            "reviews": [self._item(i) for i in reviews],
            "due_count": due_total,
            "daily_reviews": config_mod.QUEUE.daily_reviews,
            "upsolve": contests.upsolve_queue(cs, self._solved_on(log), config_mod.KNIGHT),
            "explore": self.explore_view(),
            "coverage": self.checklist_view()["summary"],
            "plan": self.plan_view(),
        }

    def progress_view(self) -> dict:
        log = self._log()
        state = self._state()
        history, live = stats.split_by_baseline(log)
        trailing = stats.trailing_clean_rate(live)
        due = self._triaged_due(log, state)
        return {
            "buckets_live": stats.bucket_counts(live, self.today()),
            "buckets_history": stats.bucket_counts(history),
            "trailing": {"clean": trailing.clean, "total": trailing.total},
            "recent": stats.newest_first(log["entries"])[:10],
            # due items in triage order, then the not-yet-due ones
            "queue": [self._item(i) for i in due + [q for q in self._queue(log)
                                                    if q.due > self.today() and q.slug not in state.archived]],
            "archived": [{"slug": k, **v} for k, v in sorted(state.archived.items(), key=lambda kv: kv[1]["date"])],
            "classify": self.classify_status(),
            "imported": self.imported_view(log),
            "level": self.level(),
            "settings": self._settings(),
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
        return contests.view(self._contests(), self.today(), self._solved_on(), config_mod.KNIGHT)

    def _find_contest(self, logged: list[dict], contest_id: str) -> dict:
        contest = next((c for c in logged if c["id"] == contest_id), None)
        if contest is None:
            raise KeyError(contest_id)
        return contest

    def patch_contest_question(self, contest_id: str, n: int, fields: dict) -> dict:
        """Tick/untick a question as upsolved (with its date) and/or set its subpattern tags."""
        with self.lock:
            logged = self._contests()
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
        """Log a contest. Its linked questions are marked served (never suggested later) and every
        unsolved one joins the re-solve queue for the next day."""
        with self.lock:
            logged = self._contests()
            contest = contests.build(fields, logged, self.today(), self.now_ms(), new_id(), self.index)
            state = self._state()
            contests.save(self.paths.contests, logged + [contest])
            for slug in contests.slugs([contest]):
                state.served.setdefault(slug, "contest")
            save_state(self.paths.coach_log, state)
            self._write_md(self._log())
            self.auto_classify_problems()
            return self.contests_view()

    def rate_contest(self, contest_id: str, rating: int | None, rating_before=contests.MISSING) -> dict:
        """Set the rating after (and optionally before) a logged contest: LeetCode publishes it later."""
        with self.lock:
            logged = self._contests()
            contest = self._find_contest(logged, contest_id)
            contest["rating_after"] = contests.check_rating(rating, contest["kind"], "rating after")
            if rating_before is not contests.MISSING:
                contest["rating_before"] = contests.check_rating(rating_before, contest["kind"], "rating before")
            contests.save(self.paths.contests, logged)
            return self.contests_view()

    def delete_contest(self, contest_id: str) -> dict:
        """Remove a contest and its queued questions. Its questions stay marked served: you've seen them."""
        with self.lock:
            logged = self._contests()
            kept = [c for c in logged if c["id"] != contest_id]
            if len(kept) == len(logged):
                raise KeyError(contest_id)
            contests.save(self.paths.contests, kept)
            self._write_md(self._log())
            return self.contests_view()

    # ---------- topic tags (external, rate-limited) ----------
    def tag_candidates(self) -> list[str]:
        """Rated problems within ± NEAR_LEVEL of your level that you haven't attempted and the catalog
        doesn't already tag, nearest to your level first."""
        log = self._log()
        seen = {self._slug(e) for e in log["entries"]} | set(self._state().served) | set(self._catalog())
        lv = self.level()["level"]
        cands = [x for x in self.index.by_slug.values()
                 if abs(x["rating"] - lv) <= NEAR_LEVEL and x["slug"] not in seen]
        cands.sort(key=lambda x: abs(x["rating"] - lv))
        return [x["slug"] for x in cands]

    AUTO_TAG_LIMIT = 1000  # per background run

    def auto_fetch_tags(self) -> bool:
        """Start a background tag fetch for uncached candidates if auto mode is on.

        No-op (False) when auto mode is off, a fetch is running, nothing is uncached, the data can't be
        read, or a previous run was stopped by LeetCode (403/429): it does not retry a block in the same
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

    # ---------- LeetCode history import (lc_profile.py) ----------
    def imported_view(self, log: dict | None = None) -> dict:
        """Progress: what the LeetCode import holds. per_sub = imported solves (not in the log) per
        classified subpattern: what you've seen before."""
        log = log or self._log()
        doc = self._solved_doc()
        logged = {self._slug(e) for e in log["entries"]}
        classes = self._classes()
        per_sub: dict[str, int] = {}
        for slug in doc["solved"]:
            if slug in logged:
                continue
            for _, s in classes.get(slug, []):
                if s:
                    per_sub[s] = per_sub.get(s, 0) + 1
        return {"count": len(doc["solved"]), "in_log": sum(1 for s in doc["solved"] if s in logged),
                "fetched": doc.get("fetched"), "per_sub": per_sub, "status": self.importer.status.to_dict()}

    def start_profile_import(self, session: str, csrf: str) -> dict:
        """Start importing your solved problems with these cookies (never stored, lc_profile.py)."""
        try:
            started = self.importer.start(session, csrf)
        except lc_profile.ProfileImportError as exc:
            raise store.StoreError(str(exc)) from None
        return {"started": started, "status": self.importer.status.to_dict()}

    # ---------- log mutations ----------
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
        if matched and entry["rating"] is None:
            entry["rating"] = self.index.rating(slug)  # zerotrac rating, None when unrated
        if matched and not entry["url"]:
            entry["url"] = f"https://leetcode.com/problems/{slug}/"
        try:
            date.fromisoformat(entry["date"])
        except (TypeError, ValueError) as exc:
            raise store.StoreError(f"date must be YYYY-MM-DD, got {entry['date']!r}") from exc
        store.validate_entry(entry)
        return entry

    def _after_change(self, log: dict, entry: dict | None) -> dict:
        """Refresh the md mirror and background jobs; report when the problem is next due."""
        self._write_md(log)
        self.auto_classify_problems()  # a newly logged problem may be unclassified
        out = {"entry": entry, "scheduled": None}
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
            return self._after_change(log, entry)

    def update_entry(self, entry_id: str, fields: dict) -> dict:
        with self.lock:
            log = self._log()
            idx = next((i for i, e in enumerate(log["entries"]) if e["id"] == entry_id), None)
            if idx is None:
                raise KeyError(entry_id)
            entry = self._complete(fields, base=log["entries"][idx])
            log["entries"][idx] = entry
            store.save_log(self.paths.log, log)
            return self._after_change(log, entry)

    def delete_entry(self, entry_id: str) -> dict:
        with self.lock:
            log = self._log()
            kept = [e for e in log["entries"] if e["id"] != entry_id]
            if len(kept) == len(log["entries"]):
                raise KeyError(entry_id)
            log["entries"] = kept
            store.save_log(self.paths.log, log)
            return self._after_change(log, None)

    def import_log(self, incoming: dict) -> dict:
        """Merge an updated lc-log.json copy (de-dupe by id; incoming wins). Keeps our baseline
        unless the incoming file sets its own."""
        with self.lock:
            log = self._log()
            merged, report = store.merge_import(log, incoming)
            store.save_log(self.paths.log, merged)
            self._write_md(merged)
            return report
