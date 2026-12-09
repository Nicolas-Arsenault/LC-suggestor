"""Big-tech "heat": how often and how recently big-tech companies asked each problem.

Purpose (user decision 2026-12-08): serve what big tech actually asks now, combined over all
big-tech companies (no single target company), weighted by recency. It replaces the static
`patterns.PATTERN_FREQUENCY` table when the dataset is present.

Sources (config.HeatConfig.sources; user decision 2026-12-08: blend two, to cut single-source risk):
- liquidslr/leetcode-company-wise-problems (last update 2026-10-20). Layout `<Company>/<n>. <Window>.csv`,
  columns Difficulty, Title, Frequency (0–100, relative within the file), Acceptance Rate, Link,
  Topics ("Array, Hash Table").
- snehasishroy/leetcode-companywise-interview-questions (data as of 2026-07-12). Layout
  `<company>/<window>.csv` (lower-case), columns ID, URL, Title, Difficulty, Acceptance %,
  Frequency % ("75.0%"), no topics.
Both have the same 30-day / 3-month / 6-month / older windows. Neither has a license: the data is
downloaded for personal use only and kept in the git-ignored data dir, never redistributed.

Blend, per company + window: the weighted mean of the sources that HAVE that file. A problem missing
from a file that exists counts as 0 there, so one source can't inflate a problem on its own. Source
weight: 1, or HeatConfig.stale_weight when its as-of date (latest commit, GitHub API) is more than
stale_gap_days older than the newest source's. An unknown as-of date counts as fresh.

Cache (`data/company_freq.json`) keeps the BLENDED raw frequencies per company + window, so the
company / window weights in config.HeatConfig can be retuned without downloading again (changing the
source weights needs `--force`):
    {"source": [url, …], "fetched": "YYYY-MM-DD", "files": n_files_read, "missing": ["src:Co/file", …],
     "sources": {name: {"url", "as_of": "YYYY-MM-DD" | None, "weight", "files", "problems"}},
     "problems": {slug: {"difficulty": "MEDIUM", "topics": [tag-slug, …],
                         "freq": {company: {window: 0–100}}}}}

Failure modes: a source whose download fails, or has fewer than HeatConfig.min_problems problems,
is left out with a warning. When every source fails, HeatError is raised and nothing is written. A
single missing file (HTTP 404: the company has no list for that window) is skipped and recorded in
"missing". Callers (bootstrap) treat HeatError as a warning: without the dataset everything falls
back to the static frequency table.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from .config import DEFAULT_DATA_DIR, HEAT, DataPaths, HeatConfig, HeatSource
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


def file_url(src: HeatSource, company: str, filename: str) -> str:
    folder = company.lower() if src.lower_dirs else company
    return f"{src.repo_raw}/{urllib.parse.quote(folder)}/{urllib.parse.quote(filename)}"


def _freq_value(raw: str) -> float:
    """ "42.5" or "42.5%" → 42.5; anything else raises ValueError."""
    return float(raw.strip().rstrip("%"))


def parse_csv(text: str) -> list[dict]:
    """One dataset CSV (either source's layout) → [{slug, difficulty, freq, topics}].

    Link column "Link" or "URL"; frequency "Frequency" or "Frequency %" (0–100, a trailing % is
    allowed); "Topics" is optional ([] without it). Malformed rows are skipped."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        m = LINK_SLUG.search(row.get("Link") or row.get("URL") or "")
        try:
            freq = _freq_value(row.get("Frequency") or row.get("Frequency %") or "")
        except ValueError:
            continue
        if not m:
            continue
        topics = [slugify(t) for t in (row.get("Topics") or "").split(",") if t.strip()]
        out.append({"slug": m.group(1), "difficulty": (row.get("Difficulty") or "").upper(),
                    "freq": max(0.0, min(100.0, freq)), "topics": topics})
    return out


def source_as_of(src: HeatSource, fetch: Fetch) -> str | None:
    """Date (YYYY-MM-DD) of the repo's latest commit, or None when the API call fails."""
    try:
        commits = json.loads(fetch(src.commits_api).decode("utf-8"))
        return str(commits[0]["commit"]["committer"]["date"])[:10]
    except Exception:
        return None


def download_source(src: HeatSource, fetch: Fetch, cfg: HeatConfig = HEAT, log=print) -> dict:
    """Read one source's company × window files.

    Returns {"files": ["Co/window", …] (files read), "missing": ["src:Co/file", …],
             "problems": {slug: {"difficulty", "topics", "freq": {company: {window: 0–100}}}}}.
    Raises HeatError on a network/decode error or a too-small result."""
    problems: dict[str, dict] = {}
    files: list[str] = []
    missing: list[str] = []
    for company in cfg.companies:
        for window, filename in src.window_files:
            try:
                rows = parse_csv(fetch(file_url(src, company, filename)).decode("utf-8"))
            except NotFound:
                missing.append(f"{src.name}:{company}/{filename}")
                continue
            except Exception as exc:  # network / decode: this source's download is unreliable
                raise HeatError(f"could not download {src.name} {company}/{filename}: {exc}") from exc
            files.append(f"{company}/{window}")
            for r in rows:
                p = problems.setdefault(r["slug"], {"difficulty": r["difficulty"], "topics": r["topics"],
                                                    "freq": {}})
                p["topics"] = p["topics"] or r["topics"]
                p["freq"].setdefault(company, {})[window] = r["freq"]
        log(f"  {src.name} {company} ✓")
    if len(problems) < cfg.min_problems:
        raise HeatError(f"{src.name} download looks wrong ({len(problems)} problems)")
    return {"files": files, "missing": missing, "problems": problems}


def source_weights(as_of: dict[str, str | None], cfg: HeatConfig = HEAT) -> dict[str, float]:
    """Source name → blend weight: stale_weight when its as-of date is more than stale_gap_days
    older than the newest known one, else 1 (also when its date is unknown)."""
    known = [date.fromisoformat(d) for d in as_of.values() if d]
    newest = max(known) if known else None
    return {name: (cfg.stale_weight if d and newest and (newest - date.fromisoformat(d)).days > cfg.stale_gap_days
                   else 1.0)
            for name, d in as_of.items()}


def blend(parts: dict[str, dict], weights: dict[str, float]) -> dict[str, dict]:
    """Per-source downloads → one problems dict (module docstring: "Blend").

    For each company + window, only the sources that read that file take part; a problem absent
    from such a file counts 0 there. Zero results are dropped. Difficulty and topics come from the
    first source (in order) that has them."""
    have: dict[tuple[str, str], list[str]] = {}
    for name, part in parts.items():
        for key in part["files"]:
            company, window = key.split("/", 1)
            have.setdefault((company, window), []).append(name)
    out: dict[str, dict] = {}
    for name, part in parts.items():
        for slug, p in part["problems"].items():
            q = out.setdefault(slug, {"difficulty": p["difficulty"], "topics": list(p["topics"]), "freq": {}})
            q["difficulty"] = q["difficulty"] or p["difficulty"]
            q["topics"] = q["topics"] or list(p["topics"])
    for slug, q in out.items():
        for (company, window), names in have.items():
            total_w = sum(weights[n] for n in names)
            v = sum(weights[n] * parts[n]["problems"].get(slug, {}).get("freq", {}).get(company, {}).get(window, 0.0)
                    for n in names) / total_w
            if v > 0:
                q["freq"].setdefault(company, {})[window] = round(v, 3)
    return out


def download(fetch: Fetch = http_get, today: date | None = None, cfg: HeatConfig = HEAT,
             log=print) -> dict:
    """Download every source, blend them, and build the cache dict (see module docstring).

    A failing source is left out with a warning; HeatError only when every source failed."""
    parts: dict[str, dict] = {}
    errors: list[str] = []
    for src in cfg.sources:
        try:
            parts[src.name] = download_source(src, fetch, cfg, log)
        except HeatError as exc:
            errors.append(str(exc))
            log(f"  Warning: {exc}; using the other sources.")
    if not parts:
        raise HeatError("; ".join(errors) or "no company-frequency source configured")
    used = [s for s in cfg.sources if s.name in parts]
    as_of = {s.name: source_as_of(s, fetch) for s in used}
    weights = source_weights(as_of, cfg)
    return {"source": [s.repo_raw for s in used], "fetched": (today or date.today()).isoformat(),
            "files": sum(len(p["files"]) for p in parts.values()),
            "missing": [m for p in parts.values() for m in p["missing"]],
            "sources": {s.name: {"url": s.repo_raw, "as_of": as_of[s.name], "weight": weights[s.name],
                                 "files": len(parts[s.name]["files"]),
                                 "problems": len(parts[s.name]["problems"])} for s in used},
            "problems": blend(parts, weights)}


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
    if paths.company_freq.exists():
        for name, info in (load_json(paths.company_freq).get("sources") or {}).items():
            print(f"source {name}: as of {info.get('as_of')}, weight {info.get('weight')}, "
                  f"{info.get('files')} lists, {info.get('problems')} problems")
    from .batch import TAG_TO_PATTERN  # local import: batch imports heat
    freq = effective_frequency(load(paths.company_freq), TAG_TO_PATTERN)
    for p, f in sorted(freq.items(), key=lambda kv: -kv[1]):
        print(f"{f:6.1f}%  {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
