"""端到端 API 测试：初始化 → 同步 → 画像 → 双轨推荐 → 反馈闭环。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import Database, reset_db_cache
from app.main import create_app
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
