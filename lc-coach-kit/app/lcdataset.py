"""LeetCodeDataset (Hugging Face newfacade/LeetCodeDataset, Apache-2.0): verified problems + tests.

Why (user suggestion 2026-12-08): mock interviews need real, verified hidden tests and the full
statement. This dataset has, per problem: the statement, Python starter code, the entry point
(`Solution().method`), a canonical solution, a header with LeetCode helpers (ListNode/TreeNode,
list_node/tree_node, is_same_list/is_same_tree) and ~100 `assert candidate(...) == ...` tests.
2,869 problems (train 2,641 + test 228), estimated dates up to 2025-03. It has NO company/frequency
data, so it doesn't replace heat.py; mocks prefer problems that are in it (mock.py).

Download (once, ~100 MB of JSONL streamed line by line) → data/lc_dataset.json (git-ignored), slim:
    {"source": url, "fetched": date, "problems": {slug: {id, difficulty, tags, date, description,
     starter, entry, header, reference, asserts: [≤ MAX_ASSERTS single-assert sources]}}}
Asserts are split from `test`'s `check(candidate)` body with ast (one statement each); the first
ones (the examples) are always kept.

Failure: network/parse errors raise DatasetError and leave any existing file untouched.
"""

from __future__ import annotations

import ast
import json
import sys
import urllib.request
import warnings
from datetime import date
from pathlib import Path
from typing import Callable, Iterable

from .store import load_json, save_json_atomic

BASE = "https://huggingface.co/datasets/newfacade/LeetCodeDataset/resolve/main/"
FILES = ("LeetCodeDataset-train.jsonl", "LeetCodeDataset-test.jsonl")
MAX_ASSERTS = 60


class DatasetError(Exception):
    pass


def split_asserts(test_src: str, limit: int = MAX_ASSERTS) -> list[str]:
    """The `assert` statements inside `def check(candidate):`, one source string each."""
    try:
        with warnings.catch_warnings():   # some dataset tests contain invalid escapes ("\k")
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(test_src)
    except SyntaxError:
        return []
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "check"), None)
    if fn is None:
        return []
    return [ast.unparse(s) for s in fn.body if isinstance(s, ast.Assert)][:limit]


def slim(row: dict) -> tuple[str, dict] | None:
    slug = row.get("task_id")
    asserts = split_asserts(row.get("test") or "")
    if not slug or not asserts or not str(row.get("entry_point", "")).startswith("Solution()."):
        return None
    return slug, {
        "id": row.get("question_id"), "difficulty": row.get("difficulty"), "tags": row.get("tags") or [],
        "date": str(row.get("estimated_date") or "")[:10], "description": row.get("problem_description") or "",
        "starter": row.get("starter_code") or "", "entry": row["entry_point"],
        "header": row.get("prompt") or "", "reference": row.get("completion") or "", "asserts": asserts,
    }


def _lines(url: str) -> Iterable[str]:
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
            for raw in resp:
                yield raw.decode("utf-8")
    except OSError as exc:
        raise DatasetError(f"download failed: {exc}") from exc


def build(lines_of: Callable[[str], Iterable[str]] = _lines) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name in FILES:
        for line in lines_of(BASE + name):
            if not line.strip():
                continue
            try:
                item = slim(json.loads(line))
            except json.JSONDecodeError as exc:
                raise DatasetError(f"{name}: bad JSON line") from exc
            if item:
                out[item[0]] = item[1]
    if not out:
        raise DatasetError("no usable problems in the dataset")
    return out


def load(path: Path) -> dict[str, dict]:
    return load_json(path)["problems"] if path.exists() else {}


def ensure(path: Path, force: bool = False, lines_of: Callable[[str], Iterable[str]] = _lines) -> int:
    """Download when missing (or force). Returns the problem count."""
    if path.exists() and not force:
        return len(load(path))
    problems = build(lines_of)
    save_json_atomic(path, {"source": BASE, "fetched": date.today().isoformat(), "problems": problems})
    return len(problems)


def main(argv: list[str]) -> int:
    from .config import DataPaths
    p = DataPaths().lc_dataset
    n = ensure(p, force="--force" in argv)
    print(f"LeetCodeDataset: {n} problems in {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
