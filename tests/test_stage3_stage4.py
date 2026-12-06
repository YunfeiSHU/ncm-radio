"""阶段 3/4 测试：纯 Python weapi/eapi 客户端、DPAPI 会话加密、数据迁移与设置接口。"""

from __future__ import annotations

import json
import sys
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.adapters.ncm_adapter import NCMAdapter
from app.adapters.ncm_client import NcmWebClient, eapi_encrypt, weapi_encrypt
from app.config import load_config
from app.dpapi import protect_text, unprotect_text
from app.main import create_app
from desktop.paths import migrate_legacy_data


def test_weapi_and_eapi_encryption():
    w = weapi_encrypt({"uid": "123", "limit": 10})
    assert set(w.keys()) == {"params", "encSecKey"}
    assert len(w["encSecKey"]) == 256
    assert int(w["encSecKey"], 16) > 0

    e = eapi_encrypt("/api/song/enhance/player/url/v1", {"ids": "[123]", "level": "exhigh"})
    assert set(e.keys()) == {"params"}
    assert len(e["params"]) % 32 == 0
    assert e["params"] == e["params"].upper()


def test_ncm_web_client_direct_dispatch(db, config, tmp_path, monkeypatch):
    config["data_source"]["mode"] = "ncm"
    config["data_source"]["ncm_transport"] = "direct"
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(db, config)

    posted: list[str] = []

    def fake_post(url, data=None, headers=None, timeout=10):
        posted.append(url)
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "/weapi/w/nuser/account/get" in url:
            resp.json.return_value = {"code": 200, "profile": {"userId": 7788, "nickname": "DirectUser"}}
        elif "/weapi/v6/playlist/detail" in url:
            resp.json.return_value = {"code": 200, "playlist": {"trackIds": [{"id": 1001}, {"id": 1002}]}}
        elif "/weapi/v3/song/detail" in url:
            resp.json.return_value = {"code": 200, "songs": [{"id": 1001, "name": "Song A"}]}
        elif "/eapi/song/enhance/player/url/v1" in url:
            resp.json.return_value = {"code": 200, "data": [{"id": 1001, "url": "https://cdn.example/a.mp3"}]}
        else:
            resp.json.return_value = {"code": 200}
        return resp

    monkeypatch.setattr(adapter.http, "post", fake_post)
    adapter.http.cookies.set("MUSIC_U", "secret_token")
    status = adapter.login_status()
    assert status["logged_in"] is True
    assert status["nickname"] == "DirectUser"

    pl = adapter.web_client.call("/playlist/track/all", {"id": 99, "limit": 10})
    assert len(pl["songs"]) == 1 and pl["songs"][0]["name"] == "Song A"

    url_res = adapter.get_song_url("1001")
    assert url_res["ok"] is True and url_res["url"] == "https://cdn.example/a.mp3"
    assert any("interface3.music.163.com/eapi/song/enhance/player/url/v1" in u for u in posted)

    assert adapter.web_client.call("/song/like", {"id": "1001", "like": "true"})["code"] == 200
    assert adapter.web_client.call("/fm_trash", {"id": "1001"})["code"] == 200
    assert any("/weapi/song/like" in u for u in posted)
    assert any("/weapi/v1/radio/trash/add" in u for u in posted)


def test_dpapi_session_encryption_and_legacy_compat(db, config, tmp_path):
    plain = "MUSIC_U=deadbeef1234; __csrf=cafe"
    enc = protect_text(plain)
    if sys.platform == "win32":
        assert enc.startswith("dpapi:")
        assert "deadbeef1234" not in enc
    assert unprotect_text(enc) == plain
    assert unprotect_text("MUSIC_U=legacy_plain") == "MUSIC_U=legacy_plain"

    sess_file = tmp_path / "session.json"
    config["data_source"]["session_file"] = str(sess_file)
    adapter = NCMAdapter(db, config)
    adapter.user = {"user_id": "42", "nickname": "Cipher", "auth_mode": "cookie"}
    adapter._save_session(plain)

    raw = json.loads(sess_file.read_text(encoding="utf-8"))
    assert "cookie" not in raw
    assert raw["cookie_enc"]
    if sys.platform == "win32":
        assert raw["cookie_enc"].startswith("dpapi:")

    reloaded = NCMAdapter(db, config)
    assert reloaded.http.cookies.get("MUSIC_U") == "deadbeef1234"


def test_migrate_legacy_data(tmp_path):
    legacy = tmp_path / "legacy"
    (legacy / "data").mkdir(parents=True)
    (legacy / "data" / "music_rec.db").write_bytes(b"SQLite format 3\x00dummy")
    (legacy / "data" / "session.json").write_text(
        json.dumps({"cookie": "MUSIC_U=old_plain", "user_id": "99", "auth_mode": "cookie"}),
        encoding="utf-8",
    )

    target = tmp_path / "appdata"
    res = migrate_legacy_data(legacy, target)
    assert res["db_migrated"] is True
    assert res["session_migrated"] is True
    assert (target / "data" / "music_rec.db").is_file()

    migrated_sess = json.loads((target / "data" / "session.json").read_text(encoding="utf-8"))
    if sys.platform == "win32":
        assert res["cookie_encrypted"] is True
        assert "cookie" not in migrated_sess
        assert unprotect_text(migrated_sess["cookie_enc"]) == "MUSIC_U=old_plain"


def test_settings_api_persists_user_config(db, config, tmp_path, monkeypatch):
    monkeypatch.setenv("NCM_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NCM_CONFIG", raising=False)
    monkeypatch.delenv("NCM_MODE", raising=False)

    app = create_app(db=db, config=config, auto_seed=False)
    with TestClient(app) as client:
        r0 = client.get("/api/settings")
        assert r0.status_code == 200
        r1 = client.post(
            "/api/settings",
            json={"mode": "local_dir", "max_per_artist": 3, "rediscover_min_age_days": 90},
        )
        assert r1.status_code == 200
        s = r1.json()["settings"]
        assert s["mode"] == "local_dir"
        assert "ncm_play_scheme" not in s
        assert s["max_per_artist"] == 3
        assert s["rediscover_min_age_days"] == 90

    reloaded = load_config()
    assert reloaded["data_source"]["mode"] == "local_dir"
    assert reloaded["recommend"]["max_per_artist"] == 3


def test_cover_url_extraction_and_db_migration(tmp_path):
    import sqlite3
    from app.adapters.ncm_adapter import _song_from_track
    from app.db import Database

    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    conn.execute(
        """
        CREATE TABLE songs (
            song_id TEXT PRIMARY KEY, name TEXT NOT NULL, artist_ids TEXT NOT NULL DEFAULT '[]',
            artist_names TEXT NOT NULL DEFAULT '[]', album_name TEXT NOT NULL DEFAULT '',
            publish_year INTEGER, duration_ms INTEGER NOT NULL DEFAULT 0,
            tags TEXT NOT NULL DEFAULT '[]', popularity REAL NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'ncm_candidate', local_path TEXT, updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()

    db = Database(legacy_db)
    song = _song_from_track(
        {"id": 123, "name": "Cover Song", "ar": [{"id": 1, "name": "A"}], "al": {"name": "Al", "picUrl": "http://p1.music.126.net/abc.jpg"}},
        "ncm_fav",
    )
    assert song.cover_url == "https://p1.music.126.net/abc.jpg?param=240y240"
    db.upsert_song(song)
    assert db.get_song("123")["cover_url"] == "https://p1.music.126.net/abc.jpg?param=240y240"


def test_ensure_covers_and_cover_proxy_cache(db, config, tmp_path, monkeypatch):
    from app.models import Song

    monkeypatch.setenv("NCM_DATA_DIR", str(tmp_path))
    config["data_source"]["mode"] = "ncm"
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    db.upsert_song(Song(song_id="666122", name="Goodbye Happiness", source="ncm_fav", cover_url=""))

    app = create_app(db=db, config=config, auto_seed=False)
    adapter = NCMAdapter(db, config)
    app.state.ncm_adapter = adapter

    monkeypatch.setattr(
        adapter,
        "_song_details",
        lambda ids: [{"id": 666122, "name": "Goodbye Happiness", "al": {"picUrl": "http://p2.music.126.net/test.jpg"}}],
    )
    fake_img = MagicMock()
    fake_img.raise_for_status.return_value = None
    fake_img.content = b"\xff\xd8\xff\xe0JPEGDATA"
    fake_img.headers = {"Content-Type": "image/jpeg"}
    monkeypatch.setattr("app.api.routes.requests.get", lambda *a, **kw: fake_img)

    with TestClient(app) as client:
        resp = client.get("/api/ncm/cover/666122")
        assert resp.status_code == 200
        assert resp.content == b"\xff\xd8\xff\xe0JPEGDATA"

    assert db.get_song("666122")["cover_url"] == "https://p2.music.126.net/test.jpg?param=240y240"
    assert (tmp_path / "data" / "covers" / "666122.jpg").read_bytes() == b"\xff\xd8\xff\xe0JPEGDATA"
