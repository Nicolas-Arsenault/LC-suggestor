"""Big-tech "heat": how often and how recently big-tech companies asked each problem.

Purpose (user decision 2026-12-08): serve what big tech actually asks now, combined over all
big-tech companies (no single target company), weighted by recency. It replaces the static
`patterns.PATTERN_FREQUENCY` table when the dataset is present.

Source: the public GitHub repo liquidslr/leetcode-company-wise-problems (freshest of the candidates
checked on 2026-12-08: last update 2026-10-20; 30-day / 3-month / 6-month / older windows). Layout:
`<Company>/<n>. <Window>.csv` with columns Difficulty, Title, Frequency (0–100, relative within the
file), Acceptance Rate, Link, Topics ("Array, Hash Table"). The repo has no license: the data is
downloaded for personal use only and kept in the git-ignored data dir, never redistributed.

Cache (`data/company_freq.json`) keeps the RAW frequencies, so weights in config.HeatConfig can be
retuned without downloading again:
    {"source": url, "fetched": "YYYY-MM-DD", "files": n_files_read, "missing": ["Co/file", …],
     "problems": {slug: {"difficulty": "MEDIUM", "topics": [tag-slug, …],
                         "freq": {company: {window: 0–100}}}}}

Failure modes: a download with fewer than HeatConfig.min_problems problems raises HeatError and
writes nothing. A single missing file (HTTP 404: the company has no list for that window) is
skipped and recorded in "missing". Callers (bootstrap) treat HeatError as a warning: without the
dataset everything falls back to the static frequency table.
"""

from __future__ import annotations

import csv
import io
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from .config import DEFAULT_DATA_DIR, HEAT, DataPaths, HeatConfig
from .patterns import slugify
from .store import load_json, save_json_atomic

Fetch = Callable[[str], bytes]
LINK_SLUG = re.compile(r"leetcode\.com/problems/([a-z0-9-]+)")


class HeatError(Exception):
    pass


class NotFound(Exception):
    """The dataset has no file at this URL (that company has no list for the window)."""


def http_get(url: str, timeout: float = 30.0) -> bytes:
    """GET with a generic User-Agent; no user data is sent. 404 → NotFound."""
    req = urllib.request.Request(url, headers={"User-Agent": "lc-coach-bootstrap"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 (fixed https host)
            return res.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise NotFound(url) from exc
        raise


def file_url(company: str, filename: str, cfg: HeatConfig = HEAT) -> str:
    return f"{cfg.repo_raw}/{urllib.parse.quote(company)}/{urllib.parse.quote(filename)}"


def parse_csv(text: str) -> list[dict]:
    """One dataset CSV → [{slug, difficulty, freq, topics}]. Malformed rows are skipped."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        m = LINK_SLUG.search(row.get("Link") or "")
        try:
            freq = float(row.get("Frequency") or "")
        except ValueError:
            continue
        if not m:
            continue
        topics = [slugify(t) for t in (row.get("Topics") or "").split(",") if t.strip()]
        out.append({"slug": m.group(1), "difficulty": (row.get("Difficulty") or "").upper(),
                    "freq": max(0.0, min(100.0, freq)), "topics": topics})
    return out


def download(fetch: Fetch = http_get, today: date | None = None, cfg: HeatConfig = HEAT,
             log=print) -> dict:
    """Read every company × window file and build the cache dict (see module docstring)."""
    problems: dict[str, dict] = {}
    missing: list[str] = []
    files = 0
    for company in cfg.companies:
        for window, filename in cfg.window_files:
            try:
                rows = parse_csv(fetch(file_url(company, filename, cfg)).decode("utf-8"))
            except NotFound:
                missing.append(f"{company}/{filename}")
                continue
            except Exception as exc:  # network / decode: the whole download is unreliable
                raise HeatError(f"could not download {company}/{filename}: {exc}") from exc
            files += 1
            for r in rows:
                p = problems.setdefault(r["slug"], {"difficulty": r["difficulty"], "topics": r["topics"],
                                                    "freq": {}})
                p["freq"].setdefault(company, {})[window] = r["freq"]
        log(f"  {company} ✓")
    if len(problems) < cfg.min_problems:
        raise HeatError(f"company-frequency download looks wrong ({len(problems)} problems)")
    return {"source": cfg.repo_raw, "fetched": (today or date.today()).isoformat(),
            "files": files, "missing": missing, "problems": problems}


def is_stale(data: dict, today: date, cfg: HeatConfig = HEAT) -> bool:
    try:
        return (today - date.fromisoformat(data["fetched"])).days > cfg.max_age_days
    except (KeyError, TypeError, ValueError):
        return True


def ensure_heat(paths: DataPaths, fetch: Fetch = http_get, today: date | None = None,
                cfg: HeatConfig = HEAT, log=print, force: bool = False) -> str:
    """Download the dataset when missing, older than max_age_days, or `force`. Never raises.

    Returns "fresh" (cache is recent), "downloaded", "kept-stale" (refresh failed, old copy kept)
    or "unavailable" (no copy: the static frequency table is used).
    """
    today = today or date.today()
    current = None
    if paths.company_freq.exists():
        try:
            current = load_json(paths.company_freq)
        except Exception:
            current = None
        if current is not None and not force and not is_stale(current, today, cfg):
            return "fresh"
    log("Downloading big-tech company frequencies (refreshed monthly)…")
    try:
        data = download(fetch, today, cfg, log=lambda *_: None)
    except HeatError as exc:
        state = "kept-stale" if current is not None else "unavailable"
        log(f"Warning: {exc}. " + ("Keeping the older copy." if current is not None
                                   else "Using the built-in topic frequencies."))
        return state
    save_json_atomic(paths.company_freq, data)
    log(f"  {len(data['problems'])} problems from {data['files']} lists")
    return "downloaded"


@dataclass
class Heat:
    """Computed view over the cached dataset. Empty (no problems) when the dataset is absent."""
    heat: dict[str, float]          # slug → heat (≥ 0)
    topics: dict[str, list[str]]    # slug → LeetCode topic-tag slugs (same format as tags_cache)
    difficulty: dict[str, str]      # slug → EASY | MEDIUM | HARD
    ref: float                      # boost reference: the boost_percentile of non-zero heats
    fetched: str | None = None

    @property
    def available(self) -> bool:
        return bool(self.heat)

    def boost(self, slug: str, cfg: HeatConfig = HEAT) -> float:
        """Batch-draw multiplier: 1 for never-asked problems, up to 1 + batch_boost for hot ones."""
        h = self.heat.get(slug, 0.0)
        if h <= 0 or self.ref <= 0:
            return 1.0
        return 1.0 + cfg.batch_boost * min(1.0, h / self.ref)


EMPTY = Heat({}, {}, {}, 0.0)


def compute(data: dict | None, cfg: HeatConfig = HEAT) -> Heat:
    """Raw cache dict → Heat using the weights in `cfg`. None / malformed → EMPTY."""
    if not data or not isinstance(data.get("problems"), dict):
        return EMPTY
    weights = dict(cfg.window_weights)
    companies = set(cfg.companies)
    heat: dict[str, float] = {}
    topics: dict[str, list[str]] = {}
    diff: dict[str, str] = {}
    for slug, p in data["problems"].items():
        h = 0.0
        for company, wins in (p.get("freq") or {}).items():
            if company in companies:
                h += sum(weights.get(w, 0.0) * f / 100.0 for w, f in wins.items())
        heat[slug] = h
        topics[slug] = list(p.get("topics") or [])
        diff[slug] = str(p.get("difficulty") or "")
    nonzero = sorted(h for h in heat.values() if h > 0)
    ref = nonzero[min(len(nonzero) - 1, int(cfg.boost_percentile * len(nonzero)))] if nonzero else 0.0
    return Heat(heat, topics, diff, ref, data.get("fetched"))


def load(path: Path, cfg: HeatConfig = HEAT) -> Heat:
    """Load and compute; a missing or unreadable file → EMPTY (static fallback)."""
    if not path.exists():
        return EMPTY
    try:
        return compute(load_json(path), cfg)
    except Exception:
        return EMPTY


def pattern_frequency(heat: Heat, tag_to_pattern: dict[str, str],
                      cfg: HeatConfig = HEAT) -> dict[str, float] | None:
    """Per-pattern asked frequency in % (same units as patterns.PATTERN_FREQUENCY).

    freq[p] = 100 × Σ heat of MEDIUM/HARD problems whose topics map to p / Σ heat of all of them.
    A problem counts once per distinct pattern, so shares add up to more than 100 (as in the
    static table). None when the dataset is absent → callers use the static table.
    """
    total = 0.0
    acc: dict[str, float] = {}
    for slug, h in heat.heat.items():
        if h <= 0 or heat.difficulty.get(slug) not in cfg.pattern_difficulties:
            continue
        total += h
        for p in {tag_to_pattern[t] for t in heat.topics.get(slug, []) if t in tag_to_pattern}:
            acc[p] = acc.get(p, 0.0) + h
    if total <= 0:
        return None
    return {p: round(100.0 * v / total, 2) for p, v in acc.items()}


def effective_frequency(heat: Heat, tag_to_pattern: dict[str, str]) -> dict[str, float]:
    """The frequency table the app uses: heat-derived where the data can see a pattern, the static
    `PATTERN_FREQUENCY` otherwise.

    Some patterns have no LeetCode tag of their own (intervals, knapsack, LIS, interval DP: merge
    intervals is tagged "Array, Sorting"), so the dataset can't measure them; they keep their
    static value instead of dropping to 0.
    """
    from .patterns import PATTERN_FREQUENCY
    out = dict(PATTERN_FREQUENCY)
    out.update(pattern_frequency(heat, tag_to_pattern) or {})
    return out


def main(argv: list[str]) -> int:
    """`python -m app.heat [data_dir] [--force]`: refresh the dataset now (prints the top patterns)."""
    args = [a for a in argv[1:] if a != "--force"]
    paths = DataPaths(Path(args[0]) if args else DEFAULT_DATA_DIR)
    print(ensure_heat(paths, force="--force" in argv))
    from .batch import TAG_TO_PATTERN  # local import: batch imports heat
    freq = effective_frequency(load(paths.company_freq), TAG_TO_PATTERN)
    for p, f in sorted(freq.items(), key=lambda kv: -kv[1]):
        print(f"{f:6.1f}%  {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
