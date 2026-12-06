"""本地音乐目录扫描：读取桌面端下载音频的元数据，免登录构建个人曲库。

支持 .mp3 / .flac / .m4a / .ogg / .wav / .aac / .wma（依赖 mutagen 读取标签）；
自动兜底解析网易云桌面端默认命名格式「歌手 - 歌名」，并生成稳定 artist_id 与真实文件时间。
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from app.adapters.base import BaseMusicAdapter
from app.config import get_config
from app.db import Database
from app.models import LibraryEntry, Song
from app.utils import now_iso

AUDIO_SUFFIXES = {".mp3", ".flac", ".m4a", ".ogg", ".wav", ".aac", ".wma"}
MAX_FILES = 5000

_ARTIST_SPLIT_RE = re.compile(r"\s*[/、;]\s*")
_TAG_SPLIT_RE = re.compile(r"\s*[/,;、]\s*")


def _artist_id_for(name: str) -> str:
    digest = hashlib.sha1(name.strip().casefold().encode("utf-8")).hexdigest()[:12]
    return f"local_artist_{digest}"


def _parse_artists(raw_values: list[str]) -> list[str]:
    names: list[str] = []
    for item in raw_values:
        for part in _ARTIST_SPLIT_RE.split(str(item).strip()):
            cleaned = part.strip()
            if cleaned and cleaned not in names:
                names.append(cleaned)
    return names


def _parse_filename_fallback(stem: str) -> tuple[str, list[str]]:
    """兜底解析网易云桌面端常见文件名：「歌手 - 歌名」。"""
    if " - " in stem:
        artist_part, title_part = stem.split(" - ", 1)
        artists = _parse_artists([artist_part])
        title = title_part.strip()
        if artists and title:
            return title, artists
    return stem.strip() or "未知歌曲", []


def _read_metadata(path: Path) -> dict[str, Any]:
    """读取音频元数据，失败时回退文件名解析。"""
    audio = None
    try:
        import mutagen  # 延迟导入，缺少依赖时不影响其它模块

        audio = mutagen.File(path, easy=True)
    except Exception:  # pragma: no cover - 取决于本地文件损坏情况
        audio = None

    def values(key: str) -> list[str]:
        if audio is None or not hasattr(audio, "get"):
            return []
        raw = audio.get(key) or []
        return [str(v).strip() for v in raw if str(v).strip()]

    def first(key: str) -> str:
        items = values(key)
        return items[0] if items else ""

    fallback_title, fallback_artists = _parse_filename_fallback(path.stem)
    title = first("title") or fallback_title
    artists = _parse_artists(values("artist")) or fallback_artists or ["未知歌手"]

    tags: list[str] = []
    for raw_genre in values("genre"):
        for part in _TAG_SPLIT_RE.split(raw_genre):
            cleaned = part.strip()
            if cleaned and cleaned not in tags:
                tags.append(cleaned)

    duration = int(getattr(getattr(audio, "info", None), "length", 0) or 0) * 1000
    year_text = first("date") or first("year")
    year = None
    if year_text:
        digits = "".join(ch for ch in year_text[:4] if ch.isdigit())
        year = int(digits) if len(digits) == 4 else None

    return {
        "title": title,
        "artists": artists,
        "album": first("album") or "",
        "year": year,
        "duration_ms": duration,
        "tags": tags,
    }


def _file_added_at(path: Path) -> str:
    try:
        mtime = path.stat().st_mtime
        return datetime.fromtimestamp(mtime).isoformat(timespec="seconds")
    except OSError:
        return now_iso()


class LocalDirAdapter(BaseMusicAdapter):
    name = "local_dir"

    def __init__(self, db: Database, config: dict[str, Any] | None = None) -> None:
        self.db = db
        self.config = config or get_config()
        self.last_scan_stats: dict[str, int] = {"scanned": 0, "skipped_ncm": 0}

    def _resolve_dir(self, directory: str | Path | None = None) -> str:
        if directory:
            return str(directory).strip()
        stored = self.db.load_profile("local_music_dir")
        if stored:
            return str(stored).strip()
        return str(self.config["data_source"].get("local_music_dir") or "").strip()

    def login_status(self) -> dict[str, Any]:
        directory = self._resolve_dir()
        exists = bool(directory) and Path(directory).is_dir()
        return {
            "logged_in": exists,
            "nickname": "桌面本地曲库",
            "user_id": None,
            "message": f"目录：{directory}" if exists else "未配置或目录不存在（可在页面设置或 config.yaml 配置 local_music_dir）",
        }

    def sync_user_library(self, directory: str | Path | None = None) -> dict[str, Any]:
        target = self._resolve_dir(directory)
        if not target or not Path(target).is_dir():
            return {
                "favorites": 0,
                "playlists": 0,
                "play_counts": 0,
                "local_files": 0,
                "skipped_ncm": 0,
                "errors": [f"本地音乐目录不存在：{target or '未设置'}"],
            }
        scanned = self.scan(target)
        skipped_ncm = self.last_scan_stats.get("skipped_ncm", 0)
        errors: list[str] = []
        if scanned == 0:
            if skipped_ncm > 0:
                errors.append(f"目录中仅有 {skipped_ncm} 个加密 .ncm 文件，暂未扫描到 mp3/flac/m4a 等标准音频")
            else:
                errors.append("本地目录未找到 mp3/flac/m4a 等标准音频文件")
        return {
            "favorites": scanned,
            "playlists": 0,
            "play_counts": 0,
            "local_files": scanned,
            "skipped_ncm": skipped_ncm,
            "errors": errors,
        }

    def scan(self, directory: str | Path, limit: int = MAX_FILES) -> int:
        root = Path(directory)
        if not root.is_dir():
            self.last_scan_stats = {"scanned": 0, "skipped_ncm": 0}
            return 0
        songs: list[Song] = []
        entries: list[LibraryEntry] = []
        skipped_ncm = 0

        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix == ".ncm":
                skipped_ncm += 1
                continue
            if suffix not in AUDIO_SUFFIXES:
                continue
            if len(songs) >= limit:
                continue

            meta = _read_metadata(path)
            artists: list[str] = meta.get("artists") or ["未知歌手"]
            artist_ids = [_artist_id_for(name) for name in artists]

            tags = list(meta.get("tags") or [])
            playlists: list[str] = []
            if path.parent != root and path.parent.name:
                folder_name = path.parent.name.strip()
                if folder_name:
                    playlists.append(folder_name)
                    if folder_name not in tags:
                        tags.append(folder_name)
            if "本地文件" not in tags:
                tags.append("本地文件")

            resolved_path = str(path.resolve())
            digest = hashlib.sha1(resolved_path.encode("utf-8")).hexdigest()[:16]
            song = Song(
                song_id=f"local_{digest}",
                name=meta.get("title") or path.stem,
                artist_ids=artist_ids,
                artist_names=artists,
                album_name=meta.get("album") or "",
                publish_year=meta.get("year"),
                duration_ms=int(meta.get("duration_ms") or 0),
                tags=tags,
                popularity=50.0,
                source="local_file",
                local_path=resolved_path,
                updated_at=now_iso(),
            )
            songs.append(song)
            entries.append(
                LibraryEntry(
                    song_id=song.song_id,
                    is_favorite=True,
                    playlist_names=playlists,
                    added_at=_file_added_at(path),
                )
            )

        if songs:
            self.db.upsert_songs(songs)
            self.db.upsert_library_entries(entries)
        self.last_scan_stats = {"scanned": len(songs), "skipped_ncm": skipped_ncm}
        return len(songs)

    def fetch_discovery_candidates(
        self,
        seed_song_ids: list[str],
        seed_artist_ids: list[str],
        limit: int = 100,
    ) -> int:
        return 0
