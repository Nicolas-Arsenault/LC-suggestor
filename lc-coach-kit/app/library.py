"""Append user-confirmed reframes to data/recognition_library.md.

Only called after the user clicks "Add to library" on a debrief (never automatically).
The new bullet goes at the END of the "## Signal → reframe" section (before the next "## "
heading), so the document's structure is kept. If the file or section doesn't exist (e.g. a
fresh public clone), it is created. Writes are atomic (temp file + os.replace).
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

SECTION = "## Signal → reframe"
MAX_LEN = 500


def clean_reframe(text: str) -> str:
    """One line, trimmed, leading bullet removed, length-capped. Raises ValueError if empty."""
    # strip a leading list marker ("- " / "* ") only — NOT the "**" that opens bold text
    line = re.sub(r"^[-*]\s+", "", " ".join(text.split())).strip()
    if line in ("-", "*"):
        line = ""
    if not line:
        raise ValueError("reframe text is empty")
    if len(line) > MAX_LEN:
        raise ValueError(f"reframe is longer than {MAX_LEN} characters")
    return line


def append_reframe(path: Path, text: str) -> str:
    """Insert `- <text>` at the end of the Signal → reframe section. Returns the inserted line.

    Duplicate lines (exact, case-insensitive) are not added twice — returns the existing line.
    """
    bullet = f"- {clean_reframe(text)}"
    doc = path.read_text(encoding="utf-8") if path.exists() else "# Recognition Library\n"
    lines = doc.splitlines()
    if any(l.strip().lower() == bullet.lower() for l in lines):
        return bullet
    if SECTION not in lines:
        lines += ["", SECTION, bullet]
    else:
        start = lines.index(SECTION)
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        insert_at = end
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1  # keep the blank line(s) before the next heading
        lines.insert(insert_at, bullet)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".lib.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        os.chmod(tmp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return bullet
