# Mock interview rubric (big-tech coding round)

Used by the mock scorer (`app/llm.py: score_mock`). Edit freely: the scorer reads this file as is.
This file follows the common shape of big-tech coding rubrics (Google, Meta, Amazon). It is not any one company's
internal rubric. Each axis is scored **1–4**, and every score must cite evidence: a quote with its timestamp from
the transcript, or a line of code.

## 1. Communication
- **4:** Restates the problem and asks the clarifying questions that matter (input size, edge cases, return
  format) before designing. Explains the approach and its trade-offs *before* coding, and keeps narrating while
  coding. The interviewer could follow every decision.
- **3:** Clarifies most of it and explains the approach before coding. Some quiet stretches while coding.
- **2:** Jumps into code with little explanation, long silences, and reasoning that is hard to follow.
- **1:** Barely talks, or doesn't explain the approach at all.

## 2. Problem solving
- **4:** Finds the optimal approach on their own. Mentions a brute force and why it isn't enough, then names the
  key insight (invariant, pattern) explicitly. Adapts quickly when an idea fails.
- **3:** Reaches the optimal or a near-optimal approach, with minor detours, or a small nudge from a clarification.
- **2:** Settles on a sub-optimal approach, or reaches the right one only late or with significant help.
- **1:** No workable approach.

## 3. Coding
- **4:** Correct, idiomatic Python. Clean structure and names, no dead code. Edge cases are handled in the code.
  Passes the hidden tests (if no tests ran, judged from the code).
- **3:** Mostly correct, with small bugs or rough spots. Passes most hidden tests.
- **2:** Significant bugs or messy structure. Fails many hidden tests.
- **1:** Code doesn't run or is far from a solution.

## 4. Verification
- **4:** Dry-runs an example out loud before submitting, tests edge cases (empty, one element, duplicates, large
  values), finds and fixes their own bugs, and states the time and space complexity correctly.
- **3:** Tests one example and states complexity, with minor mistakes.
- **2:** Little testing; complexity missing or wrong.
- **1:** No verification.

## Follow-ups
Follow-up answers count toward **Problem solving** (variants, scale) and **Verification** (complexity, edge
cases).

## Verdict
Average of the 4 axes, with no axis below 2 for a hire:
- **strong hire:** average ≥ 3.5
- **hire:** ≥ 3.0
- **lean hire:** ≥ 2.5
- **lean no hire:** ≥ 2.0
- **no hire:** below 2.0, or any axis at 1

Facts (hidden test results, time to first code, silences) are measured by the app. The scorer must not contradict
them.
