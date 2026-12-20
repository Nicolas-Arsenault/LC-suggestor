"""Contest log (app/contests.py): validation, summary, next-day re-solve, API."""
import json
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from app import contests as ct
from app.config import KnightConfig
from app.main import create_app
from app.service import Coach
from app.store import StoreError
from test_api import NOW, paths  # noqa: F401  (fixture)

TODAY = date(2026, 12, 20)
LINK = "https://leetcode.com/problems/{}/"


def q(slug="", solved=False, **kw):
    return {"url": LINK.format(slug) if slug else "", "solved": solved, **kw}


def fields(**kw):
    return {"name": "Weekly Contest 530", "date": "2026-12-20", "kind": "live", "rating_after": 1560,
            "questions": [q("new-a", True, minutes=6), q("new-b", True, minutes=15),
                          q("new-c", reason="pattern", minutes=60, wrong=2), q("new-d")], **kw}


def build(existing=(), **kw):
    return ct.build(fields(**kw), list(existing), TODAY, 1, "id1")


def test_build_normalizes_and_finds_the_first_unsolved():
    c = build()
    assert ct.first_unsolved(c)["slug"] == "new-c" and c["questions"][0]["title"] == "New A"
    assert ct.q12_minutes(c) == 21 and ct.slugs([c]) == {"new-a", "new-b", "new-c", "new-d"}
    assert ct.seed_items([c]) == [{"slug": "new-c", "name": "New C", "source": "contest", "reason": "pattern",
                                   "since": "2026-12-20", "due": "2026-12-21"}]


def test_all_solved_queues_nothing_and_needs_no_links():
    assert ct.seed_items([build(questions=[q(solved=True)] * 4)]) == []


@pytest.mark.parametrize("bad, message", [
    (dict(name=" "), "name"), (dict(date="soon"), "YYYY-MM-DD"), (dict(date="2026-12-21"), "future"),
    (dict(kind="other"), "kind"), (dict(kind="virtual"), "virtual"), (dict(rating_after=0), "rating"),
    (dict(rating_after=True), "rating"), (dict(questions=[q()] * 3), "4 questions"), (dict(evil=1), "unknown"),
    (dict(questions=[q(solved=True), q(), q(), q()]), "link of Q2"),
    (dict(questions=[q("a"), q("a"), q(), q()]), "twice"),
    (dict(questions=[{**q(), "url": "not a link"}, q(), q(), q()]), "Q1"),
    (dict(questions=[q("a", minutes=-1), q(), q(), q()]), "Q1 minutes"),
    (dict(questions=[q("a", reason="tired"), q(), q(), q()]), "reason"),
    (dict(questions=[q("a", evil=1), q(), q(), q()]), "unknown"),
])
def test_invalid_contests_are_rejected(bad, message):
    with pytest.raises(StoreError, match=message):
        build(**bad)


def test_same_live_contest_only_once_but_virtual_can_repeat():
    with pytest.raises(StoreError, match="already logged"):
        build([build()], name="weekly contest 530")
    assert build([build()], kind="virtual", rating_after=None)["kind"] == "virtual"


def test_summary():
    cfg = KnightConfig(start_rating=1500, target_rating=1850, remind_days=7, checkpoint_contests=2)
    empty = ct.summary([], TODAY, cfg)
    assert empty["rating"] == 1500 and empty["to_go"] == 350 and empty["remind"] and empty["avg_solved"] is None
    old = {**build(), "date": "2026-12-13"}
    new = {**build(), "date": "2026-12-19", "rating_after": None}      # rating not out yet
    virtual = {**build(), "date": "2026-12-20", "kind": "virtual", "rating_after": None}
    s = ct.summary([new, virtual, old], TODAY, cfg)
    assert s["rating"] == 1560 and s["live_count"] == 2 and s["virtual_count"] == 1
    assert s["days_since_live"] == 1 and not s["remind"] and s["checkpoint_reached"]
    assert s["avg_solved"] == 2 and s["median_q12"] == 21
    assert ct.summary([old], TODAY, cfg)["remind"]                      # exactly 7 days
    assert empty["history"] == []
    # chart data: live contests with a rating, oldest first; virtual and not-yet-rated ones are left out
    older = {**build(), "date": "2026-12-06", "rating_after": 1520}
    assert ct.summary([new, virtual, old, older], TODAY, cfg)["history"] == [
        {"date": "2026-12-06", "rating": 1520}, {"date": "2026-12-13", "rating": 1560}]


def client_at(paths, when):  # noqa: F811
    return TestClient(create_app(coach=Coach(paths, clock=lambda: when)))


def test_first_unsolved_leads_the_next_days_batch_and_nothing_repeats(paths):  # noqa: F811
    c = client_at(paths, NOW)
    before = paths.log.read_text()
    seen = [q("p200", True), q("p210"), q("p220"), q("p230")]      # rated problems, all servable otherwise
    r = c.post("/api/contests", json=fields(questions=seen))
    assert r.status_code == 201 and r.json()["summary"]["rating"] == 1560
    assert paths.log.read_text() == before                          # ratings/band evidence untouched
    assert c.get("/api/today").json()["due_count"] == 1             # only the old miss: contest is due tomorrow

    c = client_at(paths, datetime(2026, 12, 21, 12))
    assert c.get("/api/today").json()["due_count"] == 2
    for seed in range(10):
        items = c.post("/api/batch", params={"seed": seed, "force": True}).json()["items"]
        assert [i["slug"] for i in items[:2]] == ["p210", "happy-students"] and items[0]["resolve"]
        assert not {"p200", "p220", "p230"} & {i["slug"] for i in items}


def test_delete_removes_the_queued_question(paths):  # noqa: F811
    c = client_at(paths, NOW)
    cid = c.post("/api/contests", json=fields()).json()["contests"][0]["id"]
    assert len(c.get("/api/progress").json()["queue"]) == 2
    assert c.delete(f"/api/contests/{cid}").json()["contests"] == []
    assert len(c.get("/api/progress").json()["queue"]) == 1
    assert c.delete(f"/api/contests/{cid}").status_code == 404


def test_invalid_post_writes_nothing_and_broken_file_is_not_overwritten(paths):  # noqa: F811
    c = client_at(paths, NOW)
    assert c.post("/api/contests", json=fields(name="")).status_code == 422 and not paths.contests.exists()
    paths.contests.write_text(json.dumps({"oops": 1}))
    assert c.post("/api/contests", json=fields()).status_code == 422
    assert json.loads(paths.contests.read_text()) == {"oops": 1}


def test_push_can_be_turned_off(paths, monkeypatch):  # noqa: F811
    from app import config
    monkeypatch.setattr(config, "KNIGHT", KnightConfig(enabled=False))
    c = client_at(paths, NOW)
    items = c.post("/api/batch", params={"seed": 1}).json()["items"]
    assert len([i for i in items if not i["resolve"]]) == 6
    assert c.get("/api/today").json()["knight"]["enabled"] is False


def test_rating_can_be_added_later(paths):  # noqa: F811
    c = client_at(paths, NOW)
    cid = c.post("/api/contests", json=fields(rating_after=None)).json()["contests"][0]["id"]
    url = f"/api/contests/{cid}/rating"
    assert c.put(url, json={"rating_after": 1612}).json()["summary"]["rating"] == 1612
    for bad in (-1, 0, 15.5, "x"):
        assert c.put(url, json={"rating_after": bad}).status_code == 422
    assert c.get("/api/today").json()["knight"]["rating"] == 1612
    assert c.put("/api/contests/nope/rating", json={"rating_after": 1600}).status_code == 404
