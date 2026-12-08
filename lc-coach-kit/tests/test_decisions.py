from datetime import date, timedelta

import pytest

from app import decisions as d
from app.state import CoachState
from conftest import make_entry

TODAY = date(2026, 12, 20)
MISS = dict(solved=False, reason="pattern")   # recognition miss (not a leak)
LEAK = dict(solved=False, reason="bugs")      # execution miss (a leak)


def mk(i, topics=("Greedy",), **kw):
    """Cold entry #i; later i = newer. Dated within the last few days."""
    day = TODAY - timedelta(days=max(0, 10 - i // 3))
    return make_entry(id=f"x{i}", ts=1_000 + i, date=day.isoformat(), topics=list(topics), **kw)


def state(**kw):
    base = dict(band=[1600, 1750], band_since_ts=0, focus="greedy_exchange", focus_since_ts=0,
                pattern_status={"greedy_exchange": "weak"})
    base.update(kw)
    return CoachState(**base)


def no_slot(_):
    return None


def all_tail(_):
    return "tail"


def seq(spec, topics=("Greedy",)):
    """Build entries from a string, oldest first: c=clean, m=recognition miss, l=leak miss."""
    kinds = {"c": {}, "m": MISS, "l": LEAK}
    return [mk(i, topics, **kinds[ch]) for i, ch in enumerate(spec)]


# ---------------- band (B/C/D) ----------------

@pytest.mark.parametrize("spec, action", [
    ("", "collecting"),
    ("c" * 9, "collecting"),                 # 9 < 10 samples → never decide
    ("c" * 10, "raise"),                     # 10/10 clean
    ("mm" + "c" * 8 + "mm", "raise"),        # 8/12 clean, misses are recognition (not leaks)
    ("mmm" + "c" * 7 + "mm", "hold"),        # 7/12: below raise count, 58% above lower rate
    ("l" + "c" * 8 + "llm", "hold"),         # 8/12 clean but 3 leaks > 1
    ("c" * 8 + "l" + "mmm", "raise"),        # exactly 1 leak is allowed
    ("c" * 5 + "m" * 7, "hold"),             # 5/12 = 41.7% ≥ 35%
    ("c" * 4 + "m" * 8, "lower"),            # 4/12 = 33.3% < 35%
])
def test_band_actions(spec, action):
    assert d.evaluate_band(state(), seq(spec)).action == action


def test_band_uses_only_trailing_12():
    # 20 old misses then 12 clean: trailing 12 are all clean → raise
    assert d.evaluate_band(state(), seq("m" * 20 + "c" * 12)).action == "raise"


def test_band_window_resets_at_band_change():
    entries = seq("c" * 15)
    st = state(band_since_ts=entries[8]["ts"])  # only 7 entries since the change
    r = d.evaluate_band(st, entries)
    assert (r.action, r.samples, r.message) == ("collecting", 7, "collecting data: 7/10")


def test_band_ignores_redo_and_drill():
    entries = [mk(i, kind="redo") for i in range(12)]
    assert d.evaluate_band(state(), entries).action == "collecting"


def test_band_message_shows_triggering_numbers():
    r = d.evaluate_band(state(), seq("c" * 9 + "m" * 3))
    assert r.action == "raise" and r.new_band == [1700, 1850]
    assert r.message == "Raised to 1700–1850 · 9/12 cold-clean, 0 execution/reading misses"


# ---------------- focus (A) ----------------

def test_focus_fast_track_first_three_clean():
    r = d.evaluate_focus(state(), seq("ccc"), no_slot)
    assert r.action == "fast_track"


def test_focus_fast_track_needs_the_FIRST_three():
    assert d.evaluate_focus(state(), seq("mccc"), no_slot).action == "collecting"


def test_focus_collecting_without_unlabeled_encounters():
    r = d.evaluate_focus(state(), seq("mcccc"), no_slot)
    assert r.action == "collecting"
    assert r.message == "collecting data: 5/5 cold, 0/2 unlabeled"


def test_focus_graduates_at_70_percent_with_clean_unlabeled():
    r = d.evaluate_focus(state(), seq("mccccmcccc"), all_tail)  # 8/10 = 80%
    assert r.action == "graduate"


def test_focus_holds_below_70_percent():
    r = d.evaluate_focus(state(), seq("mcmcmcc"), all_tail)  # 4/7 = 57%
    assert r.action == "hold"


def test_focus_needs_a_clean_unlabeled_encounter():
    entries = seq("mcccccc")                       # 6/7 clean; tail = one miss + one clean
    tail = {entries[0]["id"], entries[1]["id"]}
    r = d.evaluate_focus(state(), entries, lambda e: "tail" if e["id"] in tail else "focus")
    assert r.action == "graduate"

    entries = seq("mmccccccc")                     # 7/9 clean; tail = both misses
    tail = {entries[0]["id"], entries[1]["id"]}
    r = d.evaluate_focus(state(), entries, lambda e: "tail" if e["id"] in tail else "focus")
    assert (r.action, r.unlabeled, r.unlabeled_clean) == ("hold", 2, 0)


def test_focus_stuck_after_8_below_50_percent():
    r = d.evaluate_focus(state(), seq("mmmmmccc"), all_tail)  # 3/8
    assert r.action == "stuck"
    assert d.evaluate_focus(state(), seq("mmmmcccc"), all_tail).action != "stuck"  # 4/8 = 50%


def test_focus_counts_only_focus_pattern_since_block_start():
    entries = seq("ccc", topics=("1D DP",)) + [mk(10, ("Greedy",), **MISS)]
    r = d.evaluate_focus(state(), entries, no_slot)
    assert r.attempts == 1
    st = state(focus_since_ts=10**9)
    assert d.evaluate_focus(st, seq("ccc"), no_slot).attempts == 0


# ---------------- combined focus choice ----------------

def test_choice_follows_roadmap_without_data():
    st = state(pattern_status={"intervals_sweep": "acquiring"})
    c = d.choose_focus(st, [], TODAY)
    assert c.chosen == "intervals_sweep" and c.rate_pick is None


def test_choice_skips_graduated_roadmap_items():
    st = state(pattern_status={"intervals_sweep": "graduated"})
    assert d.choose_focus(st, [], TODAY).chosen == "stack_monotonic"


def test_choice_roadmap_wins_when_its_rate_is_untrusted():
    # greedy very weak (5 attempts) but roadmap pick intervals has < 5 attempts
    entries = seq("mmmmm") + seq("c", topics=("Sweep",))
    entries[-1]["id"] = "s"
    c = d.choose_focus(state(), entries, TODAY)
    assert c.chosen == "intervals_sweep" and c.rate_pick == "greedy_exchange"
    assert "too little data" in c.why


def test_choice_override_when_gap_is_decisive():
    greedy = seq("mmmmm")                                     # 100% fail
    sweep = [mk(100 + i, ("Sweep",), **({} if i < 3 else MISS)) for i in range(5)]  # 40% fail
    c = d.choose_focus(state(), greedy + sweep, TODAY)
    assert c.chosen == "greedy_exchange" and c.roadmap_pick == "intervals_sweep"


def test_choice_no_override_when_gap_small():
    greedy = seq("mmmmc")                                     # ~80% fail
    sweep = [mk(100 + i, ("Sweep",), **({} if i < 2 else MISS)) for i in range(5)]  # ~60% fail
    c = d.choose_focus(state(), greedy + sweep, TODAY)
    assert c.chosen == "intervals_sweep" and "isn't decisive" in c.why


# ---------------- evaluate + apply ----------------

def test_evaluate_and_apply_graduation_advances_focus():
    st = state(focus="intervals_sweep", pattern_status={"intervals_sweep": "acquiring"})
    ev = d.evaluate(st, seq("ccc", topics=("Sweep",)), TODAY, no_slot)
    assert ev.focus.action == "fast_track"
    assert ev.next_focus.chosen == "stack_monotonic"
    new = d.apply(st, ev, now_ts=5_000)
    assert new.pattern_status["intervals_sweep"] == "graduated"
    assert (new.focus, new.focus_since_ts) == ("stack_monotonic", 5_000)
    assert new.pattern_status["stack_monotonic"] == "acquiring"
    assert "fast-track" in new.focus_history[-1]["why"]
    assert st.focus == "intervals_sweep"  # input not mutated


def test_apply_band_raise_resets_window():
    st = state()
    ev = d.evaluate(st, seq("c" * 12), TODAY, no_slot)
    new = d.apply(st, ev, now_ts=9_999)
    assert new.band == [1700, 1850] and new.band_since_ts == 9_999
    assert new.band_history[-1]["why"].startswith("Raised to 1700–1850")
    # immediately after the move, the fresh window is collecting again
    assert d.evaluate_band(new, seq("c" * 12)).action == "collecting"


def test_apply_stuck_sets_offset_once():
    st = state()
    ev = d.evaluate(st, seq("mmmmmccc"), TODAY, all_tail)
    once = d.apply(st, ev, 1)
    twice = d.apply(once, d.evaluate(once, seq("mmmmmccc"), TODAY, all_tail), 2)
    assert once.pattern_status["greedy_exchange"] == "stuck"
    assert once.focus_rating_offset == twice.focus_rating_offset == -50
    assert len(twice.focus_history) == 1


def test_empty_live_data_is_all_collecting():
    ev = d.evaluate(state(), [], TODAY, no_slot)
    assert ev.band.message == "collecting data: 0/10"
    assert ev.focus.message == "collecting data: 0/5 cold, 0/2 unlabeled"


def test_last_pattern_graduating_does_not_loop():
    from app.patterns import PATTERNS
    st = state(focus="tries", pattern_status={p: "graduated" for p in PATTERNS if p != "tries"})
    entries = seq("ccc", topics=("Trie",))
    once = d.apply(st, d.evaluate(st, entries, TODAY, no_slot), 1)
    twice = d.apply(once, d.evaluate(once, entries, TODAY, no_slot), 2)
    assert once.focus == twice.focus == "tries"
    assert once.pattern_status["tries"] == "graduated"
    assert len(twice.focus_history) == 1 and "maintenance" in twice.focus_history[0]["why"]
