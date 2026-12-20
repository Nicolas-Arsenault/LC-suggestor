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
              node(3, "Amazon SDE2", "2026-12-01", ["amazon-sde1-2"]), node(4, "Google old", "2025-11-01", ["google"])]]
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


def test_lists_every_source_dedupes_and_stops_at_known(tmp_path):
    """More data: the interview tag + each company's tag (Meta via "facebook"); refresh stops early."""
    by_tag = {"interview": [[node(1, "Google L4", "2026-12-07", ["google"])]],
              "google": [[node(1, "Google L4", "2026-12-07", ["google"]), node(2, "Google L5", "2026-06-01", ["google"])]],
              "facebook": [[node(3, "E5 loop", "2026-05-01", ["facebook"])]],
              "amazon": [[node(5, "Not big tech", "2026-05-01", ["citi"]), node(6, "Amazon", "2026-04-01", ["amazon"])]]}
    calls = []

    def post(url, body, headers, timeout):
        v = body["variables"]
        calls.append(v)
        if "topicId" in v:
            return {"data": {"ugcArticleDiscussionArticle": {"content": "c"}}}
        pages = by_tag[v["tagSlugs"][0]]
        i = v["skip"] // R.PAGE
        return {"data": {"ugcArticleDiscussionArticles": {"totalNum": 1, "edges": pages[i] if i < len(pages) else []}}}
    m = R.ReportMiner(tmp_path / "r.json", COMPANIES, post=post, sleep=lambda s: None, today=lambda: TODAY)
    m.start(None, set(), background=False)
    doc = json.loads((tmp_path / "r.json").read_text())
    assert {t: p["company"] for t, p in doc["posts"].items()} == {"1": "Google", "2": "Google", "3": "Meta", "6": "Amazon"}
    assert list(dict.fromkeys(v["tagSlugs"][0] for v in calls if "tagSlugs" in v)) == ["interview", "google", "facebook", "amazon"]
    calls.clear()
    m.start(None, set(), background=False)                      # refresh: every first page is all known
    assert all("topicId" not in v for v in calls) and all(v["skip"] == 0 for v in calls)


def test_network_errors_are_recorded(tmp_path):
    """Bug: a non-HTTP error (URLError, bad JSON) ended the job with no reason shown."""
    def post(url, body, headers, timeout):
        raise OSError("connection reset")
    m = R.ReportMiner(tmp_path / "r.json", COMPANIES, post=post, sleep=lambda s: None, today=lambda: TODAY)
    m.start(None, set(), background=False)
    assert "connection reset" in m.status.stopped_reason and not m.status.running


def test_quality_and_recent_boost():
    doc = {"posts": {
        "1": {"company": "Google", "date": "2026-12-01", "extracted": [
            {"slug": "lru-cache", "follow_ups": ["thread safe?"]}, {"slug": "", "follow_ups": []}]},
        "2": {"company": "Google", "date": "2026-01-01", "extracted": [{"slug": "lru-cache", "follow_ups": []}]},
        "3": {"company": "Amazon", "date": "2026-11-01", "extracted": []},
        "4": {"company": "Amazon", "date": "2026-11-02", "extracted": None}}}
    q = R.quality(doc, TODAY)
    assert (q["posts"], q["extracted"], q["with_coding"], q["questions"], q["mapped"], q["problems"],
            q["with_followups"], q["recent_posts"]) == (4, 3, 2, 3, 2, 1, 1, 3)
    assert q["per_company"]["Google"] == {"posts": 2, "coding": 2, "mapped": 2}
    reps = R.by_slug(doc)["lru-cache"]
    assert R.recent_count(reps, TODAY) == 1 and R.recent_count(reps, TODAY, "Amazon") == 0   # Jan is > 180 days


def test_save_merges_with_another_miner(tmp_path):
    """Bug: two miners (the app's job + a manual run) overwrote each other's posts and extractions."""
    path = tmp_path / "r.json"
    other = {"fetched": "2026-12-01", "posts": {
        "1": {"company": "Google", "date": "2026-12-01", "title": "", "content": "", "extracted": [{"slug": "x"}]},
        "2": {"company": "Google", "date": "2026-12-01", "title": "", "content": "", "extracted": None}}}
    path.write_text(json.dumps(other))
    m = R.ReportMiner(path, COMPANIES, today=lambda: TODAY)
    mine = {"fetched": "2026-12-08", "posts": {
        "1": {"company": "Google", "date": "2026-12-01", "title": "", "content": "", "extracted": None},
        "2": {"company": "Google", "date": "2026-12-01", "title": "", "content": "", "extracted": []},
        "3": {"company": "Amazon", "date": "2026-12-02", "title": "", "content": "", "extracted": None}}}
    m._save(mine)
    doc = json.loads(path.read_text())
    assert doc["posts"]["1"]["extracted"] == [{"slug": "x"}]     # theirs kept
    assert doc["posts"]["2"]["extracted"] == [] and "3" in doc["posts"] and doc["fetched"] == "2026-12-08"
    assert mine["posts"]["1"]["extracted"] == [{"slug": "x"}]    # and this miner won't redo it
