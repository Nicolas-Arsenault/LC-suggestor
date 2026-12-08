"""Band/focus decisions driven by pattern ratings (app/decisions.py)."""

from datetime import date, timedelta

from app import decisions as d
from app.patterns import TOPIC_TO_PATTERN, core_patterns
from app.state import CoachState
from conftest import make_entry

TODAY = date(2026, 12, 20)
BASE = 1_000
MISS = dict(solved=False, reason="pattern")
CORE_PATTERNS = core_patterns([1600, 1750])  # 19 base + adhoc_observation at bar 1750
TOPIC_FOR = {}
for _t, _p in TOPIC_TO_PATTERN.items():
    TOPIC_FOR.setdefault(_p, _t)


def mk(i, topics=("Greedy",), rating=1650, **kw):
    """Cold entry #i (later i = newer), dated within the last few days."""
    day = TODAY - timedelta(days=max(0, 10 - i // 3))
    return make_entry(id=f"x{i}", ts=BASE + i, date=day.isoformat(), topics=list(topics),
                      rating=rating, **kw)


def seq(spec, topics=("Greedy",)):
    """Entries from a string, oldest first: c=clean, m=miss."""
    return [mk(i, topics, **({} if ch == "c" else MISS)) for i, ch in enumerate(spec)]


def state(**kw):
    base = dict(band=[1600, 1750], band_since_ts=0, focus="greedy_exchange", focus_since_ts=0)
    base.update(kw)
    return CoachState(**base)


def all_core_passing(start=0, skip=()):
    """5 clean solves at 2000 for every core pattern (except `skip`)."""
    out, i = [], start
    for p in CORE_PATTERNS:
        if p in skip:
            continue
        for _ in range(5):
            out.append(mk(i, (TOPIC_FOR[p],), rating=2000))
            i += 1
    return out


def ev(st, entries, baseline=BASE):
    return d.evaluate(st, entries, baseline, TODAY)


# ---------- band ----------

def test_no_data_holds_with_passing_count():
    r = ev(state(), [])
    assert r.band.action == "hold" and r.band.passing == 0
    assert r.band.message.startswith(f"Holding 1600–1750 · 0/{len(CORE_PATTERNS)} patterns passing (need 17")


def test_raise_only_when_every_core_pattern_passes():
    r = ev(state(), all_core_passing())
    assert r.band.action == "raise" and r.band.new_band == [1700, 1850]
    assert r.band.message == (f"Raised to 1700–1850 · {len(CORE_PATTERNS)}/{len(CORE_PATTERNS)} patterns ≥ 1750, "
                              "none more than 100 below")


def near_bar(start, pattern, n=5):
    """n entries that leave `pattern` rated a bit under 1750 (within 100): clean/miss mix at 1700."""
    t = TOPIC_FOR[pattern]
    return [mk(start + i, (t,), rating=1700, **({} if i % 3 else MISS)) for i in range(n)]


def test_raise_with_most_passing_and_none_far_below():
    skip = {"tries", "topo_sort"}                       # 18/20 passing
    entries = all_core_passing(skip=skip) + near_bar(500, "tries") + near_bar(600, "topo_sort")
    r = ev(state(), entries)
    assert r.band.passing == 18 and r.band.action == "raise"


def test_no_raise_when_one_pattern_is_far_below():
    entries = all_core_passing(skip={"tries"}) + [mk(700 + i, ("Trie",), rating=1500, **MISS) for i in range(6)]
    r = ev(state(), entries)
    assert r.band.passing == 19 and r.band.action == "hold" and "next: Tries" in r.band.message


def test_no_raise_below_85_percent():
    skip = {"tries", "topo_sort", "design_lld", "linked_list"}   # 16/20 < 17
    entries = all_core_passing(skip=skip) + sum((near_bar(800 + 10 * i, p) for i, p in enumerate(skip)), [])
    assert ev(state(), entries).band.action == "hold"


def test_advanced_patterns_join_core_past_1800():
    from app.patterns import ADVANCED_PATTERNS, core_patterns
    assert core_patterns([1600, 1750]) == CORE_PATTERNS
    assert core_patterns([1700, 1850])[-len(ADVANCED_PATTERNS):] == ADVANCED_PATTERNS
    r = ev(state(band=[1700, 1850]), [])
    assert r.band.core == len(CORE_PATTERNS) + len(ADVANCED_PATTERNS)


def misses_everywhere(n_per=1, rating=1400, start=0):
    """Misses on easy problems across every core pattern: every rating falls well below 1600."""
    out, i = [], start
    for p in CORE_PATTERNS:
        for _ in range(n_per):
            out.append(mk(i, (TOPIC_FOR[p],), rating=rating, **MISS))
            i += 1
    return out


def test_lower_when_median_pattern_rating_is_below_the_band():
    r = ev(state(), misses_everywhere(2))
    assert r.band.action == "lower" and "median pattern rating" in r.band.message
    # being at your edge (misses on HARD problems in one pattern) never lowers: ratings account for it
    assert ev(state(), seq("c" * 4 + "m" * 8)).band.action == "hold"
    assert ev(state(), misses_everywhere(1)[:9]).band.action == "hold"   # 9 < 10 samples


def test_lower_ignores_history_and_redo():
    hist = misses_everywhere(2)
    assert ev(state(), hist, baseline=BASE + 1000).band.action == "hold"  # all pre-baseline: no samples
    redo = [dict(e, kind="redo") for e in misses_everywhere(2)]
    assert ev(state(), redo).band.action == "hold"


def test_band_window_resets_at_band_change():
    entries = seq("m" * 15)
    r = ev(state(band_since_ts=entries[8]["ts"]), entries)  # only 7 since the change
    assert r.band.action == "hold" and r.band.samples == 7


def test_one_band_change_per_evaluation():
    st = d.apply(state(), ev(state(), all_core_passing()), now_ts=5)
    assert st.band == [1700, 1850] and len(st.band_history) == 1


# ---------- focus ----------

def test_focus_holds_while_not_passing():
    r = ev(state(), seq("mcm"))
    assert r.focus.action == "hold" and r.focus.pattern == "greedy_exchange"
    assert "→ 1750 to pass · 3 attempts" in r.focus.message


def test_focus_switches_when_it_passes():
    entries = [mk(i, rating=2000) for i in range(6)]  # greedy now passing
    r = ev(state(), entries)
    assert r.focus.action == "switch" and r.focus.pattern != "greedy_exchange"
    new = d.apply(state(), r, now_ts=42)
    assert new.focus == r.focus.pattern and new.focus_since_ts == 42
    assert new.focus_history[-1]["why"].startswith("Greedy / exchange is now passing")


def test_after_raise_patterns_fall_below_new_bar():
    entries = all_core_passing()
    st = d.apply(state(), ev(state(), entries), now_ts=10**9)  # raise happens "now", after all entries
    r = ev(st, entries)  # same data: no fresh attempts at the new band → no second raise
    assert r.band.action == "hold" and r.band.samples == 0


def test_raise_needs_fresh_cold_attempts_at_this_band():
    entries = all_core_passing()
    r = ev(state(band_since_ts=entries[-5]["ts"]), entries)  # only 5 since the last change
    assert r.band.action == "hold" and "5/10 cold attempts" in r.band.message


def test_apply_hold_changes_nothing_and_does_not_mutate():
    st = state()
    new = d.apply(st, ev(st, seq("c")), now_ts=9)
    assert new == st and new is not st


def test_focus_rotates_after_a_block_without_passing():
    from datetime import datetime
    since = int(datetime(2026, 12, 18).timestamp() * 1000)
    st = state(focus="linked_list", focus_since_ts=since)
    assert ev(st, []).choice.chosen == "linked_list"                     # 2 days, 0 attempts: keep
    old = state(focus="linked_list", focus_since_ts=int(datetime(2026, 12, 10).timestamp() * 1000))
    c = ev(old, []).choice
    assert c.chosen != "linked_list" and c.switched and "block done (10 days on it)" in c.why
    many = [mk(i, ("Linked list",), rating=1500, **MISS) for i in range(10)]
    st2 = state(focus="linked_list", focus_since_ts=BASE)
    assert "10 attempts" in ev(st2, many).choice.why
