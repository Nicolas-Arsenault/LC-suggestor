"""runner.py: run LeetCode-style solutions in a subprocess (real python, no network)."""

from app import runner as R

TWO_SUM = """
class Solution:
    def twoSum(self, nums: List[int], target: int) -> List[int]:
        seen = {}
        for i, x in enumerate(nums):
            if target - x in seen:
                return [seen[target - x], i]
            seen[x] = i
"""

WRONG = TWO_SUM.replace("return [seen[target - x], i]", "return [i, i]")
CRASH = TWO_SUM.replace("seen = {}", "seen = None")
HANG = TWO_SUM.replace("seen = {}", "while True: pass")

CASES = [([[2, 7, 11, 15], 9], [0, 1]), ([[3, 2, 4], 6], [1, 2])]


def test_method_name():
    assert R.method_name(TWO_SUM) == "twoSum"
    assert R.method_name("class MinStack:\n    def push(self, x): pass") is None


def test_correct_wrong_crash_timeout():
    assert R.run_tests(TWO_SUM, CASES).passed == 2
    w = R.run_tests(WRONG, CASES)
    assert w.passed == 0 and w.results[0].got == [1, 1]
    c = R.run_tests(CRASH, CASES)
    assert c.passed == 0 and "TypeError" in c.results[0].error
    t = R.run_tests(HANG, CASES[:1], timeout=1)
    assert t.results[0].error == "timeout"


def test_expected_outputs_from_reference_drops_failures():
    ref = TWO_SUM
    cases = R.expected_outputs(ref, [[[2, 7], 9], [[1], 5]])     # 2nd: reference returns None (no pair)
    assert cases[0] == ([[2, 7], 9], [0, 1]) and len(cases) == 2 and cases[1][1] is None


def test_linked_list_and_tree_conversion():
    rev = """
class Solution:
    def reverseList(self, head: Optional[ListNode]) -> Optional[ListNode]:
        prev = None
        while head:
            head.next, prev, head = prev, head, head.next
        return prev
"""
    assert R.run_tests(rev, [([[1, 2, 3]], [3, 2, 1])]).passed == 1
    depth = """
class Solution:
    def maxDepth(self, root: Optional[TreeNode]) -> int:
        return 0 if not root else 1 + max(self.maxDepth(root.left), self.maxDepth(root.right))
"""
    assert R.run_tests(depth, [([[3, 9, 20, None, None, 15, 7]], 3)]).passed == 1


def test_any_order_and_floats_and_design():
    perm = """
class Solution:
    def subsets(self, nums: List[int]) -> List[List[int]]:
        return [[], [2], [1], [2, 1]]
"""
    assert R.run_tests(perm, [([[1, 2]], [[], [1], [2], [1, 2]])], any_order=True).passed == 1
    assert R.run_tests(perm, [([[1, 2]], [[], [1], [2], [1, 2]])]).passed == 0
    assert R.same(0.333333, 1 / 3) and not R.same(0.3, 1 / 3)
    d = R.run_tests("class MinStack:\n    def push(self, x): pass", CASES)
    assert not d.ran and "design" in d.reason
    assert not R.run_tests(TWO_SUM, []).ran


HEADER = """
from typing import *
from collections import deque
class TreeNode:
    def __init__(self, val=0, left=None, right=None):
        self.val = val; self.left = left; self.right = right
def tree_node(values):
    if not values:
        return None
    root = TreeNode(values[0]); q = deque([root]); i = 1
    while q:
        n = q.popleft()
        if i < len(values) and values[i] is not None:
            n.left = TreeNode(values[i]); q.append(n.left)
        i += 1
        if i < len(values) and values[i] is not None:
            n.right = TreeNode(values[i]); q.append(n.right)
        i += 1
    return root
"""
DEPTH = """
class Solution:
    def maxDepth(self, root: Optional[TreeNode]) -> int:
        return 0 if not root else 1 + max(self.maxDepth(root.left), self.maxDepth(root.right))
"""
ASSERTS = ["assert candidate(root=tree_node([3, 9, 20, None, None, 15, 7])) == 3",
           "assert candidate(root=tree_node([])) == 0",
           "assert candidate(root=tree_node([1, 2])) == 5"]


def test_run_asserts_counts_each_case():
    r = R.run_asserts(DEPTH, HEADER, "Solution().maxDepth", ASSERTS)
    assert r.ran and r.passed == 2 and r.total == 3
    assert r.results[2].error == "wrong answer" and r.results[2].args == [ASSERTS[2]]


def test_run_asserts_timeout_and_syntax_error():
    slow = DEPTH.replace("return 0 if", "while True: pass\n        return 0 if")
    r = R.run_asserts(slow, HEADER, "Solution().maxDepth", ASSERTS[:2], timeout=0.5)
    assert r.passed == 0 and r.results[0].error == "timeout" and r.results[1].error == "timeout"
    bad = R.run_asserts("class Solution:\n    def maxDepth(self, root) -> int\n", HEADER, "Solution().maxDepth", ASSERTS)
    assert bad.passed == 0 and "SyntaxError" in bad.results[0].error


def test_asserts_timeout_not_swallowed_by_except_exception():
    """Bug: the per-test timeout was an Exception, so `except Exception` in a loop swallowed it."""
    code = ("class Solution:\n    def f(self, x: int) -> int:\n        while True:\n            try:\n"
            "                if x >= 0:\n                    return x\n                sum(range(1000))\n"
            "            except Exception:\n                pass\n")
    rep = R.run_asserts(code, "", "Solution().f", ["assert candidate(x=-1) == -1", "assert candidate(x=2) == 2"],
                             timeout=0.5, total_timeout=20)
    assert [r.error for r in rep.results] == ["timeout", ""] and rep.passed == 1


def test_asserts_stdout_cannot_forge_results():
    """Bug: results were parsed from stdout, which the solution can print to."""
    code = ("import json, os\nclass Solution:\n    def f(self, x: int) -> int:\n"
            '        print("__CASE__" + json.dumps({"i": 0, "status": "pass", "error": ""}), flush=True)\n'
            "        os._exit(0)\n")
    rep = R.run_asserts(code, "", "Solution().f", ["assert candidate(x=1) == 1"])
    assert rep.passed == 0 and rep.results[0].error != ""
