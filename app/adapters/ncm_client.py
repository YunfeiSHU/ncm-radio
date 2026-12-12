"""纯 Python 网易云音乐接口客户端（weapi / eapi 加密直连 music.163.com）。

替代外部 Node.js NeteaseCloudMusicApi 进程，保持与原 HTTP 路径一致的返回结构。
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import string
import time
from typing import Any

import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

_MODULUS = int(
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725"
    "152b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e0312"
    "ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424"
    "d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7",
    16,
)
_PUBKEY = 0x10001
_NONCE = b"0CoJUm6Qyw8W8jud"
_WEAPI_IV = b"0102030405060708"
_EAPI_KEY = b"e82ckenh8dichen8"
_BASE62 = string.ascii_letters + string.digits
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _aes_cbc_b64(text: bytes, key: bytes) -> bytes:
    cipher = AES.new(key, AES.MODE_CBC, _WEAPI_IV)
    encrypted = cipher.encrypt(pad(text, AES.block_size))
    return base64.b64encode(encrypted)


def weapi_encrypt(payload: dict[str, Any]) -> dict[str, str]:
    """生成网易云 weapi 表单参数（params, encSecKey）。"""
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    sec_key = "".join(random.choice(_BASE62) for _ in range(16)).encode("ascii")
    first = _aes_cbc_b64(text, _NONCE)
    params = _aes_cbc_b64(first, sec_key).decode("ascii")
    reversed_key = sec_key[::-1]
    enc_num = pow(int.from_bytes(reversed_key, "big"), _PUBKEY, _MODULUS)
    enc_sec_key = f"{enc_num:0256x}"
    return {"params": params, "encSecKey": enc_sec_key}


def eapi_encrypt(api_path: str, payload: dict[str, Any]) -> dict[str, str]:
    """生成网易云 eapi 表单参数（params）。"""
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    digest_src = f"nobody{api_path}use{text}md5forencrypt".encode("utf-8")
    digest = hashlib.md5(digest_src).hexdigest()
    raw = f"{api_path}-36cd479b6b5-{text}-36cd479b6b5-{digest}".encode("utf-8")
    cipher = AES.new(_EAPI_KEY, AES.MODE_ECB)
    encrypted = cipher.encrypt(pad(raw, AES.block_size))
    return {"params": encrypted.hex().upper()}


class NcmWebClient:
    """无状态的网易云接口分发器，复用外部提供的 requests.Session。"""

    WEB_ORIGIN = "https://music.163.com"
    EAPI_ORIGIN = "https://interface3.music.163.com"

    def __init__(self, session: requests.Session, timeout: float = 10.0) -> None:
        self.http = session
        self.timeout = timeout

    def _headers(self, referer: str = "https://music.163.com/") -> dict[str, str]:
        return {
            "User-Agent": _USER_AGENT,
            "Referer": referer,
            "Origin": "https://music.163.com",
            "Accept": "*/*",
        }

    def _csrf(self) -> str:
        return self.http.cookies.get("__csrf") or ""

    def _post_weapi(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = dict(payload)
        csrf = self._csrf()
        if csrf and "csrf_token" not in body:
            body["csrf_token"] = csrf
        url = f"{self.WEB_ORIGIN}{path}"
        if csrf:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}csrf_token={csrf}"
        resp = self.http.post(
            url,
            data=weapi_encrypt(body),
            headers=self._headers(),
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    def _post_eapi(self, eapi_url_path: str, sign_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        header_obj = {
            "os": "pc",
            "appver": "3.0.18",
            "osver": "Microsoft-Windows-10-Professional-build-22631-64bit",
            "channel": "netease",
            "requestId": f"{int(time.time() * 1000)}_{random.randint(1000, 9999)}",
        }
        music_u = self.http.cookies.get("MUSIC_U")
        if music_u:
            header_obj["MUSIC_U"] = music_u
        csrf = self._csrf()
        if csrf:
            header_obj["__csrf"] = csrf
        body = dict(payload)
        body["header"] = json.dumps(header_obj, separators=(",", ":"))
        headers = self._headers("https://music.163.com")
        headers["Cookie"] = f"os=pc; appver=3.0.18; " + "; ".join(
            f"{c.name}={c.value}" for c in self.http.cookies
        )
        resp = self.http.post(
            f"{self.EAPI_ORIGIN}{eapi_url_path}",
            data=eapi_encrypt(sign_path, body),
            headers=headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    def call(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """按与 NeteaseCloudMusicApi 兼容的路径路由到网易云真实接口。"""
        p = dict(params or {})

        if path == "/login/status":
            data = self._post_weapi("/weapi/w/nuser/account/get", {})
            if "data" not in data:
                return {"code": data.get("code", 200), "data": data, **data}
            return data

        if path == "/user/detail":
            uid = str(p.get("uid") or "").strip()
            return self._post_weapi(f"/weapi/v1/user/detail/{uid}", {})

        if path == "/user/playlist":
            return self._post_weapi(
                "/weapi/user/playlist",
                {
                    "uid": p.get("uid"),
                    "limit": int(p.get("limit", 1000)),
                    "offset": int(p.get("offset", 0)),
                    "includeVideo": True,
                },
            )

        if path == "/playlist/detail":
            return self._post_weapi(
                "/weapi/v6/playlist/detail",
                {"id": p.get("id"), "n": 100000, "s": int(p.get("s", 8))},
            )

        if path == "/playlist/track/all":
            pid = p.get("id")
            limit = int(p.get("limit", 1000))
            offset = int(p.get("offset", 0))
            detail = self._post_weapi(
                "/weapi/v6/playlist/detail",
                {"id": pid, "n": 0, "s": 0},
            )
            track_ids = [
                str(item["id"])
                for item in ((detail.get("playlist") or {}).get("trackIds") or [])
                if item.get("id") is not None
            ]
            sliced = track_ids[offset : offset + limit]
            if not sliced:
                return {"code": detail.get("code", 200), "songs": []}
            songs: list[dict[str, Any]] = []
            for start in range(0, len(sliced), 500):
                chunk = sliced[start : start + 500]
                res = self.call("/song/detail", {"ids": ",".join(chunk)})
                songs.extend(res.get("songs") or [])
            return {"code": 200, "songs": songs}

        if path == "/likelist":
            return self._post_weapi("/weapi/song/like/get", {"uid": p.get("uid")})

        if path == "/song/detail":
            raw_ids = str(p.get("ids") or "")
            id_list = [int(x.strip()) for x in raw_ids.split(",") if x.strip().isdigit()]
            if not id_list:
                return {"code": 200, "songs": []}
            c_param = json.dumps([{"id": sid} for sid in id_list], separators=(",", ":"))
            return self._post_weapi("/weapi/v3/song/detail", {"c": c_param})

        if path == "/user/record":
            return self._post_weapi(
                "/weapi/v1/play/record",
                {"uid": p.get("uid"), "type": int(p.get("type", 0))},
            )

        if path == "/simi/song":
            return self._post_weapi(
                "/weapi/v1/discovery/simiSong",
                {"songid": p.get("id"), "limit": int(p.get("limit", 50)), "offset": int(p.get("offset", 0))},
            )

        if path == "/artist/top/song":
            return self._post_weapi("/weapi/artist/top/song", {"id": p.get("id")})

        if path == "/song/wiki/summary":
            return self._post_eapi(
                "/eapi/song/wiki/summary/get",
                "/api/song/wiki/summary/get",
                {"songId": str(p.get("id") or "").strip()},
            )

        if path == "/lyric":
            return self._post_weapi(
                "/weapi/song/lyric",
                {"id": str(p.get("id") or "").strip(), "lv": -1, "kv": -1, "tv": -1},
            )

        if path == "/simi/playlist":
            return self._post_weapi(
                "/weapi/discovery/simiPlaylist",
                {
                    "songid": str(p.get("id") or "").strip(),
                    "limit": int(p.get("limit", 10)),
                    "offset": int(p.get("offset", 0)),
                },
            )

        if path == "/simi/artist":
            return self._post_weapi(
                "/weapi/discovery/simiArtist",
                {"artistid": str(p.get("id") or "").strip()},
            )

        if path == "/recommend/songs":
            return self._post_weapi("/weapi/v3/discovery/recommend/songs", {})

        if path == "/personal_fm":
            return self._post_weapi("/weapi/v1/radio/get", {})

        if path == "/song/url/v1":
            raw_ids = str(p.get("id") or "").strip()
            id_list = [part.strip() for part in raw_ids.split(",") if part.strip().isdigit()]
            ids_expr = "[" + ",".join(id_list) + "]" if id_list else f"[{raw_ids}]"
            level = str(p.get("level") or "exhigh")
            return self._post_eapi(
                "/eapi/song/enhance/player/url/v1",
                "/api/song/enhance/player/url/v1",
                {"ids": ids_expr, "level": level, "encodeType": "flac"},
            )

        if path == "/song/url":
            raw_ids = str(p.get("id") or "").strip()
            id_list = [part.strip() for part in raw_ids.split(",") if part.strip().isdigit()]
            ids_expr = "[" + ",".join(id_list) + "]" if id_list else f"[{raw_ids}]"
            br = int(p.get("br") or 320000)
            return self._post_weapi(
                "/weapi/song/enhance/player/url",
                {"ids": ids_expr, "br": br},
            )

        if path == "/login/qr/key":
            res = self._post_weapi("/weapi/login/qrcode/unikey", {"type": 1})
            return {"code": 200, "data": {"unikey": res.get("unikey", "")}}

        if path == "/login/qr/create":
            key = str(p.get("key") or "")
            qrurl = f"https://music.163.com/login?codekey={key}"
            return {"code": 200, "data": {"qrurl": qrurl, "qrimg": ""}}

        if path == "/login/qr/check":
            res = self._post_weapi(
                "/weapi/login/qrcode/client/login",
                {"key": p.get("key"), "type": 1},
            )
            if res.get("code") == 803 and not res.get("cookie"):
                res["cookie"] = "; ".join(f"{c.name}={c.value}" for c in self.http.cookies)
            return res

        if path in ("/song/like", "/like"):
            sid = str(p.get("id") or "").strip()
            raw_like = p.get("like", True)
            if isinstance(raw_like, str):
                like = raw_like.strip().lower() not in ("false", "0", "no")
            else:
                like = bool(raw_like)
            return self._post_weapi(
                "/weapi/song/like",
                {"trackId": sid, "like": like, "time": 0, "alg": "itembased"},
            )

        if path == "/fm_trash":
            sid = str(p.get("id") or "").strip()
            return self._post_weapi(
                "/weapi/v1/radio/trash/add",
                {"songId": sid, "alg": "RT", "time": 0},
            )

        raise ValueError(f"不支持的网易云接口路径: {path}")
