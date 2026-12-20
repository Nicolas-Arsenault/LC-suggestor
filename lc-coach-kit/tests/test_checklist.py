"""Coverage checklist (app/checklist.py + Coach.checklist_*): seed, sync, edits, states, contest misses."""
import json

import pytest
from fastapi.testclient import TestClient

from app import checklist as K
from app.config import ChecklistConfig
from app.main import create_app
from app.service import Coach
from app.store import StoreError
from app.taxonomy import SUBPATTERNS
from test_api import NOW, paths  # noqa: F401  (fixture)
from test_contests import LINK, fields, q


def test_seed_is_the_taxonomy_and_missing_file_is_not_written(tmp_path):
    doc = K.load(tmp_path / "checklist.json")
    assert [i["id"] for i in doc["items"]] == list(SUBPATTERNS) and not (tmp_path / "checklist.json").exists()
    assert all(not i["hidden"] for i in doc["items"])


def test_sync_appends_new_taxonomy_items_and_keeps_yours(tmp_path):
    p = tmp_path / "checklist.json"
    doc = K.seed()
    doc["items"] = [i for i in doc["items"] if i["id"] != "heap/two_heaps"]
    doc["items"][0]["label"] = "Two heaps"                          # you used the label for something else
    K.save(p, doc)
    got = K.load(p)
    assert got["items"][0]["label"] == "Two heaps"
    assert got["items"][-1] == {"id": "heap/two_heaps", "pattern": "heap", "label": "Two heaps (taxonomy)",
                                "hidden": False}


def test_edits_add_rename_hide():
    doc = K.seed()
    K.edit(doc, {"op": "add", "label": "  Heap   of pairs ", "pattern": "heap"})
    heap_ids = [i["id"] for i in doc["items"] if i["pattern"] == "heap"]
    assert heap_ids[-1] == "custom/heap-of-pairs"                   # at the end of its pattern
    K.edit(doc, {"op": "add", "label": "Bit tricks", "pattern": "custom"})
    assert doc["items"][-1]["id"] == "custom/bit-tricks"
    K.edit(doc, {"op": "rename", "id": "heap/top_k", "label": "Top-k"})
    K.edit(doc, {"op": "rename", "id": "heap/top_k", "label": "top-K"})   # same item, other case: fine
    K.edit(doc, {"op": "hide", "id": "heap/lazy_deletion", "hidden": True})
    assert next(i for i in doc["items"] if i["id"] == "heap/lazy_deletion")["hidden"]


@pytest.mark.parametrize("op", [
    {"op": "add", "label": "Two heaps", "pattern": "heap"},          # duplicate label
    {"op": "add", "label": "x", "pattern": "nope"},
    {"op": "add", "label": "x", "pattern": "other"},
    {"op": "add", "label": "", "pattern": "heap"},
    {"op": "add", "label": "!!!", "pattern": "heap"},                # no usable id
    {"op": "add", "label": "x" * 61, "pattern": "heap"},
    {"op": "rename", "id": "heap/top_k", "label": "Two heaps"},
    {"op": "hide", "id": "heap/top_k", "hidden": "yes"},
    {"op": "hide", "id": "heap/top_k", "hidden": True, "extra": 1},
    {"op": "delete", "id": "heap/top_k"},
    "add",
])
def test_bad_edits_rejected(op):
    with pytest.raises(StoreError):
        K.edit(K.seed(), op)


def test_unknown_id_is_a_key_error():
    with pytest.raises(KeyError):
        K.edit(K.seed(), {"op": "hide", "id": "nope/x", "hidden": True})


def test_states_and_summary():
    doc = K.seed()
    doc["items"][2]["hidden"] = True
    ids = [i["id"] for i in doc["items"]]
    solved = {ids[0]: {"a"}, ids[1]: {"a", "b", "c", "d"}, ids[2]: {"z"}}
    v = K.status(doc, solved, {ids[3]: ["Weekly 430"]}, ChecklistConfig(practised_at=4))
    items = v["groups"][0]["items"]
    assert [i["state"] for i in items[:4]] == ["once", "practised", "once", "never"]
    assert items[3]["missed_in_contest"] == ["Weekly 430"]
    total = len(ids)
    assert v["summary"] == {"never": total - 3, "once": 1, "practised": 1, "hidden": 1}   # hidden not counted
    assert K.state_of(3) == "once" and K.state_of(4) == "practised"


def test_validate_rejects_broken_files(tmp_path):
    p = tmp_path / "checklist.json"
    for bad in ({"version": 2, "items": []}, {"version": 1, "items": [{"id": "a"}]}, [1]):
        p.write_text(json.dumps(bad))
        with pytest.raises(StoreError):
            K.load(p)
    p.write_text("{nope")
    with pytest.raises(StoreError):
        K.load(p)


# ---------- service + API ----------

def client(paths):  # noqa: F811
    return TestClient(create_app(coach=Coach(paths, clock=lambda: NOW)))


def item(view, item_id):
    return next(i for g in view["groups"] for i in g["items"] if i["id"] == item_id)


def test_log_and_contests_feed_the_checklist(paths):  # noqa: F811
    c = client(paths)
    for i, topics in enumerate((["Two heaps"], ["Two heaps"], ["Heap"], ["My trick"])):
        c.post("/api/entries", json={"name": f"Problem {i}", "solved": True, "topics": topics})
    c.post("/api/entries", json={"name": "Problem 9", "solved": False, "reason": "pattern", "topics": ["Two heaps"]})
    c.post("/api/entries", json={"name": "Problem 0", "solved": True, "kind": "redo", "topics": ["Two heaps"]})
    v = c.get("/api/checklist").json()
    assert item(v, "heap/two_heaps")["solved"] == 2                 # distinct problems; misses don't count
    assert item(v, "heap/two_heaps")["state"] == "once"
    c.post("/api/checklist", json={"op": "add", "label": "My trick", "pattern": "custom"})
    assert item(c.get("/api/checklist").json(), "custom/my-trick")["solved"] == 1   # typed topic = label
    qs = [q("p200", True, subpatterns=["heap/two_heaps"]), q("p210", subpatterns=["heap/top_k"]),
          q("p220", subpatterns=["heap/top_k"]), q("p230", True)]
    c.post("/api/contests", json=fields(questions=qs))
    v = c.get("/api/checklist").json()
    assert item(v, "heap/two_heaps")["solved"] == 3                 # solved in the contest
    assert item(v, "heap/top_k")["missed_in_contest"] == ["Weekly Contest 530"]   # once per contest
    c.post("/api/entries", json={"name": "P210", "url": LINK.format("p210"), "solved": True, "kind": "redo",
                                 "date": "2026-12-20"})
    c.post("/api/entries", json={"name": "P220", "url": LINK.format("p220"), "solved": True, "kind": "redo",
                                 "date": "2026-12-20"})
    assert item(c.get("/api/checklist").json(), "heap/top_k")["missed_in_contest"] == []   # upsolved


def test_api_edits_persist_and_bad_ones_write_nothing(paths):  # noqa: F811
    c = client(paths)
    r = c.post("/api/checklist", json={"op": "rename", "id": "heap/top_k", "label": "Top-k"})
    assert r.status_code == 200 and item(r.json(), "heap/top_k")["label"] == "Top-k"
    saved = paths.checklist.read_text()
    assert c.post("/api/checklist", json={"op": "rename", "id": "heap/top_k", "label": "Two heaps"}).status_code == 422
    assert c.post("/api/checklist", json={"op": "hide", "id": "nope", "hidden": True}).status_code == 404
    assert paths.checklist.read_text() == saved
    c.post("/api/checklist", json={"op": "hide", "id": "heap/top_k", "hidden": True})
    assert client(paths).get("/api/checklist").json()["summary"]["hidden"] == 1
