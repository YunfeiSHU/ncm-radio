"""推荐理由生成器：基于打分贡献度归因与动态槽位拼装（无场景模式）。"""

from __future__ import annotations

from typing import Any

MAX_REASON_PARTS = 2
MIN_CONTRIB_SHARE = 0.15


def _join(parts: list[str]) -> str:
    cleaned = [part for part in parts if part]
    if not cleaned:
        return ""
    return "，".join(cleaned[:MAX_REASON_PARTS])


def _ranked_dims(contrib: dict[str, float]) -> list[str]:
    """按相对贡献度过滤（>= 15%）并降序排列。"""
    total = sum(max(0.0, float(v)) for v in contrib.values())
    if total <= 0:
        return []
    scored = [
        (key, float(val))
        for key, val in contrib.items()
        if float(val) > 0 and (float(val) / total) >= MIN_CONTRIB_SHARE
    ]
    scored.sort(key=lambda item: item[1], reverse=True)
    return [key for key, _ in scored]


def generate_reason(
    track_type: str,
    song: dict[str, Any],
    debug_scores: dict[str, Any],
) -> str:
    """根据推荐轨道与各维度加权贡献度生成最多 2 句自然中文推荐理由。"""
    contrib: dict[str, float] = debug_scores.get("contrib") or {}
    dims = _ranked_dims(contrib)
    parts: list[str] = []

    if track_type == "collected":
        mode = debug_scores.get("mode", "rediscover")
        days = debug_scores.get("days_since")
        play_count = int(song.get("play_count") or 0)
        artists = song.get("artist_names") or []
        first_artist = artists[0] if artists else ""
        matched_tags = debug_scores.get("matched_tags") or []

        for dim in dims:
            if len(parts) >= MAX_REASON_PARTS:
                break
            if dim == "days" and days is not None:
                if days >= 365:
                    parts.append(f"收藏 {int(days // 365)} 年没重温了")
                elif days >= 30:
                    parts.append(f"距上次听已经过去 {int(days)} 天")
            elif dim == "play" and play_count >= 5:
                parts.append(f"曾经循环过 {play_count} 次的宝藏")
            elif dim == "artist" and first_artist:
                parts.append(f"你最常听的 {first_artist} 经典曲目")
            elif dim == "tag" and matched_tags:
                parts.append(f"符合你偏爱的 {' / '.join(matched_tags[:2])} 风格")

        if not parts:
            if mode == "comfort" and play_count >= 5:
                parts.append(f"曾经循环过 {play_count} 次的宝藏")
            elif days is not None and days >= 60:
                parts.append(f"距上次听已经过去 {int(days)} 天")
            elif first_artist:
                parts.append(f"你最常听的 {first_artist} 经典曲目")

        return _join(parts) or "与你收藏库中的口味相近"

    # discovery（轨道 B）
    matched_artists = debug_scores.get("matched_artists") or []
    matched_tags = debug_scores.get("matched_tags") or []
    decade = str(debug_scores.get("decade") or "unknown")
    pop_mu = float(debug_scores.get("pop_mu", 50.0))
    pop_sim = float(debug_scores.get("pop_sim", 0.0))

    for dim in dims:
        if len(parts) >= MAX_REASON_PARTS:
            break
        if dim == "artist" and matched_artists:
            parts.append(f"来自你常听的 {matched_artists[0]}")
        elif dim == "tag" and matched_tags:
            parts.append(f"和你常听的 {matched_tags[0]} 风格很接近")
        elif dim == "decade" and decade != "unknown":
            parts.append(f"符合你偏爱的 {decade} 年代质感")
        elif dim == "pop" and pop_sim >= 0.65:
            if pop_mu < 50:
                parts.append("热度适中的小众佳作")
            else:
                parts.append("热度贴合你的日常口味")
        elif dim == "explore":
            parts.append("跳出日常歌单的新鲜尝试")

    if not parts:
        if matched_artists:
            parts.append(f"来自你常听的 {matched_artists[0]}")
        elif matched_tags:
            parts.append(f"和你常听的 {matched_tags[0]} 风格很接近")

    return _join(parts) or "跳出日常歌单的新鲜尝试"
