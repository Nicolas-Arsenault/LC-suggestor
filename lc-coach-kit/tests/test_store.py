import json
from datetime import date

import pytest

from app import store
from app.store import StoreError
from conftest import make_entry, make_log


def test_load_valid_log(paths):
    log = store.load_log(paths.log)
    assert [e["id"] for e in log["entries"]] == ["e1", "e2"]


def test_save_round_trip_is_semantically_identical(paths):
    log = store.load_log(paths.log)
    store.save_log(paths.log, log)
    assert store.load_log(paths.log) == log


def test_save_leaves_no_temp_files(paths):
    store.save_log(paths.log, store.load_log(paths.log))
    assert [p.name for p in paths.data_dir.iterdir() if p.name.endswith(".tmp")] == []


def test_invalid_json_raises_store_error(tmp_path):
    bad = tmp_path / "lc-log.json"
    bad.write_text("{not json")
    with pytest.raises(StoreError, match="not valid JSON"):
        store.load_log(bad)


def test_missing_file_raises_store_error(tmp_path):
    with pytest.raises(StoreError, match="not found"):
        store.load_log(tmp_path / "nope.json")


@pytest.mark.parametrize("override, msg", [
    ({"kind": "bogus"}, "kind"),
    ({"reason": "lazy"}, "reason"),
    ({"wrong": -1}, "wrong"),
    ({"wrong": True}, "wrong"),  # bool is an int subclass
    ({"solved": "yes"}, "solved"),
    ({"topics": "Greedy"}, "topics"),
    ({"id": ""}, "id"),
])
def test_invalid_entry_rejected(override, msg):
    with pytest.raises(StoreError, match=msg):
        store.validate_entry(make_entry(**override))


def test_extra_or_missing_key_rejected():
    e = make_entry()
    e["pattern"] = "greedy"
    with pytest.raises(StoreError, match="extra"):
        store.validate_entry(e)
    e = make_entry()
    del e["note"]
    with pytest.raises(StoreError, match="missing"):
        store.validate_entry(e)


def test_duplicate_ids_rejected():
    with pytest.raises(StoreError, match="duplicate"):
        store.validate_log(make_log([make_entry(), make_entry()]))


def test_invalid_log_is_never_written(paths):
    before = paths.log.read_text()
    with pytest.raises(StoreError):
        store.save_log(paths.log, make_log([make_entry(kind="bogus")]))
    assert paths.log.read_text() == before


def test_unserializable_data_leaves_original_intact(paths):
    before = paths.log.read_text()
    with pytest.raises(TypeError):
        store.save_json_atomic(paths.log, {"x": object()})
    assert paths.log.read_text() == before
    assert not any(p.name.endswith(".tmp") for p in paths.data_dir.iterdir())


def test_save_preserves_file_permissions(paths):
    paths.log.chmod(0o644)
    store.save_log(paths.log, store.load_log(paths.log))
    assert paths.log.stat().st_mode & 0o777 == 0o644


def test_backup_of_missing_log_raises_store_error(tmp_path):
    with pytest.raises(StoreError, match="cannot back up"):
        store.ensure_backup(tmp_path / "missing.json", tmp_path / "backups")


def test_backup_created_once_per_day(paths):
    day = date(2026, 12, 7)
    first = store.ensure_backup(paths.log, paths.backups, day)
    assert first is not None and first.name == "lc-log.2026-12-07.json"
    assert json.loads(first.read_text()) == json.loads(paths.log.read_text())
    assert store.ensure_backup(paths.log, paths.backups, day) is None
    assert store.ensure_backup(paths.log, paths.backups, date(2026, 12, 8)) is not None


def test_merge_import_dedupes_by_id_and_incoming_wins():
    existing = make_log([make_entry(id="a", ts=1), make_entry(id="b", ts=2)])
    incoming = make_log([make_entry(id="b", ts=2, note="edited"), make_entry(id="c", ts=0)])
    merged, report = store.merge_import(existing, incoming)
    assert [e["id"] for e in merged["entries"]] == ["c", "a", "b"]  # sorted by ts
    assert merged["entries"][2]["note"] == "edited"
    assert report == {"added": 1, "updated": 1, "unchanged": 0}


def test_merge_import_is_idempotent_and_never_deletes():
    existing = make_log([make_entry(id="a"), make_entry(id="b", ts=5)])
    merged, report = store.merge_import(existing, make_log([make_entry(id="a")]))
    assert {e["id"] for e in merged["entries"]} == {"a", "b"}
    assert report == {"added": 0, "updated": 0, "unchanged": 1}


def test_merge_import_does_not_mutate_inputs():
    existing = make_log([make_entry(id="a")])
    snapshot = json.dumps(existing)
    store.merge_import(existing, make_log([make_entry(id="a", note="x")]))
    assert json.dumps(existing) == snapshot


def test_example_log_is_valid():
    from app.config import DEFAULT_DATA_DIR
    log = store.load_log(DEFAULT_DATA_DIR / "lc-log.example.json")
    assert log["entries"] == []


# --- real-data sanity (skipped on a public clone) ---

def test_real_log_loads_all_entries(real_data_dir):
    log = store.load_log(real_data_dir.log)
    assert len(log["entries"]) >= 62
    store.save_log(real_data_dir.log, log)
    assert store.load_log(real_data_dir.log) == log


def test_backup_keeps_original_extension(tmp_path):
    md = tmp_path / "lc-coach-log.md"
    md.write_text("# hand-written")
    out = store.ensure_backup(md, tmp_path / "backups", date(2026, 12, 7))
    assert out.name == "lc-coach-log.2026-12-07.md" and out.read_text() == "# hand-written"
