"""Shared fixtures. Tests never touch the real data/: they use synthetic files in tmp_path.

Real-data sanity tests use `real_data_dir`, which copies the private, git-ignored
data/ files into tmp_path and SKIPS when they are absent (e.g. a fresh public clone).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.config import DEFAULT_DATA_DIR, DataPaths

SAMPLE_RATINGS = [
    {"rating": 1625.4, "title": "Happy Students", "slug": "happy-students"},
    {"rating": 1715.0, "title": "Grid Game", "slug": "grid-game"},
    {"rating": 1601.2, "title": "Number of Substrings Containing All Three Characters",
     "slug": "number-of-substrings-containing-all-three-characters"},
    {"rating": 1709.0, "title": "Distribute Coins in Binary Tree", "slug": "distribute-coins-in-binary-tree"},
]


def make_entry(**overrides) -> dict:
    """A valid lc-log.json entry (clean core solve) with any field overridden."""
    entry = {
        "id": "e1", "ts": 1_000, "date": "2026-12-01", "name": "2860. Happy Students",
        "url": "", "rating": 1625, "kind": "core", "topics": ["Greedy"], "time": 20,
        "cap": 30, "wrong": 0, "solved": True, "hint": False, "reason": "", "note": "",
    }
    entry.update(overrides)
    return entry


def make_log(entries: list[dict]) -> dict:
    return {"version": 1, "settings": {"startDate": "2026-12-01", "startLow": 1600}, "entries": entries}


@pytest.fixture
def paths(tmp_path: Path) -> DataPaths:
    """A tmp data dir holding a 2-entry synthetic log and the sample ratings."""
    p = DataPaths(tmp_path)
    log = make_log([make_entry(), make_entry(id="e2", ts=2_000, name="2017. Grid Game",
                                             solved=False, reason="pattern")])
    p.log.write_text(json.dumps(log, indent=2))
    p.ratings.write_text(json.dumps(SAMPLE_RATINGS))
    return p


@pytest.fixture
def real_data_dir(tmp_path: Path) -> DataPaths:
    """Copy of the private real data (skips if not present on this machine)."""
    needed = ["lc-log.json", "zerotrac_ratings.json"]
    if not all((DEFAULT_DATA_DIR / n).exists() for n in needed):
        pytest.skip("private data/ files not present")
    for n in needed:
        shutil.copy2(DEFAULT_DATA_DIR / n, tmp_path / n)
    return DataPaths(tmp_path)
