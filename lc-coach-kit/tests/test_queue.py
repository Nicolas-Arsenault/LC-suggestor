from datetime import date

import pytest

from app import store
from app.patterns import RatingsIndex
from app.queue import build_queue, due_items, to_archive, triage, value
from conftest import SAMPLE_RATINGS, make_entry

IDX = RatingsIndex.from_list(SAMPLE_RATINGS)
MISS = dict(solved=False, reason="pattern")
_n = iter(range(10_000))


def att(day, name="2860. Happy Students", **kw):
    """An attempt on `name` on 2026-12-<day>. ts follows the day (+ a counter for ties)."""
    i = next(_n)
    return make_entry(id=f"a{i}", ts=day * 100 + i % 100, date=f"2026-12-{day:02d}", name=name, **kw)


def only(entries, **kw):
    q = build_queue(entries, IDX, **kw)
    assert len(q) == 1, q
    return q[0]


def test_clean_first_attempt_never_queued():
    assert build_queue([att(1)], IDX) == []


def test_miss_enters_at_stage0_due_in_3_days():
    item = only([att(1, **MISS)])
    assert (item.stage, item.due, item.misses, item.last_reason) == (0, date(2026, 12, 4), 1, "pattern")
    assert item.rating == 1625 and item.url == "https://leetcode.com/problems/happy-students/"


def test_clean_resolves_escalate_3_7_16_then_convert():
    e = [att(1, **MISS), att(4, kind="redo")]
    assert (only(e).stage, only(e).due) == (1, date(2026, 12, 11))     # +7
    e.append(att(11, kind="redo"))
    assert (only(e).stage, only(e).due) == (2, date(2026, 12, 27))     # +16
    e.append(att(27, kind="redo"))
    assert build_queue(e, IDX) == []                                     # converted


def test_failed_resolve_resets_to_3_days():
    # real case: Happy Students missed, then the redo failed too
    e = [att(1, **MISS), att(4, kind="redo"), att(11, kind="redo", solved=False, reason="state")]
    item = only(e)
    assert (item.stage, item.due, item.misses, item.last_reason) == (0, date(2026, 12, 14), 2, "state")


@pytest.mark.parametrize("kw", [dict(wrong=1), dict(hint=True), dict(reason="slow")])
def test_messy_resolve_counts_as_reset(kw):
    e = [att(1, **MISS), att(4, kind="redo"), att(11, kind="redo", **kw)]
    assert only(e).stage == 0


def test_solved_with_hint_first_time_is_queued():
    # real case: Min Falling Path Sum II, solved with a hint and tagged slow to force a redo
    assert only([att(1, hint=True, reason="slow")]).stage == 0


def test_clean_problem_that_later_fails_enters_queue():
    assert only([att(1), att(5, kind="redo", **MISS)]).due == date(2026, 12, 8)


def test_attempts_merge_across_name_variants():
    e = [att(1, name="2017. Grid Game", **MISS),
         att(4, name="https://leetcode.com/problems/grid-game/", kind="redo")]
    item = only(e)
    assert (item.slug, item.attempts, item.stage) == ("grid-game", 2, 1)


def test_order_is_due_then_most_misses():
    e = [att(2, name="2017. Grid Game", **MISS),
         att(2, **MISS), att(2, kind="redo", **MISS),          # happy: 2 misses, same due
         att(1, name="79. Distribute Coins in Binary Tree", **MISS)]
    assert [i.slug for i in build_queue(e, IDX)] == [
        "distribute-coins-in-binary-tree", "happy-students", "grid-game"]


def test_due_items_filters_by_today():
    q = build_queue([att(1, **MISS), att(5, name="2017. Grid Game", **MISS)], IDX)
    assert [i.slug for i in due_items(q, date(2026, 12, 4))] == ["happy-students"]
    assert q[0].days_overdue(date(2026, 12, 6)) == 2


def test_coach_seed_adds_only_items_missing_from_log():
    seed = [{"slug": "happy-students", "due": "2026-12-30"},      # in log → log wins
            {"slug": "grid-game", "due": "2026-12-09"},           # not in log → added
            {"slug": "no-due"}]                                   # malformed → skipped
    q = build_queue([att(1, **MISS)], IDX, coach_seed=seed)
    assert {(i.slug, i.source, i.due) for i in q} == {
        ("happy-students", "log", date(2026, 12, 4)),
        ("grid-game", "coach-seed", date(2026, 12, 9))}


def test_empty_log():
    assert build_queue([], IDX) == []


# --- real-data sanity (skipped on a public clone) ---

def test_real_queue_contains_known_failures(real_data_dir):
    entries = store.load_log(real_data_dir.log)["entries"]
    q = build_queue(entries, RatingsIndex.load(real_data_dir.ratings))
    slugs = {i.slug for i in q}
    # known unconverted misses from the coach log
    for s in ["grid-game", "distribute-coins-in-binary-tree", "happy-students",
              "minimize-maximum-component-cost", "divide-intervals-into-minimum-number-of-groups"]:
        assert s in slugs, s
    # always-clean problem is never queued; a miss + one clean redo is mid-chain at stage 1
    assert "minimum-operations-to-halve-array-sum" not in slugs
    boats = next(i for i in q if i.slug == "boats-to-save-people")
    assert boats.stage == 1


# ---------- triage + contest seeds ----------
SEED = {"slug": "grid-game", "name": "Grid Game", "source": "contest", "reason": "pattern",
        "since": "2026-12-05", "due": "2026-12-06"}


def test_triage_contest_first_then_by_value():
    entries = [att(1, "A", solved=False, reason="bugs"), att(2, "B", **MISS),
               att(4, "C", solved=False, reason="state"), att(5, "D", solved=False, reason="slow")]
    due = due_items(build_queue(entries, IDX, [SEED]), date(2026, 12, 20))
    values = {"A": 1.0, "B": 3.0, "C": 2.0, "D": 0.5}
    vals = {i.slug: values[i.name] for i in due if i.name in values}
    assert [i.name for i in triage(due, vals)] == ["Grid Game", "B", "C", "A", "D"]
    assert triage([], {}) == []


def test_value_weighs_freshness_reason_and_overdue_days():
    item = only([att(10, **MISS)])                                           # due 2026-12-13
    assert value(item, date(2026, 12, 13)) == pytest.approx(1.5 * 1.3)      # fresh, recognition miss, due today
    assert value(item, date(2026, 12, 15)) == pytest.approx(1.5 * 1.3 * (1 + 2 / 30))
    assert value(item, date(2026, 12, 30)) == pytest.approx(1.3 * (1 + 17 / 30))   # 20 days later: not fresh


def test_solved_bug_miss_converts_after_one_clean_resolve():
    item = only([att(1, solved=True, wrong=2, reason="bugs")])
    assert (item.chain, item.due) == ("bugs", date(2026, 12, 8))             # +7
    assert build_queue([att(1, solved=True, wrong=2, reason="bugs"), att(8, kind="redo")], IDX) == []
    # an unsolved "bugs" miss keeps the full chain
    assert only([att(1, solved=False, reason="bugs")]).chain == "full"


def test_archive_only_old_low_value_non_contest_items():
    entries = [att(1, "A", **MISS), att(2, "B", **MISS), att(3, "C", **MISS)]
    due = due_items(build_queue(entries, IDX, [SEED]), date(2027, 1, 20))
    vals = {i.slug: v for i, v in zip(due, [0.1, 5.0, 4.0, 3.0])}
    out = to_archive(due, vals, date(2027, 1, 20))
    assert all(i.source != "contest" for i in out)
    assert all(vals[i.slug] < sorted(vals.values())[2] for i in out) and out
    assert to_archive(due[:1], vals, date(2027, 1, 20)) == []


def test_contest_seed_is_added_despite_an_older_clean_solve_but_not_after_a_new_one():
    item = only([att(1, "2017. Grid Game")], coach_seed=[SEED])
    assert item.source == "contest" and item.due == date(2026, 12, 6)
    assert build_queue([att(5, "2017. Grid Game")], IDX, [SEED]) == []      # upsolved the same day
    assert only([att(1, "2017. Grid Game", **MISS)], coach_seed=[SEED]).source == "log"   # never twice
    assert only([], coach_seed=[SEED, SEED]).slug == "grid-game"
