"""Explore suggestion (app/explore.py + Coach.explore_view): ranking, candidate rules, widening, weekly flow."""
import json
from datetime import date, datetime

from fastapi.testclient import TestClient

from app import explore as X
from app import taxonomy as T
from app.config import ExploreConfig
from app.main import create_app
from app.service import Coach
from test_api import paths  # noqa: F401  (fixture)

CFG = ExploreConfig()


def item(id_, state="never", solved=0, missed=(), hidden=False):
    return {"id": id_, "label": id_, "state": state, "solved": solved, "missed_in_contest": list(missed),
            "hidden": hidden}


def view(*items):
    return {"groups": [{"items": list(items)}]}


def test_week_start_is_monday():
    assert X.week_start(date(2026, 12, 20)) == date(2026, 12, 14)      # Sunday → Monday before
    assert X.week_start(date(2026, 12, 14)) == date(2026, 12, 14)


def test_rank_missed_then_never_then_once_and_cooldown_last():
    v = view(item("a", "once", 2), item("b"), item("c", "practised", 5, missed=["W1"]), item("d"),
             item("e", "practised", 4), item("f", hidden=True))
    assert [i["id"] for i in X.rank_items(v, [])] == ["c", "b", "d", "a"]
    assert [i["id"] for i in X.rank_items(v, ["b"])] == ["c", "d", "a", "b"]
    assert X.reason_for(item("c", missed=["W1", "B2"])) == "missed in W1, B2"
    assert X.reason_for(item("a", "once", 2)) == "practised once · 2 solved"


RATED = [{"slug": s, "title": t, "rating": r} for s, t, r in (
    ("near", "Near", 1510), ("far", "Far", 1650), ("liked-less", "Liked Less", 1505), ("disliked", "Disliked", 1500),
    ("seen", "Seen", 1500), ("segtree", "Seg Tree", 1500), ("other-sub", "Other Sub", 1500), ("no-votes", "No Votes", 1490))]
SUB = "heap/two_heaps"
CLASSES = {s["slug"]: [("heap", SUB)] for s in RATED}
CLASSES["other-sub"] = [("heap", "heap/top_k")]
TAGS = {"segtree": ["segment-tree"]}
CATALOG = {"near": {"likes": 90, "dislikes": 10}, "liked-less": {"likes": 60, "dislikes": 40},
           "disliked": {"likes": 10, "dislikes": 90}, "far": {"likes": 9, "dislikes": 1}}


def test_candidates_follow_every_rule():
    got = X.candidates(SUB, 1500, 100, RATED, CLASSES, TAGS, CATALOG, {"seen"})
    # far: out of window · disliked: ratio < 0.5 · seen: excluded · segtree: contest-only · other-sub: other subpattern
    assert [p["slug"] for p in got] == ["liked-less", "near", "no-votes"]   # nearest, then better liked; no votes pass


def test_find_widens_once():
    found, window = X.find(SUB, 1650, RATED, CLASSES, TAGS, CATALOG, set())
    assert window == 100 and found[0]["slug"] == "far"
    found, window = X.find(SUB, 1700, RATED, CLASSES, TAGS, CATALOG, {"far"})
    assert window == 200 and [p["slug"] for p in found] == ["near", "liked-less", "seen"]
    assert X.find(SUB, 2500, RATED, CLASSES, TAGS, CATALOG, set()) == ([], 200)


def test_choose_item_skips_items_without_candidates():
    ranked = [item("custom/x"), item(SUB)]
    assert X.choose_item(ranked, lambda sid: sid == SUB)["id"] == SUB
    assert X.choose_item(ranked, lambda sid: False) is None


# ---------- service flow ----------

def setup_classes(paths, n=6, sub=SUB, extra=None):  # noqa: F811
    """Problems p0..p(n-1) of test_api.RATINGS (ratings 1500..) classified into `sub`, plus `extra` {slug: sub}."""
    items = {f"p{i}": [{"subpattern": sub}] for i in range(n)}
    items.update({k: [{"subpattern": v}] for k, v in (extra or {}).items()})
    paths.classifications.write_text(json.dumps({"_version": T.TAXONOMY_VERSION, "items": items}))


def coach_at(paths, when):  # noqa: F811
    return Coach(paths, clock=lambda: when)


def test_one_at_a_time_up_to_four_a_week_then_next_week_rotates(paths):  # noqa: F811
    setup_classes(paths, extra={"p50": "heap/scheduling"})               # a later checklist item
    c = coach_at(paths, datetime(2026, 12, 21, 9))
    v = c.explore_view()
    assert v["subpattern"] == SUB and v["reason"] == "never practised"        # first item with candidates
    assert v["problem"]["slug"] == "p0" and v["problem"]["window"] == 100      # nearest to level 1500
    assert c.explore_view()["problem"]["slug"] == "p0"                         # stable until logged
    client = TestClient(create_app(coach=c))
    for i in range(4):
        slug = c.explore_view()["problem"]["slug"]
        client.post("/api/entries", json={"name": f"Problem {slug[1:]}", "solved": True, "date": "2026-12-21"})
    v = c.explore_view()
    assert v["logged"] == 4 and v["problem"] is None and v["message"].startswith("Done for this week")
    state = json.loads(paths.coach_log.read_text())["app_state"]
    assert [p["status"] for p in state["explore"]["picks"]] == ["logged"] * 4
    assert all(state["served"][f"p{i}"] == "explore" for i in range(4))
    # next week: SUB is practised now (4 solved), so the week rotates to the next item
    v = coach_at(paths, datetime(2026, 12, 28, 9)).explore_view()
    assert v["subpattern"] == "heap/scheduling" and v["problem"]["slug"] == "p50" and v["logged"] == 0
    assert json.loads(paths.coach_log.read_text())["app_state"]["explore"]["history"] == [SUB, "heap/scheduling"]


def test_cooldown_brings_an_unfinished_item_back_only_when_nothing_else_fits(paths):  # noqa: F811
    setup_classes(paths, n=8, extra={"p50": "heap/scheduling"})
    assert coach_at(paths, datetime(2026, 12, 21, 9)).explore_view()["subpattern"] == SUB
    assert coach_at(paths, datetime(2026, 12, 28, 9)).explore_view()["subpattern"] == "heap/scheduling"
    v = coach_at(paths, datetime(2027, 1, 4, 9)).explore_view()     # both on cooldown → order decides
    assert v["subpattern"] == SUB and v["problem"]["slug"] == "p1"   # p0 was shown (served) in week 1


def test_skip_does_not_count_and_never_returns(paths):  # noqa: F811
    setup_classes(paths, n=2)
    c = coach_at(paths, datetime(2026, 12, 21, 9))
    client = TestClient(create_app(coach=c))
    assert client.get("/api/explore").json()["problem"]["slug"] == "p0"
    r = client.post("/api/explore/skip").json()
    assert r["problem"]["slug"] == "p1" and r["logged"] == 0
    r = client.post("/api/explore/skip").json()
    assert r["problem"] is None and "No problem found" in r["message"]       # nothing else is classified
    assert client.post("/api/explore/skip").status_code == 404


def test_an_item_that_runs_out_mid_week_hands_over_to_the_next(paths):  # noqa: F811
    setup_classes(paths, n=1, extra={"p50": "heap/scheduling"})
    c = coach_at(paths, datetime(2026, 12, 21, 9))
    client = TestClient(create_app(coach=c))
    assert client.get("/api/explore").json()["problem"]["slug"] == "p0"
    r = client.post("/api/explore/skip").json()
    assert r["subpattern"] == "heap/scheduling" and r["problem"]["slug"] == "p50"
    ex = json.loads(paths.coach_log.read_text())["app_state"]["explore"]
    assert ex["tried"] == [SUB, "heap/scheduling"] and ex["history"] == [SUB, "heap/scheduling"]


def test_nothing_classified_means_a_clear_message(paths):  # noqa: F811
    v = coach_at(paths, datetime(2026, 12, 21, 9)).explore_view()
    assert v["subpattern"] is None and v["problem"] is None and "No problem found" in v["message"]


def test_attempted_and_imported_problems_are_never_suggested(paths):  # noqa: F811
    setup_classes(paths, n=3)
    paths.solved.write_text(json.dumps({"fetched": "2026-12-20", "solved": {"p0": {"ts": None}}}))
    c = coach_at(paths, datetime(2026, 12, 21, 9))
    TestClient(create_app(coach=c)).post("/api/entries", json={"name": "Problem 1", "solved": False,
                                                                 "reason": "pattern"})
    assert c.explore_view()["problem"]["slug"] == "p2"


def test_today_carries_explore_coverage_and_plan(paths):  # noqa: F811
    setup_classes(paths, n=1)
    t = TestClient(create_app(coach=coach_at(paths, datetime(2026, 12, 21, 9)))).get("/api/today").json()
    assert t["explore"]["problem"]["slug"] == "p0"
    assert t["coverage"]["never"] > 0 and len(t["plan"]["days"]) == 7
