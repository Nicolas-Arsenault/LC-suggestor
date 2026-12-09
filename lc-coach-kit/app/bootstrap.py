"""First-run setup so a fresh clone runs with one command (`./run.sh`).

Creates only MISSING files in the data dir — it never overwrites anything:
- lc-log.json          ← copy of data/lc-log.example.json (empty tracker)
- lc-coach-log.json    ← {"meta": {"band": [startLow, startLow + 150]}} (seeds band; focus comes from ratings)
- zerotrac_ratings.json ← downloaded once from the public zerotrac/leetcode_problem_rating dataset
                          and converted to [{rating, title, slug}]

`main` then refreshes, when missing or older than HeatConfig.max_age_days:
- data/company_freq.json (big-tech company frequencies, app/heat.py)
- data/lc_catalog.json (LeetCode problem list, app/catalog.py), used to estimate ratings of unrated
  hot problems (app/estimate.py, computed when the server starts)
Both only warn on failure: the app then uses the built-in topic frequencies / zerotrac only.

Usage: python -m app.bootstrap [data_dir]   (run.sh calls it before starting the server)
Failure modes: a failed/invalid ratings download raises BootstrapError with a clear message and
writes nothing; the other files are still created. Exit code 1 in that case.
"""

from __future__ import annotations

import json
import shutil
import sys
import urllib.request
from pathlib import Path
from typing import Callable

from . import catalog, heat, lld
from .config import DEFAULT_DATA_DIR, DataPaths
from .store import load_json, save_json_atomic

RATINGS_URL = "https://raw.githubusercontent.com/zerotrac/leetcode_problem_rating/main/data.json"
BAND_WIDTH = 150          # default band = [startLow, startLow + 150], like 1600–1750
MIN_PROBLEMS = 500        # sanity check on the download

Fetch = Callable[[str], bytes]


class BootstrapError(Exception):
    pass


def http_get(url: str, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "lc-coach-bootstrap"})
    with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 (fixed https URL)
        return res.read()


def convert_zerotrac(raw: list[dict]) -> list[dict]:
    """zerotrac rows {Rating, Title, TitleSlug, …} → [{rating, title, slug}] (rating rounded)."""
    out = []
    for row in raw:
        try:
            out.append({"rating": round(float(row["Rating"])), "title": str(row["Title"]),
                        "slug": str(row["TitleSlug"])})
        except (KeyError, TypeError, ValueError):
            continue  # skip malformed rows rather than failing the whole dataset
    return out


def ensure_data(paths: DataPaths, fetch: Fetch = http_get, log=print) -> list[str]:
    """Create missing data files; returns the names created. See module docstring."""
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    created = []
    example = Path(__file__).resolve().parent.parent / "data" / "lc-log.example.json"
    if not paths.log.exists():
        shutil.copyfile(example, paths.log)
        created.append(paths.log.name)
    if not paths.coach_log.exists():
        low = int(load_json(paths.log).get("settings", {}).get("startLow", 1600))
        save_json_atomic(paths.coach_log, {"meta": {"band": [low, low + BAND_WIDTH]}})
        created.append(paths.coach_log.name)
    if not paths.ratings.exists():
        log("Downloading LeetCode problem ratings (zerotrac, one time)…")
        try:
            rows = convert_zerotrac(json.loads(fetch(RATINGS_URL)))
        except Exception as exc:
            raise BootstrapError(f"could not download ratings from {RATINGS_URL}: {exc}") from exc
        if len(rows) < MIN_PROBLEMS:
            raise BootstrapError(f"ratings download looks wrong ({len(rows)} problems)")
        save_json_atomic(paths.ratings, rows)
        created.append(paths.ratings.name)
    return created


def main(argv: list[str]) -> int:
    paths = DataPaths(Path(argv[1]) if len(argv) > 1 else DEFAULT_DATA_DIR)
    try:
        created = ensure_data(paths)
    except BootstrapError as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        return 1
    if created:
        print("Created: " + ", ".join(created))
    heat.ensure_heat(paths)        # optional data: both warn and continue on failure
    catalog.ensure_catalog(paths)
    lld.ensure(paths.lld_bank)     # OOD problem bank (GPL-3.0 source, local only); optional too
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
