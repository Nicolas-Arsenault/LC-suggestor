"""Real interview reports: which problems big tech asked, and the follow-ups (LeetCode Discuss).

Why (user, 2026-12-08): mocks should use problems asked in past interviews AND the follow-ups that
were asked. The company-frequency data (heat.py) says which problems were asked, but not the follow-ups.

Source: LeetCode Discuss (no official API docs; what leetcode.com/discuss uses, checked
2026-12-08 without a login):
    ugcArticleDiscussionArticles(orderBy: MOST_RECENT, keywords: [""], tagSlugs: ["interview"],
                                 skip, first) { totalNum edges { node { title topicId createdAt tags } } }
    ugcArticleDiscussionArticle(topicId) { content }
Each listing returns at most 3,000 posts, so the miner reads several (user, 2026-12-08: "as many
interview reports as possible"): the `interview` tag (≈ 7.5 months back) plus every company's own
tag (COMPANY_TAGS; e.g. `google` reaches 2024-05, `facebook` 2022), up to max_age_days (365).
Probed 2026-12-08: the `meta` tag returns unrelated contest posts, so Meta is listed via `facebook`.
Tag filtering isn't trusted: a post is kept only when a big-tech company (HeatConfig.companies,
Meta also as "facebook") appears as a word in its tag slugs/names or title. A refresh stops each
listing at its first page with stored posts and no new big-tech ones.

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
MAX_POSTS = 3000            # the API's cap per listing
CONTENT_CHARS = 4000
CHUNK = 8                   # posts per CLI call
MAX_ERRORS = 3
BOOST_DAYS = 180            # reports this recent boost a mock pick; older ones still give follow-ups
ALIASES = {"Meta": ("meta", "facebook")}
# Discuss tag slug per company (probed 2026-12-08); a slug that doesn't exist only costs requests,
# since posts are filtered client-side anyway.
COMPANY_TAGS = {"Meta": "facebook", "Adobe": "adobe-2"}

ExtractFn = Callable[[list[dict]], dict[str, list[dict]]]
# Per-post results, one per extraction pass; None = not read yet by that pass.
RESULT_KEYS = ("extracted", "lld")
# OOD / LLD rounds (user, 2026-12-08): posts mentioning one get a second pass (llm.extract_lld_reports).
LLD_RE = re.compile(r"\b(lld|low[- ]level design|ood|object[- ]oriented design|machine coding|"
                    r"class design|design (?:a|an|the) [a-z]+ (?:system|service|machine|lot|game|library|framework))\b", re.I)


def mentions_lld(post: dict) -> bool:
    return bool(LLD_RE.search(post.get("title", "") + " " + post.get("content", "")))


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


def sources(companies: tuple[str, ...]) -> list[str]:
    """Tag slugs to list: the shared `interview` tag, then each company's."""
    return ["interview"] + [COMPANY_TAGS.get(c, c.lower()) for c in companies]


def quality(doc: dict, today: date) -> dict:
    """How useful the mined data is: per company, coding questions found, mapped to a LeetCode slug."""
    posts = doc.get("posts", {})
    done = [p for p in posts.values() if p.get("extracted") is not None]
    coding = [p for p in done if p["extracted"]]
    items = [i for p in coding for i in p["extracted"]]
    mapped = [i for i in items if i.get("slug")]
    per = {}
    for p in posts.values():
        c = per.setdefault(p["company"], {"posts": 0, "coding": 0, "mapped": 0})
        c["posts"] += 1
        c["coding"] += bool(p.get("extracted"))
        c["mapped"] += sum(1 for i in p.get("extracted") or [] if i.get("slug"))
    dates = sorted(p["date"] for p in posts.values())
    recent = sum(1 for p in posts.values() if (today - date.fromisoformat(p["date"])).days <= BOOST_DAYS)
    lld_posts = [p for p in posts.values() if mentions_lld(p)]
    lld_items = [i for p in lld_posts for i in p.get("lld") or []]
    return {"lld": {"posts": len(lld_posts), "read": sum(1 for p in lld_posts if p.get("lld") is not None),
                    "questions": len(lld_items), "in_bank": sum(1 for i in lld_items if i.get("bank_id")),
                    "with_followups": sum(1 for i in lld_items if i.get("follow_ups"))},
            "posts": len(posts), "extracted": len(done), "with_coding": len(coding),
            "questions": len(items), "mapped": len(mapped),
            "with_followups": sum(1 for i in items if i.get("follow_ups")),
            "problems": len({i["slug"] for i in mapped}), "recent_posts": recent,
            "range": [dates[0], dates[-1]] if dates else None,
            "per_company": dict(sorted(per.items(), key=lambda kv: -kv[1]["posts"]))}


def load(path: Path) -> dict:
    return load_json(path) if path.exists() else {"fetched": None, "posts": {}}


def recent_count(reps: list[dict], today: date, company: str = "") -> int:
    """Reports within BOOST_DAYS (and of `company` when given): what boosts a mock pick."""
    return sum(1 for r in reps if (not company or r["company"] == company)
               and (today - date.fromisoformat(r["date"])).days <= BOOST_DAYS)


def lld_questions(doc: dict) -> list[dict]:
    """Every OOD question reported: [{title, bank_id, company, date, requirements, follow_ups, topic}]."""
    out = []
    for tid, p in doc.get("posts", {}).items():
        for it in p.get("lld") or []:
            out.append({**it, "company": p["company"], "date": p["date"], "topic": tid})
    return sorted(out, key=lambda r: r["date"], reverse=True)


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
    source: str = ""         # the tag being listed
    listed: int = 0
    fetched: int = 0
    to_fetch: int = 0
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
    max_age_days: int = 365
    delay: float = 1.0
    post: PostJSON = urllib_post_json
    sleep: Callable[[float], None] = time.sleep
    today: Callable[[], date] = date.today
    status: MineStatus = field(default_factory=MineStatus)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _thread: threading.Thread | None = None

    def start(self, extract: ExtractFn | None, valid_slugs: set[str], background: bool = True,
              extract_lld: ExtractFn | None = None, bank_ids: set[str] | None = None) -> bool:
        """List new posts, fetch their content, then extract with `extract` and (for posts that
        mention an OOD/LLD round) `extract_lld`. None = skip that pass (e.g. no CLI)."""
        with self._lock:
            if self.status.running:
                return False
            self.status = MineStatus(running=True)
        args = (extract, valid_slugs, extract_lld, bank_ids or set())
        if background:
            self._thread = threading.Thread(target=self._run, args=args, daemon=True)
            self._thread.start()
        else:
            self._run(*args)
        return True

    def _save(self, doc: dict) -> None:
        """Merge into the file as it is NOW, never overwrite it: another miner (the app's weekly job
        and a manual run) may have added posts or extractions since this one loaded it."""
        with self._lock:
            cur = load(self.path)
            for tid in set(doc["posts"]) | set(cur["posts"]):
                mine, theirs = doc["posts"].get(tid), cur["posts"].get(tid)
                if mine is None or theirs is None:
                    cur["posts"][tid] = doc["posts"][tid] = mine or theirs
                    continue
                for key in RESULT_KEYS:                  # a finished result (not None) wins, per pass
                    if theirs.get(key) is None and mine.get(key) is not None:
                        theirs[key] = mine[key]
                    elif mine.get(key) is None and theirs.get(key) is not None:
                        mine[key] = theirs[key]
            cur["fetched"] = max(filter(None, [cur.get("fetched"), doc.get("fetched")]), default=None)
            save_json_atomic(self.path, cur)

    def _list(self, known: set[str]) -> list[dict]:
        """New big-tech posts from every source (see module doc), deduped by topic id."""
        out: dict[str, dict] = {}
        for tag in sources(self.companies):
            self.status.source = tag
            self._list_one(tag, known, out)
        return sorted(out.values(), key=lambda p: p["date"], reverse=True)

    def _list_one(self, tag: str, known: set[str], out: dict[str, dict]) -> None:
        """One listing, newest first, until max age, its 3,000 cap, or a page of only stored posts."""
        skip = 0
        while skip < MAX_POSTS:
            self.sleep(self.delay)
            data = self.post(GRAPHQL_URL, {"query": LIST_QUERY, "variables": {
                "orderBy": "MOST_RECENT", "keywords": [""], "tagSlugs": [tag], "skip": skip, "first": PAGE}},
                headers(), 30)
            edges = ((data.get("data") or {}).get("ugcArticleDiscussionArticles") or {}).get("edges") or []
            if not edges:
                return
            old, hits, new = False, 0, 0
            for e in edges:
                n = e["node"]
                d = datetime.fromisoformat(n["createdAt"]).date()
                if (self.today() - d).days > self.max_age_days:
                    old = True          # newest first: everything after is older (pinned posts aside)
                    continue
                tid = str(n["topicId"])
                if tid in known:
                    hits += 1
                    continue
                c = company_of(n, self.companies)
                if c and tid not in out:
                    out[tid] = {"topic": tid, "title": n["title"], "company": c, "date": d.isoformat()}
                    new += 1
            self.status.listed = len(out)
            # Refresh: a page with stored posts and nothing new means we've reached last run's region.
            # (Non-big-tech posts are never stored, so they can't signal that.)
            if old or (hits and not new):
                return
            skip += PAGE

    def _run(self, extract: ExtractFn | None, valid: set[str], extract_lld: ExtractFn | None = None,
             bank_ids: set[str] = frozenset()) -> None:
        try:
            doc = load(self.path)
            self.status.phase = "listing"
            new = self._list(set(doc["posts"]))
            self.status.phase = "fetching"
            self.status.to_fetch = len(new)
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
            if extract_lld is not None and not self.status.stopped_reason:
                self._extract_lld(doc, extract_lld, bank_ids)
        except TagFetchError as exc:
            self.status.stopped_reason = f"stopped: {exc}"
        except Exception as exc:   # network / bad JSON: record it; stored posts are kept for the next run
            self.status.stopped_reason = f"stopped: {type(exc).__name__}: {exc}"[:300]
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
                      "content": doc["posts"][t]["content"]} for t in todo[i:i + CHUNK]
                     if doc["posts"][t].get("extracted") is None]     # another miner may have done it
            if not chunk:
                continue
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

    def _extract_lld(self, doc: dict, extract: ExtractFn, bank_ids: set[str]) -> None:
        """Second pass: OOD/LLD questions, requirements asked and follow-ups, for posts that mention
        such a round. Same checkpointing as _extract (saved per chunk; `lld: null` = unread)."""
        self.status.phase = "extracting OOD"
        todo = sorted((t for t, p in doc["posts"].items() if p.get("lld") is None and mentions_lld(p)),
                      key=lambda t: doc["posts"][t]["date"], reverse=True)
        self.status.to_extract, self.status.extracted = len(todo), 0
        streak = 0
        for i in range(0, len(todo), CHUNK):
            chunk = [{"topic": t, "company": doc["posts"][t]["company"], "title": doc["posts"][t]["title"],
                      "content": doc["posts"][t]["content"]} for t in todo[i:i + CHUNK]
                     if doc["posts"][t].get("lld") is None]
            if not chunk:
                continue
            try:
                got = extract(chunk)
                streak = 0
            except Exception as exc:
                self.status.errors += 1
                streak += 1
                if streak >= MAX_ERRORS:
                    self.status.stopped_reason = f"stopped after {streak} failed CLI calls: {exc}"
                    return
                continue
            for c in chunk:
                doc["posts"][c["topic"]]["lld"] = [
                    {"title": str(it.get("title", ""))[:120],
                     "bank_id": it.get("bank_id") if it.get("bank_id") in bank_ids else "",
                     "requirements": [str(r)[:200] for r in it.get("requirements") or []][:8],
                     "follow_ups": [str(f)[:300] for f in it.get("follow_ups") or []][:5],
                     "round": str(it.get("round", ""))[:40]} for it in got.get(c["topic"], [])][:3]
            self._save(doc)
            self.status.extracted += len(chunk)

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)


def main(argv: list[str] | None = None) -> int:
    """`python -m app.reports [data_dir]`: resume mining in the foreground (list new posts, fetch,
    then extract every unread post with the Claude CLI), printing progress. Safe to stop any time
    (Ctrl-C): each batch of CHUNK posts is saved as soon as it's read, so a rerun continues where
    this one stopped. Don't run it while ./run.sh is mining too (saves merge, but CLI calls double)."""
    import json
    import sys
    from .config import DataPaths
    from .llm import ClaudeCLI
    from .service import Coach

    argv = sys.argv[1:] if argv is None else argv
    coach = Coach(DataPaths(Path(argv[0])) if argv else DataPaths(), cli=ClaudeCLI())
    if not coach.llm_available():
        print("the Claude Code CLI isn't available: posts can be fetched but not read")
    coach.start_report_mining()
    try:
        last = None
        while coach.report_miner.status.running:
            s = coach.report_miner.status
            cur = (s.phase, s.source, s.fetched, s.extracted)
            if cur != last:
                print(f"\r{s.phase} {s.source}: listed {s.listed}, fetched {s.fetched}/{s.to_fetch}, "
                      f"read {s.extracted}/{s.to_extract}", end="", flush=True)
                last = cur
            time.sleep(5)
    except KeyboardInterrupt:
        print("\nstopped: progress up to the last saved batch is kept; rerun to continue")
        return 130
    print("\n" + (coach.report_miner.status.stopped_reason or "done"))
    q = quality(load(coach.paths.interview_reports), coach.today())
    q.pop("per_company")
    print(json.dumps(q))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
