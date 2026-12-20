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

def spread(spec, patterns=None, rating=1800, start=0):
    """Round-robin over `patterns` (default: all core), one entry per char: c=clean, m=miss,
    h=clean but felt struggled. Interleaved so any recent window covers many patterns."""
    pats = patterns or CORE_PATTERNS
    out = []
    for i, ch in enumerate(spec):
        kw = MISS if ch == "m" else (dict(felt="struggled") if ch == "h" else {})
        out.append(mk(start + i, (TOPIC_FOR[pats[i % len(pats)]],), rating=rating, **kw))
    return out


def test_no_data_holds_and_says_what_is_missing():
    r = ev(state(), [])
    assert r.band.action == "hold" and r.band.rate.rate is None
    assert r.band.message.startswith("Holding 1600–1750 · – band solve rate over 0 patterns (need 50%)")
    assert "0/15 attempts" in r.band.message
    assert r.band.headline == "collecting data · 0/15"         # short Today line; message keeps the detail


def test_raise_at_half_solved_across_patterns():
    r = ev(state(), spread("c" * 20 + "m" * 20))       # 40 attempts: every pattern 1 clean + 1 miss
    assert r.band.rate.rate == 0.5 and r.band.rate.breadth == 1.0
    assert r.band.action == "raise" and r.band.new_band == [1700, 1850]
    assert r.band.message.startswith("Raised to 1700–1850 · 50% band solve rate over 20 patterns")
    assert r.band.headline == "Raised to 1700–1850"


def test_no_raise_into_the_lower_zone():
    # 50% at 1700 leaves the median pattern rating ~1634 < 1650: raising to 1700 would lower right away
    r = ev(state(), spread("c" * 20 + "m" * 20, rating=1700))
    assert r.band.rate.rate == 0.5 and r.band.action == "hold" and "must reach 1650" in r.band.message
    assert r.band.headline == "50% solve rate · need 50%"


def test_no_raise_below_half():
    assert ev(state(), spread("c" * 20 + "m" * 40)).band.action == "hold"   # 33%


def test_felt_counts_struggled_solves_lower():
    assert ev(state(), spread("h" * 20 + "m" * 20)).band.action == "hold"   # 0.8 × 50% = 40%
    assert ev(state(), spread("c" * 20 + "m" * 20)).band.action == "raise"


def test_no_raise_from_grinding_few_patterns():
    r = ev(state(), spread("c" * 30, CORE_PATTERNS[:5]))
    assert r.band.rate.rate == 1.0 and r.band.rate.breadth < 0.6 and r.band.action == "hold"
    assert "breadth" in r.band.message


def test_only_band_level_problems_count():
    easy = spread("c" * 40, rating=1500)                 # below the band low: ignored
    r = ev(state(), easy)
    assert r.band.rate.samples == 0 and r.band.action == "hold"


def test_raise_needs_enough_attempts_since_the_change():
    entries = spread("c" * 40)
    r = ev(state(band_since_ts=entries[-10]["ts"]), entries)          # only 10 since the change
    assert r.band.action == "hold" and "10/15 attempts" in r.band.message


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
    assert r.band.headline.startswith("Lowered to ")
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
    st = d.apply(state(), ev(state(), spread("c" * 40)), now_ts=5)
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


def test_after_raise_the_same_data_cannot_raise_again():
    entries = spread("c" * 40)
    st = d.apply(state(), ev(state(), entries), now_ts=10**9)  # raise happens "now", after all entries
    r = ev(st, entries)
    assert r.band.action == "hold" and r.band.rate.samples == 0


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
