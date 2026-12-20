"""Coverage checklist (user decision 2026-12-19, from the "upgrade prompt"): every subpattern, and
whether you've solved it never, once (1–3 problems) or enough to call it practised (4+).

File: data/checklist.json (git-ignored), written atomically.
    {"version": 1, "items": [{"id": "heap/two_heaps", "pattern": "heap", "label": "Two heaps",
                              "hidden": false}, ...]}
- Seeded from taxonomy.TAXONOMY (100 subpatterns) when the file is missing. Subpatterns added to the
  taxonomy later are appended on load, so the list never falls behind; items are never dropped.
- Editable: add your own item (id "custom/<slug of label>"), rename any item, hide / unhide any item.
  Hidden items don't count in the summary. Labels are unique (case-insensitive).

Counting (`status`, pure; the service gathers the inputs):
- solved[id]  = the distinct problems (slugs) you solved for that item: solved log entries (any solve,
  clean or not) via their subpatterns, plus questions solved in a contest that are tagged with it.
- missed[id]  = contest names where a question tagged with it went unsolved and isn't upsolved yet.
- state: 0 → never, 1 .. practised_at-1 → once, ≥ practised_at → practised (ChecklistConfig).

Failure modes: a malformed file or edit raises StoreError (→ 422); nothing is written.
"""

from __future__ import annotations

import json
from pathlib import Path

from .config import CHECKLIST, ChecklistConfig
from .patterns import PATTERNS, slugify
from .store import StoreError, save_json_atomic
from .taxonomy import TAXONOMY

VERSION = 1
CUSTOM = "custom"                  # pattern key and id prefix of items you add
MAX_LABEL = 60                     # characters
ITEM_KEYS = frozenset({"id", "pattern", "label", "hidden"})
OPS = ("add", "rename", "hide")


def seed() -> dict:
    """The taxonomy as a fresh checklist, in taxonomy order."""
    return {"version": VERSION, "items": [
        {"id": f"{p}/{n}", "pattern": p, "label": label, "hidden": False}
        for p, subs in TAXONOMY.items() for n, label in subs]}


def validate(doc) -> dict:
    """Raise StoreError unless doc is a well-formed checklist; returns it unchanged."""
    if not isinstance(doc, dict) or doc.get("version") != VERSION or not isinstance(doc.get("items"), list):
        raise StoreError("checklist: expected {version: 1, items: [...]}")
    ids, labels = set(), set()
    for it in doc["items"]:
        if not isinstance(it, dict) or set(it) != ITEM_KEYS:
            raise StoreError(f"checklist: item must have exactly {sorted(ITEM_KEYS)}")
        if not all(isinstance(it[k], str) and it[k].strip() for k in ("id", "pattern", "label")):
            raise StoreError("checklist: id, pattern and label must be non-empty text")
        if not isinstance(it["hidden"], bool):
            raise StoreError("checklist: hidden must be true or false")
        if it["id"] in ids or it["label"].lower() in labels:
            raise StoreError(f"checklist: duplicate item {it['label']!r}")
        ids.add(it["id"])
        labels.add(it["label"].lower())
    return doc


def sync(doc: dict) -> tuple[dict, bool]:
    """Append taxonomy subpatterns the file doesn't have yet. Returns (doc, changed).
    A new subpattern whose label you already use for another item gets the suffix " (taxonomy)"."""
    have = {it["id"] for it in doc["items"]}
    labels = {it["label"].lower() for it in doc["items"]}
    changed = False
    for it in seed()["items"]:
        if it["id"] in have:
            continue
        if it["label"].lower() in labels:
            it = {**it, "label": f"{it['label']} (taxonomy)"}
        doc["items"].append(it)
        labels.add(it["label"].lower())
        changed = True
    return doc, changed


def load(path: Path) -> dict:
    """The checklist (seeded when the file is missing), synced with the taxonomy. Not written here."""
    if not path.exists():
        return seed()
    try:
        doc = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise StoreError(f"checklist: can't read {path.name}: {exc}") from exc
    return sync(validate(doc))[0]


def save(path: Path, doc: dict) -> None:
    save_json_atomic(path, validate(doc))


def _label(raw, doc: dict, except_id: str | None = None) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise StoreError("label: required")
    label = " ".join(raw.split())
    if len(label) > MAX_LABEL:
        raise StoreError(f"label: at most {MAX_LABEL} characters")
    if any(it["label"].lower() == label.lower() and it["id"] != except_id for it in doc["items"]):
        raise StoreError(f"label: {label!r} is already on the checklist")
    return label


def _find(doc: dict, item_id) -> dict:
    it = next((x for x in doc["items"] if x["id"] == item_id), None)
    if it is None:
        raise KeyError(item_id)
    return it


def edit(doc: dict, op: dict) -> dict:
    """Apply one edit in place and return the doc.
      {"op": "add", "label": str, "pattern": <pattern key> | "custom"}  → new item at the end of its pattern
      {"op": "rename", "id": str, "label": str}
      {"op": "hide", "id": str, "hidden": bool}
    Raises StoreError on bad input, KeyError for an unknown id."""
    if not isinstance(op, dict) or op.get("op") not in OPS:
        raise StoreError(f"op: one of {', '.join(OPS)}")
    kind = op["op"]
    allowed = {"add": {"op", "label", "pattern"}, "rename": {"op", "id", "label"}, "hide": {"op", "id", "hidden"}}[kind]
    if set(op) != allowed:
        raise StoreError(f"{kind}: expected exactly {sorted(allowed)}")
    if kind == "add":
        pattern = op["pattern"]
        if pattern != CUSTOM and (pattern not in PATTERNS or pattern == "other"):
            raise StoreError("pattern: unknown")
        label = _label(op["label"], doc)
        item_id = f"{CUSTOM}/{slugify(label)}"
        if not slugify(label) or any(x["id"] == item_id for x in doc["items"]):
            raise StoreError(f"label: {label!r} is too close to an existing item")
        last = max((i for i, x in enumerate(doc["items"]) if x["pattern"] == pattern), default=len(doc["items"]) - 1)
        doc["items"].insert(last + 1, {"id": item_id, "pattern": pattern, "label": label, "hidden": False})
    elif kind == "rename":
        it = _find(doc, op["id"])
        it["label"] = _label(op["label"], doc, except_id=it["id"])
    else:
        if not isinstance(op["hidden"], bool):
            raise StoreError("hidden: true or false")
        _find(doc, op["id"])["hidden"] = op["hidden"]
    return validate(doc)


def label_index(doc: dict) -> dict[str, str]:
    """lowercased label → item id, so a log topic typed as a (renamed or custom) label counts."""
    return {it["label"].lower(): it["id"] for it in doc["items"]}


def state_of(n: int, cfg: ChecklistConfig = CHECKLIST) -> str:
    return "never" if n == 0 else "once" if n < cfg.practised_at else "practised"


def status(doc: dict, solved: dict[str, set[str]], missed: dict[str, list[str]],
           cfg: ChecklistConfig = CHECKLIST) -> dict:
    """The checklist view, grouped by pattern in checklist order:
    {summary: {never, once, practised, hidden}, practised_at,
     groups: [{pattern, label, counts: {never, once, practised}, items: [
         {id, label, hidden, custom, solved, state, missed_in_contest: [contest names]}]}]}"""
    groups: dict[str, dict] = {}
    summary = {"never": 0, "once": 0, "practised": 0, "hidden": 0}
    for it in doc["items"]:
        g = groups.setdefault(it["pattern"], {
            "pattern": it["pattern"], "label": "Your own" if it["pattern"] == CUSTOM else PATTERNS.get(it["pattern"], it["pattern"]),
            "counts": {"never": 0, "once": 0, "practised": 0}, "items": []})
        n = len(solved.get(it["id"], ()))
        st = state_of(n, cfg)
        g["items"].append({"id": it["id"], "label": it["label"], "hidden": it["hidden"],
                           "custom": it["id"].startswith(CUSTOM + "/"), "solved": n, "state": st,
                           "missed_in_contest": missed.get(it["id"], [])})
        if it["hidden"]:
            summary["hidden"] += 1
        else:
            summary[st] += 1
            g["counts"][st] += 1
    return {"summary": summary, "practised_at": cfg.practised_at, "groups": list(groups.values())}
