"""Coach state that CANNOT be derived from lc-log.json: band, focus, band/focus history, and
which batch slot each served problem came from.

Stored in `lc-coach-log.json` under a new top-level key `app_state` (other keys in that file are
left untouched). On first run it is seeded: band from that file's `meta.band`, focus from the
pattern skill ratings (app/skill.py) computed on the log.

Pattern statuses ("graduated", …) and the roadmap were removed by the 2026-12-07 redesign:
every pattern now has a live rating instead. Older saved states with those keys still load
(LEGACY_KEYS are dropped).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from .patterns import RatingsIndex, core_patterns, normalize_slug
from .skill import choose_focus, rate_patterns
from .store import StoreError, load_json, save_json_atomic

STATE_KEY = "app_state"
SLOTS = ("focus", "tail", "contest", "resolve")
LEGACY_KEYS = frozenset({"pattern_status", "focus_rating_offset", "roadmap"})


@dataclass
class CoachState:
    band: list[int]                       # [low, high]
    band_since_ts: int                    # window reset point (last band change / baseline)
    focus: str                            # current focus pattern key
    focus_since_ts: int                   # start of the current focus block
    band_history: list[dict] = field(default_factory=list)   # [{ts, band, why}]
    focus_history: list[dict] = field(default_factory=list)  # [{ts, focus, why}]
    served: dict[str, str] = field(default_factory=dict)     # slug → focus|tail|contest|resolve
    last_batch: dict = field(default_factory=dict)            # legacy: batches now live in current_batch.json
    # Source of each served NEW problem + the date served (BatchConfig.source_mix quota, 2026-12-19):
    # slug → [big_tech | contest | report, "YYYY-MM-DD"]
    served_src: dict[str, list] = field(default_factory=dict)
    # Re-solves set aside by queue triage (queue.archive): slug → {"date", "reason", "pattern"}.
    # Kept, never served as new; an item returns when its pattern becomes the focus.
    archived: dict[str, dict] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CoachState":
        """Rebuild from JSON; raises StoreError on a malformed state (never guesses)."""
        try:
            st = cls(**{k: v for k, v in d.items() if k not in LEGACY_KEYS})
        except TypeError as exc:
            raise StoreError(f"invalid {STATE_KEY}: {exc}") from exc
        if len(st.band) != 2 or st.band[0] >= st.band[1]:
            raise StoreError(f"invalid band {st.band!r}")
        return st


def make_slot_of(state: CoachState, index: RatingsIndex | None = None) -> Callable[[dict], str | None]:
    """Return slot_of(entry) for decisions.evaluate: the batch slot the entry's problem was
    served in (served is keyed by SLUG, so the entry name/url is normalized first).
    None = never served by the app (e.g. manual logs, history)."""
    def slot_of(entry: dict) -> str | None:
        return state.served.get(normalize_slug(entry["name"], entry["url"], index)[0])
    return slot_of


def seed_from_coach_log(coach: dict, baseline_ts: int, entries: list[dict] | None = None,
                        today: date | None = None, freq: dict[str, float] | None = None) -> CoachState:
    """Build the initial state: band = meta.band; focus = skill.choose_focus on the log's ratings.

    Band/focus windows start at `baseline_ts` (settings.statsSinceTs).
    Raises StoreError if meta.band is missing or not [low, high].
    """
    try:
        band = [int(x) for x in coach["meta"]["band"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise StoreError("lc-coach-log.json has no usable meta.band") from exc
    if len(band) != 2 or band[0] >= band[1]:
        raise StoreError(f"invalid meta.band {band!r}")
    skills = rate_patterns(entries or [], baseline_ts, band, today or date.today(), freq=freq)
    focus = choose_focus(skills, None, core_patterns(band), freq).chosen
    return CoachState(band=band, band_since_ts=baseline_ts, focus=focus, focus_since_ts=baseline_ts)


def load_state(coach_log_path: Path, baseline_ts: int, entries: list[dict] | None = None,
               today: date | None = None, freq: dict[str, float] | None = None) -> CoachState:
    """Read app_state from lc-coach-log.json, seeding it (in memory) if absent."""
    coach = load_json(coach_log_path)
    if STATE_KEY in coach:
        return CoachState.from_dict(coach[STATE_KEY])
    return seed_from_coach_log(coach, baseline_ts, entries, today, freq)


def save_state(coach_log_path: Path, state: CoachState) -> None:
    """Write app_state into lc-coach-log.json atomically, preserving every other key."""
    coach = load_json(coach_log_path)
    coach[STATE_KEY] = state.to_dict()
    save_json_atomic(coach_log_path, coach)
