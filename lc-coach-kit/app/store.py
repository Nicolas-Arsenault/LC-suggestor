"""Persistence for `lc-log.json` (canonical history) and `lc-coach-log.json` (derived cache).

Schema: `data/lc-log-schema.md`. This module never invents fields — it validates and
round-trips the exact schema.

Guarantees
- **Atomic writes:** data goes to a temp file in the same directory, is fsynced, then
  `os.replace`d over the target. A crash mid-write leaves the old file intact.
- **Backups:** `ensure_backup` copies the log to `backups/lc-log.<YYYY-MM-DD>.json` at most
  once per calendar day (the first launch that day), so the pre-app state is always kept.
- **Fail closed:** unreadable/invalid JSON raises `StoreError`; nothing is ever written
  over a file that failed to load.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

# Every entry in lc-log.json carries exactly these keys (verified on the 62 seed entries).
ENTRY_KEYS = frozenset(
    {"id", "ts", "date", "name", "url", "rating", "kind", "topics",
     "time", "cap", "wrong", "solved", "hint", "reason", "note"}
)
# Optional keys (added after the seed log; absent on older entries, readers use .get):
# felt = how the problem felt (user decision 2026-12-08): "" (not given) | easy | ok | hard | struggled.
OPTIONAL_ENTRY_KEYS = frozenset({"felt"})
VALID_FELT = frozenset({"", "easy", "ok", "hard", "struggled"})
VALID_KINDS = frozenset({"core", "stretch", "redo", "drill"})
VALID_REASONS = frozenset({"", "bugs", "pattern", "state", "slow"})

# Optional settings key (epoch ms). Entries with ts < this are HISTORY: they feed the re-solve
# queue and no-repeats but not stats/decisions. Added because the pre-app log recorded mostly
# failures (clean solves weren't logged), so its rates aren't representative. Absent → no baseline.
STATS_SINCE_KEY = "statsSinceTs"


class StoreError(Exception):
    """Raised when a data file is missing, unparsable, or violates the schema."""


def load_json(path: Path) -> Any:
    """Read and parse a JSON file.

    Raises StoreError (not a raw OSError/JSONDecodeError) so callers handle one type.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError as exc:
        raise StoreError(f"{path} not found") from exc
    except json.JSONDecodeError as exc:
        raise StoreError(f"{path} is not valid JSON: {exc}") from exc


def save_json_atomic(path: Path, data: Any) -> None:
    """Write `data` as pretty JSON (indent=2, UTF-8, matching the seed files) atomically.

    The target's file permissions are preserved.
    Edge case: if serialization fails (e.g. a non-JSON value), the temp file is removed
    and the original file is untouched.
    """
    path = Path(path)
    # mkstemp creates 0600 files; keep the target's existing mode (default 0644 for new files).
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def validate_entry(entry: dict) -> None:
    """Check one log entry against the lc-log.json schema. Raises StoreError on violation.

    Checks: exact key set (plus OPTIONAL_ENTRY_KEYS), non-empty string id, felt enum, kind/reason enums, list topics,
    int>=0 wrong, bool solved/hint. Ratings/time may be null (classics have no rating).
    """
    if not isinstance(entry, dict):
        raise StoreError(f"entry is not an object: {entry!r}")
    keys = set(entry)
    if not ENTRY_KEYS <= keys or keys - ENTRY_KEYS - OPTIONAL_ENTRY_KEYS:
        missing, extra = ENTRY_KEYS - keys, keys - ENTRY_KEYS - OPTIONAL_ENTRY_KEYS
        raise StoreError(f"entry {entry.get('id')!r}: missing={sorted(missing)} extra={sorted(extra)}")
    eid = entry["id"]
    if not isinstance(eid, str) or not eid:
        raise StoreError(f"entry id must be a non-empty string: {eid!r}")
    if entry["kind"] not in VALID_KINDS:
        raise StoreError(f"entry {eid}: kind {entry['kind']!r} not in {sorted(VALID_KINDS)}")
    if entry["reason"] not in VALID_REASONS:
        raise StoreError(f"entry {eid}: reason {entry['reason']!r} not in {sorted(VALID_REASONS)}")
    if entry.get("felt", "") not in VALID_FELT:
        raise StoreError(f"entry {eid}: felt {entry['felt']!r} not in {sorted(VALID_FELT)}")
    if not isinstance(entry["topics"], list):
        raise StoreError(f"entry {eid}: topics must be a list")
    # bool is a subclass of int in Python, so exclude it explicitly.
    if isinstance(entry["wrong"], bool) or not isinstance(entry["wrong"], int) or entry["wrong"] < 0:
        raise StoreError(f"entry {eid}: wrong must be an int >= 0")
    for flag in ("solved", "hint"):
        if not isinstance(entry[flag], bool):
            raise StoreError(f"entry {eid}: {flag} must be a bool")


def validate_log(log: Any) -> None:
    """Validate the whole lc-log.json document (top-level shape + every entry + unique ids)."""
    if not isinstance(log, dict) or not isinstance(log.get("entries"), list):
        raise StoreError("lc-log.json must be an object with an 'entries' list")
    if log.get("version") != 1:
        raise StoreError(f"unsupported lc-log.json version {log.get('version')!r} (expected 1)")
    if not isinstance(log.get("settings"), dict):
        raise StoreError("lc-log.json must have a 'settings' object")
    since = log["settings"].get(STATS_SINCE_KEY)
    if since is not None and (isinstance(since, bool) or not isinstance(since, int)):
        raise StoreError(f"settings.{STATS_SINCE_KEY} must be an epoch-ms int or absent")
    seen: set[str] = set()
    for entry in log["entries"]:
        validate_entry(entry)
        if entry["id"] in seen:
            raise StoreError(f"duplicate entry id {entry['id']!r}")
        seen.add(entry["id"])


def load_log(path: Path) -> dict:
    """Load and validate lc-log.json. Raises StoreError on any problem."""
    log = load_json(path)
    validate_log(log)
    return log


def save_log(path: Path, log: dict) -> None:
    """Validate then atomically save lc-log.json. Invalid data is never written."""
    validate_log(log)
    save_json_atomic(path, log)


def ensure_backup(log_path: Path, backup_dir: Path, today: date | None = None) -> Path | None:
    """Copy a data file to `backup_dir/<stem>.<today><suffix>` unless that file already exists
    (works for lc-log.json, lc-coach-log.json and lc-coach-log.md alike).

    Returns the new backup path, or None if today's backup was already present.
    Called once at app start, before any write. Raises StoreError if the log is missing.
    """
    if not log_path.exists():
        raise StoreError(f"cannot back up {log_path}: file not found")
    today = today or date.today()
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{log_path.stem}.{today.isoformat()}{log_path.suffix}"
    if target.exists():
        return None
    shutil.copy2(log_path, target)
    return target


def merge_import(existing: dict, incoming: dict) -> tuple[dict, dict]:
    """Merge an updated copy of lc-log.json into the live one, de-duping by `id`.

    Policy (decision recorded in docs/ARCHITECTURE.md): the user hands over an updated copy
    deliberately, so for an id present in both with different contents, the **incoming**
    entry wins. Ids only in `existing` are kept (an import never deletes). Settings: incoming
    keys override existing ones. Result is sorted by `ts` (oldest first, as the seed file is).

    Returns (merged_log, report) where report = {"added", "updated", "unchanged"} counts.
    Raises StoreError if either document is invalid; inputs are not mutated.
    """
    validate_log(existing)
    validate_log(incoming)
    by_id = {e["id"]: e for e in existing["entries"]}
    report = {"added": 0, "updated": 0, "unchanged": 0}
    for entry in incoming["entries"]:
        old = by_id.get(entry["id"])
        if old is None:
            report["added"] += 1
        elif old != entry:
            report["updated"] += 1
        else:
            report["unchanged"] += 1
        by_id[entry["id"]] = entry
    merged = {
        "version": 1,
        "settings": {**existing["settings"], **incoming["settings"]},
        "entries": sorted(by_id.values(), key=lambda e: e["ts"]),
    }
    return merged, report
