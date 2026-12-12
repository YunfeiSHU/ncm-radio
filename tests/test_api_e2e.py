"""端到端 API 测试：初始化 → 同步 → 画像 → 双轨推荐 → 反馈闭环。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import Database, reset_db_cache
from app.main import create_app
from app.models import LibraryEntry, Song
from app.utils import dedupe_key


@pytest.fixture()
def client(tmp_path, config):
    reset_db_cache()
    database = Database(tmp_path / "e2e.db")
    app = create_app(db=database, config=config, auto_seed=False)
    with TestClient(app) as test_client:
        yield test_client
    reset_db_cache()


def test_health_and_index(client):
    health = client.get("/api/health").json()
    assert health["ok"] is True

    page = client.get("/")
    assert page.status_code == 200
    assert "网易云私人电台" in page.text

    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 200


def test_status_before_sync(client):
    status = client.get("/api/status").json()
    assert status["mode"] == "mock"
    assert status["library_count"] == 0
    assert "scenes" not in status


def test_full_flow(client):
    # 1. 同步（mock 模式写入 60 收藏 + 80 候选，并生成画像）
    sync = client.post("/api/sync").json()
    assert sync["ok"] is True
    assert sync["message"]

    status = client.get("/api/status").json()
    assert status["library_count"] == 60
    assert status["favorite_count"] > 0
    assert status["candidate_count"] == 80

    # 2. 画像
    profile = client.get("/api/profile").json()
    assert profile["total_collected"] == 60
    assert profile["top_artists"]
    assert profile["top_tags"]
    assert profile["summary_text"]

    # 3. 轨道 A：重温收藏
    collected = client.get(
        "/api/recommend/collected", params={"limit": 10, "mode": "rediscover"}
    ).json()
    assert len(collected) == 10
    assert all(item["track_type"] == "collected" for item in collected)
    assert all(item["play_links"]["web"] for item in collected)

    library_ids = {song["song_id"] for song in client.app.state.db.get_library_songs()}
    assert {item["song_id"] for item in collected} <= library_ids

    # 4. 轨道 B：发现新歌，严格排除已收藏（含同歌不同版本）
    discovery = client.get(
        "/api/recommend/discovery", params={"limit": 10, "explore_rate": 0.2}
    ).json()
    assert len(discovery) == 10
    assert all(item["track_type"] == "discovery" for item in discovery)
    assert not {item["song_id"] for item in discovery} & library_ids

    library_keys = {
        dedupe_key(song["name"], song["artist_names"])
        for song in client.app.state.db.get_library_songs()
    }
    discovery_keys = {dedupe_key(item["name"], item["artist_names"]) for item in discovery}
    assert not discovery_keys & library_keys

    # 5. 不感兴趣 → 再次推荐不再出现
    victim = discovery[0]["song_id"]
    feedback = client.post(
        "/api/feedback",
        json={"song_id": victim, "track_type": "discovery", "action": "dislike"},
    ).json()
    assert feedback["ok"] is True

    again = client.get(
        "/api/recommend/discovery", params={"limit": 10, "explore_rate": 0.0}
    ).json()
    assert victim not in {item["song_id"] for item in again}

    # 6. 喜欢 → 进入收藏库，播放计数累加
    liked = again[0]
    liked_id = liked["song_id"]
    client.post(
        "/api/feedback",
        json={"song_id": liked_id, "track_type": "discovery", "action": "like"},
    )
    client.post(
        "/api/feedback",
        json={"song_id": liked_id, "track_type": "collected", "action": "play"},
    )

    status = client.get("/api/status").json()
    assert status["library_count"] == 61
    entry = client.app.state.db.get_library_entry(liked_id)
    assert entry is not None
    assert entry["is_favorite"] is True
    assert entry["play_count"] == 1

    # 6.1 取消喜欢 → is_favorite 恢复 False
    unlike_res = client.post(
        "/api/feedback",
        json={"song_id": liked_id, "track_type": "collected", "action": "unlike"},
    ).json()
    assert unlike_res["ok"] is True
    assert client.app.state.db.get_library_entry(liked_id)["is_favorite"] is False

    # 7. 收藏库现在包含这首，发现轨道不得再推它
    after_like = client.get(
        "/api/recommend/discovery", params={"limit": 50, "explore_rate": 0.0}
    ).json()
    assert liked_id not in {item["song_id"] for item in after_like}


def test_feedback_unknown_song(client):
    response = client.post(
        "/api/feedback",
        json={"song_id": "does-not-exist", "track_type": "discovery", "action": "like"},
    )
    assert response.status_code == 404


def test_invalid_feedback_action(client):
    response = client.post(
        "/api/feedback",
        json={"song_id": "x", "track_type": "discovery", "action": "explode"},
    )
    assert response.status_code == 422


def test_profile_override_and_tuning_settings_persistence(client, tmp_path, monkeypatch):
    monkeypatch.setenv("NCM_DATA_DIR", str(tmp_path))
    assert client.post("/api/sync").json()["ok"] is True

    prof_before = client.get("/api/profile").json()
    target_tag = prof_before["top_tags"][0]["tag"]

    # 1. 置顶标签 -> overrides.pin_tags 包含该标签，权重 >= 0.92
    pinned = client.post(
        "/api/profile/override",
        json={"kind": "tag", "value": target_tag, "action": "pin"},
    ).json()
    assert target_tag in pinned["overrides"]["pin_tags"]
    pinned_entry = next(item for item in pinned["top_tags"] if item["tag"] == target_tag)
    assert pinned_entry["weight"] >= 0.92

    # 2. 屏蔽标签 -> overrides.ban_tags 包含该标签，权重归零且仍可找回恢复
    banned = client.post(
        "/api/profile/override",
        json={"kind": "tag", "value": target_tag, "action": "ban"},
    ).json()
    assert target_tag in banned["overrides"]["ban_tags"]
    assert target_tag not in banned["overrides"]["pin_tags"]
    banned_entry = next(item for item in banned["top_tags"] if item["tag"] == target_tag)
    assert banned_entry["weight"] == 0.0

    # 3. 清除覆盖 -> 恢复自然权重
    cleared = client.post(
        "/api/profile/override",
        json={"kind": "tag", "value": target_tag, "action": "clear"},
    ).json()
    assert target_tag not in cleared["overrides"]["ban_tags"]

    # 4. 定制调参设置落库与读取
    saved = client.post(
        "/api/settings",
        json={
            "preset": "dig",
            "explore_rate": 0.65,
            "artist_tag_balance": 0.8,
            "niche_bias": 0.85,
            "cloud_pool_ratio": 0.55,
        },
    ).json()
    assert saved["ok"] is True
    assert saved["settings"]["preset"] == "dig"
    assert saved["settings"]["artist_tag_balance"] == 0.8
    assert saved["settings"]["niche_bias"] == 0.85
    assert saved["settings"]["cloud_pool_ratio"] == 0.55

    fetched = client.get("/api/settings").json()
    assert fetched["preset"] == "dig"
    assert fetched["explore_rate"] == 0.65
    assert fetched["artist_tag_balance"] == 0.8
    assert fetched["niche_bias"] == 0.85
    assert fetched["cloud_pool_ratio"] == 0.55


def test_ncm_recommend_filters_trial_songs_and_backfills_limit(tmp_path, config, monkeypatch):
    reset_db_cache()
    config["data_source"]["mode"] = "ncm"
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    database = Database(tmp_path / "ncm_filter.db")

    # 构造 4 首收藏（其中 1 首仅试听）+ 5 首候选（其中 2 首仅试听）
    songs = [
        Song(song_id="100001", name="Fav Trial", artist_ids=["fa1"], artist_names=["FA1"], tags=["华语"], source="ncm_fav", cover_url="https://pic/1"),
        Song(song_id="100002", name="Fav Full 1", artist_ids=["fa2"], artist_names=["FA2"], tags=["华语"], source="ncm_fav", cover_url="https://pic/2"),
        Song(song_id="100003", name="Fav Full 2", artist_ids=["fa3"], artist_names=["FA3"], tags=["华语"], source="ncm_fav", cover_url="https://pic/3"),
        Song(song_id="100004", name="Fav Full 3", artist_ids=["fa4"], artist_names=["FA4"], tags=["华语"], source="ncm_fav", cover_url="https://pic/4"),
        Song(song_id="200001", name="Cand Trial 1", artist_ids=["ca1"], artist_names=["CA1"], tags=["华语"], popularity=99.0, source="ncm_candidate", cover_url="https://pic/5"),
        Song(song_id="200002", name="Cand Trial 2", artist_ids=["ca2"], artist_names=["CA2"], tags=["华语"], popularity=95.0, source="ncm_candidate", cover_url="https://pic/6"),
        Song(song_id="200003", name="Cand Full 1", artist_ids=["ca3"], artist_names=["CA3"], tags=["华语"], popularity=80.0, source="ncm_candidate", cover_url="https://pic/7"),
        Song(song_id="200004", name="Cand Full 2", artist_ids=["ca4"], artist_names=["CA4"], tags=["华语"], popularity=75.0, source="ncm_candidate", cover_url="https://pic/8"),
        Song(song_id="200005", name="Cand Full 3", artist_ids=["ca5"], artist_names=["CA5"], tags=["华语"], popularity=70.0, source="ncm_candidate", cover_url="https://pic/9"),
    ]
    database.upsert_songs(songs)
    database.upsert_library_entries([
        LibraryEntry(song_id="100001", is_favorite=True, play_count=50),
        LibraryEntry(song_id="100002", is_favorite=True, play_count=10),
        LibraryEntry(song_id="100003", is_favorite=True, play_count=9),
        LibraryEntry(song_id="100004", is_favorite=True, play_count=8),
    ])

    app = create_app(db=database, config=config, auto_seed=False)
    trial_ids = {"100001", "200001", "200002"}

    with TestClient(app) as test_client:
        adapter = test_client.app.state.ncm_adapter
        if adapter is None:
            from app.adapters.ncm_adapter import NCMAdapter

            adapter = NCMAdapter(database, config)
            test_client.app.state.ncm_adapter = adapter
        monkeypatch.setattr(adapter, "_sleep", lambda: None)

        def fake_request(path: str, params=None):
            ids = [x.strip() for x in str((params or {}).get("id") or "").split(",") if x.strip()]
            entries = []
            for sid in ids:
                if sid in trial_ids:
                    entries.append({"id": int(sid), "url": f"https://cdn/{sid}_t.mp3", "freeTrialInfo": {"start": 0, "end": 30}, "br": 128000})
                else:
                    entries.append({"id": int(sid), "url": f"https://cdn/{sid}_full.mp3", "time": 210000, "level": "exhigh", "br": 320000})
            return {"data": entries}

        monkeypatch.setattr(adapter, "_request", fake_request)

        collected = test_client.get("/api/recommend/collected", params={"limit": 3, "mode": "comfort"}).json()
        assert [s["song_id"] for s in collected] == ["100002", "100003", "100004"]

        discovery = test_client.get("/api/recommend/discovery", params={"limit": 3, "explore_rate": 0.0}).json()
        assert {s["song_id"] for s in discovery} == {"200003", "200004", "200005"}

        # 仅最终展示的完整歌曲被写入近期推荐记录，且试听歌曲被拉黑持久化
        recent_disc = database.load_profile("recent_discovery", {}) or {}
        assert set(recent_disc.keys()) == {"200003", "200004", "200005"}
        assert trial_ids <= set((database.load_profile("trial_song_ids", {}) or {}).keys())

    reset_db_cache()
