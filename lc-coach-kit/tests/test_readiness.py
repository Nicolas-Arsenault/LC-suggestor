import json
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import readiness as r
from app.main import create_app
from app.patterns import CORE_PATTERNS, patterns_for_entry
from app.service import Coach
from app.state import CoachState
from conftest import make_entry
from test_api import NOW, paths  # noqa: F401  (fixture)

TODAY = date(2026, 12, 20)
MISS = dict(solved=False, reason="pattern")


def mk(i, **kw):
    d = (TODAY - timedelta(days=1)).isoformat()
    base = dict(id=f"r{i}", ts=1000 + i, date=d, rating=1720)
    base.update(kw)
    return make_entry(**base)


def st(**kw):
    base = dict(band=[1700, 1850], band_since_ts=0, focus="tries", focus_since_ts=0)
    base.update(kw)
    return CoachState(**base)


def ev(state, entries, slot_of, today, skills=None):
    from app.skill import rate_patterns
    return r.evaluate(state, entries, slot_of, today,
                      skills if skills is not None else rate_patterns(entries, 0, state.band, today))


def by_key(crits):
    return {c.key: c for c in crits}


def test_nothing_met_without_data():
    out = by_key(ev(st(band=[1600, 1750]), [], lambda e: None, TODAY))
    assert list(out) == ["band", "coverage", "mixed", "leaks", "mocks"]
    assert not any(c.met for c in out.values())
    assert "collecting" in out["mixed"].value and out["mocks"].value == "0/5"


def test_band_criterion_edges():
    eight = [mk(i, **({} if i < 8 else MISS)) for i in range(12)]
    assert by_key(ev(st(), eight, lambda e: None, TODAY))["band"].met
    seven = [mk(i, **({} if i < 7 else MISS)) for i in range(12)]
    assert not by_key(ev(st(), seven, lambda e: None, TODAY))["band"].met
    assert not by_key(ev(st(band=[1600, 1750]), eight, lambda e: None, TODAY))["band"].met
    low_rated = [mk(i, rating=1650) for i in range(12)]          # below 1700 → doesn't count
    assert not by_key(ev(st(), low_rated, lambda e: None, TODAY))["band"].met


def test_coverage_requires_all_core_passing():
    from dataclasses import replace
    from app.skill import rate_patterns
    base = rate_patterns([], 0, [1700, 1850], TODAY)
    passing = {p: replace(x, rating=1900, attempts=6, passing=True, gap=0, priority=0) for p, x in base.items()}
    assert by_key(ev(st(), [], lambda e: None, TODAY, passing))["coverage"].met
    one_left = dict(passing, tries=replace(base["tries"], rating=1720, attempts=6, gap=130, priority=143))
    c = by_key(ev(st(), [], lambda e: None, TODAY, one_left))["coverage"]
    from app.patterns import core_patterns
    assert not c.met and "Tries 1720" in c.value and c.value.startswith(f"{len(core_patterns([1700, 1850])) - 1}/")


def test_mixed_recognition_needs_samples_and_rate():
    entries = [mk(i, **({} if i < 7 else MISS)) for i in range(10)]      # 7/10 = 70%
    assert by_key(ev(st(), entries, lambda e: "tail", TODAY))["mixed"].met
    assert not by_key(ev(st(), entries[:9], lambda e: "tail", TODAY))["mixed"].met  # 9 < 10
    assert not by_key(ev(st(), entries, lambda e: "focus", TODAY))["mixed"].met


def test_leak_share():
    ok = [mk(i) for i in range(8)] + [mk(8, **MISS), mk(9, **MISS)]             # 0 leaks
    assert by_key(ev(st(), ok, lambda e: None, TODAY))["leaks"].met
    leaky = ok[:-1] + [mk(9, solved=False, reason="bugs")]                     # 1/2 = 50%
    assert not by_key(ev(st(), leaky, lambda e: None, TODAY))["leaks"].met


def test_mocks_count_only_clean_mock_entries():
    entries = [mk(i, topics=["Mock", "Greedy"]) for i in range(5)] + [mk(9, topics=["Mock"], **MISS)]
    c = by_key(ev(st(), entries, lambda e: None, TODAY))["mocks"]
    assert c.met and c.value == "5/5"


def test_mock_topic_is_not_a_pattern():
    assert patterns_for_entry(make_entry(topics=["Mock", "Greedy"])) == ["greedy_exchange"]
    assert patterns_for_entry(make_entry(topics=["mock"])) == ["other"]


# ---------- API + markdown mirror ----------

def test_today_and_progress_show_readiness(paths):
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW)))
    t = c.get("/api/today").json()
    assert (t["readiness_met"], t["readiness_total"]) == (0, 5)
    p = c.get("/api/progress").json()
    assert [x["key"] for x in p["readiness"]] == ["band", "coverage", "mixed", "leaks", "mocks"]


def test_md_regenerated_after_log_and_original_backed_up(paths):
    md = paths.data_dir / "lc-coach-log.md"
    md.write_text("# hand-written by the coach")
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW)))
    assert (paths.backups / "lc-coach-log.2026-12-20.md").read_text() == "# hand-written by the coach"
    c.post("/api/entries", json={"name": "Problem 150", "solved": False, "reason": "pattern"})
    text = md.read_text()
    assert text.startswith("# LC Coaching Tracker")
    for part in ["Band:** 1600–1750", "Big-tech readiness (0/5)", "## Pattern ratings (bar: 1750)",
                 "Re-solve queue", "Problem 150 · miss · pattern"]:
        assert part in text, part


def test_md_regenerated_after_batch(paths):
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW)))
    c.post("/api/batch", params={"seed": 1})
    assert (paths.data_dir / "lc-coach-log.md").exists()
