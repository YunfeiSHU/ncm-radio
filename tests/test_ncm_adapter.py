"""NCMAdapter 同步与候选抓取逻辑测试（离线桩，不发起真实网络请求）。"""

from __future__ import annotations

from pathlib import Path

from app.adapters.ncm_adapter import NCMAdapter, extract_uid, normalize_cookie_string
from app.config import ROOT_DIR


def _track(tid: int, name: str, artist_id: int, artist_name: str, pop: float = 80.0) -> dict:
    return {
        "id": tid,
        "name": name,
        "ar": [{"id": artist_id, "name": artist_name}],
        "al": {"name": f"{name} Album", "publishTime": 1577836800000},
        "dt": 210000,
        "pop": pop,
    }


def test_sync_merges_week_data_tags_and_timestamps(db, config, tmp_path, monkeypatch):
    config["data_source"]["mode"] = "ncm"
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(db, config)
    monkeypatch.setattr(adapter, "_sleep", lambda: None)

    def fake_get(path: str, params=None):
        params = params or {}
        if path == "/login/status":
            return {"data": {"profile": {"userId": 12345, "nickname": "Tester"}}}
        if path == "/likelist":
            return {"ids": [101]}
        if path == "/user/playlist":
            return {
                "playlist": [
                    {"id": 900, "name": "我喜欢的音乐", "specialType": 5, "creator": {"userId": 12345}},
                    {"id": 901, "name": "深夜歌单", "specialType": 0, "creator": {"userId": 12345}, "tags": ["深夜", "民谣"]},
                    {"id": 902, "name": "华语精选", "specialType": 0, "creator": {"userId": 12345}, "tags": ["华语", "深夜"]},
                ]
            }
        if path == "/playlist/detail" and params.get("id") == 900:
            return {"playlist": {"trackIds": [{"id": 101, "at": 1672531200000}]}}
        if path == "/song/detail":
            ids = [int(x) for x in str(params.get("ids", "")).split(",") if x]
            tracks = {
                101: _track(101, "Liked Song", 1, "Artist A"),
                102: _track(102, "Playlist Song", 2, "Artist B"),
                103: _track(103, "Week Hit", 3, "Artist C"),
            }
            return {"songs": [tracks[i] for i in ids if i in tracks]}
        if path == "/playlist/track/all":
            if params.get("id") == 901:
                return {"songs": [_track(101, "Liked Song", 1, "Artist A"), _track(102, "Playlist Song", 2, "Artist B")]}
            if params.get("id") == 902:
                return {"songs": [_track(101, "Liked Song", 1, "Artist A")]}
        if path == "/user/record":
            if params.get("type") == "1":
                return {"weekData": [{"playCount": 0, "score": 95, "song": _track(103, "Week Hit", 3, "Artist C")}]}
            if params.get("type") == "0":
                return {"allData": [{"playCount": 42, "score": 100, "song": _track(101, "Liked Song", 1, "Artist A")}]}
        return {}

    monkeypatch.setattr(adapter, "_get", fake_get)
    res = adapter.sync_user_library()

    assert res["favorites"] == 1
    assert res["playlists"] == 2
    assert res["play_counts"] == 2

    liked = db.get_song("101")
    assert liked["source"] == "ncm_fav"
    assert liked["tags"] == ["深夜", "民谣", "华语"]

    liked_entry = db.get_library_entry("101")
    assert liked_entry["play_count"] == 42
    assert liked_entry["added_at"].startswith("2023-01-01")
    assert liked_entry["playlist_names"] == ["华语精选", "深夜歌单"]

    week_hit = db.get_library_entry("103")
    assert week_hit is not None
    assert week_hit["play_count"] == 95


def test_fetch_candidates_balances_across_seed_artists(db, config, tmp_path, monkeypatch):
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(db, config)
    monkeypatch.setattr(adapter, "_sleep", lambda: None)

    def fake_get(path: str, params=None):
        params = params or {}
        if path == "/simi/song":
            return {"songs": []}
        if path == "/artist/top/song":
            aid = int(params["id"])
            return {"songs": [_track(aid * 1000 + i, f"Song {aid}-{i}", aid, f"Artist {aid}") for i in range(50)]}
        return {}

    monkeypatch.setattr(adapter, "_get", fake_get)
    count = adapter.fetch_discovery_candidates([], ["1", "2", "3", "4"], limit=40)
    assert count == 40

    candidates = db.get_candidate_songs()
    artists_present = {c["artist_ids"][0] for c in candidates}
    assert artists_present == {"1", "2", "3", "4"}


def test_uid_binding_and_cookie_normalization(db, config, tmp_path, monkeypatch):
    assert extract_uid("12345678") == "12345678"
    assert extract_uid("分享DemoUser的主页: https://music.163.com/#/user/home?id=98765432 (@网易云音乐)") == "98765432"
    assert extract_uid("invalid") is None
    assert normalize_cookie_string("00AABBCCDD") == "MUSIC_U=00AABBCCDD"
    assert normalize_cookie_string("Cookie: MUSIC_U=abc; __csrf=xyz") == "MUSIC_U=abc; __csrf=xyz"

    config["data_source"]["mode"] = "ncm"
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(db, config)
    monkeypatch.setattr(adapter, "_sleep", lambda: None)

    def fake_get(path: str, params=None):
        params = params or {}
        if path == "/user/detail":
            return {"code": 200, "profile": {"userId": 98765432, "nickname": "DemoUser"}}
        if path == "/user/playlist":
            return {
                "playlist": [
                    {"id": 500, "name": "DemoUser喜欢的音乐", "specialType": 5, "creator": {"userId": 98765432}},
                    {"id": 501, "name": "动画OST与OP/ED", "specialType": 0, "creator": {"userId": 98765432}, "tags": ["ACG", "日语"]},
                ]
            }
        if path == "/playlist/detail" and params.get("id") == 500:
            return {"playlist": {"trackIds": [{"id": 201, "at": 1704067200000}]}}
        if path == "/playlist/track/all":
            if params.get("id") == 500:
                return {"songs": [_track(201, "Demo Song A", 10, "Artist X")]}
            if params.get("id") == 501:
                return {"songs": [_track(202, "Demo Song B", 11, "Artist Y")]}
        if path == "/user/record":
            return {"code": 200, "weekData": [], "allData": []}
        return {}

    monkeypatch.setattr(adapter, "_get", fake_get)
    bound = adapter.bind_uid("https://music.163.com/#/user/home?id=98765432")
    assert bound["logged_in"] is True
    assert bound["auth_mode"] == "uid"
    assert bound["nickname"] == "DemoUser"

    synced = adapter.sync_user_library()
    assert synced["favorites"] == 1
    assert synced["playlists"] == 1
    assert db.get_song("201")["name"] == "Demo Song A"
    assert db.get_song("202")["tags"] == ["ACG", "日语"]


def test_get_song_url_uses_v1_fallback_and_cache(db, config, tmp_path, monkeypatch):
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(db, config)
    calls = []

    def fake_request(path: str, params=None):
        calls.append(path)
        if path == "/song/url/v1":
            return {"data": [{"id": 666122, "url": "https://cdn.example/song.mp3", "level": "exhigh", "br": 320000}]}
        return {"data": []}

    monkeypatch.setattr(adapter, "_request", fake_request)
    first = adapter.get_song_url("666122")
    second = adapter.get_song_url("666122")
    assert first["ok"] is True
    assert first["url"] == "https://cdn.example/song.mp3"
    assert second["url"] == first["url"]
    assert calls == ["/song/url/v1"]


def test_index_html_desktop_first_without_qr_login():
    html = (Path(ROOT_DIR) / "static" / "index.html").read_text(encoding="utf-8")
    assert "扫码登录" not in html
    assert 'id="loginMask"' not in html
    assert 'id="ncmAuthPanel"' in html
    assert 'id="ncmAuthInput"' in html
    assert 'id="localDirPanel"' in html
    assert "/api/ncm/stream/" in html

    mini_html = (Path(ROOT_DIR) / "static" / "mini.html").read_text(encoding="utf-8")
    assert "/api/ncm/stream/" in mini_html
    assert "网易云随心听" in mini_html
    assert "preserveCurrent" in mini_html
    # 切换模式或场景时不应自动打断当前播放
    mode_block = mini_html.split('document.querySelectorAll("#modeSeg button")', 1)[1].split("});", 2)[0]
    scene_block = mini_html.split("async function setScene(key)", 1)[1].split("function desktopApi()", 1)[0]
    assert "autoPlay: false" in mode_block
    assert "autoPlay: false" in scene_block
