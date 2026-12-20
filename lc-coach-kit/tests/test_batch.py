import random
from datetime import date

import pytest

from app import batch as b
from app.config import PUSH_BATCH
from app.patterns import RatingsIndex
from app.queue import QueueItem
from app.state import CoachState
from conftest import make_entry


def problems(n=200, lo=1500, hi=1900):
    step = (hi - lo) / n
    return [{"rating": lo + i * step, "title": f"Problem {i}", "slug": f"p{i}"} for i in range(n)]


IDX = RatingsIndex.from_list(problems())


def st(**kw):
    base = dict(band=[1600, 1750], band_since_ts=0, focus="greedy_exchange", focus_since_ts=0)
    base.update(kw)
    return CoachState(**base)


def gen(state=None, entries=(), due=(), tags=None, coach=None, picker=None, seed=1, idx=IDX,
        focus_rating=1650, unsettled=None, heat=None, ratings=None, solve_delta=None, report_slugs=None,
        recent_sources=None, **cfg):
    """Default focus_rating 1650 → focus window 1650–1750 (the band's upper part)."""
    return b.generate_batch(state or st(), list(entries), idx, list(due), random.Random(seed),
                            tags=tags, coach=coach, focus_picker=picker,
                            focus_rating=focus_rating, unsettled=unsettled, heat=heat, ratings=ratings,
                            solve_delta=solve_delta, report_slugs=report_slugs, recent_sources=recent_sources,
                            cfg=b.BatchConfig(**cfg) if cfg else b.BATCH)


def new_items(batch):
    return [i for i in batch.items if not i.resolve]


def qi(slug, due="2026-12-01"):
    return QueueItem(slug=slug, name=slug, url=f"u/{slug}", rating=1650, stage=0,
                     due=date.fromisoformat(due), last_attempt=None, attempts=1, misses=1, last_reason="")


def test_shape_and_split():
    out = gen()
    assert len(new_items(out)) == 6
    slots = list(out.served.values())
    assert slots.count("focus") == 4 and slots.count("tail") == 2   # ~70/30


def test_all_new_problems_in_band():   # edge mode (legacy, kept for the simulator)
    for seed in range(20):
        for i in new_items(gen(seed=seed, targeting="edge")):
            assert 1600 <= i.rating <= 1750


def test_probe_slot_at_top_of_band():
    out = gen(tags={})  # no tags → focus falls back to in-band
    assert any(i.rating >= 1725 for i in new_items(out))


def test_edge_bias():
    ratings = [i.rating for s in range(50) for i in new_items(gen(seed=s, targeting="edge"))]
    edge = sum(r >= 1680 for r in ratings) / len(ratings)
    assert edge > 0.6  # edge window is ~47% of the band; bias pushes well above that


def test_no_repeats_attempted_served_and_coach_lists():
    in_band = [p for p in problems() if 1600 <= p["rating"] <= 1750]
    attempted = [make_entry(id=f"x{i}", name=f"https://leetcode.com/problems/{p['slug']}/")
                 for i, p in enumerate(in_band[:10])]
    state = st(served={p["slug"]: "tail" for p in in_band[10:20]})
    coach = {"problems": [{"slug": p["slug"]} for p in in_band[20:25]],
             "still_open_proposed": [{"slug": p["slug"]} for p in in_band[25:30]]}
    banned = {p["slug"] for p in in_band[:30]}
    for seed in range(10):
        assert not banned & {i.slug for i in new_items(gen(state, attempted, coach=coach, seed=seed))}


def test_deterministic_for_seed():
    assert [i.slug for i in gen(seed=7).items] == [i.slug for i in gen(seed=7).items]
    assert [i.slug for i in gen(seed=7).items] != [i.slug for i in gen(seed=8).items]


def test_public_items_have_no_topic_labels():
    out = gen(tags={"p300": ["greedy"]})
    for item in out.items:
        assert set(item.public()) == {"slug", "title", "rating", "url", "resolve", "estimated"}


def test_due_resolves_first_and_capped():
    due = [qi("r1"), qi("r2"), qi("r3")]
    out = gen(due=due)
    assert [i.slug for i in out.items[:2]] == ["r1", "r2"] and out.items[0].resolve
    assert "r3" not in {i.slug for i in out.items}
    assert out.served["r1"] == "resolve"


def test_focus_uses_tags_when_available():
    in_band = [p["slug"] for p in problems() if 1600 <= p["rating"] <= 1750]
    tags = {s: ["greedy"] for s in in_band[:30]}
    tags.update({s: ["array"] for s in in_band[30:]})
    out = gen(tags=tags)
    focus = [s for s, slot in out.served.items() if slot == "focus"]
    assert len(focus) == 4 and all("greedy" in tags[s] for s in focus)
    assert out.focus_tagged == 4 and not any("untagged" in n for n in out.notes)


def test_untagged_focus_fallback_is_reported():
    out = gen(tags={})
    assert out.focus_tagged == 0
    assert any("untagged" in n for n in out.notes)
    assert len(new_items(out)) == 6


def test_focus_picker_used_for_unknown_problems_and_filtered():
    calls = {}

    def picker(cands, focus, k):
        calls["n"], calls["focus"], calls["k"] = len(cands), focus, k
        return [cands[0]["slug"], "not-a-candidate", cands[1]["slug"]]
    out = gen(tags={}, picker=picker)
    assert calls["focus"] == "greedy_exchange" and calls["n"] <= 40
    assert out.focus_tagged == 2                       # bogus slug ignored
    assert len(new_items(out)) == 6


def test_picker_failure_degrades_gracefully():
    def boom(*_):
        raise RuntimeError("cli missing")
    out = gen(tags={}, picker=boom)
    assert len(new_items(out)) == 6 and any("cli missing" in n for n in out.notes)


def test_focus_slots_sit_at_the_focus_patterns_own_level():
    out = gen(focus_rating=1520, tags={}, targeting="edge")          # weak pattern: below the band
    focus = [i for i in new_items(out) if out.served[i.slug] == "focus"]
    tail = [i for i in new_items(out) if out.served[i.slug] == "tail"]
    assert len(focus) == 4 and all(1520 <= i.rating <= 1620 for i in focus)
    assert tail and all(1600 <= i.rating <= 1750 for i in tail)


def test_probe_is_a_tail_slot_at_the_top_of_the_band():
    for seed in range(10):
        out = gen(focus_rating=1500, seed=seed, tags={})
        assert any(1725 <= i.rating <= 1750 and out.served[i.slug] == "tail" for i in new_items(out))


def test_tail_prefers_unsettled_patterns():
    in_band = [p for p in problems() if 1600 <= p["rating"] <= 1750]
    tags = {p["slug"]: (["greedy"] if i % 2 else ["heap-priority-queue"]) for i, p in enumerate(in_band)}
    picks = []
    for seed in range(60):
        out = gen(seed=seed, tags=tags, focus_rating=1400, unsettled={"heap"}, state=st(focus="tries"),
                  targeting="edge")
        picks += [tags.get(i.slug, [""])[0] for i in new_items(out) if out.served[i.slug] == "tail"]
    # heap (6%) ×2 = 13 vs greedy (9%) = 10 → heap drawn more often despite lower frequency
    assert picks.count("heap-priority-queue") > picks.count("greedy")


def test_thin_band_returns_fewer_with_note():
    idx = RatingsIndex.from_list([{"rating": 1650, "title": "Only", "slug": "only"}])
    out = gen(idx=idx)
    assert len(new_items(out)) == 1 and any("only 1" in n for n in out.notes)


@pytest.mark.parametrize("slug, title, tags, keep", [
    ("x", "Grid Game", {}, True),                                  # default KEEP
    ("x", "Nim Game", {}, False),                                  # title marker
    ("x", "Whatever", {"x": ["game-theory", "array"]}, False),     # exotic tag
    ("candy", "Candy", {"candy": ["brainteaser"]}, True),          # KEEP-OVERRIDE wins
])
def test_interview_class_filter(slug, title, tags, keep):
    assert b.is_interview_class(slug, title, tags) is keep


def test_record_served_never_overwrites_tail():
    state = st(served={"p1": "tail"})
    fake = b.Batch(items=[], served={"p1": "resolve", "p2": "focus"}, focus="x", focus_slots=0, focus_tagged=0)
    b.record_served(state, fake)
    assert state.served == {"p1": "tail", "p2": "focus"}


@pytest.mark.parametrize("tag", ["segment-tree", "binary-indexed-tree", "string-matching", "rolling-hash"])
def test_competitive_only_topics_are_dropped(tag):
    assert not b.is_interview_class("x", "Some Problem", {"x": ["array", tag]})
    assert b.is_interview_class("y", "Some Problem", {"y": ["array", "dynamic-programming"]})


# ---------- Knight push (config.PUSH_BATCH) ----------
def push(seed=1, tags=None, idx=IDX, **kw):
    return b.generate_batch(st(), [], idx, kw.pop("due", []), random.Random(seed), tags=tags or {},
                            focus_rating=1650, cfg=PUSH_BATCH, **kw)


def test_push_batch_is_one_focus_one_tail_one_contest():
    for seed in range(20):
        out = push(seed)
        assert sorted(out.served.values()) == ["contest", "focus", "tail"]
        rating = {i.slug: i.rating for i in out.items}
        assert all(1650 <= rating[s] <= 1750 for s, slot in out.served.items() if slot == "contest")


def test_push_batch_serves_three_due_resolves_first():
    """User decision 2026-12-19: 3 new + 3 re-solves (was 2), so the queue drains."""
    due = [qi(f"due-{i}") for i in range(5)]
    out = push(due=due)
    resolves = [i for i in out.items if i.resolve]
    assert [i.slug for i in resolves] == ["due-0", "due-1", "due-2"]
    assert out.items[:3] == resolves and len(out.items) == 6


def test_contest_slot_allows_contest_topics_only_there():
    # everything at the top of the band is number theory: only the contest slot may use it
    tags = {p["slug"]: ["number-theory"] if p["rating"] >= 1650 else ["greedy"] for p in problems()}
    out = b.generate_batch(st(), [], IDX, [], random.Random(1), tags=tags, focus_rating=1600, cfg=PUSH_BATCH)
    nt = {s for s in out.served if tags[s] == ["number-theory"]}
    assert nt == {s for s, slot in out.served.items() if slot == "contest"} and len(nt) == 1


def test_contest_slot_skips_other_dropped_topics_and_estimated_ratings():
    for bad in (dict(tags={p["slug"]: ["segment-tree"] for p in problems() if p["rating"] >= 1650}),
                dict(idx=RatingsIndex.from_list([{**p, "estimated": p["rating"] >= 1650} for p in problems()]))):
        if "idx" in bad:   # from_list may not keep the flag: set it on the index itself
            for x in bad["idx"].by_slug.values():
                x["estimated"] = x["rating"] >= 1650
        out = push(**bad)
        assert "contest" not in out.served.values()
        assert len(out.items) == 3 and any("no contest problem left" in n for n in out.notes)


def test_default_batch_has_no_contest_slot():
    assert "contest" not in gen().served.values()


# ---------- solve targeting (user decision 2026-12-19) ----------
def test_target_rating_inverts_the_solve_prediction():
    from app.skill import expected
    r = b.target_rating(1650, 100, 0.55)
    assert abs(expected(1650 + 100, r) - 0.55) < 1e-9
    assert b.target_rating(1650, 100, 0.5) == 1750                 # 50% = exactly S + δ


def test_focus_picks_centre_on_the_predicted_target():
    # focus 1650, δ 0 → R* = 1650 at the default 50%: the median focus pick sits within ~25 of it
    tags = {p["slug"]: ["greedy"] for p in problems()}
    rs = []
    for seed in range(40):
        out = gen(seed=seed, tags=tags, solve_delta=0.0, source_mix=())
        rs += [i.rating for i in new_items(out) if out.served[i.slug] == "focus"]
    rs.sort()
    assert abs(rs[len(rs) // 2] - b.target_rating(1650, 0, b.BATCH.target_solve)) < 25


def test_tail_uses_the_problems_own_pattern_rating():
    # heap rated 1620, greedy 1800 (no probe slot): tail picks of each pattern sit near their own targets
    tags = {p["slug"]: (["greedy"] if i % 2 else ["heap-priority-queue"]) for i, p in enumerate(problems())}
    heap, greedy = [], []
    for seed in range(40):
        out = gen(seed=seed, tags=tags, state=st(focus="tries"), solve_delta=0.0, source_mix=(),
                  ratings={"heap": 1620, "greedy_exchange": 1800}, probes=0)
        for i in new_items(out):
            if out.served[i.slug] == "tail":
                (heap if "heap-priority-queue" in tags[i.slug] else greedy).append(i.rating)
    assert heap and greedy
    assert abs(sum(heap) / len(heap) - b.target_rating(1620, 0, b.BATCH.target_solve)) < 40
    assert abs(sum(greedy) / len(greedy) - b.target_rating(1800, 0, b.BATCH.target_solve)) < 40


def test_source_quota_over_two_weeks():
    from app.heat import Heat
    hot = {p["slug"]: 1.0 for i, p in enumerate(problems()) if i % 3 == 0}
    reports = {p["slug"] for i, p in enumerate(problems()) if i % 3 == 1}
    heat = Heat(hot, {}, {}, 1.0)
    recent = {"big_tech": 0, "contest": 0, "report": 0}
    for seed in range(14):
        out = gen(seed=seed, tags={}, heat=heat, report_slugs=reports, recent_sources=dict(recent),
                  state=st(served={k: "tail" for k in recent.get("_served", [])}), size=4)
        for slug, source in out.sources.items():
            recent[source] += 1
    total = sum(recent.values())
    assert abs(recent["big_tech"] - total * 0.5) <= 1
    assert abs(recent["contest"] - total * 0.25) <= 1 and abs(recent["report"] - total * 0.25) <= 1


def test_empty_source_falls_through():
    out = gen(tags={}, report_slugs=set())          # no reports, no heat: every pick is a contest problem
    assert len(new_items(out)) == 6 and set(out.sources.values()) == {"contest"}


def test_contest_slot_counts_as_contest():
    out = gen(tags={}, size=3, focus_share=0.5, probes=0, contest_slots=1)
    assert sum(1 for s in out.sources.values() if s == "contest") >= 1
    assert any(n.startswith("this week:") for n in out.notes)
