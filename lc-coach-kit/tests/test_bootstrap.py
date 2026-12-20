import json

import pytest

from app import bootstrap as b
from app.config import DataPaths

ROWS = [{"Rating": 1500.4 + i, "Title": f"P {i}", "TitleSlug": f"p-{i}", "ID": i} for i in range(600)]


def fake_fetch(_url):
    return json.dumps(ROWS + [{"Title": "broken"}]).encode()


def test_creates_everything_on_a_fresh_dir(tmp_path):
    p = DataPaths(tmp_path / "data")
    created = b.ensure_data(p, fetch=fake_fetch, log=lambda *_: None)
    assert created == ["lc-log.json", "zerotrac_ratings.json"]       # no lc-coach-log.json since 2026-12-19
    assert json.loads(p.log.read_text())["entries"] == [] and not p.coach_log.exists()
    ratings = json.loads(p.ratings.read_text())
    assert len(ratings) == 600 and ratings[0] == {"rating": 1500, "title": "P 0", "slug": "p-0"}


def test_never_overwrites_existing_files(tmp_path):
    p = DataPaths(tmp_path)
    for f in (p.log, p.coach_log, p.ratings):
        f.write_text('"mine"')
    assert b.ensure_data(p, fetch=lambda _: pytest.fail("no download")) == []
    assert all(f.read_text() == '"mine"' for f in (p.log, p.coach_log, p.ratings))


def test_bad_download_fails_clearly_and_writes_no_ratings(tmp_path):
    p = DataPaths(tmp_path)
    with pytest.raises(b.BootstrapError, match="looks wrong"):
        b.ensure_data(p, fetch=lambda _: b"[]", log=lambda *_: None)
    def boom(_):
        raise OSError("offline")
    with pytest.raises(b.BootstrapError, match="offline"):
        b.ensure_data(p, fetch=boom, log=lambda *_: None)
    assert p.log.exists() and not p.ratings.exists()


def test_fresh_setup_boots_the_app(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.service import Coach
    p = DataPaths(tmp_path)
    b.ensure_data(p, fetch=fake_fetch, log=lambda *_: None)
    c = TestClient(create_app(coach=Coach(p)))
    t = c.get("/api/today").json()
    assert t["knight"]["rating"] == 1500 and t["reviews"] == [] and t["level"]["source"] == "start"
    r = c.post("/api/entries", json={"name": "P 3", "solved": False, "reason": "pattern", "time": 30})
    assert r.status_code == 201 and r.json()["scheduled"]                     # a miss is scheduled
