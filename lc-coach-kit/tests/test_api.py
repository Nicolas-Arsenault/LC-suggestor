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
         "pattern_status": {"intervals_sweep": {"status": "acquiring"}},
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


def test_today_with_only_history_is_collecting(client):
    t = client.get("/api/today").json()
    assert t["band"] == [1600, 1750]
    assert t["band_message"] == "collecting data: 0/10"
    assert t["focus"] == "intervals_sweep"
    assert t["due_count"] == 1          # the old Happy Students miss is due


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
    assert set(e) == store.ENTRY_KEYS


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


def test_logging_ten_clean_raises_band_and_persists_state(client, paths):
    for i in range(10):
        client.post("/api/entries", json={"name": f"Problem {120 + i}", "solved": True})
    t = client.get("/api/today").json()
    assert t["band"] == [1700, 1850]
    raw = json.loads(paths.coach_log.read_text())
    assert raw["app_state"]["band_history"][0]["why"].startswith("Raised to 1700–1850")
    assert raw["meta"] == COACH["meta"]                 # other keys preserved


def test_batch_has_no_labels_and_records_served(client, paths):
    b = client.post("/api/batch", params={"seed": 3}).json()
    assert b["items"][0]["resolve"] is True and b["items"][0]["title"] == "Happy Students"
    for item in b["items"]:
        assert set(item) == {"slug", "title", "rating", "url", "resolve"}
    served = json.loads(paths.coach_log.read_text())["app_state"]["served"]
    assert {i["slug"] for i in b["items"]} == set(served)
    assert client.get("/api/batch").json() == b
    b2 = client.post("/api/batch", params={"seed": 4}).json()
    new1 = {i["slug"] for i in b["items"] if not i["resolve"]}
    new2 = {i["slug"] for i in b2["items"] if not i["resolve"]}
    assert not new1 & new2                               # no repeats across batches


def test_progress_view(client):
    p = client.get("/api/progress").json()
    assert p["history_count"] == 1 and p["live_count"] == 0
    assert p["buckets_history"]["recognition"]["count"] == 1
    assert p["queue"][0]["slug"] == "happy-students"
    assert any(x["pattern"] == "intervals_sweep" and x["status"] == "acquiring" for x in p["patterns"])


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
