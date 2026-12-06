"""双轨推荐引擎。

轨道 A（已收藏）：rediscover 遗忘老歌 / comfort 稳妥循环 / scene 场景模式。
轨道 B（未收藏）：严格硬过滤 + 多维打分 + 受控探索 + 多样性重排。
"""

from __future__ import annotations

import math
import random
from collections import Counter
from datetime import datetime
from typing import Any

from app.adapters.base import get_ncm_play_links
from app.config import get_config
from app.db import Database
from app.engine.explainer import explain_collected, explain_discovery
from app.engine.profiler import UserProfiler
from app.models import PlayLinks, RecommendedSong, ScoreBreakdown
from app.utils import (
    days_since,
    decade_of,
    dedupe_key,
    hours_since,
    now_iso,
)

VALID_MODES = {"rediscover", "comfort", "scene"}


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


class MusicRecommender:
    def __init__(
        self,
        db: Database,
        config: dict[str, Any] | None = None,
        profiler: UserProfiler | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.db = db
        self.config = config or get_config()
        self.profiler = profiler or UserProfiler(db, self.config)
        self.rng = rng or random.Random()

    # ------------------------------------------------------------------ 公共
    def recommend_collected(
        self,
        limit: int = 10,
        mode: str = "rediscover",
        scene: str | None = None,
    ) -> list[RecommendedSong]:
        limit = max(0, int(limit))
        if limit == 0:
            return []
        mode = mode if mode in VALID_MODES else "rediscover"
        scene_conf = self._scene_conf(scene)
        if mode == "scene" and not scene_conf:
            mode = "rediscover"

        recommend_cfg = self.config.get("recommend", {})
        recent_hours = float(recommend_cfg.get("recent_recommend_hours", 24))
        max_per_artist = max(1, int(recommend_cfg.get("max_per_artist", 2)))
        artist_weights = self.profiler.artist_weights()
        tag_weights = self.profiler.tag_weights()

        library = self.db.get_library_songs()
        disliked = self.db.get_disliked_song_ids()

        fresh: list[dict[str, Any]] = []
        stale: list[dict[str, Any]] = []
        for song in library:
            if song["song_id"] in disliked:
                continue
            elapsed = hours_since(song.get("last_recommended_at"))
            if elapsed is not None and elapsed < recent_hours:
                stale.append(song)
            else:
                fresh.append(song)
        pool = fresh if len(fresh) >= limit else fresh + stale

        scored: list[tuple[float, dict[str, Any], list[str], ScoreBreakdown, float | None]] = []
        for song in pool:
            score, breakdown, matched_tags, added_age = self._score_collected(
                song, mode, scene_conf, artist_weights, tag_weights
            )
            scored.append((score, song, matched_tags, breakdown, added_age))
        scored.sort(key=lambda item: item[0], reverse=True)

        picked = self._diversify(scored, limit, max_per_artist)
        results: list[RecommendedSong] = []
        for score, song, matched_tags, breakdown, added_age in picked:
            reason = explain_collected(
                song,
                mode=mode,
                scene_label=(scene_conf or {}).get("label"),
                matched_tags=matched_tags,
                days_since_added=added_age,
            )
            results.append(self._to_recommended(song, "collected", score, breakdown, reason))

        self.db.update_last_recommended([item.song_id for item in results])
        return results

    def recommend_discovery(
        self,
        limit: int = 10,
        explore_rate: float | None = None,
        scene: str | None = None,
    ) -> list[RecommendedSong]:
        limit = max(0, int(limit))
        if limit == 0:
            return []

        recommend_cfg = self.config.get("recommend", {})
        weights = recommend_cfg.get("weights", {})
        default_explore = float(recommend_cfg.get("explore_rate", 0.2))
        rate = _clamp(float(default_explore if explore_rate is None else explore_rate))
        max_per_artist = max(1, int(recommend_cfg.get("max_per_artist", 2)))
        scene_conf = self._scene_conf(scene)

        artist_weights = self.profiler.artist_weights()
        tag_weights = self.profiler.tag_weights()
        decade_weights = self.db.load_profile("decade_weights") or {}
        popularity_pref = self.profiler.popularity_pref()
        pref_mean = float(popularity_pref.get("mean", 50.0))
        pref_std = max(12.0, float(popularity_pref.get("std", 20.0)))
        max_decade = max(decade_weights.values()) if decade_weights else 1.0

        library = self.db.get_library_songs()
        library_ids = {song["song_id"] for song in library}
        library_keys = {dedupe_key(song.get("name", ""), song.get("artist_names")) for song in library}
        disliked = self.db.get_disliked_song_ids()
        recently_shown = self._load_recent_discovery()

        # 候选打分前先按“标准化歌名 + 歌手”去重（同曲不同版本只保留一个）
        best_by_key: dict[str, tuple[float, dict[str, Any], ScoreBreakdown, list[str]]] = {}
        for song in self.db.get_candidate_songs():
            song_id = song["song_id"]
            if song_id in disliked or song_id in library_ids:
                continue
            key = dedupe_key(song.get("name", ""), song.get("artist_names"))
            if key in library_keys:
                continue

            artist_sim = self._artist_similarity(song, artist_weights)
            tag_sim, matched_tags = self._tag_similarity(song, tag_weights, scene_conf)
            decade_sim = self._decade_similarity(song, decade_weights, max_decade)
            pop_sim = self._popularity_similarity(song, pref_mean, pref_std)
            exploration = self.rng.random()

            base = (
                float(weights.get("artist", 0.4)) * artist_sim
                + float(weights.get("tag", 0.3)) * tag_sim
                + float(weights.get("decade", 0.1)) * decade_sim
                + float(weights.get("popularity", 0.1)) * pop_sim
            )
            score = (1.0 - rate) * base + rate * exploration
            breakdown = ScoreBreakdown(
                artist=round(artist_sim, 4),
                tag=round(tag_sim, 4),
                decade=round(decade_sim, 4),
                popularity=round(pop_sim, 4),
                exploration=round(exploration, 4),
            )

            previous = best_by_key.get(key)
            if previous is None or score > previous[0]:
                best_by_key[key] = (score, song, breakdown, matched_tags)

        scored = [
            (score, song, matched_tags, breakdown, None)
            for score, song, breakdown, matched_tags in best_by_key.values()
        ]
        scored.sort(key=lambda item: item[0], reverse=True)

        # 近期推过的歌排到后面，保证“换一批”优先出新歌；候选不足时自动回补
        now = datetime.now()
        fresh: list[Any] = []
        recycled: list[Any] = []
        for item in scored:
            stamp = recently_shown.get(item[1]["song_id"])
            elapsed = hours_since(stamp)
            if elapsed is not None and elapsed < 6:
                recycled.append(item)
            else:
                fresh.append(item)
        ordered = fresh + recycled

        picked = self._diversify(ordered, limit, max_per_artist)
        artist_names_map: dict[str, str] = self.db.load_profile("artist_names", {}) or {}
        results: list[RecommendedSong] = []
        for score, song, matched_tags, breakdown, _ in picked:
            matched_artists = [
                artist_names_map.get(artist_id, "")
                for artist_id in song.get("artist_ids") or []
                if artist_weights.get(artist_id, 0) >= 0.35
            ]
            matched_artists = [name for name in matched_artists if name]
            genre_hint = matched_tags[0] if matched_tags else ""
            reason = explain_discovery(
                song,
                matched_artists=matched_artists,
                matched_tags=matched_tags,
                scene_label=(scene_conf or {}).get("label"),
                genre_hint=genre_hint,
            )
            results.append(self._to_recommended(song, "discovery", score, breakdown, reason))

        self._remember_discovery(results)
        return results

    # ------------------------------------------------------------------ 打分
    def _score_collected(
        self,
        song: dict[str, Any],
        mode: str,
        scene_conf: dict[str, Any] | None,
        artist_weights: dict[str, float],
        tag_weights: dict[str, float],
    ) -> tuple[float, ScoreBreakdown, list[str], float | None]:
        artist_score = max((artist_weights.get(aid, 0.0) for aid in song.get("artist_ids") or []), default=0.0)
        matched_tags = sorted(
            [tag for tag in song.get("tags") or [] if tag_weights.get(tag, 0) > 0],
            key=lambda tag: tag_weights.get(tag, 0),
            reverse=True,
        )
        tags = song.get("tags") or []
        if tags:
            tag_values = [tag_weights.get(tag, 0.0) for tag in tags]
            tag_score = 0.6 * max(tag_values) + 0.4 * (sum(tag_values) / len(tag_values))
        else:
            tag_score = 0.0

        play_count = int(song.get("play_count") or 0)
        play_score = min(1.0, math.log1p(play_count) / math.log1p(100))
        added_age = days_since(song.get("added_at"))
        forget_score = _clamp((added_age or 0) / 730.0)
        scene_score = self._scene_match(song, scene_conf)

        if mode == "comfort":
            score = 0.40 * artist_score + 0.35 * tag_score + 0.25 * play_score
            score += 0.20 * scene_score
        elif mode == "scene":
            score = 0.50 * scene_score + 0.30 * artist_score + 0.20 * tag_score
        else:  # rediscover
            score = 0.45 * forget_score + 0.25 * artist_score + 0.20 * tag_score + 0.10 * play_score
            score += 0.30 * scene_score

        # 已推荐过的歌做轻微降权（24h 内已在上层被过滤）
        elapsed = hours_since(song.get("last_recommended_at"))
        if elapsed is not None and elapsed < 72:
            score *= 1.0 - 0.15 * (1.0 - elapsed / 72.0)

        if scene_conf is not None and scene_score <= 0:
            score *= 0.75

        breakdown = ScoreBreakdown(
            artist=round(artist_score, 4),
            tag=round(tag_score, 4),
            decade=0.0,
            popularity=round(play_score, 4),
            exploration=0.0,
            memory=round(forget_score, 4),
        )
        return round(score, 6), breakdown, matched_tags[:2], added_age

    @staticmethod
    def _artist_similarity(song: dict[str, Any], artist_weights: dict[str, float]) -> float:
        return max((artist_weights.get(aid, 0.0) for aid in song.get("artist_ids") or []), default=0.0)

    @staticmethod
    def _tag_similarity(
        song: dict[str, Any],
        tag_weights: dict[str, float],
        scene_conf: dict[str, Any] | None,
    ) -> tuple[float, list[str]]:
        tags = song.get("tags") or []
        if not tags:
            return 0.0, []
        values = [tag_weights.get(tag, 0.0) for tag in tags]
        matched = sorted(
            [tag for tag in tags if tag_weights.get(tag, 0) > 0],
            key=lambda tag: tag_weights.get(tag, 0),
            reverse=True,
        )
        score = 0.6 * max(values) + 0.4 * (sum(values) / len(values))
        if scene_conf:
            scene_tags = set(scene_conf.get("tags") or [])
            overlap = len(set(tags) & scene_tags) / max(1, min(3, len(scene_tags) or 1))
            score = 0.7 * score + 0.3 * _clamp(overlap)
        return _clamp(score), matched

    @staticmethod
    def _decade_similarity(song: dict[str, Any], decade_weights: dict[str, float], max_decade: float) -> float:
        decade = decade_of(song.get("publish_year"))
        if decade == "unknown" or not decade_weights:
            return 0.3  # 年代未知给中性分，避免直接淘汰
        return _clamp(decade_weights.get(decade, 0.0) / (max_decade or 1.0))

    @staticmethod
    def _popularity_similarity(song: dict[str, Any], pref_mean: float, pref_std: float) -> float:
        try:
            popularity = float(song.get("popularity") or 0)
        except (TypeError, ValueError):
            popularity = 0.0
        z = (popularity - pref_mean) / pref_std
        return math.exp(-0.5 * z * z)

    # ------------------------------------------------------------------ 场景
    def _scene_conf(self, scene: str | None) -> dict[str, Any] | None:
        if not scene or scene in {"all", "全部", "none"}:
            return None
        scenes = self.config.get("scenes") or {}
        return scenes.get(scene)

    def _scene_match(self, song: dict[str, Any], scene_conf: dict[str, Any] | None) -> float:
        if not scene_conf:
            return 0.0
        tags = set(song.get("tags") or [])
        scene_tags = scene_conf.get("tags") or []
        overlap = len(tags & set(scene_tags)) / max(1, min(3, len(scene_tags) or 1))
        score = _clamp(overlap)
        duration = int(song.get("duration_ms") or 0)
        if duration:
            if scene_conf.get("prefer_quiet") and duration <= 300_000:
                score = _clamp(score + 0.15)
            elif not scene_conf.get("prefer_quiet") and duration >= 200_000:
                score = _clamp(score + 0.10)
        return score

    # ------------------------------------------------------------------ 多样性
    @staticmethod
    def _diversify(
        scored: list[tuple[float, dict[str, Any], list[str], ScoreBreakdown, float | None]],
        limit: int,
        max_per_artist: int,
    ) -> list[tuple[float, dict[str, Any], list[str], ScoreBreakdown, float | None]]:
        picked: list[Any] = []
        overflow: list[Any] = []
        counts: Counter[str] = Counter()
        for item in scored:
            song = item[1]
            artist = (song.get("artist_ids") or [song.get("artist_names") or ["unknown"]])[0]
            if counts[artist] >= max_per_artist:
                overflow.append(item)
                continue
            counts[artist] += 1
            picked.append(item)
            if len(picked) >= limit:
                return picked
        # 不足时只补位“未达上限”的歌手，宁缺毋滥
        for item in overflow:
            artist = (item[1].get("artist_ids") or ["unknown"])[0]
            if counts[artist] >= max_per_artist:
                continue
            counts[artist] += 1
            picked.append(item)
            if len(picked) >= limit:
                break
        return picked

    # ------------------------------------------------------------------ 记录
    def _load_recent_discovery(self) -> dict[str, str]:
        value = self.db.load_profile("recent_discovery", {})
        return value if isinstance(value, dict) else {}

    def _remember_discovery(self, results: list[RecommendedSong]) -> None:
        history = self._load_recent_discovery()
        stamp = now_iso()
        for item in results:
            history[item.song_id] = stamp
        # 只保留最近 7 天，最多 500 条
        cutoff = datetime.now().timestamp() - 7 * 86400
        trimmed: dict[str, str] = {}
        for song_id, value in history.items():
            try:
                if datetime.fromisoformat(value).timestamp() >= cutoff:
                    trimmed[song_id] = value
            except (TypeError, ValueError):
                continue
        if len(trimmed) > 500:
            trimmed = dict(sorted(trimmed.items(), key=lambda kv: kv[1], reverse=True)[:500])
        self.db.save_profile("recent_discovery", trimmed)

    # ------------------------------------------------------------------ 转换
    def _to_recommended(
        self,
        song: dict[str, Any],
        track_type: str,
        score: float,
        breakdown: ScoreBreakdown,
        reason: str,
    ) -> RecommendedSong:
        artist_names = song.get("artist_names") or []
        links = get_ncm_play_links(
            song["song_id"],
            song.get("name", ""),
            artist_names[0] if artist_names else "",
        )
        links["local_path"] = song.get("local_path")
        return RecommendedSong(
            song_id=song["song_id"],
            name=song.get("name", ""),
            artist_ids=song.get("artist_ids") or [],
            artist_names=artist_names,
            album_name=song.get("album_name", ""),
            publish_year=song.get("publish_year"),
            duration_ms=int(song.get("duration_ms") or 0),
            tags=song.get("tags") or [],
            popularity=float(song.get("popularity") or 0),
            source=song.get("source", ""),
            local_path=song.get("local_path"),
            cover_url=song.get("cover_url") or "",
            is_favorite=bool(song.get("is_favorite")),
            track_type=track_type,  # type: ignore[arg-type]
            score=round(score, 6),
            reason=reason,
            playlist_names=song.get("playlist_names") or [],
            play_count=int(song.get("play_count") or 0),
            added_at=song.get("added_at"),
            play_links=PlayLinks(**links),
            score_breakdown=breakdown,
        )

    # ------------------------------------------------------------------ 种子
    def top_seed_artists(self, limit: int = 10) -> list[str]:
        seeds = self.db.load_profile("top_seed_artists") or []
        return [str(item.get("artist_id")) for item in seeds[:limit] if item.get("artist_id")]

    def top_seed_songs(self, limit: int = 10) -> list[str]:
        seeds = self.db.load_profile("top_seed_songs") or []
        return [str(item.get("song_id")) for item in seeds[:limit] if item.get("song_id")]
