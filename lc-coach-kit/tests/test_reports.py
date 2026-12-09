"""reports.py: mining interview reports from LeetCode Discuss (network + CLI faked)."""

import json
from datetime import date

from app import reports as R

COMPANIES = ("Google", "Meta", "Amazon")
TODAY = date(2026, 12, 8)


def node(tid, title, day, tags=()):
    return {"node": {"title": title, "topicId": tid, "createdAt": f"{day}T10:00:00+00:00",
                     "tags": [{"slug": t, "name": t} for t in tags]}}


def test_company_of():
    assert R.company_of({"title": "Onsite", "tags": [{"slug": "l4-google", "name": "L4 Google"}]}, COMPANIES) == "Google"
    assert R.company_of({"title": "Facebook E5 loop", "tags": []}, COMPANIES) == "Meta"
    assert R.company_of({"title": "Metadata question", "tags": []}, COMPANIES) is None
    assert R.company_of({"title": "Citi round 1", "tags": [{"slug": "citi", "name": "Citigroup"}]}, COMPANIES) is None


def fake_post(pages, contents, calls):
    def post(url, body, headers, timeout):
        calls.append(body["variables"])
        if "topicId" in body["variables"]:
            return {"data": {"ugcArticleDiscussionArticle": {"content": contents[body["variables"]["topicId"]]}}}
        i = body["variables"]["skip"] // R.PAGE
        return {"data": {"ugcArticleDiscussionArticles": {"totalNum": 9, "edges": pages[i] if i < len(pages) else []}}}
    return post


def test_mine_lists_fetches_and_extracts(tmp_path):
    pages = [[node(1, "Google onsite", "2026-12-07", ["google"]), node(2, "Citi R1", "2026-12-06", ["citi"]),
              node(3, "Amazon SDE2", "2026-12-01", ["amazon-sde1-2"]), node(4, "Google old", "2026-01-01", ["google"])]]
    calls = []
    m = R.ReportMiner(tmp_path / "r.json", COMPANIES, post=fake_post(pages, {"1": "asked time map", "3": "lru"}, calls),
                      sleep=lambda s: None, today=lambda: TODAY)

    def extract(chunk):
        assert [c["topic"] for c in chunk] == ["1", "3"]          # newest first, big tech only
        return {"1": [{"slug": "time-based-key-value-store", "problem": "timestamp map",
                       "follow_ups": ["what if values are huge?"], "round": "phone"}],
                "3": [{"slug": "not-a-real-slug", "problem": "cache", "follow_ups": [], "round": ""}]}
    m.start(extract, {"time-based-key-value-store"}, background=False)
    doc = json.loads((tmp_path / "r.json").read_text())
    assert set(doc["posts"]) == {"1", "3"}                          # Citi dropped; the old one stops the listing
    assert doc["posts"]["3"]["extracted"][0]["slug"] == ""          # invalid slug dropped
    rep = R.by_slug(doc)
    assert rep["time-based-key-value-store"][0] == {"company": "Google", "date": "2026-12-07", "round": "phone",
                                                    "follow_ups": ["what if values are huge?"], "topic": "1"}
    # a second run fetches nothing new and doesn't re-extract
    n = len(calls)
    m.start(lambda c: (_ for _ in ()).throw(AssertionError("no re-extract")), set(), background=False)
    assert all("topicId" not in c for c in calls[n:])


def test_extract_failures_stop_after_three(tmp_path):
    pages = [[node(i, f"Google {i}", "2026-12-07", ["google"]) for i in range(1, 25)]]
    m = R.ReportMiner(tmp_path / "r.json", COMPANIES, post=fake_post(pages, {str(i): "x" for i in range(1, 25)}, []),
                      sleep=lambda s: None, today=lambda: TODAY)

    def boom(chunk):
        raise RuntimeError("cli down")
    m.start(boom, set(), background=False)
    assert m.status.errors == 3 and "cli down" in m.status.stopped_reason
    assert len(json.loads((tmp_path / "r.json").read_text())["posts"]) == 24   # content kept for a retry
