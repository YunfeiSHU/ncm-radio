"""数据源适配器子包。"""

from app.adapters.base import BaseMusicAdapter, get_ncm_play_links, is_real_song_id

__all__ = ["BaseMusicAdapter", "get_ncm_play_links", "is_real_song_id"]
