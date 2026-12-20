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


def test_today_with_only_history_holds_and_rates_focus(client):
    from app.patterns import core_patterns
    t = client.get("/api/today").json()
    assert t["band"] == [1600, 1750]
    assert t["band_message"].startswith("Holding 1600–1750 · ") and "band solve rate" in t["band_message"]
    assert t["focus"] in core_patterns([1600, 1750]) and t["focus_bar"] == 1750
    assert isinstance(t["focus_rating"], int) and t["focus_why"]
    assert t["due_count"] == 1          # the old Happy Students miss is due
    assert t["goal"] == {"band": [1800, 2000], "to_go": 250}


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


def test_logging_misses_everywhere_lowers_band_and_persists_state(client, paths):
    from app.patterns import TOPIC_TO_PATTERN, core_patterns
    topic = {}
    for t, p in TOPIC_TO_PATTERN.items():
        topic.setdefault(p, t)
    for i, p in enumerate(core_patterns([1600, 1750]) * 2):
        client.post("/api/entries", json={"name": f"Problem {120 + i}", "solved": False, "rating": 1300,
                                          "reason": "pattern", "topics": [topic[p]]})
    t = client.get("/api/today").json()
    assert t["band"][0] < 1600                           # one step per 10 fresh attempts, while still below
    raw = json.loads(paths.coach_log.read_text())
    assert raw["app_state"]["band_history"][0]["why"].startswith("Lowered to 1500–1650")
    assert "pattern_status" not in raw["app_state"]
    assert raw["meta"] == COACH["meta"]                 # other keys preserved


def test_batch_has_no_labels_and_records_served(client, paths):
    b = client.post("/api/batch", params={"seed": 3}).json()
    assert b["items"][0]["resolve"] is True and b["items"][0]["title"] == "Happy Students"
    for item in b["items"]:
        assert set(item) == {"slug", "title", "rating", "url", "resolve", "estimated", "done"}
    served = json.loads(paths.coach_log.read_text())["app_state"]["served"]
    assert {i["slug"] for i in b["items"]} == set(served)
    assert client.get("/api/batch").json() == b
    b2 = client.post("/api/batch", params={"seed": 4, "force": True}).json()
    new1 = {i["slug"] for i in b["items"] if not i["resolve"]}
    new2 = {i["slug"] for i in b2["items"] if not i["resolve"]}
    assert not new1 & new2                               # no repeats across batches


def test_progress_view(client):
    p = client.get("/api/progress").json()
    assert p["history_count"] == 1 and p["live_count"] == 0
    assert p["buckets_history"]["recognition"]["count"] == 1
    assert p["queue"][0]["slug"] == "happy-students"
    assert p["bar"] == 1750 and p["focus"]
    greedy = next(x for x in p["patterns"] if x["pattern"] == "greedy_exchange")
    assert greedy["attempts"] == 1 and greedy["rating"] < 1600 and greedy["state"] == "probe"
    assert {x["state"] for x in p["patterns"]} <= {"passing", "near", "below", "probe"}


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


def test_batch_uses_cli_focus_picker(paths):
    from test_llm import StubCLI

    class Picker(StubCLI):
        def run_json(self, prompt, schema):
            super().run_json(prompt, schema)
            slugs = [line.split(" | ")[0] for line in prompt.splitlines() if " | " in line and line[0] == "p"]
            return {"slugs": slugs[:3]}
    cli = Picker(None)
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW, cli=cli)))
    b = c.post("/api/batch", params={"seed": 1}).json()
    focus_label = c.get("/api/today").json()["focus_label"]
    assert cli.prompts and f'"{focus_label}"' in cli.prompts[0]
    assert len([i for i in b["items"] if not i["resolve"]]) == 3   # Knight push: 1 focus + 1 tail + 1 contest


def test_batch_stays_until_every_problem_is_logged(client, paths):
    b = client.post("/api/batch", params={"seed": 5}).json()
    assert paths.current_batch.exists() and b["done_count"] == 0 and not b["complete"]
    assert client.get("/api/today").json()["batch"] == {"done": 0, "total": len(b["items"]), "complete": False}
    r = client.post("/api/batch", params={"seed": 6})
    assert r.status_code == 409 and "finish the current batch" in r.json()["detail"]
    for i, item in enumerate(b["items"]):
        # log via the URL for one, the title for the others (any name variant counts)
        name = item["url"] if i == 0 else item["title"]
        client.post("/api/entries", json={"name": name, "solved": True})
        cur = client.get("/api/batch").json()
        assert cur["done_count"] == i + 1 and cur["items"][i]["done"]
    assert client.get("/api/batch").json()["complete"]
    nxt = client.post("/api/batch", params={"seed": 7})
    assert nxt.status_code == 200 and nxt.json()["done_count"] == 0


def test_logs_before_the_batch_do_not_count(client):
    # the old Happy Students miss (logged before) is a re-solve item: not done until re-logged
    b = client.post("/api/batch", params={"seed": 3}).json()
    hs = next(i for i in b["items"] if i["slug"] == "happy-students")
    assert hs["resolve"] and not hs["done"]


def test_legacy_last_batch_is_migrated(paths):
    coach = json.loads(paths.coach_log.read_text())
    coach["app_state"] = {"band": [1600, 1750], "band_since_ts": 0, "focus": "greedy_exchange",
                          "focus_since_ts": 0, "last_batch": {"date": "2026-12-20", "notes": [],
                          "items": [{"slug": "p150", "title": "Problem 150", "rating": 1650,
                                     "url": "https://leetcode.com/problems/p150/", "resolve": False}]}}
    paths.coach_log.write_text(json.dumps(coach))
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW)))
    assert c.get("/api/batch").json()["items"][0]["slug"] == "p150"
    assert c.post("/api/batch").status_code == 409
    c.post("/api/entries", json={"name": "Problem 150", "solved": True})
    assert c.get("/api/batch").json()["complete"]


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
    assert i["weighed"] <= 1                       # the log wins; unknown slugs can't be weighed
    assert client.get("/api/progress").json()["imported"]["count"] == 3


def test_import_needs_both_cookies_and_never_echoes_them(client, paths):
    r = client.post("/api/import-profile", json={"session": "", "csrf": "x"})
    assert r.status_code == 422 and "paste both" in r.json()["detail"]
    from app import lc_profile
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
