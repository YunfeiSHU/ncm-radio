"""桌面端本地目录适配器与 local_dir 模式闭环测试。"""

from __future__ import annotations

import os
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.adapters.local_dir_adapter import LocalDirAdapter
from app.api.routes import get_status, stream_local_audio, sync_data
from app.engine.profiler import UserProfiler
from app.engine.recommender import MusicRecommender
from app.main import create_app
from app.mock_data import seed_mock_data
from app.models import SyncRequest


def test_local_dir_scan_builds_artists_tags_and_timestamps(db, config, tmp_path):
    sub = tmp_path / "民谣私藏"
    sub.mkdir()
    audio_file = sub / "赵雷 - 成都.mp3"
    audio_file.write_bytes(b"not-a-real-mp3-header")
    old_ts = datetime(2022, 5, 10, 12, 0, 0).timestamp()
    os.utime(audio_file, (old_ts, old_ts))

    ncm_file = tmp_path / "VIP歌曲.ncm"
    ncm_file.write_bytes(b"encrypted")

    adapter = LocalDirAdapter(db, config)
    res = adapter.sync_user_library(tmp_path)

    assert res["local_files"] == 1
    assert res["skipped_ncm"] == 1
    assert res["errors"] == []

    songs = db.get_library_songs()
    assert len(songs) == 1
    song = songs[0]
    assert song["name"] == "成都"
    assert song["artist_names"] == ["赵雷"]
    assert song["artist_ids"] and song["artist_ids"][0].startswith("local_artist_")
    assert "民谣私藏" in song["tags"]
    assert "本地文件" in song["tags"]
    assert song["playlist_names"] == ["民谣私藏"]
    assert song["added_at"].startswith("2022-05-10")

    profiler = UserProfiler(db, config)
    summary = profiler.get_profile_summary()
    assert summary["total_collected"] == 1
    assert summary["top_artists"][0]["name"] == "赵雷"

    rec = MusicRecommender(db, config, profiler=profiler)
    items = rec.recommend_collected(limit=5, mode="rediscover")
    assert len(items) == 1
    assert items[0].name == "成都"
    assert items[0].play_links.local_path == song["local_path"]


def test_local_dir_sync_clears_mock_and_streams_audio_safely(db, config, tmp_path):
    seed_mock_data(db, reset=True)
    assert db.load_profile("mock_seeded_at") is not None

    music_dir = tmp_path / "CloudMusic"
    music_dir.mkdir()
    track = music_dir / "陈奕迅 - 富士山下.flac"
    track.write_bytes(b"fLaC-stub")

    outside = tmp_path / "secret.mp3"
    outside.write_bytes(b"outside")

    config["data_source"]["mode"] = "local_dir"
    app = create_app(db=db, config=config, auto_seed=False)
    req = SimpleNamespace(app=app)

    result = sync_data(
        req,
        db,
        config,
        app.state.profiler,
        SyncRequest(local_dir=str(music_dir)),
    )
    assert result.ok is True
    assert result.favorite_count == 1
    assert db.load_profile("mock_seeded_at") is None

    status = get_status(db, config)
    assert status.mode == "local_dir"
    assert status.has_mock_data is False
    assert status.local_music_dir == str(music_dir)
    assert status.library_count == 1

    songs = db.get_library_songs()
    resp = stream_local_audio(songs[0]["song_id"], db, config)
    assert str(resp.path) == str(track.resolve())

    # 越界路径禁止访问
    db.upsert_song(
        {
            "song_id": "local_evil",
            "name": "evil",
            "source": "local_file",
            "local_path": str(outside),
        }
    )
    with pytest.raises(HTTPException) as exc_info:
        stream_local_audio("local_evil", db, config)
    assert exc_info.value.status_code == 403

