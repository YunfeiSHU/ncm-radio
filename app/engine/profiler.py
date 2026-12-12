"""个人音乐品味画像：歌手 / 标签 / 年代 / 热度偏好。

纯 Python + math 实现，不依赖机器学习库。计算方式：
1. 收藏与听歌行为得到原始分（收藏 = 基础分，播放量取 log1p 抑制头部垄断）；
2. 对数压缩后按最大值归一化到 0~1，避免单一歌手/标签吃掉全部权重；
3. 用户反馈叠加修正：like 歌手 +0.3 / 标签 +0.2，dislike 歌手 -0.15 / 标签 -0.1；
4. 结果写入 user_profile 表，供推荐引擎与前端复用。
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any

from app.config import get_config
from app.db import Database
from app.utils import decade_of, now_iso

TOP_ARTISTS = 10
TOP_TAGS = 8
TOP_SEED_SONGS = 10
TOP_SEED_ARTISTS = 10

LIKE_ARTIST_BONUS = 0.3
LIKE_TAG_BONUS = 0.2
DISLIKE_ARTIST_PENALTY = 0.15
DISLIKE_TAG_PENALTY = 0.1


def _normalize(raw: dict[str, float]) -> dict[str, float]:
    """log1p 压缩 + 最大值归一化到 0~1。"""
    if not raw:
        return {}
    compressed = {key: math.log1p(max(0.0, value)) for key, value in raw.items()}
    peak = max(compressed.values()) or 1.0
    return {key: round(value / peak, 4) for key, value in compressed.items()}


def _clip01(value: float) -> float:
    return round(max(0.0, min(1.0, value)), 4)


def normalize_profile_overrides(raw: Any) -> dict[str, list[str]]:
    """规范化用户手动置顶/屏蔽的标签与歌手覆盖项。"""
    src = raw if isinstance(raw, dict) else {}
    result: dict[str, list[str]] = {}
    for key in ("pin_tags", "ban_tags", "pin_artists", "ban_artists"):
        items: list[str] = []
        for val in src.get(key) or []:
            text = str(val).strip()
            if text and text not in items:
                items.append(text)
        result[key] = items
    return result


class UserProfiler:
    def __init__(self, db: Database, config: dict[str, Any] | None = None) -> None:
        self.db = db
        self.config = config or get_config()

    # ------------------------------------------------------------------ 构建
    def build_profile(self) -> dict[str, Any]:
        library = self.db.get_library_songs()
        feedback = self.db.get_feedback_events()
        meta = {song["song_id"]: song for song in self.db.get_songs()}
        for song in library:
            meta[song["song_id"]] = song

        artist_raw: dict[str, float] = defaultdict(float)
        artist_names: dict[str, str] = {}
        tag_raw: dict[str, float] = defaultdict(float)
        decade_counts: Counter[str] = Counter()
        popularity_values: list[float] = []
        total_plays = 0
        playlist_names: set[str] = set()
        seed_song_scores: dict[str, float] = {}

        for song in library:
            play_count = int(song.get("play_count") or 0)
            total_plays += play_count
            play_component = min(2.5, math.log1p(play_count) * 0.5)
            favorite_component = 0.6 if song.get("is_favorite") else 0.0
            playlists = song.get("playlist_names") or []
            playlist_component = min(0.5, 0.15 * len(playlists))
            base = 1.0 + favorite_component + play_component + playlist_component

            for artist_id, artist_name in zip(song.get("artist_ids") or [], song.get("artist_names") or []):
                artist_raw[artist_id] += base
                artist_names.setdefault(artist_id, artist_name)

            # 歌单名也是一种风格信号（如“晚安曲”“跑步 BPM180”）
            for name in playlists:
                playlist_names.add(name)
                tag_raw[name] += 0.5

            for tag in song.get("tags") or []:
                tag_raw[tag] += 0.5 + min(0.8, play_component * 0.3)
                if song.get("is_favorite"):
                    tag_raw[tag] += 0.2

            decade = decade_of(song.get("publish_year"))
            if decade != "unknown":
                decade_counts[decade] += 1
            try:
                popularity_values.append(float(song.get("popularity") or 0))
            except (TypeError, ValueError):
                pass

            seed_song_scores[song["song_id"]] = base

        artist_weights = _normalize(artist_raw)
        tag_weights = _normalize(tag_raw)

        # ------------------------- 反馈修正 -------------------------
        like_artist: Counter[str] = Counter()
        dislike_artist: Counter[str] = Counter()
        like_tag: Counter[str] = Counter()
        dislike_tag: Counter[str] = Counter()
        feedback_stats: Counter[str] = Counter()

        for event in feedback:
            song = meta.get(event["song_id"])
            if not song:
                continue
            action = event["action"]
            feedback_stats[action] += 1
            artists = song.get("artist_ids") or []
            artist_labels = song.get("artist_names") or []
            tags = song.get("tags") or []
            if action == "like":
                for index, artist_id in enumerate(artists):
                    like_artist[artist_id] += 1
                    if index < len(artist_labels):
                        artist_names.setdefault(artist_id, artist_labels[index])
                for tag in tags:
                    like_tag[tag] += 1
            elif action == "unlike":
                for artist_id in artists:
                    if like_artist[artist_id] > 0:
                        like_artist[artist_id] -= 1
                for tag in tags:
                    if like_tag[tag] > 0:
                        like_tag[tag] -= 1
            elif action == "dislike":
                for artist_id in artists:
                    dislike_artist[artist_id] += 1
                for tag in tags:
                    dislike_tag[tag] += 1

        for artist_id in set(like_artist) | set(dislike_artist):
            weight = artist_weights.get(artist_id, 0.0)
            weight += LIKE_ARTIST_BONUS * like_artist[artist_id]
            weight -= DISLIKE_ARTIST_PENALTY * dislike_artist[artist_id]
            artist_weights[artist_id] = _clip01(weight)

        for tag in set(like_tag) | set(dislike_tag):
            weight = tag_weights.get(tag, 0.0)
            weight += LIKE_TAG_BONUS * like_tag[tag]
            weight -= DISLIKE_TAG_PENALTY * dislike_tag[tag]
            tag_weights[tag] = _clip01(weight)

        # ------------------------- 手动脸谱覆盖 -------------------------
        overrides = normalize_profile_overrides(self.db.load_profile("profile_overrides", {}))
        for tag in overrides["pin_tags"]:
            tag_weights[tag] = _clip01(max(tag_weights.get(tag, 0.0), 0.92))
        for tag in overrides["ban_tags"]:
            tag_weights[tag] = 0.0

        for val in overrides["pin_artists"]:
            matched_ids = [aid for aid, name in artist_names.items() if aid == val or name == val]
            if not matched_ids:
                artist_names.setdefault(val, val)
                matched_ids = [val]
            for aid in matched_ids:
                artist_weights[aid] = _clip01(max(artist_weights.get(aid, 0.0), 0.92))

        for val in overrides["ban_artists"]:
            matched_ids = [aid for aid, name in artist_names.items() if aid == val or name == val]
            for aid in matched_ids:
                artist_weights[aid] = 0.0

        # ------------------------- 年代 / 热度 -------------------------
        total_decade = sum(decade_counts.values())
        decade_weights = (
            {decade: round(count / total_decade, 4) for decade, count in sorted(decade_counts.items())}
            if total_decade
            else {}
        )

        if popularity_values:
            mean = sum(popularity_values) / len(popularity_values)
            variance = sum((value - mean) ** 2 for value in popularity_values) / len(popularity_values)
            std = math.sqrt(variance)
        else:
            mean, std = 50.0, 20.0
        niche_index = round(max(0.0, min(1.0, 1.0 - mean / 100.0)), 4)
        if mean < 40:
            label = "小众探索者"
        elif mean < 62:
            label = "均衡偏小众"
        elif mean < 80:
            label = "大众口味"
        else:
            label = "热门追随者"

        # ------------------------- 种子 -------------------------
        top_songs = sorted(
            seed_song_scores.items(),
            key=lambda item: item[1],
            reverse=True,
        )[:TOP_SEED_SONGS]
        top_seed_songs = []
        for song_id, score in top_songs:
            song = meta.get(song_id) or {}
            top_seed_songs.append(
                {
                    "song_id": song_id,
                    "name": song.get("name", ""),
                    "artist_names": song.get("artist_names") or [],
                    "score": round(score, 4),
                }
            )

        top_seed_artists = [
            {"artist_id": artist_id, "name": artist_names.get(artist_id, artist_id), "weight": weight}
            for artist_id, weight in sorted(artist_weights.items(), key=lambda item: item[1], reverse=True)[
                :TOP_SEED_ARTISTS
            ]
        ]

        profile: dict[str, Any] = {
            "artist_weights": artist_weights,
            "artist_names": artist_names,
            "tag_weights": tag_weights,
            "decade_weights": decade_weights,
            "popularity_pref": {
                "mean": round(mean, 2),
                "std": round(std, 2),
                "niche_index": niche_index,
                "label": label,
            },
            "top_seed_songs": top_seed_songs,
            "top_seed_artists": top_seed_artists,
            "total_collected": len(library),
            "total_playlists": len(playlist_names),
            "total_plays": total_plays,
            "feedback_stats": dict(feedback_stats),
            "overrides": overrides,
            "updated_at": now_iso(),
        }

        for key, value in profile.items():
            self.db.save_profile(key, value)
        return profile

    # ------------------------------------------------------------------ 展示
    def get_profile_summary(self) -> dict[str, Any]:
        profile = self.db.load_profile_all()
        if not profile or not profile.get("artist_weights"):
            profile = self.build_profile()

        artist_names: dict[str, str] = profile.get("artist_names") or {}
        artist_weights: dict[str, float] = profile.get("artist_weights") or {}
        tag_weights: dict[str, float] = profile.get("tag_weights") or {}
        overrides = normalize_profile_overrides(
            profile.get("overrides") or self.db.load_profile("profile_overrides", {})
        )

        top_artists = [
            {"name": artist_names.get(artist_id, artist_id), "artist_id": artist_id, "weight": round(weight, 4)}
            for artist_id, weight in sorted(artist_weights.items(), key=lambda item: item[1], reverse=True)[
                :TOP_ARTISTS
            ]
        ]
        present_artist_names = {item["name"] for item in top_artists}
        for banned_artist in overrides["ban_artists"]:
            if banned_artist not in present_artist_names:
                top_artists.append({"name": banned_artist, "artist_id": banned_artist, "weight": 0.0})
                present_artist_names.add(banned_artist)

        top_tags = [
            {"tag": tag, "weight": round(weight, 4)}
            for tag, weight in sorted(tag_weights.items(), key=lambda item: item[1], reverse=True)[:TOP_TAGS]
        ]
        present_tags = {item["tag"] for item in top_tags}
        for banned_tag in overrides["ban_tags"]:
            if banned_tag not in present_tags:
                top_tags.append({"tag": banned_tag, "weight": 0.0})
                present_tags.add(banned_tag)

        top_artist_names = [item["name"] for item in top_artists[:3]]
        top_tag_names = [item["tag"] for item in top_tags[:3]]
        popularity = profile.get("popularity_pref") or {}
        total_collected = int(profile.get("total_collected") or 0)

        if total_collected == 0:
            summary_text = "还没有收藏数据，先同步网易云数据或写入模拟数据吧。"
        else:
            summary_text = (
                f"你收藏了 {total_collected} 首歌曲，常听 {'、'.join(top_artist_names) or '暂无'}；"
                f"偏爱 {' / '.join(top_tag_names) or '暂无'} 风格。"
                f"整体口味：{popularity.get('label', '均衡')}（平均热度 {popularity.get('mean', 50):.0f}）。"
            )

        return {
            "top_artists": top_artists,
            "top_tags": top_tags,
            "decade_weights": profile.get("decade_weights") or {},
            "popularity_pref": {
                "mean": float(popularity.get("mean", 50)),
                "std": float(popularity.get("std", 20)),
                "niche_index": float(popularity.get("niche_index", 0.5)),
                "label": popularity.get("label", "均衡"),
            },
            "top_seed_songs": (profile.get("top_seed_songs") or [])[:TOP_SEED_SONGS],
            "total_collected": total_collected,
            "total_playlists": int(profile.get("total_playlists") or 0),
            "total_plays": int(profile.get("total_plays") or 0),
            "summary_text": summary_text,
            "overrides": overrides,
            "updated_at": profile.get("updated_at"),
        }

    # ------------------------------------------------------------------ 便捷
    def artist_weights(self) -> dict[str, float]:
        weights = self.db.load_profile("artist_weights")
        return weights if isinstance(weights, dict) else {}

    def tag_weights(self) -> dict[str, float]:
        weights = self.db.load_profile("tag_weights")
        return weights if isinstance(weights, dict) else {}

    def popularity_pref(self) -> dict[str, Any]:
        value = self.db.load_profile("popularity_pref")
        return value if isinstance(value, dict) else {"mean": 50.0, "std": 20.0}
