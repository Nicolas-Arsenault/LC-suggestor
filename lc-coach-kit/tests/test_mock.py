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
    assert len(starts) == 2 and starts[1] == 300.0                            # 2nd part offset at 05:00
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
