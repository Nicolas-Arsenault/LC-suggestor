"""Importing LeetCode solved history (lc_profile.py) and its light weight in ratings (skill.py)."""

import json
from datetime import date, datetime

import pytest

from app import lc_profile as L
from app.skill import rate_patterns
from app.tags import TagFetchError
from tests.conftest import make_entry

SESSION, CSRF = "sess-SECRET-123", "csrf-SECRET-456"
TODAY = date(2026, 12, 20)


def fake_post(pages, seen=None, fail=None):
    def post(url, body, headers, timeout):
        if seen is not None:
            seen.append((body, headers))
        if fail:
            raise fail
        skip = body["variables"]["filters"]["skip"]
        qs = pages[skip // L.PAGE] if skip // L.PAGE < len(pages) else []
        return {"data": {"userProgressQuestionList": {"totalNum": sum(map(len, pages)), "questions": qs}}}
    return post


def q(slug, ts=None):
    return {"titleSlug": slug, "title": slug, "difficulty": "MEDIUM", "lastSubmittedAt": ts}


def importer(tmp_path, post):
    return L.ProfileImporter(tmp_path / "lc_solved.json", post=post, sleep=lambda s: None, today=lambda: TODAY)


def test_parse_ts_accepts_seconds_ms_iso():
    assert L.parse_ts(1_700_000_000) == 1_700_000_000_000
    assert L.parse_ts("1700000000000") == 1_700_000_000_000
    assert L.parse_ts("2024-01-02T00:00:00Z") == int(datetime.fromisoformat("2024-01-02T00:00:00+00:00").timestamp() * 1000)
    assert L.parse_ts(None) is None and L.parse_ts("garbage") is None


def test_pages_dedupe_and_cookie_headers(tmp_path):
    seen = []
    page1 = [q(f"p{i}", 1_700_000_000) for i in range(L.PAGE)]
    page2 = [q("p0", 1_800_000_000), q("x")]                           # p0 again, newer
    imp = importer(tmp_path, fake_post([page1, page2], seen))
    assert imp.start(SESSION, CSRF, background=False)
    doc = json.loads((tmp_path / "lc_solved.json").read_text())
    assert len(doc["solved"]) == L.PAGE + 1 and doc["fetched"] == "2026-12-20"
    assert doc["solved"]["p0"]["ts"] == 1_800_000_000_000 and doc["solved"]["x"]["ts"] is None
    assert [b["variables"]["filters"]["skip"] for b, _ in seen] == [0, L.PAGE]
    h = seen[0][1]
    assert h["Cookie"] == f"LEETCODE_SESSION={SESSION}; csrftoken={CSRF}" and h["x-csrftoken"] == CSRF
    assert imp.status.imported == L.PAGE + 1 and imp.status.error == ""


def test_reimport_merges(tmp_path):
    importer(tmp_path, fake_post([[q("a", 100), q("b")]])).start(SESSION, CSRF, background=False)
    importer(tmp_path, fake_post([[q("b", 200), q("c")]])).start(SESSION, CSRF, background=False)
    solved = json.loads((tmp_path / "lc_solved.json").read_text())["solved"]
    assert set(solved) == {"a", "b", "c"} and solved["b"]["ts"] == 200_000


@pytest.mark.parametrize("fail", [TagFetchError("HTTP 403", fatal=True), TagFetchError("HTTP 401")])
def test_auth_failure_is_reported_and_writes_nothing(tmp_path, fail):
    imp = importer(tmp_path, fake_post([], fail=fail))
    imp.start(SESSION, CSRF, background=False)
    assert "session expired" in imp.status.error and not (tmp_path / "lc_solved.json").exists()


def test_anonymous_null_means_not_logged_in(tmp_path):
    imp = importer(tmp_path, lambda *a: {"data": {"userProgressQuestionList": None}})
    imp.start(SESSION, CSRF, background=False)
    assert "session expired" in imp.status.error


def test_credentials_never_stored_or_reported(tmp_path):
    def boom(url, body, headers, timeout):
        raise RuntimeError(f"weird failure with {headers['Cookie']}")
    imp = importer(tmp_path, boom)
    imp.start(SESSION, CSRF, background=False)
    assert SESSION not in imp.status.error and "RuntimeError" in imp.status.error
    ok = importer(tmp_path, fake_post([[q("a", 1)]]))
    ok.start(SESSION, CSRF, background=False)
    text = (tmp_path / "lc_solved.json").read_text() + json.dumps(ok.status.to_dict())
    assert SESSION not in text and CSRF not in text
    with pytest.raises(L.ProfileImportError):
        ok.start("", CSRF)


# ------------------------------------------------------------------ weighting

def ms(d):
    return int(datetime(d.year, d.month, d.day).timestamp() * 1000)


def test_imports_lift_an_untested_pattern_but_never_make_it_pass():
    imported = [(1800.0, ms(date(2026, 11, 1)), ["tries"])] * 10
    s = rate_patterns([], 0, [1600, 1750], TODAY, imported=imported)["tries"]
    base = rate_patterns([], 0, [1600, 1750], TODAY)["tries"]
    assert s.rating > base.rating and s.attempts == 0 and not s.passing
    assert s.fail_rate is None and s.weighted_n == 0                     # stats come from the log only


def test_import_weight_is_capped_and_decays():
    many = rate_patterns([], 0, [1600, 1750], TODAY, imported=[(1900.0, ms(TODAY), ["heap"])] * 800)["heap"]
    few = rate_patterns([], 0, [1600, 1750], TODAY, imported=[(1900.0, ms(TODAY), ["heap"])] * 15)["heap"]
    assert many.rating == pytest.approx(few.rating)                        # both hit the 3-attempt cap
    logged = [make_entry(id=f"e{i}", ts=10 + i, date="2026-12-19", topics=["Heap"], rating=1600,
                         solved=False, reason="pattern") for i in range(15)]
    mixed = rate_patterns(logged, 0, [1600, 1750], TODAY, imported=[(1900.0, ms(TODAY), ["heap"])] * 800)["heap"]
    assert mixed.rating < 1600                                             # 15 real misses outweigh 800 old solves
    recent = rate_patterns([], 0, [1600, 1750], TODAY, imported=[(1900.0, ms(TODAY), ["heap"])])["heap"]
    old = rate_patterns([], 0, [1600, 1750], TODAY, imported=[(1900.0, None, ["heap"])])["heap"]
    assert recent.rating > old.rating > 1600
