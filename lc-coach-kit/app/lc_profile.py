"""Import the problems you've solved on LeetCode (user decision 2026-12-08), as LIGHT evidence.

Why: your log only covers practice since the app; years of earlier solves say which patterns you've
already touched. They carry no time / wrong / hint / felt, so they count much less (skill.py,
SkillConfig.import_*) and never count toward coverage, passing, the band raise or batch exclusions.

Endpoint (LeetCode has no official API docs; this is what leetcode.com/progress uses):
    POST https://leetcode.com/graphql
    userProgressQuestionList(filters: {skip, limit, questionStatus: SOLVED})
      { totalNum questions { titleSlug title difficulty lastSubmittedAt } }
Checked 2026-12-08: the schema accepts these fields; without a login it returns null, so it needs
your session. The older GET /api/problems/all/ returns 403 to scripts, so there's no fallback.

Credentials: the LEETCODE_SESSION and csrftoken cookies, pasted per import. They are passed as
arguments to the job, sent ONLY to leetcode.com, and never written to disk, status, errors or logs.

Output: data/lc_solved.json = {"fetched": date, "solved": {slug: {"ts": epoch ms | null}}}. One
record per slug (newest ts wins); a re-import merges with the existing file.
"""

from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

from .store import load_json, save_json_atomic
from .tags import GRAPHQL_URL, USER_AGENT, PostJSON, TagFetchError, urllib_post_json

QUERY = ("query q($filters: UserProgressQuestionListInput) { userProgressQuestionList(filters: $filters) "
         "{ totalNum questions { titleSlug title difficulty lastSubmittedAt } } }")
PAGE = 100
EXPIRED = "session expired or blocked: copy fresh LEETCODE_SESSION and csrftoken cookies"


class ProfileImportError(Exception):
    """A fatal import error. The message never contains the credentials."""


def parse_ts(value) -> int | None:
    """lastSubmittedAt → epoch ms. Accepts epoch seconds/ms (int or numeric string) or ISO-8601;
    anything else → None (the solve then counts as old, skill.py)."""
    if value in (None, ""):
        return None
    try:
        n = float(value)
        return int(n if n > 1e11 else n * 1000)
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def headers(session: str, csrf: str) -> dict:
    return {"Content-Type": "application/json", "User-Agent": USER_AGENT,
            "Referer": "https://leetcode.com/progress/", "x-csrftoken": csrf,
            "Cookie": f"LEETCODE_SESSION={session}; csrftoken={csrf}"}


def fetch_page(skip: int, session: str, csrf: str, post: PostJSON = urllib_post_json,
               timeout: float = 20) -> tuple[int, list[dict]]:
    """(totalNum, questions) for one page. Raises ProfileImportError when not logged in / blocked."""
    body = {"query": QUERY, "variables": {"filters": {"skip": skip, "limit": PAGE, "questionStatus": "SOLVED"}}}
    try:
        data = post(GRAPHQL_URL, body, headers(session, csrf), timeout)
    except TagFetchError as exc:
        code = str(exc)
        raise ProfileImportError(EXPIRED if any(c in code for c in ("401", "403", "429")) else code) from None
    if data.get("errors"):
        raise ProfileImportError(f"LeetCode returned an error: {str(data['errors'])[:200]}")
    res = (data.get("data") or {}).get("userProgressQuestionList")
    if res is None:
        raise ProfileImportError(EXPIRED)  # anonymous → null (checked 2026-12-08)
    return int(res.get("totalNum") or 0), list(res.get("questions") or [])


def load(path: Path) -> dict:
    return load_json(path) if path.exists() else {"fetched": None, "solved": {}}


def merge(old: dict[str, dict], new: dict[str, dict]) -> dict[str, dict]:
    """Union by slug; the newest known ts wins (None loses to any date)."""
    out = dict(old)
    for slug, rec in new.items():
        cur = out.get(slug)
        if cur is None or (rec.get("ts") or 0) > (cur.get("ts") or 0):
            out[slug] = rec
    return out


@dataclass
class ImportStatus:
    running: bool = False
    total: int = 0          # totalNum reported by LeetCode
    done: int = 0           # questions received so far
    imported: int = 0       # distinct slugs in data/lc_solved.json after the last save
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ProfileImporter:
    """One background import at a time. `post`/`sleep` are injectable for tests."""

    path: Path
    delay: float = 1.0
    post: PostJSON = urllib_post_json
    sleep: Callable[[float], None] = time.sleep
    today: Callable[[], date] = date.today
    on_done: Callable[[], object] | None = None   # e.g. classify the newly imported problems
    status: ImportStatus = field(default_factory=ImportStatus)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _thread: threading.Thread | None = None

    def start(self, session: str, csrf: str, background: bool = True) -> bool:
        """Start an import with these cookies. False if one is already running."""
        if not session.strip() or not csrf.strip():
            raise ProfileImportError("paste both LEETCODE_SESSION and csrftoken")
        with self._lock:
            if self.status.running:
                return False
            self.status = ImportStatus(running=True, imported=len(load(self.path)["solved"]))
        args = (session.strip(), csrf.strip())
        if background:
            self._thread = threading.Thread(target=self._run, args=args, daemon=True)
            self._thread.start()
        else:
            self._run(*args)
        return True

    def _run(self, session: str, csrf: str) -> None:
        got: dict[str, dict] = {}
        try:
            skip = 0
            while True:
                if skip:
                    self.sleep(self.delay)
                total, qs = fetch_page(skip, session, csrf, self.post)
                self.status.total = total
                for q in qs:
                    slug = q.get("titleSlug")
                    if slug:
                        got = merge(got, {slug: {"ts": parse_ts(q.get("lastSubmittedAt"))}})
                self.status.done += len(qs)
                skip += PAGE
                if not qs or skip >= total:
                    break
        except ProfileImportError as exc:
            self.status.error = str(exc)
        except Exception as exc:  # never leak credentials: report the type only
            self.status.error = f"import failed ({type(exc).__name__})"
        finally:
            if got:
                with self._lock:
                    doc = load(self.path)
                    doc = {"fetched": self.today().isoformat(), "solved": merge(doc["solved"], got)}
                    save_json_atomic(self.path, doc)
                    self.status.imported = len(doc["solved"])
            self.status.running = False
            if got and self.on_done:
                try:
                    self.on_done()
                except Exception:  # best effort; the import itself succeeded
                    pass

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)
