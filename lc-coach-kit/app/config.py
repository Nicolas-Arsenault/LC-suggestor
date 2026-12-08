"""Paths and tunable constants.

Thresholds from `data/decision_rules.md` are added here (one place to tune them) as the
milestones that use them land. Paths are resolved relative to the kit folder so the app
works no matter which directory it is launched from.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = KIT_DIR / "data"

LOG_FILENAME = "lc-log.json"
COACH_LOG_FILENAME = "lc-coach-log.json"
RATINGS_FILENAME = "zerotrac_ratings.json"
BACKUP_DIRNAME = "backups"


@dataclass(frozen=True)
class DataPaths:
    """All on-disk locations the app reads/writes, rooted at one data directory.

    Tests pass a tmp_path copy of `data/` so the real tracker is never touched.
    """

    data_dir: Path = DEFAULT_DATA_DIR

    @property
    def log(self) -> Path:
        return self.data_dir / LOG_FILENAME

    @property
    def coach_log(self) -> Path:
        return self.data_dir / COACH_LOG_FILENAME

    @property
    def ratings(self) -> Path:
        return self.data_dir / RATINGS_FILENAME

    @property
    def backups(self) -> Path:
        return self.data_dir / BACKUP_DIRNAME
