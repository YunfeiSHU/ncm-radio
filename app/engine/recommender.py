"""双轨推荐引擎（无场景耦合）。

轨道 A（已收藏唤醒）：rediscover 遗忘老歌 / comfort 稳妥循环。
轨道 B（未收藏发现）：硬过滤 + 跨版本去重 + 四维内容相似度 + ε-Greedy 探索 + 多样性重排。
"""

from __future__ import annotations

import math
import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.adapters.base import get_ncm_play_links
from app.config import get_config
from app.db import Database
from app.engine.explainer import generate_reason
from app.engine.profiler import UserProfiler
from app.models import PlayLinks, RecommendedSong, ScoreBreakdown
from app.utils import (
    days_since,
    decade_of,
    dedupe_key,
    hours_since,
    now_iso,
)

VALID_MODES = {"rediscover", "comfort"}
TOP_K_TAG_VECTOR = 15
RECENT_DISCOVERY_HOURS = 6.0
RECENT_DISCOVERY_PENALTY = 0.2


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _decade_start(decade: str) -> int | None:
    if len(decade) >= 5 and decade.endswith("s") and decade[:-1].isdigit():
        return int(decade[:-1])
    return None


@dataclass(slots=True)
class UserProfileSnapshot:
    """一次性构建的用户画像快照，避免逐曲计算时重复查库与统计。"""

    artist_weights: dict[str, float]
    artist_names: dict[str, str]
    tag_weights: dict[str, float]
    top_tag_weights: dict[str, float]
    tag_norm: float
    decade_dist: dict[str, float]
    pop_mu: float
    pop_sigma: float
    max_play_count: int = 0
    _decade_years: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._decade_years = {
            d: yr for d in self.decade_dist if (yr := _decade_start(d)) is not None
        }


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

    # ------------------------------------------------------------------ 画像快照
    def _build_snapshot(self, library: list[dict[str, Any]]) -> UserProfileSnapshot:
        artist_weights = self.profiler.artist_weights()
        tag_weights = self.profiler.tag_weights()
        artist_names = self.db.load_profile("artist_names", {}) or {}
        decade_dist = self.db.load_profile("decade_weights", {}) or {}
        popularity_pref = self.profiler.popularity_pref()

        top_items = sorted(tag_weights.items(), key=lambda kv: kv[1], reverse=True)[:TOP_K_TAG_VECTOR]
        top_tag_weights = {k: float(v) for k, v in top_items if float(v) > 0}
        tag_norm = math.sqrt(sum(w * w for w in top_tag_weights.values()))

        max_play = max((int(song.get("play_count") or 0) for song in library), default=0)
        return UserProfileSnapshot(
            artist_weights=artist_weights,
            artist_names=artist_names,
            tag_weights=tag_weights,
            top_tag_weights=top_tag_weights,
            tag_norm=tag_norm,
            decade_dist={str(k): float(v) for k, v in decade_dist.items()},
            pop_mu=float(popularity_pref.get("mean", 50.0)),
            pop_sigma=max(12.0, float(popularity_pref.get("std", 20.0))),
            max_play_count=max_play,
        )

    # ------------------------------------------------------------------ 轨道 A：已收藏唤醒
    def recommend_collected(
        self,
        limit: int = 10,
        mode: str = "rediscover",
    ) -> list[RecommendedSong]:
        limit = max(0, int(limit))
        if limit == 0:
            return []
        mode = mode if mode in VALID_MODES else "rediscover"

        recommend_cfg = self.config.get("recommend", {})
        recent_hours = float(recommend_cfg.get("recent_recommend_hours", 24))
        max_per_artist = max(1, int(recommend_cfg.get("max_per_artist", 2)))

        library = self.db.get_library_songs()
        disliked = self.db.get_disliked_song_ids()
        profile = self._build_snapshot(library)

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

        scored_fresh = [self._score_collected(song, mode, profile) for song in fresh]
        scored_fresh.sort(key=lambda item: item[0], reverse=True)

        # 冷却池按“距离上次推荐时间最久”排序，候选不足时按序回补
        stale.sort(key=lambda song: str(song.get("last_recommended_at") or ""))
        scored_stale = [self._score_collected(song, mode, profile) for song in stale]

        picked = self._diversify_with_backfill(scored_fresh, scored_stale, limit, max_per_artist)
        results: list[RecommendedSong] = []
        for score, song, breakdown, debug_scores in picked:
            reason = generate_reason("collected", song, debug_scores)
            results.append(self._to_recommended(song, "collected", score, breakdown, reason))

        self.db.update_last_recommended([item.song_id for item in results])
        return results

    # ------------------------------------------------------------------ 轨道 B：未收藏发现
    def recommend_discovery(
        self,
        limit: int = 10,
        explore_rate: float | None = None,
    ) -> list[RecommendedSong]:
        limit = max(0, int(limit))
        if limit == 0:
            return []

        recommend_cfg = self.config.get("recommend", {})
        weights = recommend_cfg.get("weights", {})
        w_artist = float(weights.get("artist", 0.35))
        w_tag = float(weights.get("tag", 0.35))
        w_decade = float(weights.get("decade", 0.15))
        w_pop = float(weights.get("popularity", 0.15))
        w_sum = w_artist + w_tag + w_decade + w_pop
        if w_sum > 0:
            w_artist, w_tag, w_decade, w_pop = (
                w_artist / w_sum,
                w_tag / w_sum,
                w_decade / w_sum,
                w_pop / w_sum,
            )

        default_explore = float(recommend_cfg.get("explore_rate", 0.2))
        rate = _clamp(float(default_explore if explore_rate is None else explore_rate))
        max_per_artist = max(1, int(recommend_cfg.get("max_per_artist", 2)))

        library = self.db.get_library_songs()
        profile = self._build_snapshot(library)
        library_ids = {song["song_id"] for song in library}
        library_keys = {dedupe_key(song.get("name", ""), song.get("artist_names")) for song in library}
        disliked = self.db.get_disliked_song_ids()
        recently_shown = self._load_recent_discovery()

        # 硬过滤 + 跨版本去重（同一标准化歌名 + 歌手只保留高分版本）
        best_by_key: dict[str, tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]] = {}
        for song in self.db.get_candidate_songs():
            song_id = song["song_id"]
            if song_id in disliked or song_id in library_ids:
                continue
            key = dedupe_key(song.get("name", ""), song.get("artist_names"))
            if key in library_keys:
                continue

            artist_sim = self._artist_similarity(song, profile.artist_weights)
            tag_sim, matched_tags = self._tag_cosine_similarity(song, profile)
            decade_sim, decade = self._decade_similarity(song, profile)
            pop_sim = self._popularity_similarity(song, profile.pop_mu, profile.pop_sigma)
            exploration = self.rng.random()

            base = (
                w_artist * artist_sim
                + w_tag * tag_sim
                + w_decade * decade_sim
                + w_pop * pop_sim
            )
            score = (1.0 - rate) * base + rate * exploration

            stamp = recently_shown.get(song_id)
            elapsed = hours_since(stamp)
            if elapsed is not None and elapsed < RECENT_DISCOVERY_HOURS:
                score *= RECENT_DISCOVERY_PENALTY

            matched_artists = [
                profile.artist_names.get(aid, "")
                for aid in song.get("artist_ids") or []
                if profile.artist_weights.get(aid, 0.0) > 0
            ]
            matched_artists = [name for name in matched_artists if name]

            contrib = {
                "artist": (1.0 - rate) * w_artist * artist_sim,
                "tag": (1.0 - rate) * w_tag * tag_sim,
                "decade": (1.0 - rate) * w_decade * decade_sim,
                "pop": (1.0 - rate) * w_pop * pop_sim,
                "explore": rate * exploration,
            }
            debug_scores = {
                "contrib": contrib,
                "matched_artists": matched_artists,
                "matched_tags": matched_tags,
                "decade": decade,
                "pop_mu": profile.pop_mu,
                "pop_sim": pop_sim,
            }
            breakdown = ScoreBreakdown(
                artist=round(artist_sim, 4),
                tag=round(tag_sim, 4),
                decade=round(decade_sim, 4),
                popularity=round(pop_sim, 4),
                exploration=round(exploration, 4),
            )

            previous = best_by_key.get(key)
            if previous is None or score > previous[0]:
                best_by_key[key] = (round(score, 6), song, breakdown, debug_scores)

        scored = list(best_by_key.values())
        scored.sort(key=lambda item: item[0], reverse=True)

        picked = self._diversify(scored, limit, max_per_artist)
        results: list[RecommendedSong] = []
        for score, song, breakdown, debug_scores in picked:
            reason = generate_reason("discovery", song, debug_scores)
            results.append(self._to_recommended(song, "discovery", score, breakdown, reason))

        self._remember_discovery(results)
        return results

    # ------------------------------------------------------------------ 打分细节
    @staticmethod
    def _score_collected(
        song: dict[str, Any],
        mode: str,
        profile: UserProfileSnapshot,
    ) -> tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]:
        artist_w = max((profile.artist_weights.get(aid, 0.0) for aid in song.get("artist_ids") or []), default=0.0)

        tags = song.get("tags") or []
        matched_tags = sorted(
            [tag for tag in tags if profile.tag_weights.get(tag, 0.0) > 0],
            key=lambda tag: profile.tag_weights.get(tag, 0.0),
            reverse=True,
        )
        if tags:
            tag_vals = [profile.tag_weights.get(tag, 0.0) for tag in tags]
            tag_w = _clamp(0.6 * max(tag_vals) + 0.4 * (sum(tag_vals) / len(tag_vals)))
        else:
            tag_w = 0.0

        play_count = int(song.get("play_count") or 0)
        if profile.max_play_count > 0:
            play_score = _clamp(math.log1p(play_count) / math.log1p(profile.max_play_count))
        else:
            play_score = 0.0

        days_age = days_since(song.get("last_played_at") or song.get("added_at"))
        forget_score = _clamp((days_age or 0.0) / 730.0)

        if mode == "comfort":
            contrib = {
                "play": 0.45 * play_score,
                "artist": 0.30 * artist_w,
                "tag": 0.25 * tag_w,
            }
        else:  # rediscover
            contrib = {
                "days": 0.45 * forget_score,
                "play": 0.25 * play_score,
                "artist": 0.20 * artist_w,
                "tag": 0.10 * tag_w,
            }
        score = sum(contrib.values())

        breakdown = ScoreBreakdown(
            artist=round(artist_w, 4),
            tag=round(tag_w, 4),
            decade=0.0,
            popularity=round(play_score, 4),
            exploration=0.0,
            memory=round(forget_score, 4),
        )
        debug_scores = {
            "mode": mode,
            "contrib": contrib,
            "days_since": days_age,
            "matched_tags": matched_tags[:2],
        }
        return round(score, 6), song, breakdown, debug_scores

    @staticmethod
    def _artist_similarity(song: dict[str, Any], artist_weights: dict[str, float]) -> float:
        return max((artist_weights.get(aid, 0.0) for aid in song.get("artist_ids") or []), default=0.0)

    @staticmethod
    def _tag_cosine_similarity(
        song: dict[str, Any],
        profile: UserProfileSnapshot,
    ) -> tuple[float, list[str]]:
        unique_tags = list(dict.fromkeys(str(t).strip() for t in (song.get("tags") or []) if str(t).strip()))
        if not unique_tags or profile.tag_norm <= 0:
            return 0.0, []
        matched = sorted(
            [tag for tag in unique_tags if profile.tag_weights.get(tag, 0.0) > 0],
            key=lambda tag: profile.tag_weights.get(tag, 0.0),
            reverse=True,
        )
        dot = sum(profile.top_tag_weights.get(tag, 0.0) for tag in unique_tags)
        if dot <= 0:
            # 若命中了非 Top-K 的用户标签，给予温和保底匹配
            dot = sum(profile.tag_weights.get(tag, 0.0) * 0.5 for tag in unique_tags)
        sim = dot / (math.sqrt(len(unique_tags)) * profile.tag_norm)
        return _clamp(sim), matched

    @staticmethod
    def _decade_similarity(
        song: dict[str, Any],
        profile: UserProfileSnapshot,
    ) -> tuple[float, str]:
        decade = decade_of(song.get("publish_year"))
        song_decade_year = _decade_start(decade)
        if song_decade_year is None or not profile.decade_dist:
            return 0.3, decade

        total_w = 0.0
        weighted_sim = 0.0
        for d, prob in profile.decade_dist.items():
            target_year = profile._decade_years.get(d)
            if target_year is None or prob <= 0:
                continue
            diff = abs(song_decade_year - target_year)
            if diff == 0:
                kernel = 1.0
            elif diff == 10:
                kernel = 0.6
            else:
                kernel = 0.2
            weighted_sim += prob * kernel
            total_w += prob
        if total_w <= 0:
            return 0.3, decade
        return _clamp(weighted_sim / total_w), decade

    @staticmethod
    def _popularity_similarity(song: dict[str, Any], pop_mu: float, pop_sigma: float) -> float:
        try:
            popularity = float(song.get("popularity") or 0)
        except (TypeError, ValueError):
            popularity = 0.0
        z = (popularity - pop_mu) / pop_sigma
        return math.exp(-0.5 * z * z)

    # ------------------------------------------------------------------ 多样性重排
    @staticmethod
    def _artist_key(song: dict[str, Any]) -> str:
        ids = song.get("artist_ids") or []
        if ids:
            return str(ids[0])
        names = song.get("artist_names") or []
        return str(names[0]) if names else "unknown"

    @classmethod
    def _diversify(
        cls,
        scored: list[tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]],
        limit: int,
        max_per_artist: int,
    ) -> list[tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]]:
        picked: list[tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]] = []
        counts: Counter[str] = Counter()
        for item in scored:
            artist = cls._artist_key(item[1])
            if counts[artist] >= max_per_artist:
                continue
            counts[artist] += 1
            picked.append(item)
            if len(picked) >= limit:
                break
        return picked

    @classmethod
    def _diversify_with_backfill(
        cls,
        primary: list[tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]],
        backfill: list[tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]],
        limit: int,
        max_per_artist: int,
    ) -> list[tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]]:
        picked: list[tuple[float, dict[str, Any], ScoreBreakdown, dict[str, Any]]] = []
        counts: Counter[str] = Counter()
        for pool in (primary, backfill):
            for item in pool:
                artist = cls._artist_key(item[1])
                if counts[artist] >= max_per_artist:
                    continue
                counts[artist] += 1
                picked.append(item)
                if len(picked) >= limit:
                    return picked
        return picked

    # ------------------------------------------------------------------ 近期发现记录
    def _load_recent_discovery(self) -> dict[str, str]:
        value = self.db.load_profile("recent_discovery", {})
        return value if isinstance(value, dict) else {}

    def _remember_discovery(self, results: list[RecommendedSong]) -> None:
        history = self._load_recent_discovery()
        stamp = now_iso()
        for item in results:
            history[item.song_id] = stamp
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

    # ------------------------------------------------------------------ 模型转换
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
