"""Low-level-design (OOD) problem bank for OOD mocks, from ashishps1/awesome-low-level-design.

Why (user, 2026-12-08): some loops (Amazon most of all) include an OOD / LLD round, and the user
wants to mock it like the coding round. This repo has the classic problems (parking lot, elevator,
Splitwise, vending machine, …), each with requirements, a class breakdown, the patterns used and a
Python reference design.

Licence: the repo is GPL-3.0. Its content is downloaded at runtime into git-ignored
data/lld_bank.json and never committed or redistributed (same rule as company_freq.json).

Fetching: one GitHub API call (git tree, recursive) to list files, then raw.githubusercontent.com
downloads, which the unauthenticated API limit (60/hour) doesn't count. `python -m app.lld [data_dir]`
builds the bank; ./run.sh builds it when missing.

Each problems/<name>.md is parsed by its sections ("## Requirements", "## Classes, Interfaces and
Enumerations", "## Design Patterns Used"); a missing section becomes empty, never an error. The
Python folder comes from the "Python Implementation" link. Reference files are concatenated
(demo files last) and capped at REF_CHARS.

File: {"source", "license", "fetched", "problems": {id: {title, prompt, requirements[], classes,
       patterns[], reference}}}; id = the .md name (e.g. "parking-lot").
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Callable

from .heat import http_get
from .store import load_json, save_json_atomic

REPO = "ashishps1/awesome-low-level-design"
TREE_URL = f"https://api.github.com/repos/{REPO}/git/trees/main?recursive=1"
RAW = f"https://raw.githubusercontent.com/{REPO}/main/"
REF_CHARS = 12000
LICENSE = "GPL-3.0 (downloaded locally, never redistributed)"

Fetch = Callable[[str, float], bytes]


def sections(md: str) -> dict[str, str]:
    """'## Heading' → body text (headings lower-cased)."""
    out, cur = {}, None
    for line in md.splitlines():
        m = re.match(r"^##\s+(.*?)\s*:?\s*$", line)
        if m:
            cur = m.group(1).lower()
            out[cur] = ""
        elif cur is not None:
            out[cur] += line + "\n"
    return out


def numbered(text: str) -> list[str]:
    """'1. …' / '- …' list items → plain strings (markdown bold removed)."""
    items = [re.sub(r"^\s*(\d+\.|[-*])\s+", "", l).replace("**", "").strip()
             for l in text.splitlines() if re.match(r"^\s*(\d+\.|[-*])\s+", l)]
    return [i for i in items if i]


def parse_problem(pid: str, md: str) -> dict:
    """One problem .md → bank entry (without the reference code)."""
    title_m = re.search(r"^#\s+(.*)$", md, re.M)
    title = re.sub(r"^Design(ing)?\s+(an?\s+|the\s+)?", "", title_m.group(1).strip(), flags=re.I) if title_m else pid
    sec = sections(md)
    classes = next((v for k, v in sec.items() if k.startswith("classes")), "")
    patterns = next((v for k, v in sec.items() if "pattern" in k), "")
    py = re.search(r"\[Python Implementation\]\(\.\./solutions/python/([^/)]+)/?\)", md)
    return {"title": title, "prompt": f"Design {_article(title)}{title}.",
            "requirements": numbered(sec.get("requirements", "")),
            "classes": "\n".join(numbered(classes)), "patterns": numbered(patterns),
            "python_dir": py.group(1) if py else ""}


def _article(title: str) -> str:
    return "an " if title[:1].lower() in "aeiou" else "a "


def reference(files: dict[str, str]) -> str:
    """Python files of one solution → one text, demo files last, capped."""
    order = sorted(files, key=lambda p: ("demo" in p or "main" in p, p))
    text = "\n\n".join(f"# --- {Path(p).name}\n{files[p].strip()}" for p in order)
    return text[:REF_CHARS]


def build(fetch: Fetch = http_get, today: date | None = None) -> dict:
    """Download and parse the whole bank. Raises on a failed tree listing (nothing to build)."""
    tree = json.loads(fetch(TREE_URL, 30))["tree"]
    paths = [t["path"] for t in tree if t.get("type") == "blob"]
    out = {}
    for p in sorted(x for x in paths if x.startswith("problems/") and x.endswith(".md")):
        pid = Path(p).stem
        try:
            entry = parse_problem(pid, fetch(RAW + p, 30).decode("utf-8", "replace"))
        except Exception:
            continue                                   # one bad file never sinks the bank
        files = {}
        if entry["python_dir"]:
            prefix = f"solutions/python/{entry['python_dir']}/"
            for f in (x for x in paths if x.startswith(prefix) and x.endswith(".py")):
                try:
                    files[f] = fetch(RAW + f, 30).decode("utf-8", "replace")
                except Exception:
                    continue
        entry["reference"] = reference(files)
        if entry["requirements"]:                      # unusable for a mock without requirements
            out[pid] = entry
    return {"source": f"https://github.com/{REPO}", "license": LICENSE,
            "fetched": (today or date.today()).isoformat(), "problems": out}


def load(path: Path) -> dict[str, dict]:
    """id → problem; {} when missing or unreadable."""
    if not path.exists():
        return {}
    try:
        return dict(load_json(path).get("problems") or {})
    except Exception:
        return {}


def ensure(path: Path, fetch: Fetch = http_get, log=print) -> int:
    """Build the bank if missing. Returns the problem count (0 on failure: OOD mocks then use
    report questions only)."""
    if path.exists():
        return len(load(path))
    try:
        doc = build(fetch)
    except Exception as exc:
        log(f"OOD problem bank download failed ({exc}); OOD mocks will use interview reports only")
        return 0
    save_json_atomic(path, doc)
    return len(doc["problems"])


def main(argv: list[str] | None = None) -> int:
    from .config import DataPaths
    argv = sys.argv[1:] if argv is None else argv
    paths = DataPaths(Path(argv[0])) if argv and not argv[0].startswith("-") else DataPaths()
    if "--force" in argv and paths.lld_bank.exists():
        paths.lld_bank.unlink()
    n = ensure(paths.lld_bank)
    print(f"{n} OOD problems in {paths.lld_bank}")
    return 0 if n else 1


if __name__ == "__main__":
    raise SystemExit(main())
