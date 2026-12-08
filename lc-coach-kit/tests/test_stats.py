from datetime import date, timedelta

import pytest

from app import stats, store
from app.config import StatsConfig
from conftest import make_entry

TODAY = date(2026, 12, 7)


def e(i, days_ago=0, **kw):
    """Entry #i dated `days_ago` before TODAY; ts increases with recency."""
    d = TODAY - timedelta(days=days_ago)
    return make_entry(id=f"e{i}", ts=10_000 - days_ago * 10 + i, date=d.isoformat(), **kw)


MISS = dict(solved=False, reason="pattern")


# --- definitions ---

@pytest.mark.parametrize("kw, cold, clean", [
    ({}, True, True),
    ({"kind": "stretch"}, True, True),
    ({"kind": "redo"}, False, False),
    ({"kind": "drill"}, False, False),
    ({"wrong": 1}, True, False),
    ({"hint": True}, True, False),
    ({"solved": False}, True, False),
    ({"reason": "slow"}, True, False),  # solved but tagged → not clean
])
def test_cold_and_cold_clean(kw, cold, clean):
    entry = make_entry(**kw)
    assert stats.is_cold(entry) is cold
    assert stats.is_cold_clean(entry) is clean


def test_recency_weight_half_life():
    cfg = StatsConfig(half_life_days=28)
    assert stats.recency_weight(e(0, 0), TODAY, cfg) == 1.0
    assert stats.recency_weight(e(0, 28), TODAY, cfg) == pytest.approx(0.5)
    assert stats.recency_weight(e(0, 56), TODAY, cfg) == pytest.approx(0.25)
    assert stats.recency_weight(e(0, -3), TODAY, cfg) == 1.0  # future date clamped


# --- decision window ---

def test_window_takes_count_when_days_cover_less():
    cfg = StatsConfig(window_days=10, window_min_cold=3)
    entries = [e(i, days_ago=i * 20) for i in range(5)]  # only e0 within 10 days
    assert [x["id"] for x in stats.decision_window(entries, TODAY, cfg)] == ["e0", "e1", "e2"]


def test_window_takes_days_when_they_cover_more():
    cfg = StatsConfig(window_days=10, window_min_cold=2)
    entries = [e(i, days_ago=i) for i in range(6)]
    assert len(stats.decision_window(entries, TODAY, cfg)) == 6


def test_window_excludes_redo_and_drill():
    entries = [e(0), e(1, kind="redo"), e(2, kind="drill"), e(3, kind="stretch")]
    assert {x["id"] for x in stats.decision_window(entries, TODAY)} == {"e0", "e3"}


def test_window_with_fewer_cold_than_min_returns_all():
    assert len(stats.decision_window([e(0, 400), e(1, 500)], TODAY)) == 2


# --- trailing clean rate ---

def test_trailing_clean_rate_uses_newest_n_cold():
    entries = [e(i, days_ago=i, **(MISS if i % 2 else {})) for i in range(14)]
    entries.append(e(99, days_ago=0, kind="redo"))  # ignored
    r = stats.trailing_clean_rate(entries, n=4)
    assert (r.clean, r.total, r.rate) == (2, 4, 0.5)


def test_trailing_clean_rate_empty_has_no_rate():
    r = stats.trailing_clean_rate([])
    assert (r.total, r.rate) == (0, None)


# --- pattern stats ---

def test_weakness_is_a_rate_not_a_count():
    # greedy: 10 fails of 200 → 5%; dp: 4 fails of 5 → 80%
    cfg = StatsConfig(window_days=1000, half_life_days=1e9)  # no recency effect
    greedy = [e(i, topics=["Greedy"], **(MISS if i < 10 else {})) for i in range(200)]
    dp = [e(1000 + i, topics=["1D DP"], **(MISS if i < 4 else {})) for i in range(5)]
    ps = stats.pattern_stats(greedy + dp, TODAY, cfg)
    assert ps["greedy_exchange"].fails == 10
    assert ps["greedy_exchange"].weighted_fail_rate == pytest.approx(0.05)
    assert ps["dp_general"].weighted_fail_rate == pytest.approx(0.8)
    assert not ps["dp_general"].needs_probe


def test_recency_weighting_favors_recent_attempts():
    cfg = StatsConfig(half_life_days=28)
    entries = [e(0, days_ago=0, **MISS), e(1, days_ago=28)]  # recent fail (w=1), old clean (w=.5)
    s = stats.pattern_stats(entries, TODAY, cfg)["greedy_exchange"]
    assert s.weighted_fail_rate == pytest.approx(1 / 1.5)
    assert (s.attempts, s.fails) == (2, 1)


def test_needs_probe_below_min_attempts():
    ps = stats.pattern_stats([e(i) for i in range(4)], TODAY)
    assert ps["greedy_exchange"].needs_probe


def test_multi_topic_entry_counts_once_per_pattern():
    ps = stats.pattern_stats([e(0, topics=["Sweep", "Intervals", "Prefix sum"])], TODAY)
    assert ps["intervals_sweep"].attempts == 1
    assert ps["prefix_difference_array"].attempts == 1


# --- buckets & topics ---

def test_bucket_counts_map_reasons_and_skip_clean():
    entries = [e(0), e(1, reason="bugs", wrong=2), e(2, **MISS), e(3, reason="state", solved=False),
               e(4, reason="slow"), e(5, wrong=1), e(6, kind="redo", **MISS)]
    b = stats.bucket_counts(entries)
    assert {k: v["count"] for k, v in b.items()} == {
        "execution": 1, "recognition": 2, "reading": 1, "complexity": 1, "untagged": 1}


def test_bucket_counts_weighted_by_recency():
    b = stats.bucket_counts([e(0, days_ago=28, **MISS)], TODAY, StatsConfig(half_life_days=28))
    assert b["recognition"]["weighted"] == pytest.approx(0.5)


def test_topic_clean_rates():
    entries = [e(0, topics=["Greedy", "Sorting"]), e(1, topics=["Greedy"], **MISS),
               e(2, topics=["Greedy"], kind="redo")]
    t = stats.topic_clean_rates(entries)
    assert (t["Greedy"].clean, t["Greedy"].total) == (1, 2)
    assert t["Sorting"].rate == 1.0


# --- real-data sanity (skipped on a public clone) ---

def test_real_data_stats_are_sane(real_data_dir):
    entries = store.load_log(real_data_dir.log)["entries"]
    r = stats.trailing_clean_rate(entries)
    assert r.total == 12 and 0 <= r.clean <= 12
    window = stats.decision_window(entries, TODAY)
    assert len(window) == sum(stats.is_cold(x) for x in entries)  # all history is < 8 weeks old
    ps = stats.pattern_stats(entries, TODAY)
    assert ps["greedy_exchange"].attempts >= 5
    for s in ps.values():
        assert s.weighted_fail_rate is None or 0 <= s.weighted_fail_rate <= 1


# --- baseline (history vs live) ---

def _log_with(entries, since=None):
    from conftest import make_log
    log = make_log(entries)
    if since is not None:
        log["settings"]["statsSinceTs"] = since
    return log


def test_no_baseline_means_everything_is_live():
    log = _log_with([e(0), e(1)])
    assert stats.split_by_baseline(log) == ([], log["entries"])


def test_baseline_splits_history_and_live_inclusive():
    a = make_entry(id="a", ts=100)
    b = make_entry(id="b", ts=200)  # exactly at the baseline → live
    c = make_entry(id="c", ts=300)
    history, live = stats.split_by_baseline(_log_with([a, b, c], since=200))
    assert [x["id"] for x in history] == ["a"]
    assert [x["id"] for x in live] == ["b", "c"]


def test_failures_only_history_does_not_drag_rates():
    old_misses = [make_entry(id=f"m{i}", ts=i, **MISS) for i in range(10)]
    new_clean = [make_entry(id="n1", ts=1000)]
    log = _log_with(old_misses + new_clean, since=500)
    r = stats.trailing_clean_rate(stats.live_entries(log))
    assert (r.clean, r.total) == (1, 1)


@pytest.mark.parametrize("bad", ["2026-12-07", 1.5, True])
def test_baseline_must_be_int_ms(bad):
    with pytest.raises(store.StoreError, match="statsSinceTs"):
        store.validate_log(_log_with([e(0)], since=bad))


def test_momentum_streak_and_week():
    from datetime import date
    from app.stats import momentum
    today = date(2026, 12, 20)
    days = ["2026-12-20", "2026-12-19", "2026-12-18", "2026-12-16", "2026-12-10"]
    entries = [make_entry(id=f"m{i}", date=d, solved=(i % 2 == 0)) for i, d in enumerate(days)]
    m = momentum(entries, today)
    assert (m.streak_days, m.week_total, m.week_clean, m.logged_today) == (3, 4, 2, True)
    # nothing yet today: yesterday's streak still shows
    m2 = momentum(entries[1:], today)
    assert (m2.streak_days, m2.logged_today) == (2, False)
    assert momentum([], today).streak_days == 0
