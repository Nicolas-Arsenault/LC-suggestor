import json

import pytest

from app import state as st
from app.store import StoreError

COACH = {
    "meta": {"band": [1600, 1750]},
    "pattern_status": {
        "binary_search_on_answer": {"status": "graduated"},
        "two_pointers": {"status": "graduated-maintenance"},
        "intervals_sweep": {"status": "acquiring"},
        "prefix_difference_array": {"status": "acquired"},
        "greedy_exchange": {"status": "WEAK-priority"},
        "tries": {"status": "to-drill"},
        "heap": {"status": "something-new"},
        "not_a_pattern": {"status": "graduated"},
    },
    "problems": [{"slug": "keep-me"}],
}


def test_seed_band_from_meta_and_focus_from_ratings():
    s = st.seed_from_coach_log(COACH, baseline_ts=123)
    assert s.band == [1600, 1750]
    assert s.band_since_ts == s.focus_since_ts == 123
    # no data: every pattern sits at the prior → the most interview-frequent core pattern leads
    assert s.focus == "arrays_hashing"


def test_seed_focus_uses_the_log():
    from datetime import date
    from conftest import make_entry
    misses = [make_entry(id=f"m{i}", ts=200 + i, date="2026-12-06", topics=["Union-Find"],
                         solved=False, reason="pattern") for i in range(6)]
    s = st.seed_from_coach_log(COACH, 0, misses, date(2026, 12, 7))
    assert s.focus == "union_find"


def test_legacy_state_keys_are_dropped_on_load():
    old = st.seed_from_coach_log(COACH, 0).to_dict()
    old.update(pattern_status={"heap": "graduated"}, focus_rating_offset=-50, roadmap=["heap"])
    assert st.CoachState.from_dict(old) == st.seed_from_coach_log(COACH, 0)


def test_seed_without_band_fails_closed():
    with pytest.raises(StoreError, match="meta.band"):
        st.seed_from_coach_log({"meta": {}}, 0)


def test_save_and_load_round_trip_preserves_other_keys(tmp_path):
    path = tmp_path / "lc-coach-log.json"
    path.write_text(json.dumps(COACH))
    seeded = st.load_state(path, baseline_ts=5)
    seeded.served["grid-game"] = "tail"
    st.save_state(path, seeded)
    raw = json.loads(path.read_text())
    assert raw["problems"] == [{"slug": "keep-me"}]
    assert st.load_state(path, baseline_ts=999) == seeded   # persisted, not re-seeded


@pytest.mark.parametrize("bad", [
    {"band": [1750, 1600]},
    {"band": [1600]},
    {"unknown_field": 1},
])
def test_invalid_state_rejected(bad):
    good = st.seed_from_coach_log(COACH, 0).to_dict()
    good.update(bad)
    with pytest.raises(StoreError):
        st.CoachState.from_dict(good)


def test_real_coach_log_seeds(tmp_path):
    from app.config import DEFAULT_DATA_DIR
    from app.patterns import CORE_PATTERNS
    from app.store import load_log
    src = DEFAULT_DATA_DIR / "lc-coach-log.json"
    if not src.exists() or not (DEFAULT_DATA_DIR / "lc-log.json").exists():
        pytest.skip("private data/ files not present")
    log = load_log(DEFAULT_DATA_DIR / "lc-log.json")
    s = st.seed_from_coach_log(json.loads(src.read_text()), log["settings"].get("statsSinceTs", 0),
                               log["entries"])
    assert s.focus in CORE_PATTERNS and len(s.band) == 2


def test_make_slot_of_resolves_entry_names_to_served_slugs():
    from conftest import SAMPLE_RATINGS, make_entry
    from app.patterns import RatingsIndex
    s = st.seed_from_coach_log(COACH, 0)
    s.served["grid-game"] = "tail"
    slot_of = st.make_slot_of(s, RatingsIndex.from_list(SAMPLE_RATINGS))
    assert slot_of(make_entry(name="2017. Grid Game")) == "tail"
    assert slot_of(make_entry(name="https://leetcode.com/problems/grid-game/")) == "tail"
    assert slot_of(make_entry(name="2860. Happy Students")) is None
