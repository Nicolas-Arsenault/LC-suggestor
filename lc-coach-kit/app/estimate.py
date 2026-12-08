"""Estimated ratings for the hot interview problems zerotrac doesn't rate.

Why (user decision 2026-12-08): zerotrac rates contest problems only, so 157 of the 200 hottest
MEDIUM/HARD big-tech problems (LRU Cache, Number of Islands, Trapping Rain Water, …) had no rating
and could never be served. The user chose "data + Claude CLI":
1. Data estimate (offline, reproducible): per difficulty, rating = a + b·logit(acceptance rate),
   least squares over the zerotrac-rated problems in the LeetCode catalog (catalog.py).
2. CLI refinement (background, cached): the Claude CLI rates the problems in chunks, given
   calibration anchors (well-known rated problems) and the data estimate. Its answer is clamped
   to data ± EstimateConfig.cli_max_shift.

File `data/estimated_ratings.json` (git-ignored):
    {"fit": {difficulty: {"a", "b", "mae", "n"}},
     "items": {slug: {"title", "difficulty", "rating", "data", "source": "data" | "cli"}}}
A refresh recomputes every data estimate and keeps CLI ratings already obtained.

Estimated problems are flagged `estimated` in the ratings index: the UI shows "~1720", logged
entries keep rating null (the log only stores real ratings), and pattern ratings count those
attempts × EstimateConfig.skill_weight.
"""

from __future__ import annotations

import math
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .config import ESTIMATE, EstimateConfig
from .heat import Heat
from .patterns import RatingsIndex
from .store import load_json, save_json_atomic

Fit = dict[str, dict]
# (items [{slug, title, difficulty, ac_rate, data}], anchors [{title, difficulty, rating}]) → {slug: rating}
Estimator = Callable[[list[dict], list[dict]], dict[str, float]]


def logit(ac_rate: float) -> float:
    p = min(max(ac_rate / 100.0, 0.01), 0.99)
    return math.log(p / (1 - p))


def fit(catalog: dict[str, dict], rated: dict[str, float]) -> Fit:
    """Least squares rating ~ a + b·logit(ac) per difficulty over rated catalog problems.
    A difficulty with fewer than 20 rated problems gets no fit (no estimate)."""
    out: Fit = {}
    for diff in {q["difficulty"] for q in catalog.values()}:
        pts = [(logit(q["ac_rate"]), rated[s]) for s, q in catalog.items()
               if q["difficulty"] == diff and s in rated]
        if len(pts) < 20:
            continue
        mx = sum(x for x, _ in pts) / len(pts)
        my = sum(y for _, y in pts) / len(pts)
        sxx = sum((x - mx) ** 2 for x, _ in pts)
        b = sum((x - mx) * (y - my) for x, y in pts) / sxx if sxx else 0.0
        a = my - b * mx
        mae = sum(abs(y - (a + b * x)) for x, y in pts) / len(pts)
        out[diff] = {"a": round(a, 2), "b": round(b, 2), "mae": round(mae), "n": len(pts)}
    return out


def data_estimate(q: dict, fits: Fit, cfg: EstimateConfig = ESTIMATE) -> int | None:
    f = fits.get(q["difficulty"])
    if not f:
        return None
    r = f["a"] + f["b"] * logit(q["ac_rate"])
    return round(min(max(r, cfg.rating_min), cfg.rating_max))


def targets(catalog: dict[str, dict], rated: dict[str, float], heat: Heat,
            cfg: EstimateConfig = ESTIMATE) -> list[str]:
    """Unrated problems of the estimated difficulties that big tech asked, hottest first."""
    out = [s for s, q in catalog.items()
           if s not in rated and q["difficulty"] in cfg.difficulties and heat.heat.get(s, 0) > 0]
    return sorted(out, key=lambda s: (-heat.heat[s], s))


def refresh(catalog: dict[str, dict], rated: dict[str, float], heat: Heat, existing: dict | None,
            cfg: EstimateConfig = ESTIMATE) -> dict:
    """New estimates file: fresh data estimates for every target, CLI ratings kept (re-clamped)."""
    fits = fit(catalog, rated)
    old = (existing or {}).get("items") or {}
    items: dict[str, dict] = {}
    for s in targets(catalog, rated, heat, cfg):
        q = catalog[s]
        d = data_estimate(q, fits, cfg)
        if d is None:
            continue
        item = {"title": q["title"], "difficulty": q["difficulty"], "rating": d, "data": d, "source": "data"}
        prev = old.get(s)
        if prev and prev.get("source") == "cli":
            item.update(rating=clamp_cli(prev["rating"], d, cfg), source="cli")
        items[s] = item
    return {"fit": fits, "items": items}


def clamp_cli(value: float, data: int, cfg: EstimateConfig = ESTIMATE) -> int:
    lo = max(cfg.rating_min, data - cfg.cli_max_shift)
    hi = min(cfg.rating_max, data + cfg.cli_max_shift)
    return round(min(max(float(value), lo), hi))


def pick_anchors(rated: dict[str, float], titles: dict[str, str], heat: Heat,
                 cfg: EstimateConfig = ESTIMATE) -> list[dict]:
    """Calibration anchors for the CLI: well-known (hottest) rated problems spread over the rating
    range: the hottest rated problem in each of cfg.anchors equal-width rating bins 1200–2600."""
    lo, hi, n = 1200, 2600, cfg.anchors
    bins: dict[int, tuple[float, str]] = {}
    for s, r in rated.items():
        if not lo <= r < hi or s not in titles:
            continue
        b = int((r - lo) * n / (hi - lo))
        h = heat.heat.get(s, 0.0)
        if b not in bins or h > bins[b][0]:
            bins[b] = (h, s)
    return [{"title": titles[s], "rating": round(rated[s])} for _, (_, s) in sorted(bins.items())]


def merged_index(base: RatingsIndex, estimates: dict | None) -> RatingsIndex:
    """zerotrac index + estimated items flagged {"estimated": True}. zerotrac always wins."""
    idx = RatingsIndex(dict(base.by_slug), dict(base.by_title))
    for s, it in ((estimates or {}).get("items") or {}).items():
        if s in idx.by_slug:
            continue
        item = {"rating": it["rating"], "title": it["title"], "slug": s, "estimated": True}
        idx.by_slug[s] = item
        idx.by_title.setdefault(it["title"].strip().lower(), item)
    return idx


def load(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return load_json(path)
    except Exception:
        return {}


def counts(estimates: dict) -> dict:
    items = (estimates or {}).get("items") or {}
    return {"estimated": len(items), "refined": sum(1 for i in items.values() if i.get("source") == "cli")}


@dataclass
class RefineStatus:
    running: bool = False
    total: int = 0
    done: int = 0
    errors: int = 0
    stopped_reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class EstimateRefiner:
    """One background CLI refinement job at a time. Saves after every chunk, so a stop or crash
    keeps what was refined. Items still on source "data" are the to-do list."""

    path: Path
    cfg: EstimateConfig = ESTIMATE
    status: RefineStatus = field(default_factory=RefineStatus)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _thread: threading.Thread | None = None

    def start(self, estimator: Estimator, anchors: list[dict], background: bool = True) -> bool:
        with self._lock:
            if self.status.running:
                return False
            todo = [s for s, it in (load(self.path).get("items") or {}).items() if it.get("source") != "cli"]
            if not todo:
                return False
            self.status = RefineStatus(running=True, total=len(todo))
        if background:
            self._thread = threading.Thread(target=self._run, args=(todo, estimator, anchors), daemon=True)
            self._thread.start()
        else:
            self._run(todo, estimator, anchors)
        return True

    def _run(self, todo: list[str], estimator: Estimator, anchors: list[dict]) -> None:
        streak = 0
        try:
            for i in range(0, len(todo), self.cfg.cli_chunk):
                chunk = todo[i:i + self.cfg.cli_chunk]
                data = load(self.path)
                items = data.get("items") or {}
                batch = [{"slug": s, **items[s]} for s in chunk if s in items]
                try:
                    got = estimator(batch, anchors)
                    streak = 0
                except Exception as exc:  # CLI missing/slow/bad output: skip this chunk
                    self.status.errors += 1
                    streak += 1
                    if streak >= self.cfg.cli_max_errors:
                        self.status.stopped_reason = f"stopped after {streak} failed CLI calls: {exc}"
                        break
                    continue
                with self._lock:
                    data = load(self.path)  # re-read: a refresh may have replaced the file
                    items = data.get("items") or {}
                    for s, v in got.items():
                        if s in items and isinstance(v, (int, float)):
                            items[s].update(rating=clamp_cli(v, items[s]["data"], self.cfg), source="cli")
                    save_json_atomic(self.path, data)
                self.status.done += len(chunk)
        finally:
            self.status.running = False

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)
