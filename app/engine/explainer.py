"""推荐理由生成器：把算法命中的维度翻译成简短中文标签。"""

from __future__ import annotations

from typing import Any

MAX_REASON_PARTS = 3


def _join(parts: list[str]) -> str:
    cleaned = [part for part in parts if part]
    return " · ".join(cleaned[:MAX_REASON_PARTS])


def explain_collected(
    song: dict[str, Any],
    *,
    mode: str = "rediscover",
    scene_label: str | None = None,
    matched_tags: list[str] | None = None,
    days_since_added: float | None = None,
) -> str:
    """已收藏歌曲（库内唤醒）的推荐理由。"""
    parts: list[str] = []
    play_count = int(song.get("play_count") or 0)
    artists = song.get("artist_names") or []
    first_artist = artists[0] if artists else ""

    if mode == "rediscover":
        if days_since_added and days_since_added >= 365:
            parts.append(f"收藏 {int(days_since_added // 365)} 年没重温了")
        elif days_since_added and days_since_added >= 60:
            parts.append(f"收藏 {int(days_since_added)} 天没重温")
        else:
            parts.append("久未播放的私藏")
        if play_count >= 30:
            parts.append("曾经循环过很多次")
    elif mode == "comfort":
        if play_count >= 30:
            parts.append(f"你的高频循环 · 听过 {play_count} 次")
        else:
            parts.append("稳妥选择 · 符合日常口味")
        if first_artist:
            parts.append(f"常听 {first_artist}")
    elif mode == "scene":
        parts.append(f"{scene_label or '当前'}氛围契合")

    if matched_tags:
        parts.append(f"符合你偏爱的 {' / '.join(matched_tags[:2])} 风格")
    if song.get("playlist_names"):
        parts.append(f"来自歌单「{song['playlist_names'][0]}」")
    return _join(parts) or "与你收藏库中的口味相近"


def explain_discovery(
    song: dict[str, Any],
    *,
    matched_artists: list[str] | None = None,
    matched_tags: list[str] | None = None,
    scene_label: str | None = None,
    genre_hint: str = "",
) -> str:
    """未收藏新歌（库外发现）的推荐理由。"""
    parts: list[str] = []
    if matched_artists:
        parts.append(f"和你常听的 {matched_artists[0]} 风格接近")
    elif genre_hint:
        parts.append(f"贴近你常听的{genre_hint}口味")
    if matched_tags:
        parts.append(f"标签匹配：{' / '.join(matched_tags[:3])}")
    if scene_label:
        parts.append(f"适合{scene_label}场景")
    return _join(parts) or "基于你的整体口味探索发现"
