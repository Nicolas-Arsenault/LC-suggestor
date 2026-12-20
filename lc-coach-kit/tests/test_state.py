"""App state (app/state.py): served + archived only; older keys are ignored on load and kept on save."""
import json

import pytest

from app import state as st
from app.store import StoreError


def test_missing_file_or_key_means_empty_state(tmp_path):
    assert st.load_state(tmp_path / "none.json") == st.CoachState()
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"meta": {"band": [1600, 1750]}}))
    assert st.load_state(p) == st.CoachState()


def test_old_state_keys_are_ignored_on_load_and_preserved_on_save(tmp_path):
    p = tmp_path / "c.json"
    old = {"band": [1600, 1750], "band_since_ts": 0, "focus": "heap", "focus_since_ts": 0,
           "served": {"a": "tail"}, "archived": {"b": {"date": "2026-12-01"}}, "served_src": {}}
    p.write_text(json.dumps({"meta": {"x": 1}, "problems": [1], "app_state": old}))
    s = st.load_state(p)
    assert s == st.CoachState(served={"a": "tail"}, archived={"b": {"date": "2026-12-01"}})
    s.served["c"] = "explore"
    st.save_state(p, s)
    doc = json.loads(p.read_text())
    assert doc["meta"] == {"x": 1} and doc["problems"] == [1]                  # other keys untouched
    assert doc["app_state"]["band"] == [1600, 1750] and doc["app_state"]["focus"] == "heap"   # old keys kept
    assert doc["app_state"]["served"] == {"a": "tail", "c": "explore"}


def test_save_creates_the_file(tmp_path):
    p = tmp_path / "new.json"
    st.save_state(p, st.CoachState(served={"x": "contest"}))
    assert json.loads(p.read_text()) == {"app_state": {"served": {"x": "contest"}, "archived": {}, "explore": {}}}


@pytest.mark.parametrize("bad", ["nope", {"served": []}, {"archived": "x"}, {"explore": []}])
def test_invalid_state_rejected(bad):
    with pytest.raises(StoreError):
        st.CoachState.from_dict(bad)
