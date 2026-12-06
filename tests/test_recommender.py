"""推荐引擎测试：双轨输出、硬过滤、去重、多样性、负反馈排除。"""

from __future__ import annotations

import random
from collections import Counter

import pytest

from app.engine.profiler import UserProfiler
from app.engine.recommender import MusicRecommender
from app.utils import dedupe_key


@pytest.fixture()
def recommender(seeded_db, config):
    profiler = UserProfiler(seeded_db, config)
    profiler.build_profile()
    return MusicRecommender(seeded_db, config, profiler=profiler, rng=random.Random(7))


def _artist_counts(items):
    return Counter((item.artist_ids or ["unknown"])[0] for item in items)


def test_collected_rediscover(recommender, seeded_db):
    items = recommender.recommend_collected(limit=10, mode="rediscover")

    assert len(items) == 10
    assert all(item.track_type == "collected" for item in items)
    assert all(item.song_id in seeded_db.get_library_song_ids() for item in items)
    assert all(item.reason for item in items)
    assert max(_artist_counts(items).values()) <= 2


def test_collected_comfort(recommender):
    items = recommender.recommend_collected(limit=6, mode="comfort")
    assert len(items) == 6
    assert all(item.track_type == "collected" for item in items)


def test_collected_scene(recommender):
    items = recommender.recommend_collected(limit=6, mode="scene", scene="night")
    assert len(items) == 6
    assert all(item.track_type == "collected" for item in items)


def test_discovery_hard_filter(recommender, seeded_db):
    items = recommender.recommend_discovery(limit=10, explore_rate=0.2)
    assert len(items) == 10
    assert all(item.track_type == "discovery" for item in items)

    library = seeded_db.get_library_songs()
    library_ids = {song["song_id"] for song in library}
    library_keys = {dedupe_key(song["name"], song["artist_names"]) for song in library}

    result_ids = [item.song_id for item in items]
    assert len(result_ids) == len(set(result_ids))
    assert not set(result_ids) & library_ids

    result_keys = [dedupe_key(item.name, item.artist_names) for item in items]
    assert len(result_keys) == len(set(result_keys))
    assert not set(result_keys) & library_keys
    assert max(_artist_counts(items).values()) <= 2


def test_discovery_deduplicates_same_song_versions(recommender):
    items = recommender.recommend_discovery(limit=50, explore_rate=0.0)
    keys = [dedupe_key(item.name, item.artist_names) for item in items]
    assert len(keys) == len(set(keys))


def test_dislike_excludes_song(recommender, seeded_db):
    first = recommender.recommend_discovery(limit=10, explore_rate=0.0)
    victim = first[0]
    seeded_db.add_feedback(victim.song_id, "discovery", "dislike")

    second = recommender.recommend_discovery(limit=10, explore_rate=0.0)
    assert victim.song_id not in {item.song_id for item in second}


def test_explore_rate_changes_order(seeded_db, config):
    profiler = UserProfiler(seeded_db, config)
    profiler.build_profile()

    conservative = MusicRecommender(seeded_db, config, profiler=profiler, rng=random.Random(1))
    a = [item.song_id for item in conservative.recommend_discovery(limit=10, explore_rate=0.0)]

    # 重置近期推荐记录，避免“换一批”效应干扰对比
    seeded_db.save_profile("recent_discovery", {})
    adventurous = MusicRecommender(seeded_db, config, profiler=profiler, rng=random.Random(1))
    b = [item.song_id for item in adventurous.recommend_discovery(limit=10, explore_rate=1.0)]

    assert a != b


def test_play_links(recommender):
    for item in recommender.recommend_discovery(limit=3):
        assert item.play_links.web.startswith("https://music.163.com/")
        assert "orpheus" in item.play_links.model_fields
