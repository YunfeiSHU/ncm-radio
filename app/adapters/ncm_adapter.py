"""网易云数据适配器（基于本地 NeteaseCloudMusicApi HTTP 服务）。

推荐用法：本地启动 NeteaseCloudMusicApi（默认 http://localhost:3000），
本适配器只负责“取数 → 规范化 → 写入 SQLite”，不处理任何加密数据库。

如需改用 pyncm：实现同样的三个方法后替换 main.py 中的适配器即可，
数据库与推荐引擎完全不需要改动。

接口文档：https://github.com/Binaryify/NeteaseCloudMusicApi
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
import random
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import requests

from app.adapters.base import BaseMusicAdapter, is_real_song_id
from app.adapters.ncm_client import NcmWebClient
from app.config import get_config, project_path
from app.db import Database
from app.dpapi import protect_text, unprotect_text
from app.models import LibraryEntry, Song
from app.utils import dedupe_key, now_iso

CHUNK = 500
SIMILAR_SONG_SEEDS = 8
TOP_ARTIST_SEEDS = 5
MAX_SUBSCRIBED_PLAYLISTS = 15
MAX_SUBSCRIBED_CANDIDATES = 120
TRIAL_SONG_TTL_SECONDS = 7 * 86400
MAX_TRIAL_SONG_CACHE = 5000

_TIMESTAMP_RE = re.compile(r"\[[^\]]+\]")
_LRC_META_WORDS = ("作词", "作曲", "编曲", "制作人", "混音", "母带", "纯音乐")

_COOKIE_ATTRS = {"path", "domain", "expires", "max-age", "httponly", "secure", "samesite", "priority"}
_UID_LINK_RE = re.compile(r"[?&]id=(\d{5,15})")
_UID_PLAIN_RE = re.compile(r"^\s*(\d{5,15})\s*$")


def extract_uid(raw_input: str) -> str | None:
    """从纯数字 UID 或网易云桌面端分享的主页链接中提取用户 ID。"""
    text = str(raw_input or "").strip()
    if not text:
        return None
    m = _UID_LINK_RE.search(text)
    if m:
        return m.group(1)
    m = _UID_PLAIN_RE.match(text)
    if m:
        return m.group(1)
    return None


def normalize_cookie_string(raw_cookie: str) -> str:
    """规范化用户粘贴的 Cookie（兼容仅粘贴 MUSIC_U 值或完整 Cookie 头）。"""
    text = str(raw_cookie or "").strip().strip('"').strip("'")
    text = re.sub(r"[\r\n]+", "; ", text)
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()
    if not text:
        return ""
    if "=" not in text:
        return f"MUSIC_U={text}"
    return text


class NCMError(RuntimeError):
    """网易云接口调用失败。"""


def _extract_wiki_tags(data: dict[str, Any] | None) -> list[str]:
    """从网易云音乐百科响应中提取曲风/语种/情绪短标签。"""
    if not isinstance(data, dict):
        return []
    found: list[str] = []

    def _push(raw: Any) -> None:
        text = str(raw or "").strip()
        if not text or len(text) > 12 or text.isdigit() or "\n" in text:
            return
        if text not in found:
            found.append(text)

    root = data.get("data") if isinstance(data.get("data"), dict) else data
    for key in ("tags", "styles", "genres"):
        val = root.get(key)
        if isinstance(val, list):
            for item in val:
                _push(item.get("name") if isinstance(item, dict) else item)

    for block in root.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        code = str(block.get("code") or "").upper()
        title = str(((block.get("uiElement") or {}).get("mainTitle") or {}).get("title") or "")
        if code and not any(k in code for k in ("STYLE", "TAG", "GENRE", "LANG", "MOOD", "REC")):
            if title and not any(k in title for k in ("曲风", "风格", "语种", "流派", "标签")):
                continue
        for creative in block.get("creatives") or []:
            if not isinstance(creative, dict):
                continue
            ui = creative.get("uiElement") or {}
            _push((ui.get("mainTitle") or {}).get("title"))
            for text_link in ui.get("textLinks") or []:
                if isinstance(text_link, dict):
                    _push(text_link.get("text"))
            for res in creative.get("resources") or []:
                if isinstance(res, dict):
                    res_ui = res.get("uiElement") or {}
                    _push((res_ui.get("mainTitle") or {}).get("title"))
    return found[:6]


def _is_instrumental_lyric(data: dict[str, Any] | None) -> bool:
    """结合歌词响应辅助判定是否纯音乐。"""
    if not isinstance(data, dict):
        return False
    if data.get("nolyric"):
        return True
    lrc_raw = str(((data.get("lrc") or {}).get("lyric")) or "").strip()
    if not lrc_raw:
        return False
    if "纯音乐" in lrc_raw:
        return True
    sung_lines = 0
    for line in lrc_raw.splitlines():
        cleaned = _TIMESTAMP_RE.sub("", line).strip()
        if not cleaned:
            continue
        if any(word in cleaned for word in _LRC_META_WORDS):
            continue
        sung_lines += 1
    return sung_lines == 0


def _song_from_track(
    track: dict[str, Any],
    source: str,
    tags: list[str] | None = None,
    recall_channel: str = "",
) -> Song:
    """把网易云 track / song 对象规范化为 Song。"""
    album = track.get("al") or track.get("album") or {}
    artists = track.get("ar") or track.get("artists") or []
    publish_ms = album.get("publishTime") or 0
    year = None
    if publish_ms:
        try:
            year = int(time.gmtime(int(publish_ms) / 1000).tm_year)
        except (ValueError, OverflowError, OSError):
            year = None
    tag_list: list[str] = []
    for tag in tags or []:
        tag = str(tag).strip()
        if tag and tag not in tag_list:
            tag_list.append(tag)
    pic_url = str(album.get("picUrl") or track.get("picUrl") or "").strip()
    if pic_url.startswith("http://"):
        pic_url = "https://" + pic_url[7:]
    if pic_url and "?" not in pic_url:
        pic_url = f"{pic_url}?param=240y240"
    return Song(
        song_id=str(track.get("id")),
        name=track.get("name") or "",
        artist_ids=[str(a.get("id")) for a in artists if a.get("id") is not None],
        artist_names=[str(a.get("name")) for a in artists if a.get("name")],
        album_name=album.get("name") or "",
        publish_year=year,
        duration_ms=int(track.get("dt") or track.get("duration") or 0),
        tags=tag_list,
        popularity=float(track.get("pop") or 0),
        source=source,  # type: ignore[arg-type]
        recall_channel=recall_channel,
        cover_url=pic_url,
        updated_at=now_iso(),
    )


class NCMAdapter(BaseMusicAdapter):
    name = "ncm"

    def __init__(self, db: Database, config: dict[str, Any] | None = None) -> None:
        self.db = db
        self.config = config or get_config()
        ds = self.config["data_source"]
        self.transport = str(ds.get("ncm_transport", "direct")).lower()
        self.base_url = str(ds.get("ncm_api_base", "http://localhost:3000")).rstrip("/")
        self.timeout = float(ds.get("request_timeout", 10))
        self.min_interval = float(ds.get("min_interval", 0.3))
        self.max_interval = float(ds.get("max_interval", 0.8))
        self.retries = int(ds.get("retries", 2))
        self.session_file = project_path(ds.get("session_file", "data/session.json"))
        self._rng = random.Random()
        self.http = requests.Session()
        self.web_client = NcmWebClient(self.http, timeout=self.timeout)
        self.user: dict[str, Any] = {}
        self._url_cache: dict[tuple[str, str], tuple[dict[str, Any], float]] = {}
        self._load_session()

    def _connect_error_message(self) -> str:
        if self.transport == "http":
            return f"无法连接 NeteaseCloudMusicApi：{self.base_url}（请先启动本地 API 服务或改用 direct 直连模式）"
        return "无法连接网易云音乐服务器，请检查网络连接"

    # ------------------------------------------------------------------ 基础
    def _sleep(self) -> None:
        time.sleep(self._rng.uniform(self.min_interval, max(self.min_interval, self.max_interval)))

    def _request(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """带超时、重试、限速的请求；默认直连网易云纯 Python 接口，可选 HTTP 代理。"""
        payload = dict(params or {})
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                if self.transport == "http":
                    http_payload = dict(payload)
                    http_payload.setdefault("timestamp", int(time.time() * 1000))
                    response = self.http.get(f"{self.base_url}{path}", params=http_payload, timeout=self.timeout)
                    response.raise_for_status()
                    data = response.json()
                else:
                    data = self.web_client.call(path, payload)
                if isinstance(data, dict):
                    return data
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
            if attempt < self.retries:
                time.sleep(0.6 * (attempt + 1))
        raise NCMError(f"请求 {path} 失败: {last_error}")

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """安全请求：任何失败都返回 None，供批量同步时逐条降级。"""
        try:
            self._sleep()
            data = self._request(path, params)
            return data
        except NCMError:
            return None

    def _safe_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """可选增强接口请求：走 _get 便于测试桩拦截，异常时静默降级返回 None。"""
        try:
            return self._get(path, params)
        except Exception:
            return None

    # ------------------------------------------------------------------ 登录 / 账号绑定
    def _load_session(self) -> None:
        if not self.session_file.exists():
            return
        try:
            data = json.loads(self.session_file.read_text(encoding="utf-8"))
            raw_cookie = data.get("cookie_enc") or data.get("cookie") or ""
            cookie = unprotect_text(raw_cookie) if raw_cookie else ""
            if cookie:
                self._apply_cookie(cookie)
            if data.get("user_id") or cookie:
                self.user = {
                    "user_id": str(data["user_id"]) if data.get("user_id") else None,
                    "nickname": data.get("nickname", ""),
                    "auth_mode": data.get("auth_mode") or ("cookie" if cookie else "uid"),
                }
        except (OSError, ValueError):
            return

    def _apply_cookie(self, cookie: str, *, clear: bool = False) -> None:
        normalized = normalize_cookie_string(cookie)
        if clear:
            self.http.cookies.clear()
        for part in normalized.split(";"):
            if "=" not in part:
                continue
            key, value = part.split("=", 1)
            key = key.strip()
            value = value.strip()
            if not key or key.lower() in _COOKIE_ATTRS:
                continue
            self.http.cookies.set(key, value)

    def _save_session(self, cookie: str | None = None) -> None:
        if cookie is not None:
            self._apply_cookie(cookie, clear=True)
        cookie_text = "; ".join(f"{c.name}={c.value}" for c in self.http.cookies)
        self.session_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "cookie_enc": protect_text(cookie_text) if cookie_text else "",
            "user_id": self.user.get("user_id"),
            "nickname": self.user.get("nickname", ""),
            "auth_mode": self.user.get("auth_mode") or ("cookie" if cookie_text else "uid"),
            "saved_at": now_iso(),
        }
        self.session_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def login_status(self) -> dict[str, Any]:
        has_cookie = len(self.http.cookies) > 0
        if has_cookie:
            data = self._get("/login/status")
            if not data:
                return {
                    "logged_in": False,
                    "auth_mode": "cookie",
                    "nickname": self.user.get("nickname", ""),
                    "user_id": self.user.get("user_id"),
                    "message": self._connect_error_message(),
                }
            account = (data.get("data") or {}).get("profile") or (data.get("profile") or {})
            if account and account.get("userId"):
                self.user = {
                    "user_id": str(account["userId"]),
                    "nickname": account.get("nickname", ""),
                    "auth_mode": "cookie",
                }
                self._save_session()
                return {
                    "logged_in": True,
                    "auth_mode": "cookie",
                    "nickname": account.get("nickname", ""),
                    "user_id": str(account["userId"]),
                    "message": "已通过 Cookie 登录",
                }

        uid = self.user.get("user_id")
        if uid:
            detail = self._get("/user/detail", {"uid": uid})
            if not detail:
                return {
                    "logged_in": False,
                    "auth_mode": "uid",
                    "nickname": self.user.get("nickname", ""),
                    "user_id": str(uid),
                    "message": self._connect_error_message(),
                }
            profile = detail.get("profile") or {}
            if profile.get("userId") or detail.get("code") == 200:
                nickname = profile.get("nickname") or self.user.get("nickname", "") or f"用户 {uid}"
                self.user = {"user_id": str(uid), "nickname": nickname, "auth_mode": "uid"}
                self._save_session()
                return {
                    "logged_in": True,
                    "auth_mode": "uid",
                    "nickname": nickname,
                    "user_id": str(uid),
                    "message": f"已绑定桌面端账号：{nickname}",
                }

        probe = self._get("/login/status")
        if not probe:
            return {
                "logged_in": False,
                "auth_mode": "",
                "nickname": "",
                "user_id": None,
                "message": self._connect_error_message(),
            }
        account = (probe.get("data") or {}).get("profile") or (probe.get("profile") or {})
        if account and account.get("userId"):
            self.user = {
                "user_id": str(account["userId"]),
                "nickname": account.get("nickname", ""),
                "auth_mode": "cookie",
            }
            self._save_session()
            return {
                "logged_in": True,
                "auth_mode": "cookie",
                "nickname": account.get("nickname", ""),
                "user_id": str(account["userId"]),
                "message": "已通过 Cookie 登录",
            }
        return {
            "logged_in": False,
            "auth_mode": "",
            "nickname": "",
            "user_id": None,
            "message": "未绑定账号，请粘贴桌面端主页链接 / UID 或 Cookie（MUSIC_U）",
        }

    def login_with_cookie(self, cookie: str) -> dict[str, Any]:
        """导入 Cookie（支持完整 Cookie 或单独 MUSIC_U 值）并校验。"""
        normalized = normalize_cookie_string(cookie)
        if not normalized:
            return {"logged_in": False, "auth_mode": "", "nickname": "", "user_id": None, "message": "Cookie 不能为空"}

        prev_cookies = {c.name: c.value for c in self.http.cookies}
        prev_user = dict(self.user)
        self._apply_cookie(normalized, clear=True)
        self.user = {"user_id": None, "nickname": "", "auth_mode": "cookie"}
        status = self.login_status()
        if status.get("logged_in") and status.get("auth_mode") == "cookie":
            self._save_session()
            self.clear_trial_song_ids()
            return status

        # 校验失败时恢复原状态，避免覆盖可用会话
        self.http.cookies.clear()
        for k, v in prev_cookies.items():
            self.http.cookies.set(k, v)
        self.user = prev_user
        if "无法连接" not in status.get("message", ""):
            status["message"] = "Cookie 无效或已过期，请重新复制包含 MUSIC_U 的 Cookie"
        return status

    def bind_uid(self, raw_input: str) -> dict[str, Any]:
        """绑定网易云桌面端个人主页链接或 UID（免扫码、免 Cookie）。"""
        uid = extract_uid(raw_input)
        if not uid:
            return {
                "logged_in": False,
                "auth_mode": "",
                "nickname": "",
                "user_id": None,
                "message": "未能识别 UID，请粘贴桌面端复制的个人主页链接（含 ?id=数字）或纯数字 UID",
            }
        detail = self._get("/user/detail", {"uid": uid})
        if not detail:
            return {
                "logged_in": False,
                "auth_mode": "",
                "nickname": "",
                "user_id": None,
                "message": self._connect_error_message(),
            }
        profile = detail.get("profile") or {}
        if not profile.get("userId") and detail.get("code") != 200:
            return {
                "logged_in": False,
                "auth_mode": "",
                "nickname": "",
                "user_id": None,
                "message": f"未找到 UID={uid} 对应的网易云账号，请检查链接是否正确",
            }
        nickname = profile.get("nickname") or f"用户 {uid}"
        self.http.cookies.clear()
        self.user = {"user_id": str(uid), "nickname": nickname, "auth_mode": "uid"}
        self._save_session()
        self.clear_trial_song_ids()
        return {
            "logged_in": True,
            "auth_mode": "uid",
            "nickname": nickname,
            "user_id": str(uid),
            "message": f"已绑定账号：{nickname}（UID {uid}）",
        }

    def qr_key(self) -> dict[str, Any]:
        """获取二维码登录 unikey。"""
        data = self._get("/login/qr/key", {"timestamp": int(time.time() * 1000)})
        unikey = ((data or {}).get("data") or {}).get("unikey")
        if not unikey:
            raise NCMError(f"获取二维码失败：{self._connect_error_message()}")
        return {"unikey": unikey}

    def qr_create(self, unikey: str) -> dict[str, Any]:
        """根据 unikey 生成二维码（返回二维码链接与 base64 图片）。"""
        data = self._get("/login/qr/create", {"key": unikey, "qrimg": "true"})
        payload = (data or {}).get("data") or {}
        if not payload.get("qrurl"):
            raise NCMError("生成二维码失败，请稍后重试")
        return {
            "unikey": unikey,
            "qrurl": payload.get("qrurl", ""),
            "qrimg": payload.get("qrimg", ""),
        }

    def qr_check(self, unikey: str) -> dict[str, Any]:
        """轮询扫码状态：801 等待 / 802 已扫待确认 / 803 成功 / 800 过期。"""
        data = self._get("/login/qr/check", {"key": unikey, "noCookie": "true"})
        code = (data or {}).get("code")
        message = (data or {}).get("message", "")
        if code == 803:
            cookie = (data or {}).get("cookie", "")
            self._save_session(cookie)
            self.clear_trial_song_ids()
            status = self.login_status()
            return {"code": 803, "message": "登录成功", **status, "logged_in": status.get("logged_in", True)}
        if code == 800:
            return {"code": 800, "message": "二维码已过期，请刷新", "logged_in": False}
        if code == 802:
            return {"code": 802, "message": "已扫码，请在手机上确认", "logged_in": False}
        return {"code": code or 801, "message": message or "等待扫码", "logged_in": False}

    def qr_login(self, timeout_seconds: int = 180) -> dict[str, Any]:
        """命令行二维码登录：打印二维码链接并轮询状态。"""
        key = self.qr_key()["unikey"]
        create = self.qr_create(key)
        print(f"[NCM] 请用网易云音乐 App 扫码登录：{create['qrurl']}")
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            time.sleep(2)
            result = self.qr_check(key)
            if result["code"] == 803:
                return result
            if result["code"] == 800:
                return result
        return {"logged_in": False, "message": "扫码登录超时", "nickname": "", "user_id": None}

    # ------------------------------------------------------------------ 同步
    def sync_user_library(self) -> dict[str, Any]:
        status = self.login_status()
        result: dict[str, Any] = {"favorites": 0, "playlists": 0, "play_counts": 0, "errors": []}
        if not status["logged_in"]:
            result["errors"].append(status["message"])
            return result

        uid = status["user_id"]
        auth_mode = status.get("auth_mode") or "cookie"

        # 读取歌单列表：同时提取“我喜欢的音乐”歌单（specialType == 5）和自建歌单
        playlists_resp = self._get("/user/playlist", {"uid": uid, "limit": 1000})
        playlists = (playlists_resp or {}).get("playlist") or []
        fav_playlist_id = None
        fav_added_at: dict[str, str] = {}
        for playlist in playlists:
            if playlist.get("specialType") == 5 and playlist.get("id"):
                fav_playlist_id = playlist["id"]
                detail = self._get("/playlist/detail", {"id": fav_playlist_id})
                for item in ((detail or {}).get("playlist") or {}).get("trackIds") or []:
                    sid = str(item.get("id") or "")
                    at_ms = item.get("at") or 0
                    if sid and at_ms:
                        try:
                            fav_added_at[sid] = datetime.fromtimestamp(int(at_ms) / 1000).isoformat(timespec="seconds")
                        except (ValueError, OverflowError, OSError):
                            pass
                break

        liked_ids: list[str] = []
        favourite_tracks: list[dict[str, Any]] = []
        if auth_mode == "cookie":
            like_data = self._get("/likelist", {"uid": uid})
            if like_data and isinstance(like_data.get("ids"), list):
                liked_ids = [str(song_id) for song_id in like_data["ids"]]
                favourite_tracks = self._song_details(liked_ids)

        # UID 绑定模式或 /likelist 不可用时，回退读取“我喜欢的音乐”歌单曲目
        if not favourite_tracks and fav_playlist_id:
            fav_track_data = self._get("/playlist/track/all", {"id": fav_playlist_id, "limit": 1000})
            favourite_tracks = (fav_track_data or {}).get("songs") or []
            liked_ids = [str(track["id"]) for track in favourite_tracks if track.get("id") is not None]

        if not favourite_tracks:
            result["errors"].append("获取“我喜欢的音乐”失败（如仅绑定 UID，请确认该歌单未设为隐私，或改用 Cookie 导入）")

        liked_id_set = set(liked_ids)
        if favourite_tracks:
            self.db.upsert_songs(
                [_song_from_track(track, "ncm_fav") for track in favourite_tracks]
            )
            self.db.upsert_library_entries(
                [
                    LibraryEntry(
                        song_id=str(track["id"]),
                        is_favorite=True,
                        added_at=fav_added_at.get(str(track["id"])) or now_iso(),
                    )
                    for track in favourite_tracks
                ]
            )
            result["favorites"] = len(favourite_tracks)

        # 自建歌单：先合并同一首歌所属的多个歌单及标签，避免 upsert 覆盖
        playlist_map: dict[str, set[str]] = {}
        playlist_tracks: dict[str, dict[str, Any]] = {}
        playlist_song_tags: dict[str, list[str]] = {}
        subscribed_playlists: list[dict[str, Any]] = []
        for playlist in playlists:
            if playlist.get("specialType") == 5:  # 我喜欢的音乐，已单独处理
                continue
            if str((playlist.get("creator") or {}).get("userId")) != str(uid):
                if playlist.get("tags") and playlist.get("id"):
                    subscribed_playlists.append(playlist)
                continue
            playlist_id = playlist.get("id")
            name = playlist.get("name", "")
            track_data = self._get("/playlist/track/all", {"id": playlist_id, "limit": 1000})
            tracks = (track_data or {}).get("songs") or []
            if not tracks:
                result["errors"].append(f"歌单《{name}》读取失败或为空")
                continue
            tags = [str(tag).strip() for tag in (playlist.get("tags") or []) if str(tag).strip()]
            for track in tracks:
                sid = str(track["id"])
                playlist_tracks[sid] = track
                playlist_map.setdefault(sid, set()).add(name)
                merged_tags = playlist_song_tags.setdefault(sid, [])
                for tag in tags:
                    if tag not in merged_tags:
                        merged_tags.append(tag)
            result["playlists"] += 1

        # 维度 2：吸收用户收藏的他人精选歌单标签（不污染红心收藏数，未收藏曲目进入候选池）
        subscribed_candidates: dict[str, dict[str, Any]] = {}
        for playlist in subscribed_playlists[:MAX_SUBSCRIBED_PLAYLISTS]:
            playlist_id = playlist.get("id")
            tags = [str(tag).strip() for tag in (playlist.get("tags") or []) if str(tag).strip()]
            if not playlist_id or not tags:
                continue
            track_data = self._safe_get("/playlist/track/all", {"id": playlist_id, "limit": 200})
            for track in (track_data or {}).get("songs") or []:
                if track.get("id") is None:
                    continue
                sid = str(track["id"])
                if sid in liked_id_set or sid in playlist_tracks:
                    merged_tags = playlist_song_tags.setdefault(sid, [])
                    for tag in tags:
                        if tag not in merged_tags:
                            merged_tags.append(tag)
                elif len(subscribed_candidates) < MAX_SUBSCRIBED_CANDIDATES:
                    existing_cand = subscribed_candidates.get(sid)
                    if existing_cand is None:
                        subscribed_candidates[sid] = _song_from_track(
                            track, "ncm_candidate", tags=tags, recall_channel="simi_playlist"
                        ).model_dump()
                    else:
                        cand_tags = existing_cand.setdefault("tags", [])
                        for tag in tags:
                            if tag not in cand_tags:
                                cand_tags.append(tag)

        if playlist_tracks:
            self.db.upsert_songs(
                [
                    _song_from_track(
                        track,
                        "ncm_fav" if sid in liked_id_set else "ncm_playlist",
                        playlist_song_tags.get(sid),
                    )
                    for sid, track in playlist_tracks.items()
                ]
            )
        fav_only_tags = {
            sid: tags
            for sid, tags in playlist_song_tags.items()
            if sid in liked_id_set and sid not in playlist_tracks and tags
        }
        if fav_only_tags:
            self.db.update_song_tags(fav_only_tags)
        if subscribed_candidates:
            self.db.upsert_songs(list(subscribed_candidates.values()))
        if playlist_map:
            self.db.upsert_library_entries(
                [
                    LibraryEntry(song_id=song_id, playlist_names=sorted(names), added_at=now_iso())
                    for song_id, names in playlist_map.items()
                ]
            )

        # 听歌排行（最近一周 weekData + 所有时间 allData），用于 play_count 权重
        play_counts: dict[str, int] = {}
        for record_type in ("1", "0"):
            record = self._get("/user/record", {"uid": uid, "type": record_type}) or {}
            items = record.get("allData") or record.get("weekData") or []
            for item in items:
                song_id = str((item.get("song") or {}).get("id") or "")
                if not song_id:
                    continue
                count = int(item.get("playCount") or 0) or int(item.get("score") or 0)
                if count > 0:
                    play_counts[song_id] = max(play_counts.get(song_id, 0), count)
        if play_counts:
            known = {song["song_id"] for song in self.db.get_songs(list(play_counts))}
            details = self._song_details([sid for sid in play_counts if sid not in known])
            if details:
                self.db.upsert_songs([_song_from_track(track, "ncm_playlist") for track in details])
            self.db.upsert_library_entries(
                [
                    LibraryEntry(song_id=song_id, play_count=count, added_at=now_iso())
                    for song_id, count in play_counts.items()
                ]
            )
            result["play_counts"] = len(play_counts)

        # 维度 1：为缺少标签的收藏歌曲补全曲风百科/纯音乐标签
        if liked_ids:
            try:
                self.enrich_song_tags(liked_ids, max_fetch=25)
            except Exception:
                pass

        self.db.set_sync_time()
        return result

    def _song_details(self, song_ids: list[str]) -> list[dict[str, Any]]:
        tracks: list[dict[str, Any]] = []
        for start in range(0, len(song_ids), CHUNK):
            chunk = song_ids[start : start + CHUNK]
            data = self._get("/song/detail", {"ids": ",".join(chunk)})
            tracks.extend((data or {}).get("songs") or [])
        return tracks

    def ensure_covers(self, song_ids: list[str]) -> dict[str, str]:
        """按需批量补全缺失的网易云专辑封面并写回 SQLite。"""
        candidates = [str(sid).strip() for sid in song_ids if is_real_song_id(str(sid))]
        if not candidates:
            return {}
        existing = self.db.get_songs(candidates)
        found: dict[str, str] = {
            row["song_id"]: str(row.get("cover_url") or "")
            for row in existing
            if row.get("cover_url")
        }
        missing = [sid for sid in dict.fromkeys(candidates) if sid not in found]
        if not missing:
            return found

        try:
            tracks = self._song_details(missing)
        except Exception:
            tracks = []
        updates: dict[str, str] = {}
        for track in tracks:
            parsed = _song_from_track(track, "ncm_candidate")
            if parsed.cover_url:
                updates[parsed.song_id] = parsed.cover_url
                found[parsed.song_id] = parsed.cover_url
        if updates:
            self.db.update_cover_urls(updates)
        return found

    def enrich_song_tags(self, song_ids: list[str], max_fetch: int = 30) -> int:
        """维度 1：按需批量补全缺失曲风百科与纯音乐标签，并记录缓存防重复请求。"""
        candidates = [str(sid).strip() for sid in dict.fromkeys(song_ids) if is_real_song_id(str(sid))]
        if not candidates or max_fetch <= 0:
            return 0

        raw_cache = self.db.load_profile("enriched_song_ids", {})
        enriched_map: dict[str, str] = dict(raw_cache) if isinstance(raw_cache, dict) else {}
        songs_by_id = {row["song_id"]: row for row in self.db.get_songs(candidates)}

        targets: list[str] = []
        for sid in candidates:
            row = songs_by_id.get(sid)
            if not row or sid in enriched_map:
                continue
            if len(row.get("tags") or []) < 2:
                targets.append(sid)
                if len(targets) >= max_fetch:
                    break

        if not targets:
            return 0

        tag_updates: dict[str, list[str]] = {}
        stamp = now_iso()
        for sid in targets:
            wiki = self._safe_get("/song/wiki/summary", {"id": sid})
            new_tags = _extract_wiki_tags(wiki)
            if not new_tags:
                lyric = self._safe_get("/lyric", {"id": sid})
                if _is_instrumental_lyric(lyric):
                    new_tags = ["纯音乐"]

            existing_tags = list(songs_by_id[sid].get("tags") or [])
            merged = list(existing_tags)
            for tag in new_tags:
                if tag not in merged:
                    merged.append(tag)
            if len(merged) > len(existing_tags):
                tag_updates[sid] = merged
            enriched_map[sid] = stamp

        if tag_updates:
            self.db.update_song_tags(tag_updates)

        if len(enriched_map) > 2000:
            enriched_map = dict(sorted(enriched_map.items(), key=lambda kv: str(kv[1]), reverse=True)[:2000])
        self.db.save_profile("enriched_song_ids", enriched_map)
        return len(tag_updates)

    # ------------------------------------------------------------------ 候选
    def fetch_discovery_candidates(
        self,
        seed_song_ids: list[str],
        seed_artist_ids: list[str],
        limit: int = 240,
    ) -> int:
        is_cookie_mode = self.user.get("auth_mode") == "cookie" and len(self.http.cookies) > 0
        if not seed_song_ids and not seed_artist_ids and not is_cookie_mode:
            return 0

        library = self.db.get_library_songs()
        known_ids = {song["song_id"] for song in library}
        known_keys = {dedupe_key(song.get("name", ""), song.get("artist_names")) for song in library}

        collected: dict[str, dict[str, Any]] = {}
        errors = 0

        def _merge_candidate(song: Song) -> bool:
            if song.song_id in known_ids:
                return False
            key = dedupe_key(song.name, song.artist_names)
            if key in known_keys:
                return False
            existing = collected.get(song.song_id)
            if existing is not None:
                cur_tags = existing.setdefault("tags", [])
                for tag in song.tags:
                    if tag not in cur_tags:
                        cur_tags.append(tag)
                return False
            if len(collected) >= limit:
                return False
            collected[song.song_id] = song.model_dump()
            return True

        # 维度 3A：Cookie 态接入云端日推与私人 FM 预召回池（UID 模式安全跳过）
        if is_cookie_mode and len(collected) < limit:
            daily = self._safe_get("/recommend/songs")
            daily_tracks = (
                ((daily or {}).get("data") or {}).get("dailySongs")
                or (daily or {}).get("recommend")
                or []
            )
            daily_cap = min(45, max(10, limit // 3))
            daily_added = 0
            for track in daily_tracks:
                if track.get("id") is None or track.get("noCopyrightRcmd"):
                    continue
                if _merge_candidate(_song_from_track(track, "ncm_candidate", recall_channel="cloud_feed")):
                    daily_added += 1
                    if daily_added >= daily_cap or len(collected) >= limit:
                        break

            fm_cap = min(15, max(5, limit // 8))
            fm_added = 0
            for _ in range(2):
                if fm_added >= fm_cap or len(collected) >= limit:
                    break
                fm_data = self._safe_get("/personal_fm")
                for track in (fm_data or {}).get("data") or []:
                    if track.get("id") is None or track.get("noCopyrightRcmd"):
                        continue
                    if _merge_candidate(_song_from_track(track, "ncm_candidate", recall_channel="cloud_feed")):
                        fm_added += 1
                        if fm_added >= fm_cap or len(collected) >= limit:
                            break

        # 维度 3B：相似单曲扩散
        for song_id in seed_song_ids[:SIMILAR_SONG_SEEDS]:
            if len(collected) >= limit:
                break
            data = self._get("/simi/song", {"id": song_id})
            if data is None:
                errors += 1
                continue
            for track in (data or {}).get("songs") or []:
                if track.get("id") is None or track.get("noCopyrightRcmd"):
                    continue
                _merge_candidate(_song_from_track(track, "ncm_candidate", recall_channel="simi_song"))
                if len(collected) >= limit:
                    break

        # 维度 2：相似公共歌单共现召回（按出现频次反哺官方歌单标签）
        if seed_song_ids and len(collected) < limit:
            seen_playlists: set[str] = set()
            playlist_tags_by_id: dict[str, list[str]] = {}
            for song_id in seed_song_ids[:4]:
                if len(seen_playlists) >= 6:
                    break
                pl_resp = self._safe_get("/simi/playlist", {"id": song_id, "limit": 4})
                for pl in (pl_resp or {}).get("playlists") or []:
                    pid = str(pl.get("id") or "").strip()
                    if not pid or pid in seen_playlists:
                        continue
                    seen_playlists.add(pid)
                    playlist_tags_by_id[pid] = [
                        str(t).strip() for t in (pl.get("tags") or []) if str(t).strip()
                    ]
                    if len(seen_playlists) >= 6:
                        break

            co_tracks: dict[str, dict[str, Any]] = {}
            co_tag_counts: dict[str, Counter[str]] = defaultdict(Counter)
            for pid, pl_tags in playlist_tags_by_id.items():
                track_data = self._safe_get("/playlist/track/all", {"id": pid, "limit": 30})
                for track in (track_data or {}).get("songs") or []:
                    if track.get("id") is None or track.get("noCopyrightRcmd"):
                        continue
                    sid = str(track["id"])
                    co_tracks[sid] = track
                    for tag in pl_tags:
                        co_tag_counts[sid][tag] += 1

            for sid, track in co_tracks.items():
                if len(collected) >= limit:
                    break
                top_co_tags = [tag for tag, _ in co_tag_counts[sid].most_common(4)]
                _merge_candidate(
                    _song_from_track(
                        track,
                        "ncm_candidate",
                        tags=top_co_tags,
                        recall_channel="simi_playlist",
                    )
                )

        # 维度 3D：种子歌手热门曲 + 相似歌手扩展
        artist_seeds = seed_artist_ids[:TOP_ARTIST_SEEDS]
        if artist_seeds and len(collected) < limit:
            for idx, artist_id in enumerate(artist_seeds):
                if len(collected) >= limit:
                    break
                remaining_artists = len(artist_seeds) - idx
                per_artist_cap = max(8, (limit - len(collected) + remaining_artists - 1) // remaining_artists)
                data = self._get("/artist/top/song", {"id": artist_id})
                if data is None:
                    errors += 1
                    continue
                added_for_artist = 0
                for track in (data or {}).get("songs") or []:
                    if track.get("id") is None or track.get("noCopyrightRcmd"):
                        continue
                    if _merge_candidate(_song_from_track(track, "ncm_candidate", recall_channel="artist_extend")):
                        added_for_artist += 1
                        if len(collected) >= limit or added_for_artist >= per_artist_cap:
                            break

        if seed_artist_ids and len(collected) < limit:
            seed_artist_set = {str(aid) for aid in seed_artist_ids}
            simi_artist_ids: list[str] = []
            for artist_id in seed_artist_ids[:3]:
                simi_resp = self._safe_get("/simi/artist", {"id": artist_id})
                for art in ((simi_resp or {}).get("artists") or [])[:3]:
                    aid = str(art.get("id") or "").strip()
                    if aid and aid not in seed_artist_set and aid not in simi_artist_ids:
                        simi_artist_ids.append(aid)

            for aid in simi_artist_ids[:6]:
                if len(collected) >= limit:
                    break
                top_resp = self._safe_get("/artist/top/song", {"id": aid})
                added = 0
                for track in (top_resp or {}).get("songs") or []:
                    if track.get("id") is None or track.get("noCopyrightRcmd"):
                        continue
                    if _merge_candidate(_song_from_track(track, "ncm_candidate", recall_channel="artist_extend")):
                        added += 1
                        if added >= 6 or len(collected) >= limit:
                            break

        if collected:
            self.db.upsert_songs(list(collected.values()))
            try:
                self.enrich_song_tags(list(collected.keys()), max_fetch=25)
            except Exception:
                pass
        if errors:
            raise NCMError(f"{errors} 个候选接口调用失败，已跳过")
        return len(collected)

    # ------------------------------------------------------------------ 试听片段缓存与批量可播过滤
    def _load_trial_song_ids(self) -> dict[str, str]:
        raw = self.db.load_profile("trial_song_ids", {})
        if not isinstance(raw, dict):
            return {}
        cutoff = datetime.now().timestamp() - TRIAL_SONG_TTL_SECONDS
        active: dict[str, str] = {}
        for sid, stamp in raw.items():
            sid_str = str(sid).strip()
            if not sid_str:
                continue
            try:
                if datetime.fromisoformat(str(stamp)).timestamp() >= cutoff:
                    active[sid_str] = str(stamp)
            except (TypeError, ValueError):
                continue
        return active

    def _mark_trial_songs(self, song_ids: Iterable[str]) -> None:
        cleaned = [str(sid).strip() for sid in song_ids if str(sid).strip()]
        if not cleaned:
            return
        cache = self._load_trial_song_ids()
        stamp = now_iso()
        changed = False
        for sid in cleaned:
            if sid not in cache:
                changed = True
            cache[sid] = stamp
        if not changed and len(cache) <= MAX_TRIAL_SONG_CACHE:
            return
        if len(cache) > MAX_TRIAL_SONG_CACHE:
            cache = dict(sorted(cache.items(), key=lambda kv: kv[1], reverse=True)[:MAX_TRIAL_SONG_CACHE])
        self.db.save_profile("trial_song_ids", cache)

    def _unmark_trial_songs(self, song_ids: Iterable[str]) -> None:
        targets = {str(sid).strip() for sid in song_ids if str(sid).strip()}
        if not targets:
            return
        cache = self._load_trial_song_ids()
        if not (targets & cache.keys()):
            return
        for sid in targets:
            cache.pop(sid, None)
        self.db.save_profile("trial_song_ids", cache)

    def clear_trial_song_ids(self) -> None:
        self._url_cache.clear()
        self.db.save_profile("trial_song_ids", {})

    # ------------------------------------------------------------------ 音频直链
    @staticmethod
    def _extract_free_trial(entry: dict[str, Any]) -> tuple[bool, int | None]:
        info = entry.get("freeTrialInfo")
        if not info:
            return False, None
        if isinstance(info, dict):
            raw_end = info.get("end")
            try:
                trial_end = int(raw_end) if raw_end is not None else None
            except (TypeError, ValueError):
                trial_end = None
            return True, trial_end
        return True, None

    @classmethod
    def _detect_trial_clip(cls, entry: dict[str, Any], duration_ms: int = 0) -> tuple[bool, int | None]:
        is_trial, trial_end = cls._extract_free_trial(entry)
        if is_trial:
            return True, trial_end
        try:
            stream_ms = int(entry.get("time") or 0)
        except (TypeError, ValueError):
            stream_ms = 0
        if duration_ms >= 90_000 and 0 < stream_ms <= 65_000 and stream_ms < duration_ms * 0.45:
            return True, int(stream_ms // 1000)
        return False, None

    def get_song_url(
        self,
        song_id: str,
        level: str = "exhigh",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """获取网易云歌曲可播放音频直链（内置 5 分钟缓存，支持刷新与试听降级）。"""
        sid = str(song_id).strip()
        cache_key = (sid, level)
        if force_refresh:
            self._url_cache.pop(cache_key, None)
        else:
            cached = self._url_cache.get(cache_key)
            if cached and cached[1] > time.time():
                return dict(cached[0])

        song_duration_ms = int(((self.db.get_song(sid)) or {}).get("duration_ms") or 0)
        had_api_response = False
        entry: dict[str, Any] = {}
        try:
            data = self._request("/song/url/v1", {"id": sid, "level": level})
            had_api_response = True
            items = data.get("data") or []
            if items and isinstance(items[0], dict):
                entry = items[0]
        except NCMError:
            entry = {}

        url = str(entry.get("url") or "").strip()
        is_trial, trial_end = self._detect_trial_clip(entry, song_duration_ms) if url else (False, None)

        # 若返回 VIP 试听片段且请求了较高音质，尝试降级到标准音质看能否拿到完整版
        if url and is_trial and level != "standard":
            for path, req_params in (
                ("/song/url/v1", {"id": sid, "level": "standard"}),
                ("/song/url", {"id": sid, "br": 128000}),
            ):
                try:
                    alt = self._request(path, req_params)
                    had_api_response = True
                    alt_items = alt.get("data") or []
                    if alt_items and isinstance(alt_items[0], dict):
                        alt_entry = alt_items[0]
                        alt_url = str(alt_entry.get("url") or "").strip()
                        alt_trial, alt_end = self._detect_trial_clip(alt_entry, song_duration_ms)
                        if alt_url and not alt_trial:
                            entry = alt_entry
                            url = alt_url
                            is_trial = False
                            trial_end = alt_end
                            break
                except NCMError:
                    continue

        if not url:
            try:
                fallback = self._request("/song/url", {"id": sid})
                had_api_response = True
                items = fallback.get("data") or []
                if items and isinstance(items[0], dict):
                    entry = items[0]
                    url = str(entry.get("url") or "").strip()
                    is_trial, trial_end = self._detect_trial_clip(entry, song_duration_ms) if url else (False, None)
            except NCMError:
                url = ""

        if not url:
            if had_api_response:
                self._mark_trial_songs([sid])
            return {
                "ok": False,
                "song_id": sid,
                "url": "",
                "message": "未能获取该歌曲的播放音频（可能受版权限制或网络异常）",
            }

        if is_trial:
            self._mark_trial_songs([sid])
        else:
            self._unmark_trial_songs([sid])

        result = {
            "ok": True,
            "song_id": sid,
            "url": url,
            "level": str(entry.get("level") or level),
            "br": int(entry.get("br") or 0),
            "free_trial": is_trial,
            "free_trial_end": trial_end,
        }
        self._url_cache[cache_key] = (result, time.time() + 300)
        return dict(result)

    def filter_playable_songs(
        self,
        songs: list[Any],
        limit: int,
        level: str = "exhigh",
    ) -> list[Any]:
        """批量预检歌曲可播性，过滤仅试听片段或无版权曲目并缓存完整直链。"""
        if not songs or limit <= 0:
            return []

        trial_map = self._load_trial_song_ids()
        now_ts = time.time()
        playable: list[Any] = []
        pending: list[Any] = []

        def _cache_playable(sid: str, entry: dict[str, Any], used_level: str) -> None:
            res = {
                "ok": True,
                "song_id": sid,
                "url": str(entry.get("url") or "").strip(),
                "level": str(entry.get("level") or used_level),
                "br": int(entry.get("br") or 0),
                "free_trial": False,
                "free_trial_end": None,
            }
            self._url_cache[(sid, level)] = (res, time.time() + 300)

        def _flush_pending() -> None:
            nonlocal pending
            if not pending:
                return
            batch = pending
            pending = []
            batch_ids = [str(s.song_id).strip() for s in batch]
            duration_by_id = {
                str(s.song_id).strip(): int(getattr(s, "duration_ms", 0) or 0)
                for s in batch
            }

            try:
                resp = self._request("/song/url/v1", {"id": ",".join(batch_ids), "level": level})
            except NCMError:
                # 瞬时网络异常时放行本批，避免误拉黑可播曲目
                for song in batch:
                    if len(playable) >= limit:
                        break
                    playable.append(song)
                return

            entries: dict[str, dict[str, Any]] = {
                str(item.get("id")): item
                for item in (resp.get("data") or [])
                if isinstance(item, dict) and item.get("id") is not None
            }

            confirmed_playable: set[str] = set()
            downgrade_ids: list[str] = []
            for sid in batch_ids:
                entry = entries.get(sid) or {}
                url = str(entry.get("url") or "").strip()
                is_trial, _ = self._detect_trial_clip(entry, duration_by_id.get(sid, 0)) if url else (False, None)
                if url and not is_trial:
                    confirmed_playable.add(sid)
                    _cache_playable(sid, entry, level)
                else:
                    downgrade_ids.append(sid)

            verdict_known = level == "standard"
            if downgrade_ids:
                still_bad = list(downgrade_ids)
                if level != "standard":
                    try:
                        alt_v1 = self._request(
                            "/song/url/v1",
                            {"id": ",".join(still_bad), "level": "standard"},
                        )
                        verdict_known = True
                        alt_map = {
                            str(item.get("id")): item
                            for item in (alt_v1.get("data") or [])
                            if isinstance(item, dict) and item.get("id") is not None
                        }
                        next_bad: list[str] = []
                        for sid in still_bad:
                            alt_entry = alt_map.get(sid) or {}
                            alt_url = str(alt_entry.get("url") or "").strip()
                            alt_trial, _ = (
                                self._detect_trial_clip(alt_entry, duration_by_id.get(sid, 0))
                                if alt_url
                                else (False, None)
                            )
                            if alt_url and not alt_trial:
                                confirmed_playable.add(sid)
                                _cache_playable(sid, alt_entry, "standard")
                            else:
                                next_bad.append(sid)
                        still_bad = next_bad
                    except NCMError:
                        pass

                if still_bad:
                    try:
                        alt_legacy = self._request(
                            "/song/url",
                            {"id": ",".join(still_bad), "br": 128000},
                        )
                        verdict_known = True
                        leg_map = {
                            str(item.get("id")): item
                            for item in (alt_legacy.get("data") or [])
                            if isinstance(item, dict) and item.get("id") is not None
                        }
                        next_bad = []
                        for sid in still_bad:
                            leg_entry = leg_map.get(sid) or {}
                            leg_url = str(leg_entry.get("url") or "").strip()
                            leg_trial, _ = (
                                self._detect_trial_clip(leg_entry, duration_by_id.get(sid, 0))
                                if leg_url
                                else (False, None)
                            )
                            if leg_url and not leg_trial:
                                confirmed_playable.add(sid)
                                _cache_playable(sid, leg_entry, "standard")
                            else:
                                next_bad.append(sid)
                        still_bad = next_bad
                    except NCMError:
                        pass

                if verdict_known and still_bad:
                    self._mark_trial_songs(still_bad)
                    for sid in still_bad:
                        trial_map[sid] = "1"

            for song in batch:
                if len(playable) >= limit:
                    break
                sid = str(song.song_id).strip()
                if sid in confirmed_playable:
                    playable.append(song)
                elif not verdict_known and sid not in trial_map:
                    playable.append(song)

        batch_size = min(30, max(limit * 2, 20))
        for song in songs:
            if len(playable) >= limit:
                break
            sid = str(song.song_id).strip()
            if getattr(song, "local_path", None) or not is_real_song_id(sid):
                playable.append(song)
                continue
            if sid in trial_map:
                continue
            cached = self._url_cache.get((sid, level))
            if cached and cached[1] > now_ts:
                info = cached[0]
                if info.get("ok") and info.get("url") and not info.get("free_trial"):
                    playable.append(song)
                continue
            pending.append(song)
            if len(pending) >= batch_size:
                _flush_pending()

        if len(playable) < limit and pending:
            _flush_pending()

        return playable[:limit]

    # ------------------------------------------------------------------ 反馈双向同步
    def sync_feedback(self, song_id: str, action: str) -> tuple[bool, str]:
        """将喜欢 / 取消喜欢 / 不喜欢同步写回网易云账号（仅 Cookie 登录态支持）。"""
        sid = str(song_id).strip()
        if not is_real_song_id(sid):
            return False, "仅本地生效（非网易云曲目）"
        if self.user.get("auth_mode") != "cookie" or len(self.http.cookies) == 0:
            return False, "仅本地生效（导入 Cookie 后可同步至网易云）"

        try:
            if action in ("like", "unlike"):
                like_flag = action == "like"
                path = "/like" if self.transport == "http" else "/song/like"
                resp = self._request(path, {"id": sid, "like": "true" if like_flag else "false"})
                if resp.get("code") == 200:
                    return True, "已同步红心到网易云" if like_flag else "已从网易云我喜欢移除"
                msg = resp.get("message") or resp.get("msg") or f"code={resp.get('code')}"
                return False, f"网易云同步未成功（{msg}），已保留本地状态"

            if action == "dislike":
                resp = self._request("/fm_trash", {"id": sid})
                if resp.get("code") == 200:
                    return True, "已同步网易云不再推荐"
                msg = resp.get("message") or resp.get("msg") or f"code={resp.get('code')}"
                return False, f"网易云同步未成功（{msg}），已本地拉黑"
        except Exception as exc:
            return False, f"网易云同步失败（{exc}），已保留本地操作"

        return False, ""

    # ------------------------------------------------------------------ 本地
    @staticmethod
    def local_dir() -> str:
        return str(get_config()["data_source"].get("local_music_dir") or "")

    def close(self) -> None:
        self.http.close()
