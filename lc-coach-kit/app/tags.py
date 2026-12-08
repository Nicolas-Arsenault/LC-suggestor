"""Opt-in topic-tag fetching from LeetCode's public GraphQL endpoint (build_prompt feature 7).

zerotrac ratings carry no tags; batches need them to find focus problems and DROP exotic topics.
    POST https://leetcode.com/graphql
    query($titleSlug){ question(titleSlug:$titleSlug){ topicTags { slug name } } }
Results go to data/tags_cache.json as {slug: [tag-slug, ...]} (git-ignored, merged atomically).

Rules
- Only runs when the user clicks "Fetch topic tags" (external service; user opted in 2026-12-07).
- Background thread → the UI never blocks; GET status to poll.
- Rate-limited: `delay` seconds between requests (default 1.0). Stops the whole job on HTTP 403/429
  (blocked / rate-limited) instead of hammering; other per-problem errors are counted and skipped.
- A null `question` (unknown slug) is NOT cached, so it never looks like "known, no tags".
- No personal data is sent: only the public problem slug, with a generic User-Agent.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .store import load_json, save_json_atomic

GRAPHQL_URL = "https://leetcode.com/graphql"
QUERY = "query q($titleSlug: String!) { question(titleSlug: $titleSlug) { topicTags { slug name } } }"
USER_AGENT = "lc-coach/1.0 (local study tool)"

PostJSON = Callable[[str, dict, dict, float], dict]  # (url, body, headers, timeout) → parsed JSON


class TagFetchError(Exception):
    def __init__(self, message: str, fatal: bool = False):
        super().__init__(message)
        self.fatal = fatal  # True → stop the whole job (blocked / rate-limited)


def urllib_post_json(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise TagFetchError(f"HTTP {exc.code}", fatal=exc.code in (403, 429)) from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise TagFetchError(f"network error: {exc}") from exc


def fetch_tags(slug: str, post: PostJSON = urllib_post_json, timeout: float = 15) -> list[str] | None:
    """Tag slugs for one problem, or None if LeetCode doesn't know the slug."""
    headers = {"Content-Type": "application/json", "Referer": f"https://leetcode.com/problems/{slug}/",
               "User-Agent": USER_AGENT}
    data = post(GRAPHQL_URL, {"query": QUERY, "variables": {"titleSlug": slug}}, headers, timeout)
    if data.get("errors"):
        raise TagFetchError(f"GraphQL error: {str(data['errors'])[:200]}")
    question = (data.get("data") or {}).get("question")
    if question is None:
        return None
    return [t["slug"] for t in question.get("topicTags") or [] if t.get("slug")]


def load_cache(path: Path) -> dict[str, list[str]]:
    return load_json(path) if path.exists() else {}


@dataclass
class FetchStatus:
    running: bool = False
    total: int = 0
    done: int = 0
    fetched: int = 0
    unknown: int = 0
    errors: int = 0
    stopped_reason: str = ""
    cached: int = 0
    last_error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TagFetcher:
    """One background job at a time. `sleep`/`post` are injectable for tests."""

    cache_path: Path
    delay: float = 1.0
    post: PostJSON = urllib_post_json
    sleep: Callable[[float], None] = time.sleep
    status: FetchStatus = field(default_factory=FetchStatus)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _thread: threading.Thread | None = None

    def start(self, slugs: list[str], background: bool = True) -> bool:
        """Start fetching `slugs` (already-cached ones skipped). False if a job is running."""
        with self._lock:
            if self.status.running:
                return False
            cache = load_cache(self.cache_path)
            todo = [s for s in dict.fromkeys(slugs) if s not in cache]
            self.status = FetchStatus(running=True, total=len(todo), cached=len(cache))
        if background:
            self._thread = threading.Thread(target=self._run, args=(todo,), daemon=True)
            self._thread.start()
        else:
            self._run(todo)
        return True

    def _save(self, new: dict[str, list[str]]) -> None:
        if not new:
            return
        with self._lock:
            cache = load_cache(self.cache_path)
            cache.update(new)
            save_json_atomic(self.cache_path, cache)
            self.status.cached = len(cache)
        new.clear()

    def _run(self, todo: list[str]) -> None:
        pending: dict[str, list[str]] = {}
        try:
            for i, slug in enumerate(todo):
                if i:
                    self.sleep(self.delay)
                try:
                    tags = fetch_tags(slug, self.post)
                except TagFetchError as exc:
                    self.status.errors += 1
                    self.status.last_error = str(exc)
                    if exc.fatal:
                        self.status.stopped_reason = f"stopped: {exc} (LeetCode blocked or rate-limited us)"
                        break
                else:
                    if tags is None:
                        self.status.unknown += 1
                    else:
                        pending[slug] = tags
                        self.status.fetched += 1
                self.status.done += 1
                if len(pending) >= 10:
                    self._save(pending)
        finally:
            self._save(pending)
            self.status.running = False

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)
