"""Weekly plan (app/plan.py + GET /api/plan): contest days, biweekly parity, virtual skip, upsolve ticks."""
from datetime import date, datetime

from fastapi.testclient import TestClient

from app import plan as P
from app.config import PlanConfig
from app.main import create_app
from app.service import Coach
from test_api import paths  # noqa: F401  (fixture)
from test_contests import fields, q

CFG = PlanConfig(biweekly_anchor=date(2026, 12, 19))       # a Saturday
DEFAULTS = {"biweekly_anchor": None, "skip_virtual_on_biweekly": True}


def contest(day, kind="weekly", questions=None):
    return {"id": day + kind, "date": day, "kind": kind, "name": f"{kind} {day}", "ts": 0,
            "questions": questions or [{"slug": "a", "solved": True, "upsolved": False, "upsolved_date": None}]}


def kinds(w):
    return {d["name"]: [i["kind"] for i in d["items"]] for d in w["days"]}


def test_biweekly_week_has_both_saturday_contests_and_no_virtual():
    w = P.week(date(2026, 12, 16), date(2026, 12, 16), [], {}, DEFAULTS, CFG)
    assert w["start"] == "2026-12-14" and w["end"] == "2026-12-20" and w["biweekly_week"]
    k = kinds(w)
    assert k["Sat"] == ["weekly", "biweekly"] and k["Wed"] == ["practice"] and k["Mon"] == ["upsolve"]
    assert w["contests_planned"] == 2 and next(d for d in w["days"] if d["name"] == "Wed")["today"]


def test_off_week_has_a_virtual_and_the_skip_setting_is_respected():
    w = P.week(date(2026, 12, 23), date(2026, 12, 23), [], {}, DEFAULTS, CFG)
    assert not w["biweekly_week"] and kinds(w)["Wed"] == ["virtual"] and kinds(w)["Sat"] == ["weekly"]
    assert w["contests_planned"] == 2
    w = P.week(date(2026, 12, 16), date(2026, 12, 16), [], {}, {**DEFAULTS, "skip_virtual_on_biweekly": False}, CFG)
    assert kinds(w)["Wed"] == ["virtual"] and w["contests_planned"] == 3


def test_anchor_order_you_then_log_then_default():
    logged = [contest("2026-12-05", "biweekly")]
    assert P.anchor("2026-12-12", logged, CFG) == (date(2026, 12, 12), "you")
    assert P.anchor(None, logged, CFG) == (date(2026, 12, 5), "log")
    assert P.anchor(None, [], CFG) == (date(2026, 12, 19), "default")
    assert P.is_biweekly(date(2027, 1, 2), date(2026, 12, 19)) and not P.is_biweekly(date(2026, 12, 26), date(2026, 12, 19))


def test_done_ticks_from_the_contest_log():
    open_q = {"slug": "b", "solved": False, "upsolved": False, "upsolved_date": None}
    logged = [contest("2026-12-20", "weekly", [open_q]),          # Saturday-night contest logged on Sunday
              contest("2026-12-19", "biweekly"),
              contest("2026-12-24", "virtual")]
    w = P.week(date(2026, 12, 21), date(2026, 12, 21), logged, {}, DEFAULTS, CFG)   # next week: Mon upsolve
    mon = next(d for d in w["days"] if d["name"] == "Mon")["items"][0]
    assert mon["kind"] == "upsolve" and not mon["done"]                       # Q "b" still open
    w = P.week(date(2026, 12, 21), date(2026, 12, 21), logged, {"b": "2026-12-21"}, DEFAULTS, CFG)
    assert next(d for d in w["days"] if d["name"] == "Mon")["items"][0]["done"]   # re-solve logged → done
    prev = P.week(date(2026, 12, 14), date(2026, 12, 14), logged, {}, DEFAULTS, CFG)
    sat = next(d for d in prev["days"] if d["name"] == "Sat")["items"]
    assert [i["done"] for i in sat] == [True, True]                            # weekly via the 1-day slack
    this = P.week(date(2026, 12, 21), date(2026, 12, 21), logged, {}, DEFAULTS, CFG)
    assert next(d for d in this["days"] if d["name"] == "Wed")["items"][0]["done"]  # virtual on Thursday counts


def test_api_plan_and_settings(paths):  # noqa: F811
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: datetime(2026, 12, 21, 9))))
    assert c.put("/api/settings", json={"biweekly_anchor": "2026-12-26"}).status_code == 200
    w = c.get("/api/plan").json()
    assert w["start"] == "2026-12-21" and w["anchor_source"] == "you" and w["biweekly_week"]
    assert c.get("/api/plan", params={"week": "2027-01-01"}).json()["start"] == "2026-12-28"
    assert c.get("/api/plan", params={"week": "nope"}).status_code == 422
    c.post("/api/contests", json=fields(date="2026-12-19", kind="biweekly", name="Biweekly Contest 200",
                                        questions=[q("p1", True), q("p2", True), q("p3", True), q("p4", True)]))
    c.put("/api/settings", json={"biweekly_anchor": None})
    assert c.get("/api/plan").json()["anchor"] == "2026-12-19"               # from the log
