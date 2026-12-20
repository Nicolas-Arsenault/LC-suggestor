"""Contest log v2 (app/contests.py): validation, migration, upsolving, tags, monthly summary, API."""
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
    return {"name": "Weekly Contest 530", "date": "2026-12-20", "kind": "weekly", "rating_after": 1560,
            "questions": [q("new-a", True, minutes=6), q("new-b", True, minutes=15),
                          q("new-c", reason="pattern", minutes=60, wrong=2), q("new-d")], **kw}


def build(existing=(), **kw):
    return ct.build(fields(**kw), list(existing), TODAY, 1, "id1")


def test_build_normalizes_and_queues_every_unsolved_question():
    c = build()
    assert c["questions"][0]["title"] == "New A" and c["kind"] == "weekly"
    assert [q["slug"] for q in ct.unsolved(c)] == ["new-c", "new-d"]
    assert ct.q12_minutes(c) == 21 and ct.slugs([c]) == {"new-a", "new-b", "new-c", "new-d"}
    assert ct.seed_items([c]) == [
        {"slug": "new-c", "name": "New C", "source": "contest", "reason": "pattern", "since": "2026-12-20", "due": "2026-12-21"},
        {"slug": "new-d", "name": "New D", "source": "contest", "reason": "", "since": "2026-12-20", "due": "2026-12-21"}]
    assert all(q["upsolved"] is False and q["upsolved_date"] is None and q["subpatterns"] == [] for q in c["questions"])


def test_all_solved_queues_nothing_and_needs_no_links():
    assert ct.seed_items([build(questions=[q(solved=True)] * 4)]) == []


def test_rating_before_defaults_to_the_previous_live_rating():
    first = {**build(), "date": "2026-12-13", "name": "Weekly Contest 529"}
    assert build()["rating_before"] is None
    assert build([first])["rating_before"] == 1560
    assert build([first], rating_before=1540)["rating_before"] == 1540
    assert build([first], kind="virtual", rating_after=None, name="v")["rating_before"] is None


@pytest.mark.parametrize("bad, message", [
    (dict(name=" "), "name"), (dict(date="soon"), "YYYY-MM-DD"), (dict(date="2026-12-21"), "future"),
    (dict(kind="other"), "kind"), (dict(kind="live"), "kind"), (dict(kind="virtual"), "virtual"),
    (dict(rating_after=0), "rating"), (dict(rating_after=True), "rating"), (dict(rating_before=-5), "rating before"),
    (dict(questions=[q()] * 3), "4 questions"), (dict(evil=1), "unknown"),
    (dict(questions=[q(solved=True), q(), q("c"), q("d")]), "link of every unsolved"),
    (dict(questions=[q("a"), q("a"), q("c"), q("d")]), "twice"),
    (dict(questions=[{**q(), "url": "not a link"}, q("b"), q("c"), q("d")]), "Q1"),
    (dict(questions=[q("a", minutes=-1), q("b"), q("c"), q("d")]), "Q1 minutes"),
    (dict(questions=[q("a", reason="tired"), q("b"), q("c"), q("d")]), "reason"),
    (dict(questions=[q("a", evil=1), q("b"), q("c"), q("d")]), "unknown"),
    (dict(questions=[q("a", subpatterns=["nope/x"]), q("b"), q("c"), q("d")]), "unknown subpatterns"),
    (dict(questions=[q("a", solved=True, upsolved=True), q("b"), q("c"), q("d")]), "can't be upsolved"),
    (dict(questions=[q("a", upsolved=True, upsolved_date="2026-12-01"), q("b"), q("c"), q("d")]), "before the contest"),
])
def test_invalid_contests_are_rejected(bad, message):
    with pytest.raises(StoreError, match=message):
        build(**bad)


def test_tags_are_validated_and_deduped():
    c = build(questions=[q("a", True, subpatterns=["heap/top_k", "heap/top_k"]), q("b", True), q("c"), q("d")])
    assert c["questions"][0]["subpatterns"] == ["heap/top_k"]
    with pytest.raises(StoreError, match="at most"):
        ct.check_tags(["heap/top_k", "heap/two_heaps", "greedy_exchange/reach", "tries/prefix"], "Q1")


def test_same_live_contest_only_once_but_virtual_can_repeat():
    with pytest.raises(StoreError, match="already logged"):
        build([build()], name="weekly contest 530")
    assert build([build()], kind="virtual", rating_after=None)["kind"] == "virtual"


def test_upgrade_v1_and_migrate_file_with_backup(tmp_path):
    v1 = {"version": 1, "contests": [
        {"id": "a", "ts": 1, "date": "2026-12-13", "name": "Biweekly Contest 170", "kind": "live", "rating_after": 1530,
         "questions": [{"slug": "x", "title": "X", "url": "", "solved": False, "minutes": None, "wrong": 0, "reason": ""}] * 4},
        {"id": "b", "ts": 2, "date": "2026-12-14", "name": "Weekly Contest 529", "kind": "live", "rating_after": None,
         "questions": []},
        {"id": "c", "ts": 3, "date": "2026-12-15", "name": "Weekly Contest 400", "kind": "virtual", "rating_after": None,
         "questions": []}]}
    doc, changed = ct.upgrade(v1)
    assert changed and doc["version"] == 2 and [c["kind"] for c in doc["contests"]] == ["biweekly", "weekly", "virtual"]
    q0 = doc["contests"][0]["questions"][0]
    assert (q0["upsolved"], q0["upsolved_date"], q0["subpatterns"]) == (False, None, [])
    assert doc["contests"][0]["rating_before"] is None and v1["contests"][0]["kind"] == "live"   # input not mutated
    assert ct.upgrade(doc) == (doc, False)
    path, backups = tmp_path / "contests.json", tmp_path / "backups"
    path.write_text(json.dumps(v1))
    assert ct.migrate_file(path, backups, TODAY)
    assert json.loads((backups / "contests.2026-12-20.json").read_text()) == v1
    assert json.loads(path.read_text())["version"] == 2 and not ct.migrate_file(path, backups, TODAY)
    assert not ct.migrate_file(tmp_path / "missing.json", backups, TODAY)


def test_upsolve_status_queue_and_patch():
    c = build()
    solved = {"new-d": "2026-12-22", "new-c": "2026-12-01"}            # new-c solved BEFORE the contest: not an upsolve
    assert ct.upsolve_status(c, c["questions"][3], solved) == (True, "2026-12-22")
    assert ct.upsolve_status(c, c["questions"][2], solved) == (False, None)
    assert ct.upsolve_status(c, c["questions"][0], solved) == (False, None)   # solved in contest
    cfg = KnightConfig(upsolve_days=2)
    queue = ct.upsolve_queue([c], solved, cfg)
    assert [(i["n"], i["deadline"]) for i in queue] == [(3, "2026-12-22")]
    ct.patch_question(c, 3, {"upsolved": True, "subpatterns": ["heap/top_k"]}, TODAY)
    assert c["questions"][2]["upsolved_date"] == "2026-12-20" and ct.upsolve_queue([c], solved, cfg) == []
    ct.patch_question(c, 3, {"upsolved": False}, TODAY)
    assert c["questions"][2]["upsolved_date"] is None and c["questions"][2]["subpatterns"] == ["heap/top_k"]
    for n, f, err in [(1, {"upsolved": True}, StoreError), (3, {"evil": 1}, StoreError), (3, {}, StoreError),
                      (3, {"upsolved": "yes"}, StoreError), (5, {"upsolved": True}, IndexError),
                      (3, {"upsolved": True, "upsolved_date": "2026-12-25"}, StoreError)]:
        with pytest.raises(err):
            ct.patch_question(c, n, f, TODAY)


def test_monthly_summary():
    def contest(day, before, after, kind="weekly", solved=(True, True, False, False)):
        return {"id": day, "ts": 0, "date": day, "name": day, "kind": kind, "rating_before": before, "rating_after": after,
                "questions": [{"solved": s} for s in solved]}
    cs = [contest("2026-11-02", 1500, 1540, solved=(True, True, True, False)),
          contest("2026-11-09", 1540, 1520),
          contest("2026-11-15", None, None, kind="virtual", solved=(True, True, True, True)),
          contest("2026-12-06", 1520, None)]                              # rating not out yet
    nov, dec = ct.monthly(cs)[1], ct.monthly(cs)[0]
    assert nov == {"month": "2026-11", "contests": 3, "live": 2, "avg_change": 10.0, "q3_rate": 0.67, "q4_rate": 0.33}
    assert dec["avg_change"] is None and dec["q3_rate"] == 0.0 and ct.monthly([]) == []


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
    older = {**build(), "date": "2026-12-06", "rating_after": 1520}
    assert ct.summary([new, virtual, old, older], TODAY, cfg)["history"] == [
        {"date": "2026-12-06", "rating": 1520}, {"date": "2026-12-13", "rating": 1560}]


def client_at(paths, when):  # noqa: F811
    return TestClient(create_app(coach=Coach(paths, clock=lambda: when)))


def test_every_unsolved_question_is_due_the_next_day(paths):  # noqa: F811
    c = client_at(paths, NOW)
    before = paths.log.read_text()
    seen = [q("p200", True), q("p210"), q("p220"), q("p230")]
    r = c.post("/api/contests", json=fields(questions=seen))
    assert r.status_code == 201 and r.json()["summary"]["rating"] == 1560
    assert paths.log.read_text() == before
    assert c.get("/api/today").json()["due_count"] == 1             # only the old miss: contest is due tomorrow
    c = client_at(paths, datetime(2026, 12, 21, 12))
    assert c.get("/api/today").json()["due_count"] == 4
    assert [u["n"] for u in c.get("/api/contests").json()["upsolve"]] == [2, 3, 4]


def test_logging_the_resolve_marks_it_upsolved(paths):  # noqa: F811
    c = client_at(paths, NOW)
    c.post("/api/contests", json=fields(questions=[q("p200", True), q("p210", True), q("p220"), q("p230", True)]))
    c = client_at(paths, datetime(2026, 12, 21, 12))
    r = c.post("/api/entries", json={"name": "P220", "url": LINK.format("p220"), "date": "2026-12-21", "kind": "redo",
                                     "solved": True, "time": 20, "topics": []})
    assert r.status_code in (200, 201), r.text
    q3 = c.get("/api/contests").json()["contests"][0]["questions"][2]
    assert q3["upsolved"] and q3["upsolved_date"] == "2026-12-21" and not q3["upsolved_by_hand"]
    assert c.get("/api/contests").json()["upsolve"] == []


def test_patch_question_and_tag_suggestion(paths):  # noqa: F811
    c = client_at(paths, NOW)
    cid = c.post("/api/contests", json=fields()).json()["contests"][0]["id"]
    url = f"/api/contests/{cid}/questions/3"
    r = c.patch(url, json={"upsolved": True, "subpatterns": ["heap/top_k"]})
    assert r.status_code == 200 and r.json()["contests"][0]["questions"][2]["upsolved_by_hand"]
    assert c.patch(url, json={"subpatterns": ["nope"]}).status_code == 422
    assert c.patch(f"/api/contests/{cid}/questions/9", json={"upsolved": True}).status_code == 404
    assert c.patch(f"/api/contests/nope/questions/3", json={"upsolved": True}).status_code == 404
    assert c.post("/api/contests/suggest-tags", json={"url": "nope"}).status_code == 422
    assert c.post("/api/contests/suggest-tags", json={"url": LINK.format("p210")}).status_code == 503   # no CLI in tests


def test_delete_removes_the_queued_questions(paths):  # noqa: F811
    c = client_at(paths, NOW)
    cid = c.post("/api/contests", json=fields()).json()["contests"][0]["id"]
    assert len(c.get("/api/progress").json()["queue"]) == 3
    assert c.delete(f"/api/contests/{cid}").json()["contests"] == []
    assert len(c.get("/api/progress").json()["queue"]) == 1
    assert c.delete(f"/api/contests/{cid}").status_code == 404


def test_invalid_post_writes_nothing_and_broken_file_is_not_overwritten(paths):  # noqa: F811
    c = client_at(paths, NOW)
    assert c.post("/api/contests", json=fields(name="")).status_code == 422 and not paths.contests.exists()
    paths.contests.write_text(json.dumps({"oops": 1}))
    assert c.post("/api/contests", json=fields()).status_code == 422
    assert json.loads(paths.contests.read_text()) == {"oops": 1}
    client_at(paths, NOW)                                          # app still starts with a broken file
    assert json.loads(paths.contests.read_text()) == {"oops": 1}


def test_ratings_can_be_added_later(paths):  # noqa: F811
    c = client_at(paths, NOW)
    cid = c.post("/api/contests", json=fields(rating_after=None)).json()["contests"][0]["id"]
    url = f"/api/contests/{cid}/rating"
    body = c.put(url, json={"rating_after": 1612, "rating_before": 1580}).json()
    assert body["summary"]["rating"] == 1612 and body["contests"][0]["change"] == 32
    assert c.put(url, json={"rating_after": 1620}).json()["contests"][0]["rating_before"] == 1580   # not sent: kept
    for bad in (-1, 0, 15.5, "x"):
        assert c.put(url, json={"rating_after": bad}).status_code == 422
    assert c.get("/api/today").json()["knight"]["rating"] == 1620
    assert c.put("/api/contests/nope/rating", json={"rating_after": 1600}).status_code == 404
