"""渐进式本地音频流缓存：边下边播、断流自动 Range 续传与 LRU 淘汰。

用于解耦网易云 CDN 下载速度与浏览器/WebView <audio> 慢速播放消费，
彻底避免直接透传长连接导致的 IncompleteRead / ChunkedEncodingError 中途截断。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

import requests

log = logging.getLogger(__name__)

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)


class RangeNotSatisfiableError(ValueError):
    """客户端请求的 Range 超出范围或格式非法。"""


def _safe_token(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(value).strip()) or "unknown"


def _parse_total_from_content_range(header: str | None) -> int | None:
    if not header:
        return None
    match = _CONTENT_RANGE_RE.match(header.strip())
    if not match:
        return None
    total = match.group(3)
    return int(total) if total.isdigit() else None


def parse_range_header(
    range_header: str | None,
    total_size: int | None,
) -> tuple[int, int | None] | None:
    """解析单段 HTTP Range 头；无效或越界时抛出 RangeNotSatisfiableError。"""
    if not range_header or not range_header.strip():
        return None
    raw = range_header.strip()
    if "," in raw:
        raise RangeNotSatisfiableError("不支持多段 Range")
    match = _RANGE_RE.match(raw)
    if not match:
        raise RangeNotSatisfiableError(f"非法的 Range 头: {raw}")

    start_str, end_str = match.group(1), match.group(2)
    if not start_str and not end_str:
        raise RangeNotSatisfiableError(f"空 Range 范围: {raw}")

    if not start_str:
        # bytes=-suffix
        suffix = int(end_str)
        if suffix <= 0 or total_size is None or total_size <= 0:
            raise RangeNotSatisfiableError("无法解析后缀 Range")
        start = max(0, total_size - suffix)
        return start, total_size - 1

    start = int(start_str)
    if total_size is not None and start >= total_size:
        raise RangeNotSatisfiableError(f"Range 起点越界: {start} >= {total_size}")

    if end_str:
        end = int(end_str)
        if end < start:
            raise RangeNotSatisfiableError(f"Range 终点小于起点: {end} < {start}")
        if total_size is not None:
            end = min(end, total_size - 1)
        return start, end

    end = (total_size - 1) if total_size is not None else None
    return start, end


@dataclass
class AudioDownloadJob:
    """单首歌曲的渐进下载任务状态（供多线程并发读取）。"""

    key: tuple[str, str]
    audio_path: Path
    meta_path: Path
    lock: threading.Lock = field(default_factory=threading.Lock)
    cond: threading.Condition = field(init=False)
    ready: bool = False
    done: bool = False
    downloaded: int = 0
    total_size: int | None = None
    media_type: str = "audio/mpeg"
    free_trial: bool = False
    free_trial_end: int | None = None
    error: str | None = None
    not_found_message: str | None = None

    def __post_init__(self) -> None:
        self.cond = threading.Condition(self.lock)

    def wait_ready(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        with self.cond:
            while not self.ready and not self.done and not self.error:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("等待音频响应超时")
                self.cond.wait(timeout=remaining)


class AudioStreamCache:
    """基于本地临时缓存的流式下载器，支持 Windows 安全并发读写与 LRU 淘汰。"""

    def __init__(
        self,
        cache_dir: str | Path,
        max_entries: int = 20,
        chunk_size: int = 65536,
        max_retries: int = 4,
        http_get: Callable[..., requests.Response] | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_entries = max(1, int(max_entries))
        self.chunk_size = max(4096, int(chunk_size))
        self.max_retries = max(1, int(max_retries))
        self._http_get = http_get
        self._jobs_lock = threading.Lock()
        self._active_jobs: dict[tuple[str, str], AudioDownloadJob] = {}

    def _do_get(self, url: str, headers: dict[str, str]) -> requests.Response:
        getter = self._http_get or requests.get
        return getter(url, headers=headers, stream=True, timeout=(10, 20))

    def _paths_for(self, song_id: str, level: str) -> tuple[Path, Path]:
        stem = f"{_safe_token(song_id)}_{_safe_token(level)}"
        return self.cache_dir / f"{stem}.audio", self.cache_dir / f"{stem}.meta.json"

    def ensure_job(
        self,
        song_id: str,
        level: str,
        url_fetcher: Callable[..., dict[str, Any]],
    ) -> AudioDownloadJob:
        """命中本地完整缓存直接返回，否则启动或复用后台渐进下载任务。"""
        key = (str(song_id).strip(), str(level).strip())
        audio_path, meta_path = self._paths_for(*key)

        with self._jobs_lock:
            existing = self._active_jobs.get(key)
            if existing is not None:
                return existing

            if audio_path.is_file() and meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    size = audio_path.stat().st_size
                    expected = meta.get("total_size")
                    if size > 0 and (expected is None or size >= int(expected)):
                        now = time.time()
                        try:
                            meta_path.touch()
                        except OSError:
                            pass
                        job = AudioDownloadJob(
                            key=key,
                            audio_path=audio_path,
                            meta_path=meta_path,
                            ready=True,
                            done=True,
                            downloaded=size,
                            total_size=int(expected) if expected is not None else size,
                            media_type=str(meta.get("media_type") or "audio/mpeg"),
                            free_trial=bool(meta.get("free_trial")),
                            free_trial_end=meta.get("free_trial_end"),
                        )
                        _ = now
                        return job
                except (OSError, ValueError, TypeError):
                    pass

            job = AudioDownloadJob(key=key, audio_path=audio_path, meta_path=meta_path)
            self._active_jobs[key] = job
            thread = threading.Thread(
                target=self._run_download,
                args=(job, url_fetcher),
                name=f"audio-cache-{_safe_token(song_id)}",
                daemon=True,
            )
            thread.start()
            return job

    def _run_download(
        self,
        job: AudioDownloadJob,
        url_fetcher: Callable[..., dict[str, Any]],
    ) -> None:
        try:
            info = url_fetcher(force_refresh=False)
            if not info.get("ok") or not info.get("url"):
                with job.cond:
                    job.not_found_message = str(info.get("message") or "无法获取音频流")
                    job.error = job.not_found_message
                    job.done = True
                    job.cond.notify_all()
                return

            url = str(info["url"])
            with job.cond:
                job.free_trial = bool(info.get("free_trial"))
                job.free_trial_end = info.get("free_trial_end")

            # 清理可能残留的未完成旧元信息
            if job.meta_path.exists():
                try:
                    job.meta_path.unlink()
                except OSError:
                    pass

            downloaded = 0
            total_size: int | None = None
            media_type = "audio/mpeg"
            last_error: str | None = None

            for attempt in range(self.max_retries):
                headers = {
                    "User-Agent": _BROWSER_UA,
                    "Referer": "https://music.163.com/",
                }
                if downloaded > 0:
                    headers["Range"] = f"bytes={downloaded}-"

                upstream: requests.Response | None = None
                try:
                    upstream = self._do_get(url, headers)
                    if upstream.status_code in (403, 404, 410):
                        status_code = upstream.status_code
                        upstream.close()
                        upstream = None
                        last_error = f"上游音频返回异常：{status_code}"
                        refreshed = url_fetcher(force_refresh=True)
                        if refreshed.get("ok") and refreshed.get("url"):
                            url = str(refreshed["url"])
                            with job.cond:
                                job.free_trial = bool(refreshed.get("free_trial"))
                                job.free_trial_end = refreshed.get("free_trial_end")
                            time.sleep(0.15)
                            continue
                        break

                    if upstream.status_code >= 400:
                        last_error = f"上游音频返回异常：{upstream.status_code}"
                        upstream.close()
                        upstream = None
                        time.sleep(0.25)
                        continue

                    # 如果携带了 Range 但上游忽略并返回 200，则从头重写
                    if downloaded > 0 and upstream.status_code == 200:
                        downloaded = 0
                        with job.cond:
                            job.downloaded = 0

                    if upstream.status_code == 206:
                        parsed_total = _parse_total_from_content_range(
                            upstream.headers.get("Content-Range")
                        )
                        if parsed_total is not None:
                            total_size = parsed_total
                    elif total_size is None:
                        raw_len = upstream.headers.get("Content-Length")
                        if raw_len and str(raw_len).strip().isdigit():
                            total_size = int(str(raw_len).strip())

                    raw_ct = upstream.headers.get("Content-Type")
                    if raw_ct:
                        media_type = raw_ct.split(";")[0].strip() or "audio/mpeg"

                    with job.cond:
                        job.total_size = total_size
                        job.media_type = media_type
                        job.ready = True
                        job.cond.notify_all()

                    mode = "r+b" if downloaded > 0 and job.audio_path.exists() else "wb"
                    with job.audio_path.open(mode) as fh:
                        if mode == "r+b":
                            fh.seek(downloaded)
                        for chunk in upstream.iter_content(chunk_size=self.chunk_size):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            fh.flush()
                            downloaded += len(chunk)
                            with job.cond:
                                job.downloaded = downloaded
                                job.cond.notify_all()
                            if total_size is not None and downloaded >= total_size:
                                break

                    if downloaded > 0 and (total_size is None or downloaded >= total_size):
                        final_total = total_size if total_size is not None else downloaded
                        self._write_meta(job, final_total, media_type)
                        with job.cond:
                            job.total_size = final_total
                            job.downloaded = downloaded
                            job.done = True
                            job.error = None
                            job.cond.notify_all()
                        self._evict_lru()
                        return

                    # 上游提前结束且未达到声明的 total_size，继续断点续传
                    last_error = f"音频流提前结束 ({downloaded}/{total_size})"
                    log.warning("音频流未读满，尝试续传 song=%s: %s", job.key[0], last_error)
                    time.sleep(0.25)

                except (requests.RequestException, OSError) as exc:
                    last_error = f"拉取音频流失败：{exc}"
                    log.warning(
                        "音频下载中断（第 %d/%d 次）song=%s downloaded=%d: %s",
                        attempt + 1,
                        self.max_retries,
                        job.key[0],
                        downloaded,
                        exc,
                    )
                    time.sleep(0.25)
                finally:
                    if upstream is not None:
                        try:
                            upstream.close()
                        except Exception:
                            pass

            with job.cond:
                job.error = last_error or "音频流下载失败"
                job.done = True
                job.cond.notify_all()
        except Exception as exc:  # pragma: no cover - 兜底保护后台线程不静默崩溃
            log.exception("音频缓存后台任务异常 song=%s", job.key[0])
            with job.cond:
                job.error = str(exc)
                job.done = True
                job.cond.notify_all()
        finally:
            with self._jobs_lock:
                if self._active_jobs.get(job.key) is job:
                    self._active_jobs.pop(job.key, None)

    @staticmethod
    def _write_meta(job: AudioDownloadJob, total_size: int, media_type: str) -> None:
        payload = {
            "total_size": int(total_size),
            "media_type": media_type,
            "free_trial": bool(job.free_trial),
            "free_trial_end": job.free_trial_end,
            "completed_at": time.time(),
        }
        tmp_path = job.meta_path.with_suffix(".meta.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(job.meta_path)

    def _evict_lru(self) -> None:
        meta_files = list(self.cache_dir.glob("*.meta.json"))
        if len(meta_files) <= self.max_entries:
            return

        with self._jobs_lock:
            protected_stems = {
                f"{_safe_token(sid)}_{_safe_token(lvl)}" for sid, lvl in self._active_jobs
            }

        ranked: list[tuple[float, Path]] = []
        for mf in meta_files:
            stem = mf.name[: -len(".meta.json")]
            if stem in protected_stems:
                continue
            try:
                ranked.append((mf.stat().st_mtime, mf))
            except OSError:
                continue

        ranked.sort(key=lambda item: item[0])
        excess = len(meta_files) - self.max_entries
        for _, mf in ranked[:excess]:
            stem = mf.name[: -len(".meta.json")]
            audio_file = self.cache_dir / f"{stem}.audio"
            try:
                mf.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                audio_file.unlink(missing_ok=True)
            except OSError:
                pass

    def iter_file_range(
        self,
        job: AudioDownloadJob,
        start: int,
        end: int | None,
        stall_timeout: float = 30.0,
    ) -> Iterator[bytes]:
        """按字节范围顺序读取正在下载或已缓存的音频文件。"""
        with job.cond:
            if not job.audio_path.exists() and not job.done:
                job.cond.wait_for(lambda: job.audio_path.exists() or job.done or job.error is not None, timeout=15.0)
            if not job.audio_path.exists():
                if job.error:
                    raise RuntimeError(job.error)
                return

        pos = max(0, int(start))
        last_progress = time.monotonic()
        with job.audio_path.open("rb") as fh:
            while True:
                if end is not None and pos > end:
                    break

                with job.cond:
                    while pos >= job.downloaded and not job.done and not job.error:
                        if time.monotonic() - last_progress > stall_timeout:
                            raise TimeoutError("读取音频缓存等待超时")
                        job.cond.wait(timeout=0.5)
                    avail = job.downloaded
                    done = job.done
                    err = job.error

                if pos >= avail:
                    if err:
                        raise RuntimeError(err)
                    if done:
                        break
                    continue

                last_progress = time.monotonic()
                to_read = avail - pos
                if end is not None:
                    to_read = min(to_read, end - pos + 1)
                to_read = min(to_read, self.chunk_size)

                fh.seek(pos)
                data = fh.read(to_read)
                if not data:
                    if done:
                        break
                    continue
                pos += len(data)
                yield data
