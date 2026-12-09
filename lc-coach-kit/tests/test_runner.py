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
