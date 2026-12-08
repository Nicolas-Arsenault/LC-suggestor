"""Coach state that CANNOT be derived from lc-log.json: band, focus, pattern statuses, roadmap,
band history, and which batch slot each served problem came from.

Stored in `lc-coach-log.json` under a new top-level key `app_state` (other keys in that file are
left untouched). On first run it is seeded from that file's existing `meta.band`,
`pattern_status` and `acquisition_roadmap` (the coach's assessment — user decision 2026-12-07:
start from the coach's statuses rather than resetting).

Status vocabulary (ui_prompt.md chips): graduated · acquiring · weak · stuck · todo.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from typing import Callable

from .patterns import PATTERNS, RatingsIndex, normalize_slug
from .store import StoreError, load_json, save_json_atomic

STATE_KEY = "app_state"
STATUSES = ("graduated", "acquiring", "weak", "stuck", "todo")
SLOTS = ("focus", "tail", "resolve")

# Coach-log free-text statuses → our vocabulary.
_SEED_STATUS = {
    "graduated": "graduated",
    "graduated-maintenance": "graduated",
    "acquired": "acquiring",       # "graduate via mixed tail" → not yet proven cold
    "acquiring": "acquiring",
    "ok": "acquiring",
    "mostly-good": "acquiring",
    "mechanics-solid": "acquiring",
    "weak-next-focus": "weak",
    "weak-priority": "weak",
    "recognition-gap": "weak",
    "to-drill": "todo",
    "to-practice": "todo",
}

# acquisition_roadmap in lc-coach-log.json is free text; this is its pattern-key translation:
# 0 intervals → 1 stack → 2 greedy → 3 DP block (knapsack, LIS, interval, bitmask)
# → 4 graphs cleanup (topo sort, union-find) → 5 design + tries.
DEFAULT_ROADMAP = [
    "intervals_sweep", "stack_monotonic", "greedy_exchange",
    "dp_knapsack", "dp_subsequence_LIS", "dp_interval", "dp_bitmask",
    "topo_sort", "union_find", "design_lld", "tries",
]


@dataclass
class CoachState:
    band: list[int]                       # [low, high]
    band_since_ts: int                    # window reset point (last band change / baseline)
    focus: str                            # current focus pattern key
    focus_since_ts: int                   # start of the current focus block
    focus_rating_offset: int = 0          # stuck guard lowers focus difficulty (e.g. -50)
    pattern_status: dict[str, str] = field(default_factory=dict)
    roadmap: list[str] = field(default_factory=lambda: list(DEFAULT_ROADMAP))
    band_history: list[dict] = field(default_factory=list)   # [{ts, band, why}]
    focus_history: list[dict] = field(default_factory=list)  # [{ts, focus, why}]
    served: dict[str, str] = field(default_factory=dict)     # slug → focus|tail|resolve
    last_batch: dict = field(default_factory=dict)            # {date, items (public), notes}

    def status(self, pattern: str) -> str:
        return self.pattern_status.get(pattern, "todo")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CoachState":
        """Rebuild from JSON; raises StoreError on a malformed state (never guesses)."""
        try:
            st = cls(**d)
        except TypeError as exc:
            raise StoreError(f"invalid {STATE_KEY}: {exc}") from exc
        if len(st.band) != 2 or st.band[0] >= st.band[1]:
            raise StoreError(f"invalid band {st.band!r}")
        bad = {p: s for p, s in st.pattern_status.items() if s not in STATUSES}
        if bad:
            raise StoreError(f"invalid pattern statuses {bad}")
        return st


def make_slot_of(state: CoachState, index: RatingsIndex | None = None) -> Callable[[dict], str | None]:
    """Return slot_of(entry) for decisions.evaluate: the batch slot the entry's problem was
    served in (served is keyed by SLUG, so the entry name/url is normalized first).
    None = never served by the app (e.g. manual logs, history)."""
    def slot_of(entry: dict) -> str | None:
        return state.served.get(normalize_slug(entry["name"], entry["url"], index)[0])
    return slot_of


def seed_from_coach_log(coach: dict, baseline_ts: int) -> CoachState:
    """Build the initial state from lc-coach-log.json's coach assessment.

    - band = meta.band
    - pattern_status mapped via _SEED_STATUS (unknown strings → "todo"; unknown keys ignored)
    - focus = first non-graduated roadmap item
    - band/focus windows start at `baseline_ts` (settings.statsSinceTs), so only live entries count
    Raises StoreError if meta.band is missing.
    """
    try:
        band = [int(x) for x in coach["meta"]["band"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise StoreError("lc-coach-log.json has no usable meta.band") from exc
    statuses = {}
    for key, info in (coach.get("pattern_status") or {}).items():
        if key in PATTERNS:
            raw = str(info.get("status", "")).strip().lower()
            statuses[key] = _SEED_STATUS.get(raw, "todo")
    focus = next((p for p in DEFAULT_ROADMAP if statuses.get(p) != "graduated"), "other")
    return CoachState(band=band, band_since_ts=baseline_ts, focus=focus,
                      focus_since_ts=baseline_ts, pattern_status=statuses)


def load_state(coach_log_path: Path, baseline_ts: int) -> CoachState:
    """Read app_state from lc-coach-log.json, seeding it (in memory) if absent."""
    coach = load_json(coach_log_path)
    if STATE_KEY in coach:
        return CoachState.from_dict(coach[STATE_KEY])
    return seed_from_coach_log(coach, baseline_ts)


def save_state(coach_log_path: Path, state: CoachState) -> None:
    """Write app_state into lc-coach-log.json atomically, preserving every other key."""
    coach = load_json(coach_log_path)
    coach[STATE_KEY] = state.to_dict()
    save_json_atomic(coach_log_path, coach)
