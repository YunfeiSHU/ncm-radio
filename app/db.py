"""SQLite 数据访问层（标准库 sqlite3，无重型 ORM）。

四张表：songs / user_library / user_feedback / user_profile。
所有写操作均为幂等 Upsert，读接口返回普通 dict（JSON 字段已反序列化为 list）。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from app.config import db_path as default_db_path
from app.config import get_config
from app.models import LibraryEntry, Song
from app.utils import now_iso, safe_json_list

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
    song_id       TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    artist_ids    TEXT NOT NULL DEFAULT '[]',
    artist_names  TEXT NOT NULL DEFAULT '[]',
    album_name    TEXT NOT NULL DEFAULT '',
    publish_year  INTEGER,
    duration_ms   INTEGER NOT NULL DEFAULT 0,
    tags          TEXT NOT NULL DEFAULT '[]',
    popularity     REAL NOT NULL DEFAULT 0,
    source         TEXT NOT NULL DEFAULT 'ncm_candidate',
    recall_channel TEXT NOT NULL DEFAULT '',
    local_path     TEXT,
    cover_url     TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_library (
    song_id             TEXT PRIMARY KEY REFERENCES songs(song_id) ON DELETE CASCADE,
    is_favorite         INTEGER NOT NULL DEFAULT 0,
    playlist_names      TEXT NOT NULL DEFAULT '[]',
    play_count          INTEGER NOT NULL DEFAULT 0,
    added_at            TEXT NOT NULL,
    last_recommended_at TEXT
);

CREATE TABLE IF NOT EXISTS user_feedback (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    song_id     TEXT NOT NULL,
    track_type  TEXT NOT NULL,
    action      TEXT NOT NULL,
    scene       TEXT,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_song   ON user_feedback(song_id);
CREATE INDEX IF NOT EXISTS idx_feedback_action ON user_feedback(action);
CREATE INDEX IF NOT EXISTS idx_songs_source    ON songs(source);

CREATE TABLE IF NOT EXISTS user_profile (
    profile_key   TEXT PRIMARY KEY,
    profile_value TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
"""

_SONG_JSON_FIELDS = ("artist_ids", "artist_names", "tags")
_LIBRARY_JSON_FIELDS = ("playlist_names",)


def _dumps(value: Any) -> str:
    return json.dumps(list(value) if isinstance(value, (list, tuple, set)) else value, ensure_ascii=False)


def _row_to_dict(row: sqlite3.Row, json_fields: Sequence[str] = ()) -> dict[str, Any]:
    data = dict(row)
    for field in json_fields:
        data[field] = safe_json_list(data.get(field))
    return data


def _as_song(song: Song | dict[str, Any]) -> Song:
    return song if isinstance(song, Song) else Song(**song)


def _as_library(entry: LibraryEntry | dict[str, Any]) -> LibraryEntry:
    return entry if isinstance(entry, LibraryEntry) else LibraryEntry(**entry)


class Database:
    """封装一个 SQLite 文件；每次操作使用独立连接，线程安全。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or default_db_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.init_db()

    # ------------------------------------------------------------------ 基础
    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        with self._lock, self.connect() as conn:
            conn.executescript(SCHEMA)
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(songs)").fetchall()}
            if "cover_url" not in cols:
                conn.execute("ALTER TABLE songs ADD COLUMN cover_url TEXT NOT NULL DEFAULT ''")
            if "recall_channel" not in cols:
                conn.execute("ALTER TABLE songs ADD COLUMN recall_channel TEXT NOT NULL DEFAULT ''")

    def clear(self) -> None:
        """清空所有业务表（测试用）。"""
        with self._lock, self.connect() as conn:
            for table in ("user_feedback", "user_library", "songs", "user_profile"):
                conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'user_feedback'")

    # ------------------------------------------------------------------ 歌曲
    def upsert_song(self, song: Song | dict[str, Any]) -> None:
        self.upsert_songs([song])

    def upsert_songs(self, songs: Iterable[Song | dict[str, Any]]) -> int:
        rows = []
        for raw in songs:
            song = _as_song(raw)
            rows.append(
                (
                    song.song_id,
                    song.name,
                    _dumps(song.artist_ids),
                    _dumps(song.artist_names),
                    song.album_name,
                    song.publish_year,
                    song.duration_ms,
                    _dumps(song.tags),
                    song.popularity,
                    song.source,
                    song.recall_channel,
                    song.local_path,
                    song.cover_url,
                    song.updated_at or now_iso(),
                )
            )
        if not rows:
            return 0
        with self._lock, self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO songs (song_id, name, artist_ids, artist_names, album_name,
                                   publish_year, duration_ms, tags, popularity, source,
                                   recall_channel, local_path, cover_url, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(song_id) DO UPDATE SET
                    name = excluded.name,
                    artist_ids = excluded.artist_ids,
                    artist_names = excluded.artist_names,
                    album_name = excluded.album_name,
                    publish_year = excluded.publish_year,
                    duration_ms = excluded.duration_ms,
                    tags = CASE WHEN excluded.tags != '[]' THEN excluded.tags ELSE songs.tags END,
                    popularity = excluded.popularity,
                    source = excluded.source,
                    recall_channel = COALESCE(NULLIF(excluded.recall_channel, ''), songs.recall_channel),
                    local_path = COALESCE(excluded.local_path, songs.local_path),
                    cover_url = COALESCE(NULLIF(excluded.cover_url, ''), songs.cover_url),
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def get_song(self, song_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM songs WHERE song_id = ?", (song_id,)).fetchone()
        return _row_to_dict(row, _SONG_JSON_FIELDS) if row else None

    def get_songs(self, song_ids: Sequence[str] | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if song_ids is None:
                rows = conn.execute("SELECT * FROM songs").fetchall()
            else:
                if not song_ids:
                    return []
                placeholders = ",".join("?" for _ in song_ids)
                rows = conn.execute(f"SELECT * FROM songs WHERE song_id IN ({placeholders})", list(song_ids)).fetchall()
        return [_row_to_dict(row, _SONG_JSON_FIELDS) for row in rows]

    def update_cover_urls(self, cover_map: dict[str, str]) -> int:
        rows = [(url, sid) for sid, url in cover_map.items() if sid and url]
        if not rows:
            return 0
        with self._lock, self.connect() as conn:
            conn.executemany(
                "UPDATE songs SET cover_url = ? WHERE song_id = ? AND (cover_url = '' OR cover_url IS NULL)",
                rows,
            )
        return len(rows)

    def update_song_tags(self, tag_map: dict[str, list[str]]) -> int:
        """批量更新歌曲标签列表。"""
        rows = [
            (_dumps([str(t).strip() for t in tags if str(t).strip()]), str(sid))
            for sid, tags in tag_map.items()
            if sid and tags
        ]
        if not rows:
            return 0
        with self._lock, self.connect() as conn:
            conn.executemany("UPDATE songs SET tags = ? WHERE song_id = ?", rows)
        return len(rows)

    def count_songs(self, source: str | None = None) -> int:
        with self.connect() as conn:
            if source:
                row = conn.execute("SELECT COUNT(*) AS c FROM songs WHERE source = ?", (source,)).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS c FROM songs").fetchone()
        return int(row["c"]) if row else 0

    # ------------------------------------------------------------------ 收藏库
    def upsert_library_entry(self, entry: LibraryEntry | dict[str, Any]) -> None:
        self.upsert_library_entries([entry])

    def upsert_library_entries(self, entries: Iterable[LibraryEntry | dict[str, Any]]) -> int:
        rows = []
        for raw in entries:
            entry = _as_library(raw)
            rows.append(
                (
                    entry.song_id,
                    int(bool(entry.is_favorite)),
                    _dumps(entry.playlist_names),
                    int(entry.play_count or 0),
                    entry.added_at or now_iso(),
                    entry.last_recommended_at,
                )
            )
        if not rows:
            return 0
        with self._lock, self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO user_library (song_id, is_favorite, playlist_names, play_count,
                                          added_at, last_recommended_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(song_id) DO UPDATE SET
                    is_favorite = MAX(user_library.is_favorite, excluded.is_favorite),
                    playlist_names = CASE
                        WHEN excluded.playlist_names = '[]' THEN user_library.playlist_names
                        ELSE excluded.playlist_names
                    END,
                    play_count = MAX(user_library.play_count, excluded.play_count),
                    added_at = MIN(user_library.added_at, excluded.added_at)
                """,
                rows,
            )
        return len(rows)

    def get_library_entry(self, song_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM user_library WHERE song_id = ?", (song_id,)).fetchone()
        if not row:
            return None
        data = _row_to_dict(row, _LIBRARY_JSON_FIELDS)
        data["is_favorite"] = bool(data["is_favorite"])
        return data

    def get_library_songs(self) -> list[dict[str, Any]]:
        """收藏库 + 歌曲元数据（扁平化）。"""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*, l.is_favorite, l.playlist_names, l.play_count,
                       l.added_at, l.last_recommended_at
                FROM user_library l
                JOIN songs s ON s.song_id = l.song_id
                ORDER BY l.added_at ASC
                """
            ).fetchall()
        result = []
        for row in rows:
            data = _row_to_dict(row, (*_SONG_JSON_FIELDS, "playlist_names"))
            data["is_favorite"] = bool(data.get("is_favorite"))
            result.append(data)
        return result

    # 语义别名：收藏歌曲列表
    def get_collected_songs(self, limit: int | None = None) -> list[dict[str, Any]]:
        songs = self.get_library_songs()
        return songs[:limit] if limit else songs

    def get_library_song_ids(self) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT song_id FROM user_library").fetchall()
        return {row["song_id"] for row in rows}

    def count_library(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM user_library").fetchone()
        return int(row["c"]) if row else 0

    def count_favorites(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM user_library WHERE is_favorite = 1").fetchone()
        return int(row["c"]) if row else 0

    def count_playlist_songs(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM user_library WHERE playlist_names != '[]'"
            ).fetchone()
        return int(row["c"]) if row else 0

    def get_candidate_songs(self) -> list[dict[str, Any]]:
        """未收藏候选池（source = ncm_candidate / local_file，且不在收藏库）。"""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT s.* FROM songs s
                LEFT JOIN user_library l ON l.song_id = s.song_id
                WHERE l.song_id IS NULL
                  AND s.source IN ('ncm_candidate', 'local_file')
                ORDER BY s.popularity DESC
                """
            ).fetchall()
        return [_row_to_dict(row, _SONG_JSON_FIELDS) for row in rows]

    def increment_play_count(self, song_id: str, delta: int = 1) -> None:
        with self._lock, self.connect() as conn:
            conn.execute(
                "UPDATE user_library SET play_count = play_count + ? WHERE song_id = ?",
                (max(0, int(delta)), song_id),
            )

    def set_favorite(self, song_id: str, is_favorite: bool) -> None:
        """显式更新收藏状态（用于红心喜欢与取消红心）。"""
        with self._lock, self.connect() as conn:
            conn.execute(
                "UPDATE user_library SET is_favorite = ? WHERE song_id = ?",
                (1 if is_favorite else 0, song_id),
            )

    def update_last_recommended(self, song_ids: Sequence[str], at: str | None = None) -> int:
        if not song_ids:
            return 0
        stamp = at or now_iso()
        with self._lock, self.connect() as conn:
            conn.executemany(
                "UPDATE user_library SET last_recommended_at = ? WHERE song_id = ?",
                [(stamp, song_id) for song_id in song_ids],
            )
        return len(song_ids)

    # ------------------------------------------------------------------ 反馈
    def add_feedback(
        self,
        song_id: str,
        track_type: str,
        action: str,
        scene: str | None = None,
        created_at: str | None = None,
    ) -> int:
        with self._lock, self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO user_feedback (song_id, track_type, action, scene, created_at) VALUES (?, ?, ?, ?, ?)",
                (song_id, track_type, action, scene, created_at or now_iso()),
            )
            return int(cursor.lastrowid or 0)

    def get_feedback_events(self, since: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM user_feedback"
        params: list[Any] = []
        if since:
            query += " WHERE created_at >= ?"
            params.append(since)
        query += " ORDER BY id ASC"
        if limit:
            query += " LIMIT ?"
            params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def get_feedback_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT action, COUNT(*) AS c FROM user_feedback GROUP BY action"
            ).fetchall()
        return {row["action"]: int(row["c"]) for row in rows}

    def count_feedback(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM user_feedback").fetchone()
        return int(row["c"]) if row else 0

    def get_disliked_song_ids(self) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT song_id FROM user_feedback WHERE action = 'dislike'"
            ).fetchall()
        return {row["song_id"] for row in rows}

    def get_liked_song_ids(self) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT song_id FROM user_feedback WHERE action = 'like'"
            ).fetchall()
        return {row["song_id"] for row in rows}

    def has_feedback(self, song_id: str, action: str | None = None) -> bool:
        query = "SELECT 1 FROM user_feedback WHERE song_id = ?"
        params: list[Any] = [song_id]
        if action:
            query += " AND action = ?"
            params.append(action)
        with self.connect() as conn:
            return conn.execute(query + " LIMIT 1", params).fetchone() is not None

    # ------------------------------------------------------------------ 画像
    def save_profile(self, key: str, value: Any) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO user_profile (profile_key, profile_value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(profile_key) DO UPDATE SET
                    profile_value = excluded.profile_value,
                    updated_at = excluded.updated_at
                """,
                (key, payload, now_iso()),
            )

    def load_profile(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT profile_value FROM user_profile WHERE profile_key = ?", (key,)
            ).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["profile_value"])
        except (TypeError, ValueError):
            return default

    def load_profile_all(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT profile_key, profile_value FROM user_profile").fetchall()
        result: dict[str, Any] = {}
        for row in rows:
            try:
                result[row["profile_key"]] = json.loads(row["profile_value"])
            except (TypeError, ValueError):
                result[row["profile_key"]] = None
        return result

    def profile_updated_at(self) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MAX(updated_at) AS t FROM user_profile"
            ).fetchone()
        return row["t"] if row else None

    def set_sync_time(self, at: str | None = None) -> None:
        self.save_profile("last_sync_at", at or now_iso())

    def get_sync_time(self) -> str | None:
        return self.load_profile("last_sync_at")

    def stats(self) -> dict[str, int]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM user_library) AS library_count,
                    (SELECT COUNT(*) FROM user_library WHERE is_favorite = 1) AS favorite_count,
                    (SELECT COUNT(*) FROM user_library WHERE playlist_names != '[]') AS playlist_song_count,
                    (SELECT COUNT(*) FROM user_feedback) AS feedback_count,
                    (SELECT COUNT(*) FROM songs WHERE source IN ('ncm_candidate','local_file')
                        AND song_id NOT IN (SELECT song_id FROM user_library)) AS candidate_count
                """
            ).fetchone()
        return {key: int(row[key]) for key in row.keys()} if row else {}


_instances: dict[str, Database] = {}


def get_db(path: str | Path | None = None) -> Database:
    """按路径缓存的 Database 单例（Web 服务与 CLI 共用）。"""
    target = Path(path) if path else default_db_path(get_config())
    key = str(target.resolve())
    if key not in _instances:
        _instances[key] = Database(target)
    return _instances[key]


def reset_db_cache() -> None:
    _instances.clear()
