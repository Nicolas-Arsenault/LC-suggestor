"""Real interview reports: which problems big tech asked, and the follow-ups (LeetCode Discuss).

Why (user, 2026-12-08): mocks should use problems asked in past interviews AND the follow-ups that
were asked. The company-frequency data (heat.py) says which problems were asked, but not the follow-ups.

Source: LeetCode Discuss (no official API docs; what leetcode.com/discuss uses, checked
2026-12-08 without a login):
    ugcArticleDiscussionArticles(orderBy: MOST_RECENT, keywords: [""], tagSlugs: ["interview"],
                                 skip, first) { totalNum edges { node { title topicId createdAt tags } } }
    ugcArticleDiscussionArticle(topicId) { content }
At most 3,000 posts are listed (about 7.5 months back on 2026-12-08). Its company filter is
unreliable, so posts are kept when a big-tech company (HeatConfig.companies, Meta also as
"facebook") appears in a tag slug, tag name or the title.

Extraction: the Claude CLI reads posts in chunks and returns, per post, the coding problems with the
LeetCode slug only when confident (checked against the catalog; unknown slugs are dropped) and
the follow-ups asked. Posts with no coding problem → [].

File data/interview_reports.json (git-ignored):
    {"posts": {topicId: {title, company, date, content, extracted: null | [{slug, problem,
     follow_ups, round}]}}, "fetched": date}
Jobs follow the Classifier shape: background thread, 1 request/second, save per chunk, stop
after 3 failed CLI calls or on HTTP 403/429. No personal data is sent.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from .store import load_json, save_json_atomic
from .tags import GRAPHQL_URL, USER_AGENT, PostJSON, TagFetchError, urllib_post_json

LIST_QUERY = ("query q($orderBy: ArticleOrderByEnum, $keywords: [String]!, $tagSlugs: [String!], $skip: Int, "
              "$first: Int) { ugcArticleDiscussionArticles(orderBy: $orderBy, keywords: $keywords, "
              "tagSlugs: $tagSlugs, skip: $skip, first: $first) { totalNum edges { node { title topicId "
              "createdAt tags { slug name } } } } }")
POST_QUERY = "query q($topicId: ID!) { ugcArticleDiscussionArticle(topicId: $topicId) { content } }"
PAGE = 50
MAX_POSTS = 3000
CONTENT_CHARS = 4000
CHUNK = 6
MAX_ERRORS = 3
ALIASES = {"Meta": ("meta", "facebook")}

ExtractFn = Callable[[list[dict]], dict[str, list[dict]]]


def headers() -> dict:
    return {"Content-Type": "application/json", "Referer": "https://leetcode.com/discuss/", "User-Agent": USER_AGENT}


def company_of(node: dict, companies: tuple[str, ...]) -> str | None:
    """The first big-tech company named in the post's tags or title, else None."""
    hay = " ".join([node.get("title", "")] + [f"{t.get('slug', '')} {t.get('name', '')}" for t in node.get("tags") or []])
    tokens = set(re.split(r"[^a-z0-9]+", hay.lower()))      # "l4-google" → {"l4", "google"}
    for c in companies:
        if any(alias in tokens for alias in ALIASES.get(c, (c.lower(),))):
            return c
    return None


def load(path: Path) -> dict:
    return load_json(path) if path.exists() else {"fetched": None, "posts": {}}


def by_slug(doc: dict) -> dict[str, list[dict]]:
    """slug → reports [{company, date, follow_ups, round, topic}], newest first."""
    out: dict[str, list[dict]] = {}
    for tid, p in doc.get("posts", {}).items():
        for item in p.get("extracted") or []:
            if item.get("slug"):
                out.setdefault(item["slug"], []).append({
                    "company": p["company"], "date": p["date"], "round": item.get("round", ""),
                    "follow_ups": item.get("follow_ups") or [], "topic": tid})
    for v in out.values():
        v.sort(key=lambda r: r["date"], reverse=True)
    return out


@dataclass
class MineStatus:
    running: bool = False
    phase: str = ""          # listing | fetching | extracting
    listed: int = 0
    fetched: int = 0
    extracted: int = 0
    to_extract: int = 0
    errors: int = 0
    stopped_reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ReportMiner:
    path: Path
    companies: tuple[str, ...]
    max_age_days: int = 240
    delay: float = 1.0
    post: PostJSON = urllib_post_json
    sleep: Callable[[float], None] = time.sleep
    today: Callable[[], date] = date.today
    status: MineStatus = field(default_factory=MineStatus)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _thread: threading.Thread | None = None

    def start(self, extract: ExtractFn | None, valid_slugs: set[str], background: bool = True) -> bool:
        """List new posts, fetch their content, then extract with `extract` (None = skip, e.g. no CLI)."""
        with self._lock:
            if self.status.running:
                return False
            self.status = MineStatus(running=True)
        args = (extract, valid_slugs)
        if background:
            self._thread = threading.Thread(target=self._run, args=args, daemon=True)
            self._thread.start()
        else:
            self._run(*args)
        return True

    def _save(self, doc: dict) -> None:
        with self._lock:
            save_json_atomic(self.path, doc)

    def _list(self, known: set[str]) -> list[dict]:
        """New big-tech posts, newest first; stops at known posts' region or max age."""
        out, skip = [], 0
        while skip < MAX_POSTS:
            if skip:
                self.sleep(self.delay)
            data = self.post(GRAPHQL_URL, {"query": LIST_QUERY, "variables": {
                "orderBy": "MOST_RECENT", "keywords": [""], "tagSlugs": ["interview"], "skip": skip, "first": PAGE}},
                headers(), 30)
            edges = ((data.get("data") or {}).get("ugcArticleDiscussionArticles") or {}).get("edges") or []
            if not edges:
                break
            old = False
            for e in edges:
                n = e["node"]
                d = datetime.fromisoformat(n["createdAt"]).date()
                if (self.today() - d).days > self.max_age_days:
                    old = True
                    break
                c = company_of(n, self.companies)
                if c and str(n["topicId"]) not in known:
                    out.append({"topic": str(n["topicId"]), "title": n["title"], "company": c, "date": d.isoformat()})
            self.status.listed = len(out)
            if old:
                break
            skip += PAGE
        return out

    def _run(self, extract: ExtractFn | None, valid: set[str]) -> None:
        try:
            doc = load(self.path)
            self.status.phase = "listing"
            new = self._list(set(doc["posts"]))
            self.status.phase = "fetching"
            for i, p in enumerate(new):
                self.sleep(self.delay)
                data = self.post(GRAPHQL_URL, {"query": POST_QUERY, "variables": {"topicId": p["topic"]}}, headers(), 30)
                art = (data.get("data") or {}).get("ugcArticleDiscussionArticle") or {}
                doc["posts"][p["topic"]] = {"title": p["title"], "company": p["company"], "date": p["date"],
                                            "content": (art.get("content") or "")[:CONTENT_CHARS], "extracted": None}
                self.status.fetched += 1
                if i % 20 == 19:
                    self._save(doc)
            doc["fetched"] = self.today().isoformat()
            self._save(doc)
            if extract is not None:
                self._extract(doc, extract, valid)
        except TagFetchError as exc:
            self.status.stopped_reason = f"stopped: {exc}"
        finally:
            self.status.running = False

    def _extract(self, doc: dict, extract: ExtractFn, valid: set[str]) -> None:
        self.status.phase = "extracting"
        todo = sorted((t for t, p in doc["posts"].items() if p.get("extracted") is None),
                      key=lambda t: doc["posts"][t]["date"], reverse=True)
        self.status.to_extract = len(todo)
        streak = 0
        for i in range(0, len(todo), CHUNK):
            chunk = [{"topic": t, "company": doc["posts"][t]["company"], "title": doc["posts"][t]["title"],
                      "content": doc["posts"][t]["content"]} for t in todo[i:i + CHUNK]]
            try:
                got = extract(chunk)
                streak = 0
            except Exception as exc:  # CLI missing/slow/bad output: skip this chunk
                self.status.errors += 1
                streak += 1
                if streak >= MAX_ERRORS:
                    self.status.stopped_reason = f"stopped after {streak} failed CLI calls: {exc}"
                    return
                continue
            for c in chunk:
                items = got.get(c["topic"], [])
                doc["posts"][c["topic"]]["extracted"] = [
                    {"slug": it.get("slug") if it.get("slug") in valid else "",
                     "problem": str(it.get("problem", ""))[:200],
                     "follow_ups": [str(f)[:300] for f in it.get("follow_ups") or []][:5],
                     "round": str(it.get("round", ""))[:40]} for it in items][:6]
            self._save(doc)
            self.status.extracted += len(chunk)

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)
