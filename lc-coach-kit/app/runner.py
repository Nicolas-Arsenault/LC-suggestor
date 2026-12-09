"""Run a LeetCode-style Python solution against tests, in a separate process (mock interviews).

Used only AFTER a mock is submitted (user decision 2026-12-08: the mock itself never runs code,
like a real Google/Meta round; the hidden tests are a fact for the report). What runs locally:
your own submitted code, and the reference solution the Claude CLI wrote for the mock (to turn
test inputs into expected outputs). Nothing else.

Isolation: `python3 -I` (no site/user paths, no env vars) in a fresh temp dir, one process per
test, `timeout` seconds each, nothing imported from this app. This is protection against hangs and
accidents, NOT a security sandbox: only run code you or the CLI wrote.

Format (LeetCode Python): `class Solution` with one method, called as
    Solution().<method>(*args)
`args` are JSON values. ListNode / TreeNode parameters (detected from the method's annotations)
are built from LeetCode's list forms, and returned ones are converted back. Class-design problems
("MinStack" style, no `class Solution`) aren't run: run_tests returns ran=False with the reason.

Dataset tests (run_asserts, used by mocks): LeetCodeDataset's own `assert candidate(...) == ...`
statements, run one by one after the dataset's header (imports + ListNode/TreeNode helpers) and
your code, with a per-assert alarm. Each assert is reported pass / wrong answer / error / timeout.

Comparison: exact JSON equality, unless `any_order` (the outer list may be in any order; inner
lists too when they're lists of lists) or a float within `tol`.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

HARNESS = r'''
import json, sys, typing, collections, heapq, bisect, math, itertools, functools, string, random
from typing import *
from collections import *
from heapq import *
from bisect import *
from functools import *
from itertools import *
from math import *
sys.setrecursionlimit(100000)

class ListNode:
    def __init__(self, val=0, next=None):
        self.val = val; self.next = next

class TreeNode:
    def __init__(self, val=0, left=None, right=None):
        self.val = val; self.left = left; self.right = right

def to_list_node(xs):
    head = cur = ListNode()
    for x in xs or []:
        cur.next = ListNode(x); cur = cur.next
    return head.next

def from_list_node(n):
    out = []
    while n is not None and len(out) < 100000:
        out.append(n.val); n = n.next
    return out

def to_tree(xs):
    if not xs or xs[0] is None:
        return None
    it = iter(xs); root = TreeNode(next(it)); q = deque([root])
    for a in it:
        node = q.popleft()
        if a is not None:
            node.left = TreeNode(a); q.append(node.left)
        b = next(it, None)
        if b is not None:
            node.right = TreeNode(b); q.append(node.right)
    return root

def from_tree(root):
    out, q = [], deque([root])
    while q:
        n = q.popleft()
        if n is None:
            out.append(None); continue
        out.append(n.val); q.append(n.left); q.append(n.right)
    while out and out[-1] is None:
        out.pop()
    return out

exec(open("solution.py").read(), globals())
payload = json.load(sys.stdin)
method = getattr(Solution(), payload["method"])
hints = typing.get_type_hints(method) if hasattr(method, "__annotations__") else {}
def kind(t):
    s = str(t)
    return "list" if "ListNode" in s else ("tree" if "TreeNode" in s else None)
params = [p for p in method.__code__.co_varnames[1:method.__code__.co_argcount]]
args = []
for name, a in zip(params, payload["args"]):
    k = kind(hints.get(name))
    args.append(to_list_node(a) if k == "list" else to_tree(a) if k == "tree" else a)
res = method(*args)
k = kind(hints.get("return"))
if k == "list" or isinstance(res, ListNode):
    res = from_list_node(res)
elif k == "tree" or isinstance(res, TreeNode):
    res = from_tree(res)
print("__RESULT__" + json.dumps(res))
'''


@dataclass
class TestResult:
    args: list
    expected: object = None
    got: object = None
    passed: bool = False
    error: str = ""          # exception tail / "timeout"


@dataclass
class RunReport:
    ran: bool
    reason: str = ""                       # why not run (design problem, no tests, …)
    passed: int = 0
    total: int = 0
    results: list[TestResult] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def method_name(code: str) -> str | None:
    """The first public method of `class Solution`, or None (not a Solution-style problem)."""
    m = re.search(r"class\s+Solution\b.*?:\s*(.*)", code, re.S)
    if not m:
        return None
    d = re.search(r"def\s+([A-Za-z]\w*)\s*\(\s*self", m.group(1))
    return d.group(1) if d and not d.group(1).startswith("_") else None


def run_one(code: str, method: str, args: list, timeout: float = 10.0) -> tuple[object, str]:
    """(result, error) for one call; error is "" on success, "timeout", or the exception tail."""
    with tempfile.TemporaryDirectory(prefix="lc-mock-") as tmp:
        Path(tmp, "solution.py").write_text(code)
        Path(tmp, "harness.py").write_text(HARNESS)
        try:
            proc = subprocess.run([sys.executable, "-I", "harness.py"], cwd=tmp, timeout=timeout,
                                  input=json.dumps({"method": method, "args": args}),
                                  capture_output=True, text=True, env={})
        except subprocess.TimeoutExpired:
            return None, "timeout"
        out = proc.stdout.rsplit("__RESULT__", 1)
        if proc.returncode != 0 or len(out) != 2:
            tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
            return None, tail[:300]
        try:
            return json.loads(out[1]), ""
        except json.JSONDecodeError:
            return None, "result is not JSON-serializable"


def _norm(x, any_order: bool):
    if any_order and isinstance(x, list):
        inner = [sorted(i, key=json.dumps) if isinstance(i, list) else i for i in x]
        return sorted(inner, key=json.dumps)
    return x


def same(expected, got, any_order: bool = False, tol: float = 1e-5) -> bool:
    if isinstance(expected, float) or isinstance(got, float):
        try:
            return abs(float(expected) - float(got)) <= tol
        except (TypeError, ValueError):
            return False
    return _norm(expected, any_order) == _norm(got, any_order)


def expected_outputs(reference: str, tests: list[list], timeout: float = 10.0) -> list[tuple[list, object]]:
    """Run the reference on each input; keep (args, output) for those it handles."""
    method = method_name(reference)
    if not method:
        return []
    out = []
    for args in tests:
        res, err = run_one(reference, method, args, timeout)
        if not err:
            out.append((args, res))
    return out


def run_tests(code: str, cases: list[tuple[list, object]], any_order: bool = False,
              timeout: float = 10.0) -> RunReport:
    """Run the submitted code on (args, expected) cases."""
    if not cases:
        return RunReport(False, "no hidden tests for this problem")
    method = method_name(code)
    if not method:
        return RunReport(False, "no `class Solution` method found (design problems aren't run)")
    rep = RunReport(True, total=len(cases))
    for args, exp in cases:
        got, err = run_one(code, method, args, timeout)
        ok = not err and same(exp, got, any_order)
        rep.results.append(TestResult(args, exp, got, ok, err))
        rep.passed += ok
    return rep


ASSERT_HARNESS = r'''
import json, os, signal, sys
sys.setrecursionlimit(100000)
payload = json.load(sys.stdin)
# Results go to a file the solution doesn't know about, never stdout (which the solution can print to).
_out = open(os.path.join(os.getcwd(), payload["results"]), "a")
ns = {}
exec(payload["header"], ns)
exec(open("solution.py").read(), ns)
ns["candidate"] = eval(payload["entry"], ns)
class _Timeout(BaseException):      # BaseException: a solution's `except Exception` can't swallow it
    pass
def _alarm(signum, frame):
    raise _Timeout()
signal.signal(signal.SIGALRM, _alarm)
for i, stmt in enumerate(payload["asserts"]):
    signal.setitimer(signal.ITIMER_REAL, payload["timeout"])
    try:
        exec(stmt, ns)
        status, err = "pass", ""
    except AssertionError:
        status, err = "fail", "wrong answer"
    except _Timeout:
        status, err = "fail", "timeout"
    except BaseException as exc:
        status, err = "fail", f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    _out.write(json.dumps({"i": i, "status": status, "error": err}) + "\n")
    _out.flush()
'''


def run_asserts(code: str, header: str, entry: str, asserts: list[str], timeout: float = 10.0,
                total_timeout: float = 120.0) -> RunReport:
    """Run dataset asserts against `code` in one isolated process (see module doc).
    A crash before the first assert (syntax error, missing class) fails every case with its message."""
    if not asserts:
        return RunReport(False, "no hidden tests for this problem")
    rep = RunReport(True, total=len(asserts))
    seen: dict[int, dict] = {}
    err_all = ""
    with tempfile.TemporaryDirectory(prefix="lc-mock-") as tmp:
        Path(tmp, "solution.py").write_text(code)
        Path(tmp, "harness.py").write_text(ASSERT_HARNESS)
        results = f"results-{secrets.token_hex(8)}.jsonl"     # unguessable: the solution can't forge it
        try:
            proc = subprocess.run([sys.executable, "-I", "harness.py"], cwd=tmp, timeout=total_timeout,
                                  input=json.dumps({"header": header, "entry": entry, "asserts": asserts,
                                                    "timeout": timeout, "results": results}),
                                  capture_output=True, text=True, env={})
            stderr = proc.stderr
        except subprocess.TimeoutExpired:
            stderr, err_all = "", "timeout"
        res = Path(tmp, results)
        for line in (res.read_text().splitlines() if res.exists() else []):
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            seen[c["i"]] = c
        if not seen and not err_all:
            err_all = (stderr.strip().splitlines() or ["no output"])[-1][:300]
    for i, a in enumerate(asserts):
        c = seen.get(i)
        ok = bool(c and c["status"] == "pass")
        rep.results.append(TestResult([a[:300]], None, None, ok, "" if ok else (c["error"] if c else err_all or "not run")))
        rep.passed += ok
    return rep
