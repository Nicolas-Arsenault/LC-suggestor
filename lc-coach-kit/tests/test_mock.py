"""Mock interviews: pure parts (mock.py) and the whole flow through Coach with fakes (no mic,
no Whisper, no CLI, no network). The hidden tests really run (runner.py)."""

import json
import random
from datetime import datetime

import pytest

from app import llm, mock as M
from app.config import DataPaths
from app.service import Coach
from app.speech import Segment
from app.store import StoreError
from tests.conftest import make_log

C = M.Candidate


def cand(slug, rating=1650, diff="Medium", heat=1.0, reports=0, pattern="heap", sub="heap/top_k"):
    return C(slug, slug, rating, diff, heat, reports, pattern, sub)


def test_choose_filters_and_weights():
    rng = random.Random(0)
    cands = [cand("easy", diff="Easy"), cand("cold", heat=0), cand("far", rating=2400),
             cand("recent", pattern="tries"), cand("ok")]
    picks = {M.choose_problem(cands, [1600, 1750], set(), set(), ["tries"], rng).slug for _ in range(30)}
    assert picks == {"ok"}
    hard = cand("hard", diff="Hard")
    assert M.choose_problem([hard], [1600, 1750], set(), set(), [], rng) is None
    assert M.choose_problem([hard], [1750, 1900], set(), set(), [], rng).slug == "hard"   # bar ≥ 1850
    # widened when nothing is in the band; reported + weak + uncovered weigh 8×
    assert M.choose_problem([cand("near", rating=1820)], [1600, 1750], set(), set(), [], rng).slug == "near"
    a, b = cand("plain"), cand("boosted", reports=1, pattern="graph_bfs_dfs", sub="graph_bfs_dfs/grid_fill")
    n = sum(M.choose_problem([a, b], [1600, 1750], {"graph_bfs_dfs"}, {"graph_bfs_dfs/grid_fill"}, [],
                             random.Random(i)).slug == "boosted" for i in range(400))
    assert 320 < n < 390                                                                    # ≈ 8/9


def test_verdict_thresholds():
    assert M.verdict({"communication": 4, "problem_solving": 4, "coding": 3, "verification": 3}) == "strong hire"
    assert M.verdict({"communication": 3, "problem_solving": 3, "coding": 3, "verification": 3}) == "hire"
    assert M.verdict({"communication": 3, "problem_solving": 2, "coding": 3, "verification": 2}) == "lean hire"
    assert M.verdict({"communication": 4, "problem_solving": 4, "coding": 4, "verification": 1}) == "no hire"


def test_signals():
    tr = [{"start": 10, "end": 20, "text": "a"}, {"start": 100, "end": 110, "text": "b"}]
    snaps = [{"t": 30, "code": "class Solution:\n    def f(self):"}, {"t": 60, "code": "x = 1"}]
    s = M.signals(tr, snaps, "class Solution:\n    def f(self):", 5, 200)
    assert s["first_code_s"] == 60 and s["solve_minutes"] == 3.2
    assert s["silences"] == [{"start": 20, "length": 80}, {"start": 110, "length": 90}]
    assert s["talk_share"] == round(20 / 195, 2)


def test_due_twice_a_week():
    h = [{"phase": "done", "date": "2026-12-07"}]          # Monday
    assert M.due(h, "2026-12-08")["due"] is False          # only 1 day since
    assert M.due(h, "2026-12-09")["due"] is True
    h.append({"phase": "done", "date": "2026-12-09"})
    assert M.due(h, "2026-12-12")["due"] is False          # 2 this week
    assert M.due(h, "2026-12-14")["due"] is True           # new week


def test_ids_cant_escape_the_folder(tmp_path):
    with pytest.raises(KeyError):
        M.load(tmp_path, "../../etc")


# ------------------------------------------------------------------ the whole flow

HEADER = "from typing import *\n"
REF = "class Solution:\n    def addTwo(self, a: int, b: int) -> int:\n        return a + b\n"
DATASET = {"add-two": {"id": 9001, "difficulty": "Medium", "tags": ["Math"], "date": "2024-01-01",
                       "description": "Return a + b.", "starter": "class Solution:\n    def addTwo(self, a: int, b: int) -> int:\n",
                       "entry": "Solution().addTwo", "header": HEADER, "reference": REF,
                       "asserts": ["assert candidate(a=1, b=2) == 3", "assert candidate(a=-1, b=1) == 0"]}}


class FakeCLI(llm.ClaudeCLI):
    def __init__(self):
        super().__init__(binary="fake")
        self.prompts = []

    def available(self):
        return True

    def run_json(self, prompt, schema):
        self.prompts.append(prompt)
        props = schema.get("properties", {})
        if "reply" in props:
            return {"reply": "Inputs fit in 32-bit ints."}
        if "followups" in props:
            return {"followups": [{"question": "What if a and b are huge?", "source": "reported: Google 2026-11-30"},
                                  {"question": "Complexity?", "source": "common"}]}
        if "axes" in props:
            return {"axes": {a: {"score": 3, "evidence": ["[00:05] I'll add them"]} for a in M.AXES},
                    "summary": "Solid. Talked through it.", "top_fixes": ["dry-run earlier"], "fail_reason": ""}
        return {}


class FakeWhisper:
    def missing(self):
        return []

    def transcribe(self, path):
        return [Segment(0.0, 2.0, "what is the input range")] if "clip" in path.name else \
            [Segment(0.0, 5.0, "I'll just add them"), Segment(6.0, 9.0, "it's constant time")]


@pytest.fixture
def coach(tmp_path):
    p = DataPaths(tmp_path)
    p.log.write_text(json.dumps(make_log([])))
    p.ratings.write_text(json.dumps([{"rating": 1650, "title": "Add Two", "slug": "add-two"}]))
    p.coach_log.write_text(json.dumps({"meta": {"band": [1600, 1750]}}))
    p.lc_dataset.write_text(json.dumps({"problems": DATASET}))
    p.company_freq.write_text(json.dumps({"fetched": "2026-12-08", "problems": {
        "add-two": {"difficulty": "MEDIUM", "topics": ["math"], "freq": {"Google": {"30d": 80}}}}}))
    p.interview_reports.write_text(json.dumps({"fetched": "2026-12-08", "posts": {"77": {
        "title": "Google onsite", "company": "Google", "date": "2026-11-30", "content": "",
        "extracted": [{"slug": "add-two", "problem": "add", "follow_ups": ["huge numbers?"], "round": "onsite"}]}}}))
    clock = {"t": datetime(2026, 12, 8, 10, 0, 0)}
    c = Coach(p, clock=lambda: clock["t"], cli=FakeCLI(), transcriber=FakeWhisper())
    c._clock = clock
    return c


def test_full_mock_flow(coach):
    st = coach.mock_status()
    assert st["missing"] == [] and st["due"]["due"]
    with pytest.raises(StoreError, match="unknown company"):
        coach.mock_start("Initech")
    m = coach.mock_start("Google", seed=1)
    assert m["slug"] == "add-two" and "Google" in m["intro"] and m["reported"][0]["follow_ups"] == ["huge numbers?"]
    assert "reference" not in m and "asserts" not in m                       # hidden from the browser
    with pytest.raises(StoreError, match="already in progress"):
        coach.mock_start()
    mid = m["id"]
    out = coach.mock_clip(mid, b"audio", "webm", "clarify")
    assert out == {"heard": "what is the input range", "reply": "Inputs fit in 32-bit ints."}
    coach._clock["t"] = datetime(2026, 12, 8, 10, 1, 0)
    coach.mock_begin_solve(mid)
    coach.mock_chunk(mid, b"part1", first=True)
    coach.mock_chunk(mid, b"part2")
    coach._clock["t"] = datetime(2026, 12, 8, 10, 5, 0)
    coach.mock_chunk(mid, b"after-reload", first=True)                      # a new recorder → a new part
    coach.mock_snapshot(mid, DATASET["add-two"]["starter"])
    coach._clock["t"] = datetime(2026, 12, 8, 10, 12, 0)
    code = REF.replace("return a + b", "return a + b + (a < 0)")                # fails the 2nd assert
    s = coach.mock_submit(mid, code)
    assert [f["source"] for f in s["followups"]] == ["reported: Google 2026-11-30", "common"]
    assert "huge numbers?" in coach.cli.prompts[-1]                           # reported follow-ups were given
    coach.mock_clip(mid, b"a", "webm", "followup", index=0)
    done = coach.mock_finish(mid, background=False)
    r = done["report"]
    assert done["phase"] == "done" and r["tests"]["passed"] == 1 and r["tests"]["total"] == 2
    assert r["verdict"] == "hire" and r["signals"]["solve_minutes"] > 0
    assert r["log_prefill"]["solved"] is False and r["log_prefill"]["reason"] == "bugs"
    assert r["log_prefill"]["topics"][0] == "Mock"
    assert not list((coach.paths.mocks / mid).glob("part-*"))                 # audio deleted
    starts = [t["start"] for t in done["transcript"] if t["text"] == "I'll just add them"]
    assert starts == [60.0, 300.0]                                            # each part at its own offset
    assert any(t["who"] == "interviewer" for t in done["transcript"])
    hist = coach.mock_history()
    assert hist[0]["scores"]["coding"] == 3 and hist[0]["tests"] == "1/2" and hist[0]["company"] == "Google"
    with pytest.raises(StoreError, match="no mock problem"):
        coach.mock_start()                                                    # the only problem was used


def test_abandoned_mock_frees_its_problem(coach):
    m = coach.mock_start()
    coach.mock_abandon(m["id"])
    assert coach.mock_start()["slug"] == "add-two"


def test_start_requires_setup(coach):
    class Missing(FakeWhisper):
        def missing(self):
            return ["whisper.cpp (brew install whisper-cpp)"]
    coach.transcriber = Missing()
    with pytest.raises(StoreError, match="whisper"):
        coach.mock_start()


def test_api_routes(coach):
    from fastapi.testclient import TestClient
    from app.main import create_app
    c = TestClient(create_app(coach=coach))
    m = c.post("/api/mock/start", json={"company": ""}).json()
    r = c.post(f"/api/mock/{m['id']}/clip?purpose=clarify", content=b"audio")
    assert r.status_code == 200 and r.json()["reply"]
    assert c.post(f"/api/mock/{m['id']}/begin").json()["phase"] == "solve"
    assert c.post(f"/api/mock/{m['id']}/chunk", content=b"x").json() == {"ok": True}
    assert c.post(f"/api/mock/{m['id']}/submit", json={"code": REF}).json()["phase"] == "followup"
    assert c.get("/api/mock/nope-1").status_code == 404
    assert c.post(f"/api/mock/{m['id']}/abandon").json()["phase"] == "abandoned"


# ------------------------------------------------------------------ review fixes (2026-12-08)

def test_readiness_replay_never_swaps_the_clock(coach, monkeypatch):
    """Bug: readiness_history swapped self.clock, so concurrent requests saw a past date."""
    from app import coverage, service
    from tests.conftest import make_entry
    log = make_log([make_entry(id="a", date="2026-11-10", ts=1), make_entry(id="b", date="2026-11-20", ts=2),
                    make_entry(id="c", date="2026-12-08", ts=3)])
    coach.paths.log.write_text(json.dumps(log))
    clock_before, seen_today, seen_clock = coach.clock, [], []
    real = coverage.compute

    def spy(entries, pairs, rating_of, today, key, share):
        seen_today.append((today, len(entries)))
        seen_clock.append(coach.today())          # what a concurrent request would read
        return real(entries, pairs, rating_of, today, key, share)
    monkeypatch.setattr(service.coverage, "compute", spy)
    coach.readiness_history()
    assert coach.clock is clock_before
    assert set(seen_clock) == {datetime(2026, 12, 8).date()}
    assert (datetime(2026, 11, 10).date(), 1) in seen_today and (datetime(2026, 11, 17).date(), 1) in seen_today


def test_logged_mock_counts_for_readiness(coach):
    """The report's log prefill, saved as is, is a clean timed mock for readiness criterion 5."""
    from app import readiness, stats
    from app.patterns import is_mock
    m = coach.mock_start()
    coach.mock_begin_solve(m["id"])
    coach.mock_submit(m["id"], REF)
    r = coach.mock_finish(m["id"], background=False)["report"]
    pre = dict(r["log_prefill"])
    assert pre.pop("direct") is True
    e = coach.add_entry({**pre, "date": "2026-12-08", "cap": 45, "felt": ""})
    saved = next(x for x in coach._log()["entries"] if x["name"] == pre["name"])
    assert is_mock(saved) and stats.is_clean(saved)


def test_scoring_resumes_after_restart(coach):
    """Bug: a server restart mid-scoring left the mock in "scoring" forever (page polled, new mocks blocked)."""
    m = coach.mock_start()
    coach.mock_submit(m["id"], REF)
    raw = M.load(coach.paths.mocks, m["id"])
    raw["phase"] = "scoring"                                  # what a crash during _score leaves behind
    M.save(coach.paths.mocks, raw)
    fresh = Coach(coach.paths, clock=coach.clock, cli=FakeCLI(), transcriber=FakeWhisper())
    fresh.mock_get(m["id"])                                   # the page's poll restarts scoring
    for _ in range(100):
        if M.load(coach.paths.mocks, m["id"])["phase"] == "done":
            break
        import time; time.sleep(0.05)
    assert M.load(coach.paths.mocks, m["id"])["phase"] == "done" and not fresh.scoring


def test_clip_timing_windows_and_phases(coach):
    m = coach.mock_start()
    mid = m["id"]
    coach._clock["t"] = datetime(2026, 12, 8, 10, 0, 30)
    coach.mock_clip(mid, b"a", "webm", "clarify")             # FakeWhisper: a 2 s question
    raw = M.load(coach.paths.mocks, mid)
    q = next(t for t in raw["transcript"] if t["who"] == "candidate")
    assert (q["start"], q["end"]) == (28.0, 30.0)             # bug: the start was the arrival time
    assert raw["quiet"][0] == [28.0, 30.0] and raw["quiet"][1][0] == 30.0
    with pytest.raises(StoreError, match="followup clip"):
        coach.mock_clip(mid, b"a", "webm", "followup")        # bug: clips were accepted in any phase
    coach.mock_abandon(mid)
    with pytest.raises(StoreError, match="abandoned"):
        coach.mock_clip(mid, b"a", "webm", "clarify")


def test_recording_drops_clip_and_interviewer_windows():
    segs = [{"start": 10, "end": 12, "text": "my question again"}, {"start": 13, "end": 16, "text": "tts voice"},
            {"start": 40, "end": 45, "text": "me thinking"}]
    assert [s["text"] for s in M.drop_overlapping(segs, [[9, 12.5], [13, 17]])] == ["me thinking"]


def test_signals_count_overlaps_once_and_only_the_candidate():
    tr = [{"start": 0, "end": 60, "text": "a"}, {"start": 30, "end": 60, "text": "dup"},
          {"start": 70, "end": 80, "text": "reply", "who": "interviewer"}]
    s = M.signals(tr, [], "", 0, 100)
    assert s["talk_share"] == 0.6                             # bug: overlapping segments were summed twice


def test_recent_unclassified_mock_blocks_nothing():
    c = cand("x", pattern=None, sub=None)
    assert M.choose_problem([c], [1600, 1750], set(), set(), [None], random.Random(0)).slug == "x"


def test_prefill_without_tests_uses_claudes_verdict(coach):
    """Bug: when hidden tests couldn't run, the log prefill said "unsolved, bugs"."""
    DATASET["add-two"]["asserts"], saved = [], DATASET["add-two"]["asserts"]
    try:
        coach.paths.lc_dataset.write_text(json.dumps({"problems": DATASET}))
        m = coach.mock_start()
        coach.mock_submit(m["id"], REF)
        r = coach.mock_finish(m["id"], background=False)["report"]
    finally:
        DATASET["add-two"]["asserts"] = saved
    assert r["tests"]["ran"] is False
    assert r["log_prefill"]["solved"] is True and r["log_prefill"]["reason"] == ""


def _only_problem(coach, slug, title):
    """Make `slug` the only candidate: rated, asked by Google, NOT in LeetCodeDataset."""
    coach.paths.ratings.write_text(json.dumps([{"rating": 1650, "title": title, "slug": slug}]))
    coach.paths.company_freq.write_text(json.dumps({"fetched": "2026-12-08", "problems": {
        slug: {"difficulty": "MEDIUM", "topics": ["design"], "freq": {"Google": {"30d": 80}}}}}))
    coach.paths.lc_dataset.write_text(json.dumps({"problems": {}}))
    coach.paths.interview_reports.write_text(json.dumps({"fetched": "2026-12-08", "posts": {}}))
    from app.patterns import RatingsIndex
    coach.base_index = RatingsIndex.load(coach.paths.ratings)   # loaded once at Coach creation
    coach._mtime_cache.clear()
    coach._heat_cache = None


def test_design_problem_outside_the_dataset_is_mocked(coach, monkeypatch):
    """Gap: design problems (LRU Cache, …) weren't in LeetCodeDataset, so mocks never picked them."""
    from app import statement
    _only_problem(coach, "lru-cache", "LRU Cache")
    monkeypatch.setattr(coach, "_fetch_statement",
                        lambda slug: statement.Statement("Design an LRU cache.", "class LRUCache:\n", False))
    m = coach.mock_start()
    assert m["slug"] == "lru-cache" and m["statement"] == "Design an LRU cache." and m["has_tests"] is False
    coach.mock_submit(m["id"], "class LRUCache:\n    pass\n")
    r = coach.mock_finish(m["id"], background=False)["report"]
    assert r["tests"]["ran"] is False and "judge correctness by reading the code" in coach.cli.prompts[-1]


def test_premium_problem_without_statement(coach, monkeypatch):
    """Premium (user has LeetCode Premium): no statement without a login → read it on LeetCode;
    the CLI is told which exact problem it is."""
    from app import statement
    _only_problem(coach, "max-stack", "Max Stack")
    monkeypatch.setattr(coach, "_fetch_statement", lambda slug: statement.Statement(None, "", True))
    m = coach.mock_start()
    assert m["slug"] == "max-stack" and m["statement"] == ""
    coach.mock_clip(m["id"], b"a", "webm", "clarify")
    assert 'LeetCode problem "Max Stack"' in coach.cli.prompts[-1]


def test_statement_html_to_text_and_fetch():
    from app import statement
    t = statement.html_to_text("<p>Given <code>nums</code>, return x<sup>2</sup>.</p><pre>Input: [1, 2]\n"
                               "Output: 3</pre><ul><li>1 &lt;= n</li></ul>")
    assert t == "Given nums, return x^2.\n\nInput: [1, 2]\nOutput: 3\n\n- 1 <= n"

    def post(url, body, headers, timeout):
        return {"data": {"question": {"isPaidOnly": True, "content": None, "codeSnippets": None}}}
    assert statement.fetch("max-stack", post) == statement.Statement(None, "", True)


def test_human_mock_counts_and_skip_week(coach):
    """User, 2026-12-08: the AI mock is optional; a mock with a person counts the same way."""
    assert coach.mock_status()["due"]["due"] is True
    h = coach.mock_log_human({"company": "Google", "title": "LRU Cache", "url": "https://leetcode.com/problems/lru-cache/",
                              "scores": {"communication": 3, "problem_solving": 3, "coding": 4, "verification": 2},
                              "notes": "Missed the eviction edge case."})
    assert h["kind"] == "human" and h["report"]["verdict"] == "hire"           # computed from 4 scores
    assert h["log_prefill"]["topics"] == ["Mock"] and h["log_prefill"]["direct"] is True
    st = coach.mock_status()
    assert st["due"]["this_week"] == 1 and st["due"]["due"] is False and st["active"] is None
    hist = coach.mock_history()
    assert hist[0]["kind"] == "human" and hist[0]["scores"]["coding"] == 4 and hist[0]["tests"] == "—"
    # partial scores + the interviewer's own verdict; no problem named → no log prefill
    h2 = coach.mock_log_human({"date": "2026-12-01", "scores": {"coding": 2}, "verdict": "lean no hire"})
    assert h2["report"]["verdict"] == "lean no hire" and "log_prefill" not in h2
    with pytest.raises(StoreError):
        coach.mock_log_human({"scores": {"coding": 7}})
    with pytest.raises(StoreError):
        coach.mock_log_human({"company": "Initech"})


def test_skip_week_hides_the_suggestion(coach):
    assert coach.mock_status()["due"]["due"] is True
    st = coach.mock_skip_week()
    assert st["due"]["due"] is False and st["due"]["skipped"] is True
    coach._clock["t"] = datetime(2026, 12, 14, 9, 0, 0)        # next ISO week
    assert coach.mock_status()["due"]["due"] is True
    assert coach.mock_history() == []                          # the skips file isn't a mock


def test_api_human_and_skip(coach):
    from fastapi.testclient import TestClient
    from app.main import create_app
    c = TestClient(create_app(coach=coach))
    assert c.post("/api/mock/skip-week").json()["due"]["skipped"] is True
    assert c.post("/api/mock/human", json={"title": "X", "scores": {"coding": 9}}).status_code == 422
    assert c.post("/api/mock/human", json={"title": "X"}).json()["kind"] == "human"
