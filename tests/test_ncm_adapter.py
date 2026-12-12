"""NCMAdapter 同步与候选抓取逻辑测试（离线桩，不发起真实网络请求）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.adapters.ncm_adapter import NCMAdapter, NCMError, extract_uid, normalize_cookie_string
from app.adapters.ncm_client import NcmWebClient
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

    dist_html = Path(ROOT_DIR) / "static" / "dist" / "index.html"
    assert dist_html.is_file()
    assert "/static/dist/assets/" in dist_html.read_text(encoding="utf-8")

    app_tsx = (Path(ROOT_DIR) / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "preserveCurrent: keepCurrent" in app_tsx
    assert 'action: "like" | "unlike" | "play" | "skip" | "dislike"' in app_tsx


def test_sync_feedback_cookie_and_uid_fallback(db, config, tmp_path, monkeypatch):
    config["data_source"]["mode"] = "ncm"
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(db, config)
    calls = []

    def fake_request(path: str, params=None):
        calls.append((path, params))
        return {"code": 200}

    monkeypatch.setattr(adapter, "_request", fake_request)

    # UID 模式不调用远端写接口，安全降级
    adapter.user = {"user_id": "123", "nickname": "UIDUser", "auth_mode": "uid"}
    ok_uid, msg_uid = adapter.sync_feedback("1001", "like")
    assert ok_uid is False and "Cookie" in msg_uid and not calls

    # Cookie 模式同步红心、取消红心与不再推荐
    adapter.user = {"user_id": "123", "nickname": "CookieUser", "auth_mode": "cookie"}
    adapter.http.cookies.set("MUSIC_U", "valid_cookie")
    assert adapter.sync_feedback("1001", "like")[0] is True
    assert adapter.sync_feedback("1001", "unlike")[0] is True
    assert adapter.sync_feedback("1002", "dislike")[0] is True
    assert calls == [
        ("/song/like", {"id": "1001", "like": "true"}),
        ("/song/like", {"id": "1001", "like": "false"}),
        ("/fm_trash", {"id": "1002"}),
    ]


def test_sync_absorbs_subscribed_playlist_tags_and_candidates(db, config, tmp_path, monkeypatch):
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
                    {
                        "id": 950,
                        "name": "他人精选CityPop",
                        "specialType": 0,
                        "creator": {"userId": 99999},
                        "tags": ["CityPop", "复古"],
                    },
                ]
            }
        if path == "/playlist/detail":
            return {"playlist": {"trackIds": [{"id": 101, "at": 1672531200000}]}}
        if path == "/song/detail":
            return {"songs": [_track(101, "Fav Song", 1, "Artist A")]}
        if path == "/playlist/track/all" and params.get("id") == 950:
            return {
                "songs": [
                    _track(101, "Fav Song", 1, "Artist A"),
                    _track(951, "Sub Cand", 9, "Artist Sub"),
                ]
            }
        return {}

    monkeypatch.setattr(adapter, "_get", fake_get)
    res = adapter.sync_user_library()

    assert res["favorites"] == 1
    assert res["playlists"] == 0
    assert db.get_song("101")["tags"] == ["CityPop", "复古"]
    sub_cand = db.get_song("951")
    assert sub_cand is not None
    assert sub_cand["source"] == "ncm_candidate"
    assert sub_cand["recall_channel"] == "simi_playlist"
    assert sub_cand["tags"] == ["CityPop", "复古"]
    assert db.get_library_entry("951") is None


def test_fetch_candidates_multichannel_wiki_lyric_and_uid_downgrade(db, config, tmp_path, monkeypatch):
    config["data_source"]["mode"] = "ncm"
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(db, config)
    monkeypatch.setattr(adapter, "_sleep", lambda: None)

    seen_paths: list[str] = []

    def fake_get(path: str, params=None):
        params = params or {}
        seen_paths.append(path)
        if path == "/recommend/songs":
            return {"data": {"dailySongs": [_track(3001, "Daily Track", 31, "Daily Artist")]}}
        if path == "/personal_fm":
            return {"data": [_track(3002, "FM Instrumental", 32, "FM Artist")]}
        if path == "/simi/song":
            return {"songs": [_track(3003, "Simi Track", 33, "Simi Artist")]}
        if path == "/simi/playlist":
            return {"playlists": [{"id": 8801, "tags": ["深夜", "氛围"]}]}
        if path == "/playlist/track/all" and str(params.get("id")) == "8801":
            return {"songs": [_track(3004, "Cooccur Track", 34, "Co Artist")]}
        if path == "/simi/artist":
            return {"artists": [{"id": 55, "name": "Similar Artist"}]}
        if path == "/artist/top/song":
            aid = str(params.get("id"))
            if aid == "55":
                return {"songs": [_track(3005, "Simi Artist Song", 55, "Similar Artist")]}
            return {"songs": [_track(3006, "Seed Artist Song", 10, "Seed Artist")]}
        if path == "/song/wiki/summary":
            if str(params.get("id")) == "3001":
                return {
                    "data": {
                        "blocks": [
                            {
                                "code": "SONG_PLAY_STYLE_TAG",
                                "creatives": [
                                    {"uiElement": {"mainTitle": {"title": "独立摇滚"}}},
                                    {"resources": [{"uiElement": {"mainTitle": {"title": "日语"}}}]},
                                ],
                            }
                        ]
                    }
                }
            return {"data": {"blocks": []}}
        if path == "/lyric" and str(params.get("id")) == "3002":
            return {"nolyric": True}
        return {}

    monkeypatch.setattr(adapter, "_get", fake_get)

    # Cookie 模式：拉齐 4 路召回并补全百科曲风 + 纯音乐标签
    adapter.user = {"user_id": "123", "nickname": "CookieUser", "auth_mode": "cookie"}
    adapter.http.cookies.set("MUSIC_U", "valid_cookie")
    added = adapter.fetch_discovery_candidates(["100"], ["10"], limit=50)
    assert added == 6

    assert db.get_song("3001")["recall_channel"] == "cloud_feed"
    assert set(db.get_song("3001")["tags"]) >= {"独立摇滚", "日语"}
    assert db.get_song("3002")["recall_channel"] == "cloud_feed"
    assert "纯音乐" in db.get_song("3002")["tags"]
    assert db.get_song("3003")["recall_channel"] == "simi_song"
    assert db.get_song("3004")["recall_channel"] == "simi_playlist"
    assert db.get_song("3004")["tags"] == ["深夜", "氛围"]
    assert db.get_song("3005")["recall_channel"] == "artist_extend"

    # 二次调用 enrich_song_tags 命中已补全缓存，不再发起请求
    seen_paths.clear()
    assert adapter.enrich_song_tags(["3001", "3002"], max_fetch=10) == 0
    assert seen_paths == []

    # UID 模式：自动跳过需要 Cookie 的日推与私人 FM
    seen_paths.clear()
    adapter.user = {"user_id": "123", "nickname": "UIDUser", "auth_mode": "uid"}
    adapter.http.cookies.clear()
    adapter.fetch_discovery_candidates(["100"], ["10"], limit=50)
    assert "/recommend/songs" not in seen_paths
    assert "/personal_fm" not in seen_paths


def test_ncm_client_formats_batch_ids(monkeypatch):
    import requests

    client = NcmWebClient(requests.Session(), timeout=5)
    captured: list[tuple[str, dict]] = []

    def fake_eapi(eapi_path: str, api_path: str, payload: dict):
        captured.append((eapi_path, payload))
        return {"code": 200, "data": []}

    def fake_weapi(path: str, payload: dict):
        captured.append((path, payload))
        return {"code": 200, "data": []}

    monkeypatch.setattr(client, "_post_eapi", fake_eapi)
    monkeypatch.setattr(client, "_post_weapi", fake_weapi)

    client.call("/song/url/v1", {"id": "101, 102, 103", "level": "exhigh"})
    client.call("/song/url", {"id": "201,202", "br": 128000})

    assert captured[0][1]["ids"] == "[101,102,103]"
    assert captured[1][1]["ids"] == "[201,202]"
    assert captured[1][1]["br"] == 128000


def test_filter_playable_songs_excludes_trials_rescues_standard_and_resets_on_rebind(
    db, config, tmp_path, monkeypatch
):
    config["data_source"]["mode"] = "ncm"
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(db, config)
    monkeypatch.setattr(adapter, "_sleep", lambda: None)

    def _cand(sid: str, duration_ms: int = 240_000):
        return SimpleNamespace(song_id=sid, duration_ms=duration_ms, local_path=None)

    songs = [
        _cand("1001"),  # freeTrialInfo（标准音质也仍是试听）-> 过滤
        _cand("1002"),  # 无直链 -> 过滤
        _cand("1003"),  # 无 freeTrialInfo，但时长 240s 返回 30s 片段 -> 过滤
        _cand("1004"),  # exhigh 试听，标准音质完整 -> 降级保留并写入缓存
        _cand("1005"),  # exhigh 完整直链 -> 保留
    ]

    calls: list[tuple[str, dict]] = []

    def fake_request(path: str, params=None):
        params = params or {}
        calls.append((path, dict(params)))
        ids = [x.strip() for x in str(params.get("id") or "").split(",") if x.strip()]
        level = params.get("level")
        if path == "/song/url/v1" and level == "exhigh":
            return {
                "data": [
                    {"id": 1001, "url": "https://cdn/1001_t.mp3", "freeTrialInfo": {"start": 0, "end": 30}, "br": 128000},
                    {"id": 1002, "url": None, "br": 0},
                    {"id": 1003, "url": "https://cdn/1003_clip.mp3", "time": 30000, "br": 128000},
                    {"id": 1004, "url": "https://cdn/1004_t.mp3", "freeTrialInfo": {"start": 0, "end": 30}, "br": 320000},
                    {"id": 1005, "url": "https://cdn/1005_full.mp3", "time": 240000, "level": "exhigh", "br": 320000},
                ]
            }
        if path == "/song/url/v1" and level == "standard":
            return {
                "data": [
                    {"id": 1001, "url": "https://cdn/1001_t.mp3", "freeTrialInfo": {"start": 0, "end": 30}, "br": 128000},
                    {"id": 1002, "url": "", "br": 0},
                    {"id": 1003, "url": "https://cdn/1003_clip.mp3", "time": 30000, "br": 128000},
                    {"id": 1004, "url": "https://cdn/1004_std.mp3", "time": 240000, "level": "standard", "br": 128000},
                ]
            }
        if path == "/song/url":
            return {
                "data": [
                    {"id": int(sid), "url": None, "br": 0}
                    for sid in ids
                ]
            }
        return {"data": []}

    monkeypatch.setattr(adapter, "_request", fake_request)

    kept = adapter.filter_playable_songs(songs, limit=5)
    assert [s.song_id for s in kept] == ["1004", "1005"]

    # 降级救回的 1004 已写入 _url_cache，且不可播的 1001/1002/1003 已持久化
    assert adapter.get_song_url("1004")["url"] == "https://cdn/1004_std.mp3"
    trial_ids = set((db.load_profile("trial_song_ids", {}) or {}).keys())
    assert trial_ids == {"1001", "1002", "1003"}

    # 二次调用时 1001/1002/1003 直接走持久化黑名单，不再请求远端；1004/1005 命中 _url_cache
    calls.clear()
    kept_again = adapter.filter_playable_songs(songs, limit=5)
    assert [s.song_id for s in kept_again] == ["1004", "1005"]
    assert calls == []

    # 瞬时网络异常时 fail-open，不会误标黑新曲
    calls.clear()
    monkeypatch.setattr(adapter, "_request", lambda path, params=None: (_ for _ in ()).throw(NCMError("timeout")))
    net_err_songs = [_cand("2001"), _cand("2002")]
    assert [s.song_id for s in adapter.filter_playable_songs(net_err_songs, limit=2)] == ["2001", "2002"]
    assert "2001" not in (db.load_profile("trial_song_ids", {}) or {})

    # 切换 Cookie / UID 时清空 trial_song_ids，方便 VIP 账号立即解锁
    monkeypatch.setattr(
        adapter,
        "_get",
        lambda path, params=None: {"data": {"profile": {"userId": 777, "nickname": "VIPUser"}}}
        if path == "/login/status"
        else {},
    )
    login_res = adapter.login_with_cookie("MUSIC_U=vip_token")
    assert login_res["logged_in"] is True
    assert db.load_profile("trial_song_ids", {}) == {}
