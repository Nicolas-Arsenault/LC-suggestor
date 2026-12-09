"""Coach methods for voice mock interviews (mixed into service.Coach). See mock.py for the flow.

Every method takes/returns plain dicts for the API. Long steps (transcription, tests, scoring) run
in a background thread; the page polls GET /api/mock/<id>. Errors in a step are recorded on the
mock (`error`) rather than lost; a missing CLI/Whisper is reported before a mock can start.
"""

from __future__ import annotations

import dataclasses
import random
import threading
from pathlib import Path

from . import batch as batch_mod
from . import heat as heat_mod
from . import lcdataset, llm, mock, reports, runner, speech
from .config import HEAT, MOCK
from .patterns import PATTERNS, core_patterns
from .store import StoreError, load_json
from .taxonomy import SUBPATTERNS, TAXONOMY

RUBRIC = Path(__file__).resolve().parent.parent / "docs" / "mock_rubric.md"


class MockMixin:
    # set by Coach.__init__: self.paths, self.cli, self.transcriber, self.mock_lock

    # ---------- data ----------
    def _dataset(self) -> dict[str, dict]:
        return self._cached(self.paths.lc_dataset, lcdataset.load)

    def _reports_doc(self) -> dict:
        return self._cached(self.paths.interview_reports, reports.load)

    def _company_heat(self, company: str) -> dict[str, float]:
        if not company:
            return self._heat()[0].heat
        raw = load_json(self.paths.company_freq) if self.paths.company_freq.exists() else None
        return heat_mod.compute(raw, dataclasses.replace(HEAT, companies=(company,))).heat

    def _resume_scoring(self, m: dict) -> None:
        """A mock left in "scoring" by a server restart has no thread: start it again."""
        if m.get("phase") != "scoring":
            return
        with self.mock_lock:
            if m["id"] in self.scoring:
                return
            self.scoring.add(m["id"])
        threading.Thread(target=self._score_job, args=(m["id"],), daemon=True).start()

    def _score_job(self, mid: str) -> None:
        try:
            self._score(mid)
        finally:
            with self.mock_lock:
                self.scoring.discard(mid)

    def mock_status(self) -> dict:
        """Mock page / Today card: setup, due, active mock, companies."""
        hist = mock.history(self.paths.mocks)
        for m in hist:
            self._resume_scoring(m)
        active = next((m["id"] for m in hist if m["phase"] in ("clarify", "solve", "followup", "scoring")), None)
        missing = list(self.transcriber.missing())
        if not self.paths.lc_dataset.exists():
            missing.append("the LeetCode dataset (python -m app.lcdataset)")
        if not self.llm_available():
            missing.append("the Claude Code CLI")
        return {"missing": missing, "due": mock.due(hist, self.today().isoformat()), "active": active,
                "companies": list(HEAT.companies), "minutes": MOCK.minutes, "followups": MOCK.followups,
                "reports": self.reports_status()}

    def reports_status(self) -> dict:
        doc = self._reports_doc()
        posts = doc.get("posts", {})
        return {"posts": len(posts), "extracted": sum(1 for p in posts.values() if p.get("extracted") is not None),
                "problems": len(reports.by_slug(doc)), "fetched": doc.get("fetched"),
                "job": self.report_miner.status.to_dict()}

    def auto_mine_reports(self, max_age_days: int = 7) -> bool:
        """At server start: refresh the interview reports when missing or older than a week."""
        from datetime import date
        doc = self._reports_doc()
        fetched = doc.get("fetched")
        pending = any(p.get("extracted") is None for p in doc.get("posts", {}).values())
        if fetched and (self.today() - date.fromisoformat(fetched)).days < max_age_days and not pending:
            return False
        return self.start_report_mining()

    def start_report_mining(self) -> bool:
        """Fetch new interview reports and extract them with the CLI (background)."""
        extract = (lambda chunk: llm.extract_reports(self.cli, chunk)) if self.llm_available() else None
        return self.report_miner.start(extract, set(self._catalog()))

    # ---------- start ----------
    def _mock_candidates(self, company: str) -> list[mock.Candidate]:
        log = self._log()
        state = self._state(log)
        ds, index, cat, classes, tags_ = self._dataset(), self.index, self._catalog(), self._classes(), self._tags()
        hot = self._company_heat(company)
        rep = reports.by_slug(self._reports_doc())
        excluded = batch_mod.excluded_slugs(log["entries"], state, self._coach(), index)
        excluded |= set(self._solved_doc()["solved"]) | {m["slug"] for m in mock.history(self.paths.mocks) if m["phase"] == "done"}
        out = []
        for slug, p in ds.items():
            item = index.by_slug.get(slug)
            if not item or slug in excluded or str(cat.get(slug, {}).get("paid")) == "True":
                continue
            if not batch_mod.is_interview_class(slug, item["title"], tags_):
                continue
            pairs = classes.get(slug) or [(next(iter(batch_mod.patterns_of(slug, tags_, classes) or []), None), None)]
            n_rep = sum(1 for r in rep.get(slug, []) if not company or r["company"] == company)
            out.append(mock.Candidate(slug, item["title"], float(item["rating"]), p["difficulty"],
                                      hot.get(slug, 0.0), n_rep, pairs[0][0], pairs[0][1]))
        return out

    def mock_start(self, company: str = "", seed: int | None = None) -> dict:
        status = self.mock_status()
        if status["missing"]:
            raise StoreError("set up first: " + "; ".join(status["missing"]))
        if company and company not in HEAT.companies:
            raise StoreError(f"unknown company {company!r}")
        if status["active"]:
            raise StoreError("a mock is already in progress: finish or abandon it first")
        log = self._log()
        state = self._state(log)
        ev = self._evaluate(log, state)
        cov = self._coverage(log)
        weak = {p for p in core_patterns(state.band) if not ev.skills[p].passing}
        uncovered = {s for subs in cov.key.values() for s in subs if s not in cov.covered}
        done = [m for m in mock.history(self.paths.mocks) if m["phase"] == "done"]   # abandoned ones don't count
        recent = [m.get("pattern") for m in done[:MOCK.recent_patterns]]
        pick = mock.choose_problem(self._mock_candidates(company), state.band, weak, uncovered, recent,
                                   random.Random(seed))
        if pick is None:
            raise StoreError("no mock problem fits your band right now")
        p = self._dataset()[pick.slug]
        reported = [r for r in reports.by_slug(self._reports_doc()).get(pick.slug, [])
                    if not company or r["company"] == company]
        who = f" at {company}" if company else ""
        m = {"id": mock.new_id(), "date": self.today().isoformat(), "started_ts": self.now_ms(),
             "company": company, "slug": pick.slug, "title": pick.title, "rating": round(pick.rating),
             "url": f"https://leetcode.com/problems/{pick.slug}/", "pattern": pick.pattern, "sub": pick.sub,
             "phase": "clarify", "statement": p["description"], "starter": p["starter"],
             "reference": p["reference"], "header": p["header"], "entry": p["entry"], "asserts": p["asserts"],
             "intro": (f"Hi, I'll be your interviewer{who} today. The problem is on your screen. Take a minute to "
                       "read it, ask me any clarifying questions, and talk me through your approach before you code."),
             "reported": reported[:5], "qa": [], "snapshots": [], "transcript": [], "followups": [],
             "solve_started_s": None, "submitted_s": None, "final_code": "", "report": None, "error": ""}
        mock.save(self.paths.mocks, m)
        return mock.public(m)

    # ---------- during ----------
    def _t(self, m: dict) -> float:
        return round((self.now_ms() - m["started_ts"]) / 1000, 1)

    def _mock(self, mid: str) -> dict:
        return mock.load(self.paths.mocks, mid)

    def mock_get(self, mid: str) -> dict:
        m = self._mock(mid)
        self._resume_scoring(m)
        return mock.public(m)

    def mock_clip(self, mid: str, audio: bytes, ext: str, purpose: str, index: int = 0) -> dict:
        """A push-to-talk clip: transcribe it; a clarify question gets the interviewer's answer."""
        if purpose not in ("clarify", "followup"):
            raise StoreError("purpose must be clarify or followup")
        allowed = {"clarify": ("clarify", "solve"), "followup": ("followup",)}[purpose]
        with self.mock_lock:
            m = self._mock(mid)
            if m["phase"] not in allowed:
                raise StoreError(f"can't send a {purpose} clip in the {m['phase']} phase")
            t = self._t(m)          # arrival = when you stopped talking
        d = mock.mock_dir(self.paths.mocks, mid)
        clip = d / f"clip-{int(t * 10)}.{ext if ext.isalnum() else 'webm'}"
        clip.write_bytes(audio)
        try:
            segs = self.transcriber.transcribe(clip)
        except (speech.SpeechError, speech.SpeechUnavailable) as exc:
            raise StoreError(str(exc)) from exc
        finally:
            clip.unlink(missing_ok=True)
        heard = " ".join(s.text for s in segs).strip()
        start = max(0.0, round(t - max((s.end for s in segs), default=0.0), 1))   # the clip began this long ago
        out = {"heard": heard}
        if purpose == "clarify" and heard:
            out["reply"] = llm.interviewer_reply(self._require_cli(), m["company"], m.get("statement") or m["title"],
                                                 m.get("reference", ""), m["qa"], heard)
        with self.mock_lock:
            m = self._mock(mid)
            m["transcript"].append({"start": start, "end": t, "text": heard, "who": "candidate"})
            # The solve recording also hears this clip and the interviewer's spoken reply (speakers):
            # those windows are dropped from the recording's transcript in _score.
            quiet = m.setdefault("quiet", [])
            quiet.append([start, t])
            if purpose == "clarify" and heard:
                t_reply = self._t(m)
                speak = mock.speech_seconds(out["reply"])
                m["qa"].append({"t": start, "q": heard, "a": out["reply"]})
                m["transcript"].append({"start": t_reply, "end": round(t_reply + speak, 1), "text": out["reply"],
                                        "who": "interviewer"})
                quiet.append([t_reply, round(t_reply + speak, 1)])
            elif purpose == "followup" and 0 <= index < len(m["followups"]):
                m["followups"][index]["answer"] = (m["followups"][index].get("answer", "") + " " + heard).strip()
            mock.save(self.paths.mocks, m)
        return out

    def mock_begin_solve(self, mid: str) -> dict:
        with self.mock_lock:
            m = self._mock(mid)
            if m["phase"] == "clarify":
                m["phase"], m["solve_started_s"] = "solve", self._t(m)
                mock.save(self.paths.mocks, m)
            return mock.public(m)

    def mock_chunk(self, mid: str, audio: bytes, first: bool = False, ext: str = "webm") -> dict:
        """Append a recording chunk (MediaRecorder timeslice). `first` = the first chunk of a new
        recorder (page load / resume): it starts a new part, stamped with the current mock time, so a
        reload never corrupts the earlier audio and timestamps stay right."""
        with self.mock_lock:
            m = self._mock(mid)
            if m["phase"] != "solve":
                raise StoreError("not in the solve phase")
            parts = m.setdefault("parts", [])
            if first or not parts:
                ext = ext if ext.isalnum() else "webm"
                parts.append({"file": f"part-{len(parts)}.{ext}", "offset": self._t(m)})
                mock.save(self.paths.mocks, m)
            with open(mock.mock_dir(self.paths.mocks, mid) / parts[-1]["file"], "ab") as fh:
                fh.write(audio)
        return {"ok": True}

    def mock_snapshot(self, mid: str, code: str) -> dict:
        with self.mock_lock:
            m = self._mock(mid)
            if m["phase"] == "solve" and (not m["snapshots"] or m["snapshots"][-1]["code"] != code):
                m["snapshots"].append({"t": self._t(m), "code": code[:20000]})
                mock.save(self.paths.mocks, m)
        return {"ok": True}

    def _followup_context(self, m: dict) -> str:
        lines = []
        if m.get("sub"):
            lines.append(f"Subpattern drilled: {SUBPATTERNS.get(m['sub'], m['sub'])}")
        if m.get("pattern") in TAXONOMY:
            sibs = [lbl for n, lbl in TAXONOMY[m["pattern"]] if f"{m['pattern']}/{n}" != m.get("sub")]
            lines.append(f"Other variants of {PATTERNS.get(m['pattern'], m['pattern'])}: " + ", ".join(sibs[:8]))
        sim = self._catalog().get(m["slug"], {}).get("similar") or []
        if isinstance(sim, str):
            sim = [s.strip(" '\"") for s in sim.strip("[]").split(",") if s.strip()]
        if sim:
            lines.append("Similar LeetCode problems: " + ", ".join(sim[:6]))
        try:
            cov = self._coverage(self._log())
            weak = [SUBPATTERNS.get(s, s) for s in cov.key.get(m.get("pattern"), []) if s not in cov.covered]
            if weak:
                lines.append("The candidate hasn't shown these key variants yet: " + ", ".join(weak))
        except StoreError:
            pass
        return "\n".join(lines)

    def mock_submit(self, mid: str, code: str) -> dict:
        """End the solve phase and ask the follow-ups."""
        with self.mock_lock:
            m = self._mock(mid)
            if m["phase"] not in ("clarify", "solve"):
                raise StoreError("already submitted")
            m["final_code"], m["submitted_s"], m["phase"] = code[:20000], self._t(m), "followup"
            m["snapshots"].append({"t": m["submitted_s"], "code": code[:20000]})
            mock.save(self.paths.mocks, m)
        try:
            fus = llm.mock_followups(self._require_cli(), m["company"], m["statement"], code, m["reported"],
                                     self._followup_context(m), MOCK.followups)
        except llm.LLMError as exc:
            fus, m["error"] = [], f"follow-ups unavailable: {exc}"
        with self.mock_lock:
            m2 = self._mock(mid)
            m2["followups"] = [dict(f, answer="") for f in fus]
            m2["error"] = m.get("error", "")
            mock.save(self.paths.mocks, m2)
            return mock.public(m2)

    def mock_abandon(self, mid: str) -> dict:
        with self.mock_lock:
            m = self._mock(mid)
            m["phase"] = "abandoned"
            for part in m.get("parts", []):
                (mock.mock_dir(self.paths.mocks, mid) / part["file"]).unlink(missing_ok=True)
            mock.save(self.paths.mocks, m)
            return mock.public(m)

    # ---------- finish ----------
    def mock_finish(self, mid: str, background: bool = True) -> dict:
        with self.mock_lock:
            m = self._mock(mid)
            if m["phase"] != "followup":
                raise StoreError("answer the follow-ups first (or submit)")
            m["phase"] = "scoring"
            mock.save(self.paths.mocks, m)
            self.scoring.add(mid)
        if background:
            threading.Thread(target=self._score_job, args=(mid,), daemon=True).start()
        else:
            self._score_job(mid)
        return mock.public(self._mock(mid))

    def _score(self, mid: str) -> None:
        m = self._mock(mid)
        d = mock.mock_dir(self.paths.mocks, mid)
        errors = []
        for part in m.get("parts", []):
            rec = d / part["file"]
            if not rec.exists():
                continue
            try:
                off = part["offset"]
                segs = [{"start": round(s.start + off, 1), "end": round(s.end + off, 1), "text": s.text,
                         "who": "candidate"} for s in self.transcriber.transcribe(rec)]
                m["transcript"] += mock.drop_overlapping(segs, m.get("quiet", []))
            except (speech.SpeechError, speech.SpeechUnavailable) as exc:
                errors.append(f"transcription failed: {exc}")
            if not MOCK.keep_audio:
                rec.unlink(missing_ok=True)
        m["transcript"].sort(key=lambda s: s["start"])
        tests = runner.run_asserts(m["final_code"], m["header"], m["entry"], m["asserts"], MOCK.test_timeout)
        solve_start = m["solve_started_s"] or 0
        sig = mock.signals(m["transcript"], m["snapshots"], m["starter"], solve_start, m["submitted_s"] or solve_start)
        fails = [r for r in tests.results if not r.passed][:3]
        tests_txt = (f"{tests.passed}/{tests.total} passed" + (
            "; failing examples: " + " | ".join(f"{r.args[0][:160]} → {r.error}" for r in fails) if fails else "")
            if tests.ran else f"not run ({tests.reason})")
        sig_txt = (f"solve time {sig['solve_minutes']} min; first code at "
                   f"{mock.fmt_ts(sig['first_code_s']) if sig['first_code_s'] is not None else 'never'}; "
                   f"spoke {round(sig['talk_share'] * 100)}% of the solve time; silences ≥ 60 s: "
                   + (", ".join(f"{mock.fmt_ts(g['start'])} ({g['length']} s)" for g in sig["silences"]) or "none"))
        timeline = "\n\n".join(f"[{mock.fmt_ts(s['t'])}]\n{s['code']}" for s in m["snapshots"][-6:])
        fu_txt = "\n".join(f"Q ({f['source']}): {f['question']}\nA: {f.get('answer') or '(no answer)'}"
                           for f in m["followups"])
        report = {"tests": tests.to_dict(), "signals": sig, "axes": None, "verdict": None, "summary": "",
                  "top_fixes": [], "fail_reason": ""}
        try:
            rubric = RUBRIC.read_text() if RUBRIC.exists() else ""
            sc = llm.score_mock(self._require_cli(), rubric, m["company"], m["statement"],
                                mock.transcript_text(m["transcript"]), timeline, m["final_code"], tests_txt,
                                fu_txt, sig_txt)
            report.update(sc)
            report["verdict"] = mock.verdict({a: v["score"] for a, v in sc["axes"].items()})
        except llm.LLMError as exc:
            errors.append(f"scoring failed: {exc}")
        if tests.ran:
            solved = tests.passed == tests.total
        else:                                    # no hidden tests: Claude's reading of the code decides
            solved = report["axes"] is not None and report["fail_reason"] in ("", "slow")
        clean = solved and not report["fail_reason"]
        report["log_prefill"] = {
            "name": m["title"], "url": m["url"], "rating": m["rating"], "kind": "core",
            "topics": ["Mock"] + ([SUBPATTERNS[m["sub"]]] if m.get("sub") in SUBPATTERNS else []),
            "direct": True, "time": round(sig["solve_minutes"]), "solved": solved,
            "wrong": 0, "hint": False, "reason": "" if clean else (report["fail_reason"] or ("bugs" if tests.ran else "")),
            "note": f"Mock{(' (' + m['company'] + ')') if m['company'] else ''}: {report['verdict'] or ''} · "
                    + (report["summary"].split(". ")[0] if report["summary"] else "")}
        with self.mock_lock:
            m2 = self._mock(mid)
            m2.update({"transcript": m["transcript"], "report": report, "phase": "done",
                       "error": "; ".join(filter(None, [m2.get("error", "")] + errors))})
            mock.save(self.paths.mocks, m2)

    def mock_history(self) -> list[dict]:
        """Finished mocks, newest first: what Progress plots and lists."""
        out = []
        for m in mock.history(self.paths.mocks):
            if m["phase"] != "done" or not m.get("report"):
                continue
            r = m["report"]
            out.append({"id": m["id"], "date": m["date"], "company": m["company"], "title": m["title"],
                        "rating": m["rating"], "verdict": r.get("verdict"),
                        "scores": {a: v["score"] for a, v in (r.get("axes") or {}).items()},
                        "tests": f"{r['tests']['passed']}/{r['tests']['total']}" if r["tests"]["ran"] else "—"})
        return out
