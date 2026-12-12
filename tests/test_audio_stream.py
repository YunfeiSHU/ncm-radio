"""音频渐进缓存、断流 Range 续传、过期直链刷新与 VIP 试听降级测试。"""

from __future__ import annotations

import requests
from fastapi.testclient import TestClient

from app.adapters.audio_cache import AudioStreamCache
from app.adapters.ncm_adapter import NCMAdapter
from app.db import Database, reset_db_cache
from app.main import create_app


class _FakeStreamResponse:
    def __init__(
        self,
        status_code: int,
        chunks: list[bytes],
        headers: dict[str, str] | None = None,
        fail_after_chunks: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self._chunks = chunks
        self.headers = headers or {}
        self._fail = fail_after_chunks
        self.closed = False

    def iter_content(self, chunk_size: int = 65536):
        _ = chunk_size
        for chunk in self._chunks:
            yield chunk
        if self._fail is not None:
            raise self._fail

    def close(self) -> None:
        self.closed = True


def _make_client(tmp_path, config, monkeypatch, http_get=None):
    reset_db_cache()
    database = Database(tmp_path / "stream.db")
    app = create_app(db=database, config=config, auto_seed=False)
    app.state.audio_cache = AudioStreamCache(
        tmp_path / "audio_cache",
        max_entries=5,
        chunk_size=4096,
        http_get=http_get,
    )
    return app


def test_stream_full_range_and_disk_cache_hit(tmp_path, config, monkeypatch):
    payload = b"0123456789ABCDEF" * 2048  # 32 KiB
    calls: list[tuple[str, dict[str, str]]] = []

    def fake_get(url: str, headers: dict[str, str] | None = None, **_kw):
        calls.append((url, dict(headers or {})))
        return _FakeStreamResponse(
            200,
            [payload[:16384], payload[16384:]],
            headers={"Content-Length": str(len(payload)), "Content-Type": "audio/flac"},
        )

    app = _make_client(tmp_path, config, monkeypatch, http_get=fake_get)
    adapter = NCMAdapter(app.state.db, config)
    monkeypatch.setattr(
        adapter,
        "get_song_url",
        lambda sid, level="exhigh", force_refresh=False: {
            "ok": True,
            "song_id": sid,
            "url": "https://cdn.example/track.flac",
            "level": level,
            "br": 999000,
            "free_trial": False,
            "free_trial_end": None,
        },
    )
    app.state.ncm_adapter = adapter

    with TestClient(app) as client:
        full = client.get("/api/ncm/stream/186016")
        assert full.status_code == 200
        assert full.content == payload
        assert full.headers["accept-ranges"] == "bytes"
        assert full.headers["content-type"].startswith("audio/flac")
        assert len(calls) == 1
        assert calls[0][1].get("Referer") == "https://music.163.com/"

        # 第二次（带 Range）直接命中本地磁盘缓存，不再发起上游 HTTP 请求
        partial = client.get("/api/ncm/stream/186016", headers={"Range": "bytes=100-199"})
        assert partial.status_code == 206
        assert partial.content == payload[100:200]
        assert partial.headers["content-range"] == f"bytes 100-199/{len(payload)}"
        assert partial.headers["content-length"] == "100"
        assert len(calls) == 1

        # 越界 Range 返回 416
        bad_range = client.get("/api/ncm/stream/186016", headers={"Range": f"bytes={len(payload) + 10}-"})
        assert bad_range.status_code == 416
    reset_db_cache()


def test_stream_resumes_on_incomplete_read(tmp_path, config, monkeypatch):
    payload = b"ABCD1234" * 4096  # 32 KiB
    half = len(payload) // 2
    seen_ranges: list[str | None] = []

    def fake_get(url: str, headers: dict[str, str] | None = None, **_kw):
        hdrs = dict(headers or {})
        rng = hdrs.get("Range")
        seen_ranges.append(rng)
        if rng is None:
            return _FakeStreamResponse(
                200,
                [payload[:half]],
                headers={"Content-Length": str(len(payload)), "Content-Type": "audio/mpeg"},
                fail_after_chunks=requests.exceptions.ChunkedEncodingError("IncompleteRead simulated"),
            )
        assert rng == f"bytes={half}-"
        return _FakeStreamResponse(
            206,
            [payload[half:]],
            headers={
                "Content-Range": f"bytes {half}-{len(payload) - 1}/{len(payload)}",
                "Content-Type": "audio/mpeg",
            },
        )

    app = _make_client(tmp_path, config, monkeypatch, http_get=fake_get)
    adapter = NCMAdapter(app.state.db, config)
    monkeypatch.setattr(
        adapter,
        "get_song_url",
        lambda sid, level="exhigh", force_refresh=False: {
            "ok": True,
            "song_id": sid,
            "url": "https://cdn.example/drop.mp3",
            "level": level,
            "br": 320000,
            "free_trial": False,
            "free_trial_end": None,
        },
    )
    app.state.ncm_adapter = adapter

    with TestClient(app) as client:
        resp = client.get("/api/ncm/stream/299999")
        assert resp.status_code == 200
        assert resp.content == payload
        assert seen_ranges == [None, f"bytes={half}-"]
    reset_db_cache()


def test_stream_refreshes_expired_url_on_403(tmp_path, config, monkeypatch):
    payload = b"FRESH_URL_AUDIO" * 1024
    refresh_calls: list[bool] = []

    def fake_get_song_url(sid: str, level: str = "exhigh", force_refresh: bool = False):
        refresh_calls.append(force_refresh)
        return {
            "ok": True,
            "song_id": sid,
            "url": "https://cdn.example/new.mp3" if force_refresh else "https://cdn.example/expired.mp3",
            "level": level,
            "br": 320000,
            "free_trial": False,
            "free_trial_end": None,
        }

    def fake_get(url: str, headers: dict[str, str] | None = None, **_kw):
        _ = headers
        if "expired" in url:
            return _FakeStreamResponse(403, [])
        return _FakeStreamResponse(
            200,
            [payload],
            headers={"Content-Length": str(len(payload)), "Content-Type": "audio/mpeg"},
        )

    app = _make_client(tmp_path, config, monkeypatch, http_get=fake_get)
    adapter = NCMAdapter(app.state.db, config)
    monkeypatch.setattr(adapter, "get_song_url", fake_get_song_url)
    app.state.ncm_adapter = adapter

    with TestClient(app) as client:
        resp = client.get("/api/ncm/stream/388888")
        assert resp.status_code == 200
        assert resp.content == payload
        assert refresh_calls == [False, True]
    reset_db_cache()


def test_get_song_url_downgrades_vip_trial_and_exposes_header(tmp_path, config, monkeypatch):
    config["data_source"]["session_file"] = str(tmp_path / "session.json")
    adapter = NCMAdapter(Database(tmp_path / "vip.db"), config)
    calls: list[tuple[str, dict]] = []

    def fake_request_downgrade(path: str, params=None):
        calls.append((path, dict(params or {})))
        if path == "/song/url/v1" and params.get("level") == "exhigh":
            return {
                "data": [
                    {
                        "id": 777111,
                        "url": "https://cdn.example/trial30s.mp3",
                        "level": "exhigh",
                        "br": 320000,
                        "freeTrialInfo": {"start": 0, "end": 30},
                    }
                ]
            }
        if path == "/song/url/v1" and params.get("level") == "standard":
            return {
                "data": [
                    {
                        "id": 777111,
                        "url": "https://cdn.example/full_standard.mp3",
                        "level": "standard",
                        "br": 128000,
                        "freeTrialInfo": None,
                    }
                ]
            }
        return {"data": []}

    monkeypatch.setattr(adapter, "_request", fake_request_downgrade)
    res = adapter.get_song_url("777111", level="exhigh")
    assert res["ok"] is True
    assert res["url"] == "https://cdn.example/full_standard.mp3"
    assert res["free_trial"] is False
    assert calls == [
        ("/song/url/v1", {"id": "777111", "level": "exhigh"}),
        ("/song/url/v1", {"id": "777111", "level": "standard"}),
    ]

    # 若所有音质均只有试听，保留 free_trial 标记并透传响应头
    payload = b"TRIAL_AUDIO" * 512

    def fake_request_always_trial(path: str, params=None):
        _ = (path, params)
        return {
            "data": [
                {
                    "id": 777222,
                    "url": "https://cdn.example/only_trial.mp3",
                    "level": "standard",
                    "br": 128000,
                    "freeTrialInfo": {"start": 15, "end": 45},
                }
            ]
        }

    monkeypatch.setattr(adapter, "_request", fake_request_always_trial)
    app = _make_client(
        tmp_path,
        config,
        monkeypatch,
        http_get=lambda *_a, **_kw: _FakeStreamResponse(
            200,
            [payload],
            headers={"Content-Length": str(len(payload)), "Content-Type": "audio/mpeg"},
        ),
    )
    app.state.ncm_adapter = adapter

    with TestClient(app) as client:
        resp = client.get("/api/ncm/stream/777222")
        assert resp.status_code == 200
        assert resp.content == payload
        assert resp.headers.get("x-ncm-free-trial") == "1"
        assert resp.headers.get("x-ncm-free-trial-end") == "45"
    reset_db_cache()
