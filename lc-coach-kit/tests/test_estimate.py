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
                                       "paid": False, "tags": ["array"], "likes": 0, "dislikes": 0,
                                       "submissions": 0, "hints": 0, "similar": []}


def test_catalog_features_parse_and_tolerate_garbage():
    row = q("x") | {"likes": 10, "dislikes": "bad", "hints": ["h1", "h2"],
                    "stats": '{"totalSubmissionRaw": 1234}',
                    "similarQuestions": '[{"titleSlug": "y"}, {"title": "no slug"}]'}
    assert C._features(row) == {"likes": 10, "dislikes": 0, "submissions": 1234, "hints": 2, "similar": ["y"]}
    assert C._features(q("x") | {"stats": "not json", "similarQuestions": "{"})["similar"] == []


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
    out["items"]["lru-cache"].update(cli=2500, source="cli")              # out of range → re-clamped
    cal = {"weight_cli": 0.5, "bias": {"MEDIUM": -10}, "mae": 100}
    again = E.refresh(cat, rated, HEAT, out, calibration=cal)
    it = again["items"]["lru-cache"]
    assert it["cli"] == 1700 + EstimateConfig().cli_max_shift and it["source"] == "cli"
    assert it["rating"] == round(0.5 * 2100 + 0.5 * 1700 - 10)             # calibrated blend
    assert again["calibration"] == cal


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
    assert {i["cli"] for i in data["items"].values()} == {2000}         # 1600 + 400 clamp
    cal = E.default_calibration()
    assert {i["rating"] for i in data["items"].values()} == {E.blend(1600, 2000, "MEDIUM", cal)}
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
    r = c.progress_view()["ratings"]
    assert (r["rated"], r["estimated"], r["refined"]) == (30, 1, 0)
    res = c.add_entry({"name": "146. LRU Cache", "topics": ["Design"], "solved": True})
    assert res["entry"]["rating"] is None                               # the log keeps real ratings only
    assert res["entry"]["url"] == "https://leetcode.com/problems/lru-cache/"
    rating, weight = c._estimated_rating(res["entry"])
    assert rating == 1700 and weight == pytest.approx(E.skill_weight(E.default_calibration()))
    assert c.progress_view()["ratings"]["accuracy"] == EstimateConfig().calib_mae


def test_skill_uses_estimate_at_reduced_weight():
    from app.skill import rate_patterns
    from tests.conftest import make_entry
    e = make_entry(rating=None, topics=["Design"], ts=5_000)
    plain = rate_patterns([e], 0, [1600, 1750], date(2026, 12, 1))["design_lld"]
    est = rate_patterns([e], 0, [1600, 1750], date(2026, 12, 1), estimated=lambda _: (2400.0, 0.7))["design_lld"]
    assert est.rating > plain.rating                                    # a clean solve of a ~2400 counts more
    assert est.weighted_n == pytest.approx(plain.weighted_n * 0.7)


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


# ------------------------------------------------------------------ benchmark + calibration

def test_metrics_and_blend():
    m = E.metrics([(1500, 1400), (1500, 1700)])
    assert m == {"n": 2, "mae": 150, "bias": -50, "within100": 0.5}
    assert E.metrics([])["mae"] is None
    assert E.blend(1600, None, "MEDIUM", {"weight_cli": 1}) == 1600     # no CLI answer → data
    assert E.blend(1600, 1800, "HARD", {"weight_cli": 0.8, "bias": {"HARD": -100}}) == 1660


def test_calibrate_prefers_the_accurate_source():
    rows = [{"set": "new", "difficulty": "MEDIUM", "truth": 1500 + i * 10, "data": 1900, "cli": [1500 + i * 10 + 20]}
            for i in range(10)]
    cal = E.calibrate(rows)
    assert cal["weight_cli"] == 1.0 and cal["bias"] == {"MEDIUM": -20}
    rep = E.report(rows, cal)["new"]
    assert rep["blend"]["mae"] == 0 and rep["data"]["mae"] > 300


def test_skill_weight_follows_measured_error():
    assert E.skill_weight({"mae": 0}) == 1.0
    assert E.skill_weight({"mae": 130}) == pytest.approx(1 / (1 + 0.65 ** 2))
    assert E.skill_weight({"mae": 1000}) == 0.5


def test_benchmark_sets_and_run_hold_problems_out_of_fit_and_anchors():
    cat, rated = linear_catalog()
    for i, s in enumerate(sorted(s for s in cat if s.startswith("r"))):
        cat[s]["id"] = str(100 + i)
    sets = E.benchmark_sets(cat, rated, n_old=3, n_new=2)
    assert len(sets["old"]) == 3 and len(sets["new"]) == 2 and not set(sets["old"]) & set(sets["new"])
    seen_anchors = []
    def est(items, anchors):
        seen_anchors.extend(a["title"] for a in anchors)
        return {i["slug"]: 1650 for i in items}
    titles = {s: s for s in rated}
    rows = E.run_benchmark(cat, rated, titles, HEAT, est, sets, repeats=2, log=lambda *_: None)
    assert len(rows) == 5 and all(len(r["cli"]) == 2 for r in rows)
    held = set(sets["old"]) | set(sets["new"])
    assert not held & set(seen_anchors)


def test_load_calibration_file_overrides_defaults(tmp_path):
    f = tmp_path / "cal.json"
    assert E.load_calibration(f) == E.default_calibration()
    f.write_text(json.dumps({"weight_cli": 0.3, "bias": {}, "mae": 90}))
    assert E.load_calibration(f)["mae"] == 90
    f.write_text(json.dumps({"weight_cli": "x"}))
    assert E.load_calibration(f) == E.default_calibration()
