import json

import pytest
from fastapi.testclient import TestClient

from app import tags
from app.main import create_app
from app.service import Coach
from test_api import NOW, paths  # noqa: F401  (fixture)


def reply(tag_slugs):
    return {"data": {"question": {"topicTags": [{"slug": t, "name": t.title()} for t in tag_slugs]}}}


class FakeLeetCode:
    """Records requests; answers from a table. A value that is an Exception is raised."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, url, body, headers, timeout):
        slug = body["variables"]["titleSlug"]
        self.calls.append((url, body, headers))
        out = self.table.get(slug, {"data": {"question": None}})
        if isinstance(out, Exception):
            raise out
        return out


def test_fetch_tags_request_shape():
    fake = FakeLeetCode({"two-sum": reply(["array", "hash-table"])})
    assert tags.fetch_tags("two-sum", fake) == ["array", "hash-table"]
    url, body, headers = fake.calls[0]
    assert url == "https://leetcode.com/graphql"
    assert "topicTags" in body["query"] and body["variables"] == {"titleSlug": "two-sum"}
    assert headers["Referer"] == "https://leetcode.com/problems/two-sum/"
    assert "@" not in headers["User-Agent"]          # no personal contact info sent


def test_unknown_slug_returns_none_and_graphql_errors_raise():
    assert tags.fetch_tags("nope", FakeLeetCode({})) is None
    with pytest.raises(tags.TagFetchError, match="GraphQL"):
        tags.fetch_tags("x", FakeLeetCode({"x": {"errors": [{"message": "bad"}]}}))


def test_fetcher_caches_skips_known_and_rate_limits(tmp_path):
    cache = tmp_path / "tags_cache.json"
    cache.write_text(json.dumps({"a": ["array"]}))
    sleeps = []
    fake = FakeLeetCode({"b": reply(["greedy"]), "c": reply([])})
    f = tags.TagFetcher(cache, delay=1.5, post=fake, sleep=sleeps.append)
    assert f.start(["a", "b", "c", "zz"], background=False)
    assert [c[1]["variables"]["titleSlug"] for c in fake.calls] == ["b", "c", "zz"]   # "a" cached
    assert sleeps == [1.5, 1.5]                                                       # between requests
    assert json.loads(cache.read_text()) == {"a": ["array"], "b": ["greedy"], "c": []}  # zz unknown → not cached
    s = f.status
    assert (s.running, s.done, s.fetched, s.unknown, s.cached) == (False, 3, 2, 1, 3)


def test_fetcher_stops_on_rate_limit_but_keeps_progress(tmp_path):
    cache = tmp_path / "tags_cache.json"
    fake = FakeLeetCode({"a": reply(["stack"]), "b": tags.TagFetchError("HTTP 429", fatal=True),
                         "c": reply(["heap"])})
    f = tags.TagFetcher(cache, post=fake, sleep=lambda _: None)
    f.start(["a", "b", "c"], background=False)
    assert json.loads(cache.read_text()) == {"a": ["stack"]}
    assert "429" in f.status.stopped_reason and len(fake.calls) == 2


def test_fetcher_skips_non_fatal_errors(tmp_path):
    fake = FakeLeetCode({"a": tags.TagFetchError("network error: x"), "b": reply(["trie"])})
    f = tags.TagFetcher(tmp_path / "t.json", post=fake, sleep=lambda _: None)
    f.start(["a", "b"], background=False)
    assert f.status.errors == 1 and f.status.fetched == 1 and not f.status.stopped_reason


def test_only_one_job_at_a_time(tmp_path):
    f = tags.TagFetcher(tmp_path / "t.json", post=FakeLeetCode({}), sleep=lambda _: None)
    f.status.running = True
    assert f.start(["a"]) is False


def test_background_job_does_not_block(tmp_path):
    import threading
    gate = threading.Event()

    def slow_post(*args):
        gate.wait(5)
        return reply(["array"])
    f = tags.TagFetcher(tmp_path / "t.json", post=slow_post, sleep=lambda _: None)
    assert f.start(["a"]) is True          # returns immediately
    assert f.status.running
    gate.set()
    f.join(5)
    assert not f.status.running and f.status.fetched == 1


# ---------- API + batch integration ----------

def test_api_fetch_then_batch_uses_tags(paths):
    in_band = [f"p{i}" for i in range(100, 251)]
    fake = FakeLeetCode({s: reply(["line-sweep"] if i % 5 == 0 else ["array"]) for i, s in enumerate(in_band)})
    fetcher = tags.TagFetcher(paths.data_dir / "tags_cache.json", post=fake, sleep=lambda _: None)
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW, tag_fetcher=fetcher)))
    assert c.get("/api/tags/status").json()["cached"] == 0
    r = c.post("/api/tags/fetch", json={"limit": 400})
    assert r.status_code == 200 and r.json()["started"]
    fetcher.join(10)
    st = c.get("/api/tags/status").json()
    assert st["cached"] > 0 and not st["running"]
    b = c.post("/api/batch", params={"seed": 2}).json()
    assert not any("untagged" in n for n in b["notes"])   # focus (intervals) now found via tags
    assert c.post("/api/tags/fetch", json={"limit": 0}).status_code == 422


def test_api_fetch_conflict_when_running(paths):
    fetcher = tags.TagFetcher(paths.data_dir / "tags_cache.json", post=FakeLeetCode({}))
    fetcher.status.running = True
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW, tag_fetcher=fetcher)))
    assert c.post("/api/tags/fetch", json={}).status_code == 409


# ---------- automatic mode ----------

def auto_coach(paths, fake, **kw):
    fetcher = tags.TagFetcher(paths.data_dir / "tags_cache.json", post=fake, sleep=lambda _: None)
    return Coach(paths, clock=lambda: NOW, tag_fetcher=fetcher, auto_tags=True, **kw), fetcher


def test_auto_fetch_starts_and_fills_cache(paths):
    from test_api import RATINGS
    fake = FakeLeetCode({r["slug"]: reply(["array"]) for r in RATINGS})
    coach, fetcher = auto_coach(paths, fake)
    assert coach.auto_fetch_tags() is True
    fetcher.join(5)
    st = coach.tags_status()
    assert st["auto"] and st["cached"] > 0 and st["uncached_candidates"] == 0
    assert coach.auto_fetch_tags() is False          # nothing left to fetch


def test_auto_fetch_runs_after_a_batch(paths):
    from test_api import RATINGS
    fake = FakeLeetCode({r["slug"]: reply(["greedy"]) for r in RATINGS})
    coach, fetcher = auto_coach(paths, fake)
    coach.make_batch(seed=1)
    fetcher.join(5)
    assert fake.calls                                 # started by the batch, no click needed


def test_auto_fetch_does_not_retry_after_a_block(paths):
    from test_api import RATINGS
    first = RATINGS[100]["slug"]
    fake = FakeLeetCode({first: tags.TagFetchError("HTTP 429", fatal=True)})
    coach, fetcher = auto_coach(paths, fake)
    coach.auto_fetch_tags()
    fetcher.join(5)
    assert fetcher.status.stopped_reason
    n = len(fake.calls)
    assert coach.auto_fetch_tags() is False and len(fake.calls) == n


def test_auto_off_by_default(paths):
    fake = FakeLeetCode({})
    fetcher = tags.TagFetcher(paths.data_dir / "tags_cache.json", post=fake, sleep=lambda _: None)
    coach = Coach(paths, clock=lambda: NOW, tag_fetcher=fetcher)
    assert coach.auto_fetch_tags() is False and not fake.calls
    assert coach.tags_status()["auto"] is False
