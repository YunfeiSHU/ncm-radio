"""画像引擎测试：种子数据、权重范围、反馈修正、摘要文本。"""

from __future__ import annotations

from app.engine.profiler import UserProfiler


def test_seed_counts(seeded_db):
    assert seeded_db.count_library() == 60
    assert seeded_db.count_songs("ncm_fav") == 60
    assert seeded_db.count_songs("ncm_candidate") == 80
    assert seeded_db.count_feedback() == 0


def test_build_profile(seeded_db, config):
    profiler = UserProfiler(seeded_db, config)
    profile = profiler.build_profile()

    assert profile["total_collected"] == 60
    assert profile["artist_weights"]
    assert profile["tag_weights"]
    assert profile["decade_weights"]
    assert profile["top_seed_artists"]
    assert profile["top_seed_songs"]

    assert all(0.0 <= weight <= 1.0 for weight in profile["artist_weights"].values())
    assert all(0.0 <= weight <= 1.0 for weight in profile["tag_weights"].values())
    assert abs(sum(profile["decade_weights"].values()) - 1.0) < 1e-6

    popularity = profile["popularity_pref"]
    assert 0.0 <= popularity["niche_index"] <= 1.0
    assert popularity["label"] in {"小众探索者", "均衡偏小众", "大众口味", "热门追随者"}


def test_profile_summary(seeded_db, config):
    profiler = UserProfiler(seeded_db, config)
    profiler.build_profile()
    summary = profiler.get_profile_summary()

    assert summary["summary_text"].startswith("你收藏了 60 首歌曲")
    assert 1 <= len(summary["top_artists"]) <= 10
    assert 1 <= len(summary["top_tags"]) <= 8
    assert summary["popularity_pref"]["label"]


def test_like_bonus_applies(seeded_db, config):
    profiler = UserProfiler(seeded_db, config)
    profiler.build_profile()

    candidate = seeded_db.get_candidate_songs()[0]
    artist_id = candidate["artist_ids"][0]
    before = profiler.artist_weights().get(artist_id, 0.0)

    seeded_db.add_feedback(candidate["song_id"], "discovery", "like")
    profile = profiler.build_profile()
    after = profile["artist_weights"].get(artist_id, 0.0)

    assert after >= before
    assert profile["feedback_stats"].get("like") == 1


def test_empty_library_profile(db, config):
    profiler = UserProfiler(db, config)
    summary = profiler.get_profile_summary()
    assert summary["total_collected"] == 0
    assert "还没有收藏数据" in summary["summary_text"]
    assert summary["top_artists"] == []
