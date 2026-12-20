"""User settings: data/settings.json, git-ignored (2026-12-19).

The user decides what they solve; the app only needs a few values from them:
- level: the rating explore suggestions aim at (± ExploreConfig.window). The app never estimates it (user:
  "you don't manage that"). null → the latest live contest rating, else KnightConfig.start_rating.

Schema: {"level": int | null}. Unknown keys are rejected on write; a missing file means defaults.
Failure mode: StoreError on invalid values or an unreadable file; nothing is written then.
"""

from __future__ import annotations

from pathlib import Path

from .store import StoreError, load_json, save_json_atomic

DEFAULTS: dict = {"level": None}
LEVEL_RANGE = (800, 3500)


def load(path: Path) -> dict:
    """Stored settings over the defaults."""
    if not path.exists():
        return dict(DEFAULTS)
    doc = load_json(path)
    if not isinstance(doc, dict):
        raise StoreError(f"{path} is not an object")
    return {**DEFAULTS, **{k: v for k, v in doc.items() if k in DEFAULTS}}


def validate(fields: dict) -> dict:
    """Check a partial update. Raises StoreError on unknown keys or bad values."""
    unknown = set(fields) - set(DEFAULTS)
    if unknown:
        raise StoreError(f"unknown settings {sorted(unknown)}")
    if "level" in fields:
        lv = fields["level"]
        if lv is not None and (isinstance(lv, bool) or not isinstance(lv, int)
                               or not LEVEL_RANGE[0] <= lv <= LEVEL_RANGE[1]):
            raise StoreError(f"level must be a whole number between {LEVEL_RANGE[0]} and {LEVEL_RANGE[1]}, or empty")
    return fields


def update(path: Path, fields: dict) -> dict:
    """Validate and merge `fields` into the stored settings; returns the new settings."""
    new = {**load(path), **validate(fields)}
    save_json_atomic(path, new)
    return new


def effective_level(stored: dict, contest_rating: int | None, start_rating: int) -> tuple[int, str]:
    """(level, source): the user's level when set ("you"), else the latest contest rating ("contest"),
    else the starting rating ("start")."""
    if stored.get("level") is not None:
        return stored["level"], "you"
    if contest_rating is not None:
        return contest_rating, "contest"
    return start_rating, "start"
