"""catalog.py + estimate.py + their service wiring. Network and CLI are always faked."""

import json
from datetime import date

import pytest

from app import catalog as C
from app import estimate as E
from app import heat as H
from app.config import DataPaths, EstimateConfig
from app.patterns import RatingsIndex
from app.tags import TagFetchError


def page(rows, total):
    return {"data": {"questionList": {"totalNum": total, "data": rows}}}


def q(slug, diff="Medium", ac=50.0, paid=False, tags=("array",)):
    return {"titleSlug": slug, "title": slug.replace("-", " ").title(), "questionFrontendId": "1",
            "difficulty": diff, "acRate": ac, "isPaidOnly": paid, "topicTags": [{"slug": t} for t in tags]}


# ------------------------------------------------------------------ catalog

def test_fetch_catalog_pages_until_total(monkeypatch):
    monkeypatch.setattr(C, "MIN_QUESTIONS", 3)
    calls = []

    def post(url, body, headers, timeout):
        calls.append(body["variables"]["skip"])
        skip = body["variables"]["skip"]
        rows = [q(f"p{skip + i}") for i in range(min(C.PAGE, 150 - skip))]
        return page(rows, 150)
    data = C.fetch_catalog(post, sleep=lambda _: None, today=date(2026, 12, 8))
    assert calls == [0, 100] and len(data["questions"]) == 150
    assert data["questions"]["p0"] == {"title": "P0", "id": "1", "difficulty": "MEDIUM", "ac_rate": 50.0,
                                       "paid": False, "tags": ["array"]}


def test_fetch_catalog_errors(monkeypatch):
    def blocked(*_):
        raise TagFetchError("HTTP 429", fatal=True)
    with pytest.raises(C.CatalogError, match="429"):
        C.fetch_catalog(blocked, sleep=lambda _: None)
    with pytest.raises(C.CatalogError, match="looks wrong"):
        C.fetch_catalog(lambda *_: page([q("a")], 1), sleep=lambda _: None)
    with pytest.raises(C.CatalogError, match="unexpected"):
        C.fetch_catalog(lambda *_: {"errors": ["x"]}, sleep=lambda _: None)


def test_ensure_catalog_refresh_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "MIN_QUESTIONS", 1)
    p = DataPaths(tmp_path)
    ok = lambda *_: page([q("a")], 1)  # noqa: E731
    def bad(*_):
        raise TagFetchError("offline")
    say = lambda *_: None  # noqa: E731
    assert C.ensure_catalog(p, bad, lambda _: None, date(2026, 12, 8), log=say) == "unavailable"
    assert C.ensure_catalog(p, ok, lambda _: None, date(2026, 12, 8), log=say) == "downloaded"
    assert C.ensure_catalog(p, bad, lambda _: None, date(2026, 12, 20), log=say) == "fresh"
    assert C.ensure_catalog(p, bad, lambda _: None, date(2027, 3, 1), log=say) == "kept-stale"
    assert set(C.load(p.catalog)) == {"a"}


# ------------------------------------------------------------------ estimates

def cat_entry(diff, ac, title="T"):
    return {"title": title, "id": "1", "difficulty": diff, "ac_rate": ac, "paid": False, "tags": []}


def linear_catalog():
    """MEDIUM ratings exactly 1700 − 100·logit(ac) for 30 rated problems + 2 unrated hot ones."""
    cat, rated = {}, {}
    for i in range(30):
        ac = 20 + 2 * i
        cat[f"r{i}"] = cat_entry("MEDIUM", ac)
        rated[f"r{i}"] = 1700 - 100 * E.logit(ac)
    cat["lru-cache"] = cat_entry("MEDIUM", 50, "LRU Cache")
    cat["cold-one"] = cat_entry("MEDIUM", 50, "Cold")       # never asked → not a target
    cat["easy-hot"] = cat_entry("EASY", 50, "Easy Hot")      # EASY → not a target
    return cat, rated


HEAT = H.Heat({"lru-cache": 2.0, "easy-hot": 3.0, "r0": 1.0}, {}, {}, 1.0)


def test_fit_recovers_the_line_and_skips_thin_difficulties():
    cat, rated = linear_catalog()
    f = E.fit(cat, rated)
    assert f["MEDIUM"]["a"] == pytest.approx(1700, abs=0.1) and f["MEDIUM"]["b"] == pytest.approx(-100, abs=0.1)
    assert f["MEDIUM"]["mae"] == 0 and "EASY" not in f      # 1 EASY problem < 20 → no fit
    assert E.data_estimate(cat["lru-cache"], f) == 1700


def test_refresh_targets_hot_unrated_and_keeps_cli_values():
    cat, rated = linear_catalog()
    out = E.refresh(cat, rated, HEAT, None)
    assert set(out["items"]) == {"lru-cache"}
    assert out["items"]["lru-cache"] == {"title": "LRU Cache", "difficulty": "MEDIUM", "rating": 1700,
                                         "data": 1700, "source": "data"}
    out["items"]["lru-cache"].update(rating=2500, source="cli")           # out of range → re-clamped
    again = E.refresh(cat, rated, HEAT, out)
    assert again["items"]["lru-cache"]["rating"] == 1700 + EstimateConfig().cli_max_shift
    assert again["items"]["lru-cache"]["source"] == "cli"


def test_merged_index_flags_estimates_and_zerotrac_wins():
    base = RatingsIndex.from_list([{"rating": 1500, "title": "Real", "slug": "real"}])
    idx = E.merged_index(base, {"items": {
        "lru-cache": {"title": "LRU Cache", "rating": 1750, "data": 1700, "source": "cli"},
        "real": {"title": "Real", "rating": 9999, "data": 1, "source": "data"}}})
    assert idx.by_slug["lru-cache"]["estimated"] is True and idx.by_title["lru cache"]["slug"] == "lru-cache"
    assert idx.by_slug["real"]["rating"] == 1500 and "estimated" not in idx.by_slug["real"]
    assert "lru-cache" not in base.by_slug                               # base is not mutated


def test_pick_anchors_one_hottest_per_bin():
    rated = {"a": 1210, "b": 1220, "c": 2000, "z": 3000}
    titles = {s: s.upper() for s in rated}
    heat = H.Heat({"a": 1.0, "b": 5.0}, {}, {}, 1.0)
    assert E.pick_anchors(rated, titles, heat) == [{"title": "B", "rating": 1220}, {"title": "C", "rating": 2000}]


def test_refiner_applies_clamped_cli_ratings_and_stops_after_errors(tmp_path):
    path = tmp_path / "est.json"
    items = {f"s{i}": {"title": f"S{i}", "difficulty": "MEDIUM", "rating": 1600, "data": 1600, "source": "data"}
             for i in range(5)}
    path.write_text(json.dumps({"fit": {}, "items": items}))
    cfg = EstimateConfig(cli_chunk=2)
    r = E.EstimateRefiner(path, cfg)
    seen = []

    def est(batch, anchors):
        seen.append([b["slug"] for b in batch])
        return {b["slug"]: 3000 for b in batch} | {"not-asked": 1234}
    assert r.start(est, [], background=False)
    data = json.loads(path.read_text())
    assert seen == [["s0", "s1"], ["s2", "s3"], ["s4"]]
    assert {i["rating"] for i in data["items"].values()} == {2000}      # 1600 + 400 clamp
    assert "not-asked" not in data["items"] and r.status.done == 5
    assert not r.start(est, [], background=False)                     # nothing left to refine

    path.write_text(json.dumps({"fit": {}, "items": items}))
    def boom(*_):
        raise RuntimeError("cli down")
    r2 = E.EstimateRefiner(path, EstimateConfig(cli_chunk=1, cli_max_errors=2))
    r2.start(boom, [], background=False)
    assert r2.status.errors == 2 and "cli down" in r2.status.stopped_reason


# ------------------------------------------------------------------ service wiring

@pytest.fixture
def coach_with_estimates(tmp_path):
    from app.service import Coach
    from tests.conftest import make_log
    cat, rated = linear_catalog()
    p = DataPaths(tmp_path)
    ratings = [{"rating": r, "title": f"R{s}", "slug": s} for s, r in rated.items()]
    p.ratings.write_text(json.dumps(ratings))
    p.log.write_text(json.dumps(make_log([])))
    p.coach_log.write_text(json.dumps({"meta": {"band": [1600, 1750]}}))
    p.catalog.write_text(json.dumps({"fetched": "2026-12-08", "questions": cat}))
    p.company_freq.write_text(json.dumps({"fetched": "2026-12-08", "problems": {
        "lru-cache": {"difficulty": "MEDIUM", "topics": ["design"], "freq": {"Google": {"30d": 100}}}}}))
    return Coach(p), p


def test_service_estimates_lru_cache_and_never_logs_the_estimate(coach_with_estimates):
    c, p = coach_with_estimates
    assert p.estimates.exists()
    assert c.index.by_slug["lru-cache"]["estimated"] is True
    assert c.progress_view()["ratings"] == {"rated": 30, "estimated": 1, "refined": 0,
                                            "refining": E.RefineStatus().to_dict()}
    res = c.add_entry({"name": "146. LRU Cache", "topics": ["Design"], "solved": True})
    assert res["entry"]["rating"] is None                               # the log keeps real ratings only
    assert res["entry"]["url"] == "https://leetcode.com/problems/lru-cache/"
    assert c._estimated_rating(res["entry"]) == 1700


def test_skill_uses_estimate_at_reduced_weight():
    from app.skill import rate_patterns
    from tests.conftest import make_entry
    e = make_entry(rating=None, topics=["Design"], ts=5_000)
    plain = rate_patterns([e], 0, [1600, 1750], date(2026, 12, 1))["design_lld"]
    est = rate_patterns([e], 0, [1600, 1750], date(2026, 12, 1), estimated=lambda _: 2400.0)["design_lld"]
    assert est.rating > plain.rating                                    # a clean solve of a ~2400 counts more
    assert est.weighted_n == pytest.approx(plain.weighted_n * EstimateConfig().skill_weight)


def test_premium_filter(coach_with_estimates):
    import random
    from app.batch import generate_batch
    from app.config import BatchConfig
    from app.state import CoachState
    c, _ = coach_with_estimates
    st = CoachState(band=[1600, 1800], band_since_ts=0, focus="design_lld", focus_since_ts=0)
    served = lambda cfg: {i.slug for i in generate_batch(st, [], c.index, [], random.Random(1),  # noqa: E731
                                                         premium={"lru-cache"}, focus_rating=1650,
                                                         tags={"lru-cache": ["design"]},
                                                         cfg=cfg).items}
    assert "lru-cache" not in served(BatchConfig(serve_premium=False))
    assert "lru-cache" in served(BatchConfig())    # the only tagged Design problem → a focus pick
