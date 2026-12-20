"""Per-pattern skill ratings + interview-weighted focus choice (app/skill.py)."""

from dataclasses import replace
from datetime import date, timedelta

from app import skill as k
from app.patterns import CORE_PATTERNS
from conftest import make_entry

TODAY = date(2026, 12, 20)
BAND = [1600, 1750]
BASE = 10_000  # stats baseline: ts >= BASE is live


def e(i, rating=1650, topics=("Greedy",), days_ago=1, ts=None, **kw):
    return make_entry(id=f"s{i}", ts=ts if ts is not None else BASE + i, rating=rating,
                      date=(TODAY - timedelta(days=days_ago)).isoformat(), topics=list(topics), **kw)


MISS = dict(solved=False, reason="pattern")


def greedy(entries):
    return k.rate_patterns(entries, BASE, BAND, TODAY)["greedy_exchange"]


def test_no_data_is_prior_band_low_and_probe():
    s = greedy([])
    assert abs(s.rating - 1600) < 1 and s.attempts == 0 and not s.passing
    assert s.state() == "probe" and s.fail_rate is None


def test_clean_raises_and_miss_lowers_rating():
    assert greedy([e(i, 1700) for i in range(3)]).rating > 1700
    assert greedy([e(i, 1600, **MISS) for i in range(3)]).rating < 1600


def test_messy_sits_between_clean_and_miss():
    clean = greedy([e(i) for i in range(4)]).rating
    messy = greedy([e(i, wrong=2) for i in range(4)]).rating
    miss = greedy([e(i, **MISS) for i in range(4)]).rating
    assert miss < messy < clean


def test_miss_on_harder_problem_costs_less():
    assert greedy([e(0, 1800, **MISS)]).rating > greedy([e(0, 1500, **MISS)]).rating


def test_history_redo_and_old_entries_weigh_less():
    live = greedy([e(0, **MISS)]).rating
    assert greedy([e(0, ts=BASE - 1, **MISS)]).rating > live       # pre-baseline history × 0.5
    assert greedy([e(0, kind="redo", **MISS)]).rating > live       # redo × 0.5
    assert greedy([e(0, days_ago=90, **MISS)]).rating > live       # recency half-life


def test_prior_fades_with_more_data():
    few = greedy([e(i, 1900) for i in range(2)]).rating
    many = greedy([e(i, 1900) for i in range(12)]).rating
    assert few < many


def test_passing_needs_bar_and_five_attempts():
    four = greedy([e(i, 2000) for i in range(4)])
    assert four.rating >= 1750 and not four.passing and four.state() == "probe"
    five = greedy([e(i, 2000) for i in range(5)])
    assert five.passing and five.gap == 0 and five.priority == 0 and five.state() == "passing"


def test_entry_counts_for_each_of_its_patterns():
    sk = k.rate_patterns([e(0, topics=("Greedy", "Heap", "Mock"))], BASE, BAND, TODAY)
    assert sk["greedy_exchange"].attempts == sk["heap"].attempts == 1
    assert "mock" not in sk


# ---------- focus choice ----------

def skills_with(**over):
    """Every pattern passing except the overridden ones: name=(rating, attempts)."""
    base = k.rate_patterns([], BASE, BAND, TODAY)
    out = {p: replace(s, rating=1800, attempts=6, passing=True, gap=0, priority=0) for p, s in base.items()}
    for p, (r, n) in over.items():
        gap = max(0, 1750 - r)
        out[p] = replace(out[p], rating=r, attempts=n, passing=False, gap=gap,
                         priority=max(gap, 1) * k.interview_weight(p))
    return out


def test_priority_weights_gap_by_interview_frequency():
    # greedy (9%) 200 below beats tries (2%) 250 below
    c = k.choose_focus(skills_with(greedy_exchange=(1550, 8), tries=(1500, 8)), None)
    assert c.chosen == "greedy_exchange" and c.switched


def test_focus_is_sticky_until_passing():
    sk = skills_with(greedy_exchange=(1550, 8), tries=(1700, 8))
    c = k.choose_focus(sk, "tries")
    assert c.chosen == "tries" and not c.switched


def test_switch_when_focus_passes():
    sk = skills_with(greedy_exchange=(1550, 8))
    c = k.choose_focus(sk, "tries")                       # tries is passing now
    assert c.chosen == "greedy_exchange" and c.switched and "now passing" in c.why


def test_decayed_pattern_becomes_focus_again():
    # heap was passing before; it decayed below the bar and is now the biggest gap
    sk = skills_with(heap=(1500, 10), tries=(1700, 6))
    assert k.choose_focus(sk, "two_pointers").chosen == "heap"


def test_all_passing_keeps_focus():
    c = k.choose_focus(skills_with(), "heap")
    assert c.chosen == "heap" and not c.switched


def test_non_core_focus_is_replaced():
    c = k.choose_focus(skills_with(heap=(1600, 3)), "other")
    assert c.chosen == "heap" and c.switched


def test_core_set_is_what_focus_considers():
    sk = skills_with(dp_bitmask=(1000, 9))                # not a core pattern
    assert k.choose_focus(sk, None).chosen in CORE_PATTERNS


# ---------- P(solve) fit (user decision 2026-12-19) ----------
def test_solve_offset_recovers_a_known_offset_prior_when_empty_and_clamped():
    import random
    from app.skill import expected, fit_solve_offset
    rng = random.Random(3)
    data = [(1650.0, r, rng.random() < expected(1650 + 160, r))
            for r in (rng.uniform(1500, 1950) for _ in range(3000))]
    d, n = fit_solve_offset(data)
    assert n == 3000 and abs(d - 160) < 15
    assert fit_solve_offset([]) == (100.0, 0)                       # prior
    assert fit_solve_offset([(1500.0, 2500.0, True)] * 500)[0] == 250.0   # clamped at the top
    from app.config import SkillConfig
    few = data[:8]                                                  # little data: the prior pulls toward 100
    shrunk, raw = fit_solve_offset(few)[0], fit_solve_offset(few, SkillConfig(solve_delta_prior_n=0))[0]
    assert abs(shrunk - 100) < abs(raw - 100) or raw == shrunk == 100
