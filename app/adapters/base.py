"""数据源抽象接口 + 本地客户端唤起链接。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import quote


def is_real_song_id(song_id: str) -> bool:
    """网易云真实歌曲 ID 为纯数字；模拟数据使用 mock_ 前缀。"""
    return str(song_id).isdigit()


def get_ncm_play_links(song_id: str, name: str = "", artist: str = "") -> dict[str, Any]:
    """生成歌曲标识链接与网页兜底链接。"""
    song_id = str(song_id)
    if is_real_song_id(song_id):
        return {
            "orpheus": f"orpheus://song/{song_id}/?autoplay=1",
            "web": f"https://music.163.com/#/song?id={song_id}",
            "local_path": None,
        }
    query = quote(f"{name} {artist}".strip())
    return {
        "orpheus": "",
        "web": f"https://music.163.com/#/search/m/?s={query}" if query.strip() else "",
        "local_path": None,
    }


class BaseMusicAdapter(ABC):
    """数据源适配器接口，便于在 pyncm / NeteaseCloudMusicApi / 本地目录之间切换。"""

    name: str = "base"

    @abstractmethod
    def login_status(self) -> dict[str, Any]:
        """返回 {logged_in: bool, nickname: str, user_id: str|None, message: str}。"""

    @abstractmethod
    def sync_user_library(self) -> dict[str, Any]:
        """同步“我喜欢的音乐”、自建歌单、听歌排行，写入数据库。

        返回 {favorites: int, playlists: int, play_counts: int, errors: list[str]}。
        """

    @abstractmethod
    def fetch_discovery_candidates(
        self,
        seed_song_ids: list[str],
        seed_artist_ids: list[str],
        limit: int = 100,
    ) -> int:
        """根据种子歌曲/歌手抓取未收藏候选歌曲，返回写入数量。"""

    def close(self) -> None:  # pragma: no cover - 可选资源释放
        return None
