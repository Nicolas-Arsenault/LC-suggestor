"""OOD / low-level-design mocks: the problem bank (lld.py), the LLD report pass (reports.py), the
pick and code facts (mock.py) and the whole OOD flow through Coach. Network, CLI and Whisper faked."""

import json
import random
from datetime import date, datetime

import pytest

from app import lld, mock as M, reports as R
from app.store import StoreError
from tests.test_mock import FakeCLI, coach  # noqa: F401 (fixture)

PARKING_MD = """# Designing a Parking Lot System

## Requirements
1. The parking lot should have multiple levels.
2. It should support **cars**, motorcycles and trucks.
- Spots are assigned by vehicle size.

## UML Class Diagram
![](../class-diagrams/parkinglot.png)

## Implementations
#### [Java Implementation](../solutions/java/src/parkinglot/)
#### [Python Implementation](../solutions/python/parkinglot/)

## Classes, Interfaces and Enumerations
1. The **ParkingLot** class is a singleton.
2. The **Vehicle** class is abstract.

## Design Patterns Used:
1. Singleton Pattern: one lot.
2. Strategy Pattern: fees.
"""
TREE = {"tree": [
    {"path": "problems/parking-lot.md", "type": "blob"},
    {"path": "problems/empty.md", "type": "blob"},
    {"path": "solutions/python/parkinglot/parking_lot.py", "type": "blob"},
    {"path": "solutions/python/parkinglot/parking_lot_demo.py", "type": "blob"},
    {"path": "solutions/python/parkinglot/README.md", "type": "blob"},
    {"path": "solutions/python/parkinglot", "type": "tree"}]}


def fake_fetch(calls):
    def fetch(url, timeout):
        calls.append(url)
        if url == lld.TREE_URL:
            return json.dumps(TREE).encode()
        files = {"problems/parking-lot.md": PARKING_MD, "problems/empty.md": "# Designing Nothing\n\nno sections",
                 "solutions/python/parkinglot/parking_lot.py": "class ParkingLot: pass",
                 "solutions/python/parkinglot/parking_lot_demo.py": "ParkingLot()"}
        return files[url[len(lld.RAW):]].encode()
    return fetch


def test_bank_build_parses_and_skips_unusable(tmp_path):
    calls = []
    doc = lld.build(fake_fetch(calls), today=date(2026, 12, 8))
    assert list(doc["problems"]) == ["parking-lot"]                 # no requirements → not usable
    p = doc["problems"]["parking-lot"]
    assert p["title"] == "Parking Lot System" and p["prompt"] == "Design a Parking Lot System."
    assert p["requirements"] == ["The parking lot should have multiple levels.",
                                 "It should support cars, motorcycles and trucks.", "Spots are assigned by vehicle size."]
    assert p["patterns"] == ["Singleton Pattern: one lot.", "Strategy Pattern: fees."]
    assert "ParkingLot class is a singleton" in p["classes"]
    assert p["reference"].index("parking_lot.py") < p["reference"].index("parking_lot_demo.py")   # demo last
    assert not any(u.endswith("README.md") for u in calls) and "GPL" in doc["license"]
    assert sum(u.startswith("https://api.github.com") for u in calls) == 1                      # one API call
    path = tmp_path / "bank.json"
    assert lld.ensure(path, fake_fetch([])) == 1 and lld.ensure(path, lambda u, t: 1 / 0) == 1   # cached


def test_bank_failure_is_not_fatal(tmp_path):
    logs = []
    assert lld.ensure(tmp_path / "b.json", lambda u, t: (_ for _ in ()).throw(OSError("offline")), logs.append) == 0
    assert "offline" in logs[0] and lld.load(tmp_path / "b.json") == {}


# ------------------------------------------------------------------ reports: the LLD pass

def test_lld_pass_extracts_checkpoints_and_merges(tmp_path):
    path = tmp_path / "r.json"
    posts = {"1": {"title": "Amazon SDE2 onsite", "company": "Amazon", "date": "2026-12-01",
                   "content": "Round 3 was LLD: design a parking lot", "extracted": []},
             "2": {"title": "Google phone", "company": "Google", "date": "2026-12-02",
                   "content": "two sum", "extracted": []}}
    path.write_text(json.dumps({"fetched": "2026-12-08", "posts": posts}))
    m = R.ReportMiner(path, ("Amazon", "Google"), post=lambda *a: {"data": {"ugcArticleDiscussionArticles": {"edges": []}}},
                      sleep=lambda s: None, today=lambda: date(2026, 12, 8))
    seen = []

    def extract_lld(chunk):
        seen.extend(c["topic"] for c in chunk)
        return {"1": [{"title": "Parking lot", "bank_id": "parking-lot", "requirements": ["3 sizes"],
                       "follow_ups": ["add EV charging?"], "round": "onsite"},
                      {"title": "Thing", "bank_id": "made-up", "requirements": [], "follow_ups": [], "round": ""}]}
    m.start(None, set(), background=False, extract_lld=extract_lld, bank_ids={"parking-lot"})
    assert seen == ["1"]                                            # only posts that mention an LLD round
    doc = json.loads(path.read_text())
    assert doc["posts"]["1"]["lld"][0]["bank_id"] == "parking-lot"
    assert doc["posts"]["1"]["lld"][1]["bank_id"] == ""             # unknown bank id dropped
    assert "lld" not in doc["posts"]["2"]
    q = R.quality(doc, date(2026, 12, 8))["lld"]
    assert q == {"posts": 1, "read": 1, "questions": 2, "in_bank": 1, "with_followups": 1}
    # resumable: nothing left to read
    m.start(None, set(), background=False, extract_lld=lambda c: (_ for _ in ()).throw(AssertionError), bank_ids=set())
    # merge-safe: a concurrent writer's older copy (no lld yet) doesn't erase the result
    stale = {"fetched": "2026-12-08", "posts": {k: {kk: vv for kk, vv in v.items() if kk != "lld"}
                                                for k, v in doc["posts"].items()}}
    m._save(stale)
    assert json.loads(path.read_text())["posts"]["1"]["lld"][0]["title"] == "Parking lot"
    assert stale["posts"]["1"]["lld"]                               # and the stale copy picked it up
    assert R.lld_questions(doc)[0]["company"] == "Amazon"


# ------------------------------------------------------------------ pick + facts

BANK = {"parking-lot": {"title": "Parking Lot", "prompt": "Design a Parking Lot.", "requirements": ["levels", "sizes"],
                        "classes": "", "patterns": [], "reference": "class ParkingLot: ..."},
        "elevator-system": {"title": "Elevator System", "prompt": "Design an Elevator System.",
                            "requirements": ["n elevators"], "classes": "", "patterns": [], "reference": ""}}


def q(title, company, day, bank_id=""):
    return {"title": title, "bank_id": bank_id, "company": company, "date": day, "requirements": [], "follow_ups": []}


def test_ood_candidates_weights_and_filters():
    today = date(2026, 12, 8)
    qs = [q("Parking lot", "Amazon", "2026-11-01", "parking-lot"),        # recent → 2
          q("Parking lot", "Amazon", "2026-03-01", "parking-lot"),        # within a year → 1
          q("Parking lot", "Amazon", "2025-06-01", "parking-lot"),        # too old → 0
          q("Design a Rate Limiter", "Amazon", "2026-11-02"), q("rate limiter", "Uber", "2026-11-03"),
          q("Music player", "Amazon", "2026-11-04"),                       # reported once → not a candidate
          q("LLD (problem not specified)", "Amazon", "2026-11-05"), q("Unspecified system", "Amazon", "2026-11-06"),
          q("LLD problem not specified", "Uber", "2026-11-05")]
    c = {x.key: x for x in M.ood_candidates(BANK, qs, today)}
    assert c["parking-lot"].weight_reports == 3 and c["elevator-system"].weight_reports == 0
    assert c["report:rate limiter"].weight_reports == 4 and not c["report:rate limiter"].in_bank
    assert "report:music player" not in c and not any("specified" in k for k in c)
    amazon = {x.key for x in M.ood_candidates(BANK, qs, today, "Amazon")}
    assert "report:rate limiter" not in amazon                             # only 1 Amazon report
    picks = [M.choose_ood(list(c.values()), {"parking-lot"}, random.Random(i)).key for i in range(50)]
    assert "parking-lot" not in picks and M.choose_ood([], set(), random.Random(0)) is None


OOD_CODE = '''
from abc import ABC, abstractmethod
from enum import Enum

class Size(Enum):
    SMALL = 1
    LARGE = 2

class Vehicle(ABC):
    @abstractmethod
    def size(self) -> Size: ...

class Car(Vehicle):
    def size(self):
        return Size.SMALL

class Lot:
    def __init__(self):
        self.spots: dict[int, Vehicle] = {}

    def park(self, v: Vehicle) -> int:
        return 1
'''


def test_ood_facts():
    f = M.ood_facts(OOD_CODE)
    by = {c["name"]: c for c in f["classes"]}
    assert f["parses"] and by["Size"]["enum"] and by["Vehicle"]["abstract"] == ["size"]
    assert by["Car"]["bases"] == ["Vehicle"] and by["Car"]["uses"] == ["Size"]   # the base isn't a "use"
    assert by["Lot"]["uses"] == ["Vehicle"] and by["Lot"]["methods"] == ["__init__", "park"]
    assert "abstract class Vehicle(ABC)" in M.ood_facts_text(f)
    bad = M.ood_facts("class A:\n  def f(self)\n")
    assert bad["parses"] is False and "line 2" in bad["error"] and "NOT parse" in M.ood_facts_text(bad)
    assert M.ood_facts_text(M.ood_facts("x = 1")).startswith("No classes")


def test_due_is_per_type():
    h = [{"phase": "done", "date": "2026-12-07", "type": "ood"}]
    assert M.due(h, "2026-12-10", kind="ood")["due"] is False             # 1 OOD this week = enough
    assert M.due(h, "2026-12-10")["due"] is True                          # coding still suggested
    h2 = [{"phase": "done", "date": "2026-12-07"}, {"phase": "done", "date": "2026-12-09"}]
    assert M.due(h2, "2026-12-11")["due"] is False and M.due(h2, "2026-12-11", kind="ood")["due"] is True
    assert M.due([], "2026-12-10", kind="ood", skipped={M.skip_key("ood", date(2026, 12, 10))})["skipped"]
    assert M.due([], "2026-12-10", skipped={M.skip_key("ood", date(2026, 12, 10))})["due"] is True


def test_verdict_for_ood_axes():
    assert M.verdict({a: 3 for a in M.OOD_AXES}, M.OOD_AXES) == "hire"
    assert M.verdict({a: 3 for a in M.AXES}, M.OOD_AXES) == "no hire"     # missing axes


# ------------------------------------------------------------------ the whole OOD flow

class OodCLI(FakeCLI):
    def run_json(self, prompt, schema):
        props = schema.get("properties", {})
        if "axes" in props and "requirements" in props:
            self.prompts.append(prompt)
            return {"axes": {a: {"score": 3, "evidence": ["[00:05] two sizes"]} for a in M.OOD_AXES},
                    "requirements": [{"requirement": "levels", "status": "covered", "note": ""},
                                     {"requirement": "sizes", "status": "bogus", "note": "x"}],
                    "summary": "Good model.", "top_fixes": ["ask about payment"]}
        if "requirements" in props:
            self.prompts.append(prompt)
            return {"requirements": ["per-client limits", "sliding window", " "]}
        if "keep" in props:
            self.prompts.append(prompt)
            return {"keep": [11, 0, 3, 99, -1, 3]}                        # out of range / dupes dropped
        return super().run_json(prompt, schema)


@pytest.fixture
def ood_coach(coach):  # noqa: F811
    coach.cli = OodCLI()
    coach.paths.lld_bank.write_text(json.dumps({"problems": {"parking-lot": BANK["parking-lot"]}}))
    return coach


def test_full_ood_flow(ood_coach):
    c = ood_coach
    st = c.mock_status()
    assert st["due_ood"]["due"] and st["ood_bank"] == 1 and st["ood_axes"] == list(M.OOD_AXES)
    with pytest.raises(StoreError, match="type must be"):
        c.mock_start(kind="system")
    m = c.mock_start("Amazon", seed=1, kind="ood")
    assert m["type"] == "ood" and m["statement"] == "Design a Parking Lot." and "object-oriented" in m["intro"]
    assert "requirements" not in m and "reference" not in m and "reference_design" not in m   # hidden
    mid = m["id"]
    out = c.mock_clip(mid, b"audio", "webm", "clarify")
    assert out["reply"] == "Inputs fit in 32-bit ints."
    assert "- levels" in c.cli.prompts[-1] and "Don't list or volunteer" in c.cli.prompts[-1]  # spec given, not leaked
    c._clock["t"] = datetime(2026, 12, 8, 10, 1, 0)
    c.mock_begin_solve(mid)
    c.mock_chunk(mid, b"part1", first=True)
    c._clock["t"] = datetime(2026, 12, 8, 10, 30, 0)
    s = c.mock_submit(mid, OOD_CODE)
    assert len(s["followups"]) == 2 and "class Lot" in c.cli.prompts[-1]
    done = c.mock_finish(mid, background=False)
    r = done["report"]
    assert done["phase"] == "done" and r["verdict"] == "hire" and set(r["axes"]) == set(M.OOD_AXES)
    assert r["requirements"][1]["status"] == "missed"                       # invalid status sanitized
    assert r["facts"]["parses"] and "log_prefill" not in r and not r["tests"]["ran"]
    assert "abstract class Vehicle" in c.cli.prompts[-1] and "class ParkingLot" in c.cli.prompts[-1]
    assert done["reference_design"] == "class ParkingLot: ..." and done["requirements"] == ["levels", "sizes"]
    hist = c.mock_history()
    assert hist[0]["type"] == "ood" and hist[0]["scores"]["modeling"] == 3
    st = c.mock_status()
    assert not st["due_ood"]["due"] and st["due"]["due"]                   # OOD doesn't count as coding
    with pytest.raises(StoreError, match="no OOD problem"):
        c.mock_start(kind="ood")                                            # the only problem was done


def test_long_bank_spec_is_trimmed(ood_coach):
    c = ood_coach
    long = dict(BANK["parking-lot"], requirements=[f"req {i}" for i in range(12)])
    c.paths.lld_bank.write_text(json.dumps({"problems": {"parking-lot": long}}))
    m = c.mock_start(kind="ood")
    assert "11. req 11" in c.cli.prompts[-1]
    assert M.load(c.paths.mocks, m["id"])["requirements"] == ["req 0", "req 3", "req 11"]   # chosen, never rewritten


def test_ood_question_from_reports_gets_a_spec(ood_coach):
    c = ood_coach
    c.paths.lld_bank.write_text(json.dumps({"problems": {}}))
    c.paths.interview_reports.write_text(json.dumps({"fetched": "2026-12-08", "posts": {
        str(i): {"title": "Amazon LLD", "company": "Amazon", "date": "2026-11-2" + str(i), "content": "lld",
                 "extracted": [], "lld": [{"title": "Rate limiter", "bank_id": "", "requirements": ["per user"],
                                           "follow_ups": ["distributed?"], "round": "onsite"}]} for i in (1, 2)}}))
    m = c.mock_start("Amazon", kind="ood")
    assert m["title"] == "Rate limiter" and m["reported"][0]["follow_ups"] == ["distributed?"]
    assert "per user" in c.cli.prompts[-1]                                  # spec grounded in reports
    saved = M.load(c.paths.mocks, m["id"])
    assert saved["requirements"] == ["per-client limits", "sliding window"] and saved["reference"] == ""


def test_ood_human_mock_and_skip(ood_coach):
    c = ood_coach
    with pytest.raises(StoreError):
        c.mock_log_human({"type": "behavioral"})
    out = c.mock_log_human({"type": "ood", "title": "Elevator", "scores": {a: 3 for a in M.OOD_AXES}})
    assert out["type"] == "ood" and out["report"]["verdict"] == "hire" and "log_prefill" not in out
    assert not c.mock_status()["due_ood"]["due"]
    c.mock_skip_week("coding")
    st = c.mock_status()
    assert st["due"]["skipped"] and not st["due_ood"]["skipped"]
    with pytest.raises(StoreError, match="type must be"):
        c.mock_skip_week("other")


def test_ood_api(ood_coach):
    from fastapi.testclient import TestClient
    from app.main import create_app
    t = TestClient(create_app(coach=ood_coach))
    assert t.post("/api/mock/start", json={"type": "nope"}).status_code == 422
    r = t.post("/api/mock/start", json={"type": "ood"})
    assert r.status_code == 200 and r.json()["type"] == "ood"
    assert t.post("/api/mock/skip-week", json={"type": "ood"}).status_code == 200
    assert t.post("/api/mock/skip-week").status_code == 200                # old clients: coding
