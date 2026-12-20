"""settings.py: the stored level, validation and the effective level fallback."""
import json

import pytest

from app import settings as S
from app.store import StoreError


def test_effective_level_prefers_yours_then_contest_then_start():
    assert S.effective_level({"level": 1700}, 1550, 1500) == (1700, "you")
    assert S.effective_level({"level": None}, 1550, 1500) == (1550, "contest")
    assert S.effective_level({"level": None}, None, 1500) == (1500, "start")


def test_missing_file_means_defaults_and_update_round_trips(tmp_path):
    p = tmp_path / "settings.json"
    assert S.load(p) == S.DEFAULTS
    S.update(p, {"level": 1650})
    assert json.loads(p.read_text()) == {**S.DEFAULTS, "level": 1650} and S.load(p)["level"] == 1650
    S.update(p, {"biweekly_anchor": "2026-12-19", "skip_virtual_on_biweekly": False})
    assert S.load(p) == {"level": 1650, "biweekly_anchor": "2026-12-19", "skip_virtual_on_biweekly": False}


@pytest.mark.parametrize("bad", [{"level": 799}, {"level": 3501}, {"level": True}, {"level": "1600"}, {"x": 1},
                                 {"biweekly_anchor": "2026-02-30"}, {"biweekly_anchor": "19/12/2026"},
                                 {"biweekly_anchor": 20261219}, {"skip_virtual_on_biweekly": "yes"}])
def test_invalid_settings_rejected_and_not_written(tmp_path, bad):
    p = tmp_path / "settings.json"
    with pytest.raises(StoreError):
        S.update(p, bad)
    assert not p.exists()
