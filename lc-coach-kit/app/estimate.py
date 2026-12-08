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

Final rating = calibrated blend of the two (see `blend`, EstimateConfig: 0.8·CLI + 0.2·data + a
per-difficulty bias, MAE ±130 measured on problems the CLI can't have memorized).

Estimated problems are flagged `estimated` in the ratings index: the UI shows "~1720", logged
entries keep rating null (the log only stores real ratings), and pattern ratings count those
attempts × skill_weight(calibration) (0.70 at ±130).
"""

from __future__ import annotations

import math
import threading
from dataclasses import asdict, dataclass, field
from datetime import date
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


def default_calibration(cfg: EstimateConfig = ESTIMATE) -> dict:
    return {"weight_cli": cfg.calib_weight_cli, "bias": dict(cfg.calib_bias), "mae": cfg.calib_mae,
            "median": True, "note": cfg.calib_note}


def load_calibration(path: Path | None, cfg: EstimateConfig = ESTIMATE) -> dict:
    """The benchmark's calibration file when present and valid, else the measured defaults."""
    data = load(path) if path else {}
    if isinstance(data.get("weight_cli"), (int, float)) and isinstance(data.get("bias"), dict) \
            and isinstance(data.get("mae"), (int, float)):
        return data
    return default_calibration(cfg)


def skill_weight(calibration: dict | None) -> float:
    """Weight of an attempt on an estimated problem: 1/(1 + (mae/200)²) in [0.5, 1]."""
    mae = (calibration or {}).get("mae")
    mae = float(ESTIMATE.calib_mae if mae is None else mae)
    return min(1.0, max(0.5, 1.0 / (1.0 + (mae / 200.0) ** 2)))


def refresh(catalog: dict[str, dict], rated: dict[str, float], heat: Heat, existing: dict | None,
            cfg: EstimateConfig = ESTIMATE, calibration: dict | None = None) -> dict:
    """New estimates file: fresh data estimates for every target; CLI answers kept and blended."""
    calibration = calibration or default_calibration(cfg)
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
            cli = clamp_cli(prev.get("cli", prev["rating"]), d, cfg)
            item.update(cli=cli, rating=blend(d, cli, q["difficulty"], calibration, cfg), source="cli")
        items[s] = item
    return {"fit": fits, "calibration": calibration, "items": items}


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
                            it = items[s]
                            cli = clamp_cli(v, it["data"], self.cfg)
                            it.update(cli=cli, source="cli", rating=blend(
                                it["data"], cli, it["difficulty"], data.get("calibration") or
                                default_calibration(self.cfg), self.cfg))
                    save_json_atomic(self.path, data)
                self.status.done += len(chunk)
        finally:
            self.status.running = False

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)


# ---------------------------------------------------------------- benchmark (measured accuracy)
#
# Why: no public dataset rates non-contest problems (searched 2026-12-08), so estimate accuracy can
# only be MEASURED: hide some zerotrac-rated problems, estimate them exactly like production, compare.
# Two held-out sets, because the CLI may have memorized published zerotrac ratings of old problems:
# - "old": the oldest rated problems (closest in era to the classics we actually estimate)
# - "new": the newest rated problems (least likely to be memorized)
# If the CLI is as accurate on "new" as on "old", memorization isn't what makes it accurate.

def _spread(items: list, n: int) -> list:
    """n items evenly spaced through `items` (deterministic)."""
    if len(items) <= n:
        return list(items)
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def benchmark_sets(catalog: dict[str, dict], rated: dict[str, float], n_old: int = 60, n_new: int = 60,
                   cfg: EstimateConfig = ESTIMATE) -> dict[str, list[str]]:
    cands = [(int(q["id"]), s) for s, q in catalog.items()
             if s in rated and q["difficulty"] in cfg.difficulties and str(q.get("id", "")).isdigit()]
    cands.sort()
    half = len(cands) // 2
    old = [s for _, s in _spread(cands[:half], n_old)]
    new = [s for _, s in cands[::-1][:n_new]]
    return {"old": old, "new": new}


def metrics(pairs: list[tuple[float, float]]) -> dict:
    """pairs = [(truth, estimate)] → n, mean absolute error, bias (truth − estimate), share within ±100."""
    if not pairs:
        return {"n": 0, "mae": None, "bias": None, "within100": None}
    err = [t - e for t, e in pairs]
    return {"n": len(pairs), "mae": round(sum(abs(x) for x in err) / len(err)),
            "bias": round(sum(err) / len(err)), "within100": round(sum(abs(x) <= 100 for x in err) / len(err), 2)}


def run_benchmark(catalog: dict[str, dict], rated: dict[str, float], titles: dict[str, str], heat: Heat,
                  estimator: Estimator | None, sets: dict[str, list[str]], repeats: int = 1,
                  cfg: EstimateConfig = ESTIMATE, log=print) -> list[dict]:
    """Estimate every held-out problem like production does (fit and anchors exclude ALL held-out
    problems). `repeats` > 1 asks the CLI several times and keeps every answer, so the caller can
    compare a single answer with the median. Returns rows {set, slug, difficulty, truth, data, cli: [..]}."""
    held = {s for v in sets.values() for s in v}
    train = {s: r for s, r in rated.items() if s not in held}
    fits = fit(catalog, train)
    anchors = pick_anchors(train, titles, heat, cfg)
    rows = []
    for name, slugs in sets.items():
        for s in slugs:
            q = catalog[s]
            rows.append({"set": name, "slug": s, "title": q["title"], "difficulty": q["difficulty"],
                         "truth": round(rated[s]), "data": data_estimate(q, fits, cfg), "cli": []})
    if estimator:
        for rep in range(repeats):
            for i in range(0, len(rows), cfg.cli_chunk):
                chunk = rows[i:i + cfg.cli_chunk]
                got = estimator([{"slug": r["slug"], "title": r["title"], "difficulty": r["difficulty"],
                                  "data": r["data"]} for r in chunk], anchors)
                for r in chunk:
                    if r["slug"] in got:
                        r["cli"].append(clamp_cli(got[r["slug"]], r["data"], cfg))
                log(f"  repeat {rep + 1}: {min(i + cfg.cli_chunk, len(rows))}/{len(rows)}")
    return rows


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    return (s[len(s) // 2] + s[(len(s) - 1) // 2]) / 2


def calibrate(rows: list[dict], use_median: bool = True) -> dict:
    """Blend final = w·cli + (1 − w)·data + bias[difficulty], fit on the benchmark rows.
    w is chosen on a 0.0–1.0 grid (step 0.1) to minimize MAE; bias = mean residual per difficulty of
    that blend. Rows without a CLI answer only contribute to the data-only metrics."""
    rows = [r for r in rows if r["data"] is not None and r["cli"]]
    if not rows:
        return {"weight_cli": 0.0, "bias": {}, "n": 0}
    pick = (lambda r: _median(r["cli"])) if use_median else (lambda r: r["cli"][0])
    best = None
    for k in range(11):
        w = k / 10
        mae = sum(abs(r["truth"] - (w * pick(r) + (1 - w) * r["data"])) for r in rows) / len(rows)
        if best is None or mae < best[1] - 1e-9:
            best = (w, mae)
    w = best[0]
    bias: dict[str, float] = {}
    for d in {r["difficulty"] for r in rows}:
        res = [r["truth"] - (w * pick(r) + (1 - w) * r["data"]) for r in rows if r["difficulty"] == d]
        bias[d] = round(sum(res) / len(res))
    return {"weight_cli": w, "bias": bias, "n": len(rows), "median": use_median}


def blend(data: int, cli: float | None, difficulty: str, calibration: dict | None,
          cfg: EstimateConfig = ESTIMATE) -> int:
    """Final estimate from the data estimate, the CLI answer (None → data only) and the calibration."""
    if cli is None or not calibration:
        return data
    w = calibration.get("weight_cli", 1.0)
    r = w * cli + (1 - w) * data + calibration.get("bias", {}).get(difficulty, 0)
    return round(min(max(r, cfg.rating_min), cfg.rating_max))


def report(rows: list[dict], calibration: dict) -> dict:
    """Metrics per set and method: data, cli (first answer), cli median, calibrated blend."""
    out: dict[str, dict] = {}
    for name in sorted({r["set"] for r in rows}) + ["all"]:
        rs = [r for r in rows if (name == "all" or r["set"] == name) and r["data"] is not None]
        withcli = [r for r in rs if r["cli"]]
        out[name] = {
            "data": metrics([(r["truth"], r["data"]) for r in rs]),
            "cli": metrics([(r["truth"], r["cli"][0]) for r in withcli]),
            "cli_median": metrics([(r["truth"], _median(r["cli"])) for r in withcli]),
            "blend": metrics([(r["truth"], blend(r["data"], _median(r["cli"]) if calibration.get("median")
                                                 else r["cli"][0], r["difficulty"], calibration))
                              for r in withcli]),
        }
    return out


def main(argv: list[str]) -> int:
    """`python -m app.estimate --benchmark [data_dir]`: measure estimate accuracy with the real CLI
    (~15 calls), print the report, and write data/estimate_calibration.json, calibrated on the
    "new" set only (the CLI recalls published ratings of old problems, see the benchmark notes).
    The running app uses it after its next restart. Writes nothing without --benchmark."""
    import json as _json
    import sys as _sys
    from . import catalog as _catalog, heat as _heat, llm as _llm
    from .config import DEFAULT_DATA_DIR, DataPaths
    if "--benchmark" not in argv:
        print(main.__doc__)
        return 1
    args = [a for a in argv[1:] if not a.startswith("--")]
    paths = DataPaths(Path(args[0]) if args else DEFAULT_DATA_DIR)
    cat = _catalog.load(paths.catalog)
    zr = load_json(paths.ratings)
    rated = {r["slug"]: r["rating"] for r in zr}
    titles = {r["slug"]: r["title"] for r in zr}
    cli = _llm.ClaudeCLI()
    if not cat or not cli.available():
        print("needs data/lc_catalog.json and the Claude CLI", file=_sys.stderr)
        return 1
    rows = run_benchmark(cat, rated, titles, _heat.load(paths.company_freq),
                         lambda it, an: _llm.estimate_ratings(cli, it, an), benchmark_sets(cat, rated), repeats=3)
    new = [r for r in rows if r["set"] == "new"]
    cal = calibrate(new)
    rep = report(rows, cal)
    cal.update(mae=rep["new"]["blend"]["mae"], note=f"measured {date.today().isoformat()} on the "
               f"{len(new)} newest rated problems", report=rep)
    save_json_atomic(paths.estimate_calibration, cal)
    print(_json.dumps(rep, indent=1))
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv))
