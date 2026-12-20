import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import store
from app.config import DataPaths
from app.main import create_app
from app.service import Coach
from conftest import make_entry, make_log

NOW = datetime(2026, 12, 20, 12, 0, 0)
BASELINE = int(datetime(2026, 12, 10).timestamp() * 1000)

RATINGS = [{"rating": 1500 + i, "title": f"Problem {i}", "slug": f"p{i}"} for i in range(300)]
RATINGS.append({"rating": 1625.4, "title": "Happy Students", "slug": "happy-students"})

COACH = {"meta": {"band": [1600, 1750]},
         "resolve_queue": [], "problems": [], "still_open_proposed": []}


@pytest.fixture
def paths(tmp_path):
    p = DataPaths(tmp_path)
    old_miss = make_entry(id="old", ts=1000, date="2026-12-01", name="2860. Happy Students",
                          solved=False, reason="pattern")
    log = make_log([old_miss])
    log["settings"]["statsSinceTs"] = BASELINE
    p.log.write_text(json.dumps(log))
    p.ratings.write_text(json.dumps(RATINGS))
    p.coach_log.write_text(json.dumps(COACH))
    return p


@pytest.fixture
def client(paths):
    return TestClient(create_app(coach=Coach(paths, clock=lambda: NOW)))


def test_startup_creates_backups(paths, client):
    names = {p.name for p in paths.backups.iterdir()}
    assert names == {"lc-log.2026-12-20.json", "lc-coach-log.2026-12-20.json"}


def test_today_shows_reviews_contest_rating_and_level(client):
    t = client.get("/api/today").json()
    assert t["due_count"] == 1 and [r["slug"] for r in t["reviews"]] == ["happy-students"]
    assert t["daily_reviews"] == 3 and t["upsolve"] == []
    assert t["knight"]["rating"] == 1500 and t["knight"]["target"] == 1850
    assert t["level"] == {"level": 1500, "source": "start", "stored": None}


def test_today_shows_at_most_three_reviews_most_valuable_first(client):
    for i in range(5):
        client.post("/api/entries", json={"name": f"Problem {i}", "date": "2026-12-10", "solved": False,
                                          "reason": "pattern" if i == 4 else "slow", "time": 30})
    t = client.get("/api/today").json()
    assert t["due_count"] == 6 and len(t["reviews"]) == 3
    assert t["reviews"][0]["slug"] in {"p4", "happy-students"}           # recognition misses lead


def test_level_setting(client):
    assert client.put("/api/settings", json={"level": 1650}).json()["effective_level"]["source"] == "you"
    assert client.get("/api/today").json()["level"]["level"] == 1650
    for bad in ({"level": 50}, {"level": "x"}, {"evil": 1}, {"level": True}):
        assert client.put("/api/settings", json=bad).status_code == 422
    assert client.put("/api/settings", json={"level": None}).json()["effective_level"]["source"] == "start"


def test_old_low_value_reviews_are_archived_and_can_be_restored(paths):
    from datetime import datetime as dt
    old = [make_entry(id=f"o{i}", ts=2000 + i, date="2026-10-01", name=f"Problem {i}", solved=False,
                      reason="pattern" if i < 2 else "bugs") for i in range(4)]     # 2 low-value "bugs" misses
    log = make_log(old)
    paths.log.write_text(json.dumps(log))
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: dt(2026, 12, 20, 12))))
    t = c.get("/api/today").json()
    archived = c.get("/api/progress").json()["archived"]
    assert {a["slug"] for a in archived} == {"p2", "p3"} and t["due_count"] == 2
    slug = archived[0]["slug"]
    assert c.post(f"/api/queue/{slug}/restore").status_code == 200
    assert c.post(f"/api/queue/{slug}/restore").status_code == 404
    assert slug not in {a["slug"] for a in c.get("/api/progress").json()["archived"]}


def test_add_entry_fills_defaults_and_schedules_resolve(client, paths):
    r = client.post("/api/entries", json={"name": "Problem 150", "solved": False, "reason": "pattern",
                                          "topics": ["Greedy"]})
    assert r.status_code == 201
    body = r.json()
    e = body["entry"]
    assert e["rating"] == 1650 and e["url"] == "https://leetcode.com/problems/p150/"
    assert e["date"] == "2026-12-20" and len(e["id"]) == 16
    assert body["scheduled"] == "2026-12-23"
    saved = store.load_log(paths.log)
    assert saved["entries"][-1] == e                  # exact schema, persisted
    assert set(e) == store.ENTRY_KEYS | {"felt"} and e["felt"] == ""


def test_clean_entry_not_scheduled(client):
    body = client.post("/api/entries", json={"name": "Problem 151", "solved": True}).json()
    assert body["scheduled"] is None


def test_invalid_entry_is_422_and_not_written(client, paths):
    before = paths.log.read_text()
    for bad in [{"name": "x", "kind": "bogus"}, {"name": ""}, {"name": "x", "evil": 1},
                {"name": "x", "date": "yesterday"}]:
        assert client.post("/api/entries", json=bad).status_code == 422
    assert paths.log.read_text() == before


def test_update_and_delete(client, paths):
    eid = client.post("/api/entries", json={"name": "Problem 152", "solved": True}).json()["entry"]["id"]
    r = client.put(f"/api/entries/{eid}", json={"note": "edited", "wrong": 1})
    assert r.status_code == 200 and r.json()["entry"]["note"] == "edited"
    assert client.delete(f"/api/entries/{eid}").status_code == 200
    assert all(e["id"] != eid for e in store.load_log(paths.log)["entries"])
    assert client.delete(f"/api/entries/{eid}").status_code == 404
    assert client.put("/api/entries/nope", json={"note": "x"}).status_code == 404


def test_progress_view(client):
    p = client.get("/api/progress").json()
    assert p["history_count"] == 1 and p["live_count"] == 0
    assert p["buckets_history"]["recognition"]["count"] == 1
    assert p["queue"][0]["slug"] == "happy-students" and p["archived"] == []
    assert p["level"]["level"] == 1500 and "patterns" not in p and "readiness" not in p


def test_logging_writes_the_markdown_mirror(client, paths):
    client.post("/api/entries", json={"name": "Problem 7", "solved": False, "reason": "pattern", "time": 30})
    md = (paths.data_dir / "lc-coach-log.md").read_text()
    assert "Contest rating:** 1500" in md and "Problem 7" in md


def test_import_merges_by_id(client, paths):
    incoming = make_log([make_entry(id="old", ts=1000, date="2026-12-01", name="2860. Happy Students",
                                    solved=False, reason="pattern", note="updated"),
                         make_entry(id="new1", ts=2000)])
    r = client.post("/api/import", json=incoming).json()
    assert r == {"added": 1, "updated": 1, "unchanged": 0}
    log = store.load_log(paths.log)
    assert log["settings"]["statsSinceTs"] == BASELINE   # baseline kept
    assert len(log["entries"]) == 2


def test_import_rejects_invalid(client):
    assert client.post("/api/import", json={"version": 2, "entries": []}).status_code == 422


def test_static_ui_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "LC Coach" in r.text
    js = client.get("/static/app.js")
    assert js.status_code == 200 and js.headers["cache-control"] == "no-cache"


# ---------- M7: CLI-backed endpoints ----------

def test_llm_status_and_parse_log_without_cli(client):
    assert client.get("/api/llm").json() == {"available": False}
    r = client.post("/api/parse-log", json={"text": "solved it"})
    assert r.status_code == 503 and "not available" in r.json()["detail"]


def test_parse_log_with_cli_does_not_save(paths):
    from test_llm import StubCLI
    cli = StubCLI({"name": "Problem 150", "kind": "core", "solved": False, "wrong": 1, "time": None,
                   "hint": False, "reason": "pattern", "topics": ["Greedy"], "note": "n"})
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW, cli=cli)))
    before = paths.log.read_text()
    r = c.post("/api/parse-log", json={"text": "missed the greedy", "prefill": {"rating": 1650}})
    assert r.status_code == 200
    assert r.json()["draft"]["reason"] == "pattern" and r.json()["draft"]["rating"] == 1650
    assert paths.log.read_text() == before          # parsing never writes


def test_felt_round_trips_and_is_validated(client):
    r = client.post("/api/entries", json={"name": "Problem 151", "solved": True, "felt": "struggled",
                                          "topics": ["Greedy"]})
    assert r.status_code == 201 and r.json()["entry"]["felt"] == "struggled"
    bad = client.post("/api/entries", json={"name": "Problem 152", "solved": True, "felt": "meh"})
    assert bad.status_code == 422                       # StoreError → 422, like other invalid fields


# ---------- LeetCode history import (lc_profile.py) ----------

def test_import_view_dedupes_against_the_log(client, paths):
    solved = {"happy-students": {"ts": None}, "p150": {"ts": None}, "unknown-slug": {"ts": None}}
    paths.solved.write_text(json.dumps({"fetched": "2026-12-20", "solved": solved}))
    i = client.get("/api/import-profile").json()
    assert i["count"] == 3 and i["in_log"] == 1 and i["fetched"] == "2026-12-20"
    assert client.get("/api/progress").json()["imported"]["count"] == 3


def test_import_needs_both_cookies_and_never_echoes_them(client, paths):
    r = client.post("/api/import-profile", json={"session": "", "csrf": "x"})
    assert r.status_code == 422 and "paste both" in r.json()["detail"]
    pages = {"data": {"userProgressQuestionList": {"totalNum": 1, "questions": [
        {"titleSlug": "p150", "lastSubmittedAt": "1700000000"}]}}}
    coach = Coach(paths, clock=lambda: NOW)
    coach.importer.post = lambda *a: pages
    c2 = TestClient(create_app(coach=coach))
    r = c2.post("/api/import-profile", json={"session": "SECRET-S", "csrf": "SECRET-C"})
    assert r.status_code == 200 and "SECRET" not in r.text
    coach.importer.join(5)
    assert "SECRET" not in paths.solved.read_text()
    assert c2.get("/api/import-profile").json()["count"] == 1
