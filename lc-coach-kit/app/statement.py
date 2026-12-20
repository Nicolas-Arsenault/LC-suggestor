"""Problem statement + Python starter from LeetCode, for mock problems not in LeetCodeDataset.

Why (user, 2026-12-08): mocks must draw from the same problems as batches, including design problems
(LRU Cache, Find Median from Data Stream, …) and premium ones (the user has LeetCode Premium).
LeetCodeDataset has none of the design problems, so those statements come from here.

Source: LeetCode's public GraphQL (no official docs; what the problem page uses, checked 2026-12-08
without a login):
    question(titleSlug) { isPaidOnly content codeSnippets { langSlug code } }
- Free problems: HTML statement + the python3 starter.
- Premium problems: content and snippets are null without a login. We never send the user's
  session (it is never stored, see lc_profile.py), so a premium statement is None: the Mock page
  links to the problem (the user reads it on LeetCode with their Premium account) and the
  interviewer works from Claude's knowledge of the problem.
No hidden tests exist for these problems: the report says so and correctness is judged by reading
the code.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser

from .tags import GRAPHQL_URL, USER_AGENT, PostJSON, urllib_post_json

QUERY = "query q($titleSlug: String!) { question(titleSlug: $titleSlug) { isPaidOnly content codeSnippets { langSlug code } } }"


@dataclass(frozen=True)
class Statement:
    text: str | None        # None: premium (or unavailable) → read it on LeetCode
    starter: str
    paid: bool


class _Text(HTMLParser):
    """LeetCode statement HTML → readable plain text (paragraphs, lists, <pre> kept, x<sup>2</sup> → x^2)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.pre = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "div", "br", "pre", "ul", "ol"):
            self.out.append("\n")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag == "sup":
            self.out.append("^")
        if tag == "pre":
            self.pre += 1

    def handle_endtag(self, tag):
        if tag == "pre":
            self.pre -= 1
        if tag in ("p", "pre", "ul", "ol"):
            self.out.append("\n")

    def handle_data(self, data):
        self.out.append(data if self.pre else re.sub(r"\s+", " ", data))


def html_to_text(raw: str) -> str:
    p = _Text()
    p.feed(raw)
    text = html.unescape("".join(p.out)).replace("\xa0", " ")
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", "\n".join(line.rstrip() for line in text.splitlines())).strip()


def fetch(slug: str, post: PostJSON = urllib_post_json) -> Statement:
    """One request. Raises TagFetchError (tags.py) on HTTP errors; the caller decides the fallback."""
    headers = {"Content-Type": "application/json", "Referer": f"https://leetcode.com/problems/{slug}/",
               "User-Agent": USER_AGENT}
    q = (post(GRAPHQL_URL, {"query": QUERY, "variables": {"titleSlug": slug}}, headers, 30).get("data") or {}).get("question") or {}
    py = next((c["code"] for c in q.get("codeSnippets") or [] if c.get("langSlug") == "python3"), "")
    content = q.get("content")
    return Statement(html_to_text(content) if content else None, py, bool(q.get("isPaidOnly")))
