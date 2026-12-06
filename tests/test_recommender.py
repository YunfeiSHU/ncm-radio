"""推荐引擎与可解释理由测试：双轨打分、冷却回补、去重、多样性、负反馈与贡献归因。"""

from __future__ import annotations

import random
from collections import Counter
from datetime import datetime, timedelta

import pytest

from app.engine.explainer import generate_reason
from app.engine.profiler import UserProfiler
from app.engine.recommender import MusicRecommender
from app.models import LibraryEntry, Song
from app.utils import dedupe_key


@pytest.fixture()
def recommender(seeded_db, config):
    profiler = UserProfiler(seeded_db, config)
    profiler.build_profile()
    return MusicRecommender(seeded_db, config, profiler=profiler, rng=random.Random(7))


def _artist_counts(items):
    return Counter((item.artist_ids or ["unknown"])[0] for item in items)


def test_collected_rediscover(recommender, seeded_db):
    items = recommender.recommend_collected(limit=10, mode="heard")

    assert len(items) == 10
    assert all(item.track_type == "collected" for item in items)
    assert all(item.song_id in seeded_db.get_library_song_ids() for item in items)
    assert all(item.reason == "" for item in items)
    assert max(_artist_counts(items).values()) <= 2


def test_collected_comfort(recommender):
    items = recommender.recommend_collected(limit=6, mode="comfort")
    assert len(items) == 6
    assert all(item.track_type == "collected" for item in items)
    assert all(item.reason == "" for item in items)


def test_collected_cooldown_backfill_oldest_first(db, config):
    now = datetime.now()
    for i in range(4):
        sid = f"s{i}"
        db.upsert_song(Song(song_id=sid, name=f"Song {i}", artist_ids=[f"a{i}"], artist_names=[f"Artist {i}"], source="ncm_fav"))
        # s0 未推过（fresh）；s1 最早推过（20h 前）；s2（10h 前）；s3 最近推过（1h 前）
        last_rec = {
            0: None,
            1: (now - timedelta(hours=20)).isoformat(timespec="seconds"),
            2: (now - timedelta(hours=10)).isoformat(timespec="seconds"),
            3: (now - timedelta(hours=1)).isoformat(timespec="seconds"),
        }[i]
        db.upsert_library_entry(LibraryEntry(song_id=sid, is_favorite=True, play_count=10, last_recommended_at=last_rec))

    profiler = UserProfiler(db, config)
    profiler.build_profile()
    rec = MusicRecommender(db, config, profiler=profiler, rng=random.Random(1))
    items = rec.recommend_collected(limit=3, mode="comfort")
    assert [item.song_id for item in items] == ["s0", "s1", "s2"]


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


def test_discovery_decade_and_recent_penalty(db, config):
    # 构建 2010s 偏好的曲库
    for i in range(4):
        sid = f"lib{i}"
        db.upsert_song(
            Song(
                song_id=sid,
                name=f"Lib {i}",
                artist_ids=["lib_a"],
                artist_names=["Lib Artist"],
                publish_year=2015,
                tags=["摇滚", "华语"],
                popularity=60.0,
                source="ncm_fav",
            )
        )
        db.upsert_library_entry(LibraryEntry(song_id=sid, is_favorite=True, play_count=20))

    db.upsert_songs([
        Song(song_id="cand_2010", name="Same Decade", artist_ids=["c1"], artist_names=["C1"], publish_year=2016, tags=["摇滚"], popularity=60.0, source="ncm_candidate"),
        Song(song_id="cand_2000", name="Adj Decade", artist_ids=["c2"], artist_names=["C2"], publish_year=2005, tags=["摇滚"], popularity=60.0, source="ncm_candidate"),
        Song(song_id="cand_1980", name="Far Decade", artist_ids=["c3"], artist_names=["C3"], publish_year=1985, tags=["摇滚"], popularity=60.0, source="ncm_candidate"),
    ])

    profiler = UserProfiler(db, config)
    profiler.build_profile()
    rec = MusicRecommender(db, config, profiler=profiler, rng=random.Random(1))

    first = rec.recommend_discovery(limit=3, explore_rate=0.0)
    assert [item.song_id for item in first] == ["cand_2010", "cand_2000", "cand_1980"]
    assert first[0].score_breakdown.decade == 1.0
    assert first[1].score_breakdown.decade == 0.6
    assert first[2].score_breakdown.decade == 0.2

    # 短期惩罚（×0.2）使近期刚推过的 cand_2010 被软后置
    db.save_profile("recent_discovery", {"cand_2010": datetime.now().isoformat(timespec="seconds")})
    second = rec.recommend_discovery(limit=3, explore_rate=0.0)
    assert second[0].song_id == "cand_2000"
    assert second[-1].song_id == "cand_2010"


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

    seeded_db.save_profile("recent_discovery", {})
    adventurous = MusicRecommender(seeded_db, config, profiler=profiler, rng=random.Random(1))
    b = [item.song_id for item in adventurous.recommend_discovery(limit=10, explore_rate=1.0)]

    assert a != b


def test_explainer_contribution_templates():
    reason_a = generate_reason(
        "collected",
        {"play_count": 48, "artist_names": ["周杰伦"]},
        {"mode": "rediscover", "contrib": {"days": 0.42, "artist": 0.20, "play": 0.05}, "days_since": 760},
    )
    assert "收藏 2 年没重温了" in reason_a
    assert "周杰伦" in reason_a

    reason_b = generate_reason(
        "discovery",
        {},
        {
            "contrib": {"artist": 0.30, "tag": 0.28, "decade": 0.05, "pop": 0.05, "explore": 0.01},
            "matched_artists": ["Aimer"],
            "matched_tags": ["J-Pop"],
            "decade": "2010s",
            "pop_mu": 42.0,
            "pop_sim": 0.9,
        },
    )
    assert "Aimer" in reason_b
    assert "J-Pop" in reason_b

    reason_explore = generate_reason(
        "discovery",
        {},
        {"contrib": {"artist": 0.0, "tag": 0.0, "decade": 0.02, "pop": 0.02, "explore": 0.85}},
    )
    assert "新鲜尝试" in reason_explore


def test_play_links(recommender):
    for item in recommender.recommend_discovery(limit=3):
        assert item.play_links.web.startswith("https://music.163.com/")
        assert "orpheus" in item.play_links.model_fields
