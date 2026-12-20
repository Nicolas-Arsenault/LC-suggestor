"""Problem → (pattern, subpattern) classification by the Claude CLI, cached per problem.

Why (user decision 2026-12-08): pattern ratings used to come only from the topics typed in the
log, so a missing or wrong topic skewed them, and LeetCode tags can't see intervals, ad-hoc
observations, or any subpattern. Every problem the coach deals with is classified once against
taxonomy.py; attempts and batches then use that classification (see Coach.attempt_pairs).

Cache `data/classifications.json` (git-ignored):
    {"_version": taxonomy.TAXONOMY_VERSION, "items": {slug: [{"subpattern": "heap/two_heaps"}, …]}}
A different `_version` (the taxonomy changed) is treated as empty, so everything is re-classified.

The background `Classifier` works like estimate.EstimateRefiner: chunks of ClassifyConfig.chunk
problems per CLI call, saved after every chunk, stops after max_errors failed calls in a row.
Failure modes: the CLI missing/failing only means fewer classified problems; every consumer falls
back to logged topics (attempts) and LeetCode tags (batches).
"""

from __future__ import annotations

import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .store import load_json, save_json_atomic
from .taxonomy import TAXONOMY_VERSION, Pair, valid_pairs

CHUNK = 30
MAX_ERRORS = 3
# (items [{slug, title, difficulty, tags}]) → {slug: [{"subpattern": id}]}
ClassifyFn = Callable[[list[dict]], dict[str, list[dict]]]


def load(path: Path) -> dict[str, list[Pair]]:
    """slug → validated (pattern, subpattern) pairs; {} when missing, unreadable or outdated."""
    if not path.exists():
        return {}
    try:
        data = load_json(path)
    except Exception:
        return {}
    if data.get("_version") != TAXONOMY_VERSION:
        return {}
    return {s: valid_pairs(v) for s, v in (data.get("items") or {}).items() if valid_pairs(v)}


def _raw(path: Path) -> dict:
    try:
        data = load_json(path) if path.exists() else {}
    except Exception:
        data = {}
    if data.get("_version") != TAXONOMY_VERSION:
        data = {"_version": TAXONOMY_VERSION, "items": {}}
    data.setdefault("items", {})
    return data


def agreement(classes: dict[str, list[Pair]], tag_patterns: dict[str, set[str]]) -> dict:
    """Sanity check against LeetCode tags: share of classified problems whose primary pattern is
    among the patterns their tags map to. Only problems whose tags map to ≥ 1 pattern other than
    the catch-all arrays_hashing count (that tag is on half of everything). Tags can't see
    intervals or ad-hoc, so 100% isn't expected; a low rate means the classifier is off."""
    n = hit = 0
    for s, pairs in classes.items():
        pats = (tag_patterns.get(s) or set()) - {"arrays_hashing"}
        if not pats or not pairs:
            continue
        n += 1
        hit += pairs[0][0] in pats
    return {"n": n, "agree": round(hit / n, 2) if n else None}


@dataclass
class ClassifyStatus:
    running: bool = False
    total: int = 0
    done: int = 0
    errors: int = 0
    stopped_reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Classifier:
    path: Path
    chunk: int = CHUNK
    max_errors: int = MAX_ERRORS
    status: ClassifyStatus = field(default_factory=ClassifyStatus)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _thread: threading.Thread | None = None

    def start(self, items: list[dict], fn: ClassifyFn, background: bool = True) -> bool:
        """Classify `items` ({slug, title, difficulty, tags}) not yet in the cache, in order.
        False when a job is running or nothing is left."""
        with self._lock:
            if self.status.running:
                return False
            done = set(_raw(self.path)["items"])
            todo = [i for i in {i["slug"]: i for i in items}.values() if i["slug"] not in done]
            if not todo:
                return False
            self.status = ClassifyStatus(running=True, total=len(todo))
        if background:
            self._thread = threading.Thread(target=self._run, args=(todo, fn), daemon=True)
            self._thread.start()
        else:
            self._run(todo, fn)
        return True

    def _run(self, todo: list[dict], fn: ClassifyFn) -> None:
        streak = 0
        try:
            for i in range(0, len(todo), self.chunk):
                chunk = todo[i:i + self.chunk]
                try:
                    got = fn(chunk)
                    streak = 0
                except Exception as exc:  # CLI missing/slow/bad output: skip this chunk
                    self.status.errors += 1
                    streak += 1
                    if streak >= self.max_errors:
                        self.status.stopped_reason = f"stopped after {streak} failed CLI calls: {exc}"
                        break
                    continue
                with self._lock:
                    data = _raw(self.path)
                    for s, v in got.items():
                        if valid_pairs(v):
                            data["items"][s] = v
                    save_json_atomic(self.path, data)
                self.status.done += len(chunk)
        finally:
            self.status.running = False

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)


def main(argv: list[str]) -> int:
    """`python -m app.classify --check [data_dir]`: agreement of the cached classification with
    LeetCode tags (no CLI calls)."""
    from .problems import TAG_TO_PATTERN
    from .catalog import load as load_catalog
    from .config import DEFAULT_DATA_DIR, DataPaths
    if "--check" not in argv:
        print(main.__doc__)
        return 1
    args = [a for a in argv[1:] if not a.startswith("--")]
    paths = DataPaths(Path(args[0]) if args else DEFAULT_DATA_DIR)
    classes = load(paths.classifications)
    cat = load_catalog(paths.catalog)
    tagp = {s: {TAG_TO_PATTERN[t] for t in q["tags"] if t in TAG_TO_PATTERN} for s, q in cat.items()}
    print({"classified": len(classes), **agreement(classes, tagp)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
