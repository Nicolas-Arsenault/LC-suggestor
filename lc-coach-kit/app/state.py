"""App state that CANNOT be derived from lc-log.json, stored in `lc-coach-log.json` under `app_state`.

Since 2026-12-19 (suggestion engine removed) it holds only:
- served: slug → why the app showed it ("contest" for linked contest questions, "explore" for
  explore suggestions). Used to never suggest a problem twice.
- archived: re-solves set aside by queue triage (queue.to_archive): slug → {date, reason, name, url}.
  Kept, not shown; an item returns when the problem is logged again or restored by hand.

Older states carried band, focus, histories, batch slots and source quotas. Those keys are ignored when
loading and PRESERVED when saving (save_state merges), so nothing already on disk is lost.
A missing lc-coach-log.json is fine: the state starts empty and the file is created on first save.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from .store import StoreError, load_json, save_json_atomic

STATE_KEY = "app_state"


@dataclass
class CoachState:
    served: dict[str, str] = field(default_factory=dict)       # slug → contest | explore | (legacy slots)
    archived: dict[str, dict] = field(default_factory=dict)    # slug → {date, reason, name, url}

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CoachState":
        """Rebuild from JSON, ignoring keys of older versions; raises StoreError on wrong types."""
        if not isinstance(d, dict):
            raise StoreError(f"invalid {STATE_KEY}: not an object")
        served, archived = d.get("served", {}), d.get("archived", {})
        if not isinstance(served, dict) or not isinstance(archived, dict):
            raise StoreError(f"invalid {STATE_KEY}: served/archived must be objects")
        return cls(served=dict(served), archived=dict(archived))


def load_state(coach_log_path: Path) -> CoachState:
    """Read app_state from lc-coach-log.json; empty state when the file or the key is missing."""
    if not coach_log_path.exists():
        return CoachState()
    coach = load_json(coach_log_path)
    return CoachState.from_dict(coach[STATE_KEY]) if STATE_KEY in coach else CoachState()


def save_state(coach_log_path: Path, state: CoachState) -> None:
    """Write app_state atomically, preserving every other key of the file AND unknown keys of an older
    app_state (band, focus, … from before 2026-12-19)."""
    coach = load_json(coach_log_path) if coach_log_path.exists() else {}
    old = coach.get(STATE_KEY) if isinstance(coach.get(STATE_KEY), dict) else {}
    coach[STATE_KEY] = {**old, **state.to_dict()}
    save_json_atomic(coach_log_path, coach)
