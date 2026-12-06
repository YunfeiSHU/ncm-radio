"""NeteaseCloudMusicApi 托管：已在运行则复用，否则静默拉起并挂到 JobObject。

阶段 3 计划用纯 Python 接口替换这一层；在此之前它是唯一的外部依赖。
"""

from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

from desktop.paths import ROOT_DIR, log_dir
from desktop.winutil import JobObject

log = logging.getLogger(__name__)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _command() -> tuple[list[str], str] | None:
    """优先本地已安装的 API，其次 npx。"""
    candidates = [
        ROOT_DIR / "vendor" / "ncm-api" / "app.js",
        Path(os.environ.get("USERPROFILE", "")) / "ncm-api" / "node_modules" / "NeteaseCloudMusicApi" / "app.js",
    ]
    node_bin = shutil.which("node")
    for entry in candidates:
        if entry.is_file() and node_bin:
            return [node_bin, str(entry)], str(entry.parent)
    npx_bin = shutil.which("npx")
    if npx_bin:
        return [npx_bin, "--yes", "NeteaseCloudMusicApi"], str(ROOT_DIR)
    return None


class NcmApiService:
    def __init__(self, api_base: str, job: JobObject) -> None:
        parsed = urlparse(api_base)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 3000
        self.job = job
        self.proc: subprocess.Popen | None = None
        self.owned = False

    @property
    def is_local(self) -> bool:
        return self.host in ("127.0.0.1", "localhost", "::1")

    def ensure(self, wait: float = 20.0) -> bool:
        if _port_open(self.host, self.port):
            log.info("复用已运行的 NeteaseCloudMusicApi :%s", self.port)
            return True
        if not self.is_local:
            log.warning("远程 API %s:%s 不可达", self.host, self.port)
            return False
        cmd = _command()
        if not cmd:
            log.warning("未找到 node / npx，无法启动 NeteaseCloudMusicApi")
            return False
        argv, cwd = cmd
        env = dict(os.environ, PORT=str(self.port))
        out = open(log_dir() / "ncm-api.log", "ab")
        self.proc = subprocess.Popen(
            argv, cwd=cwd, env=env, creationflags=CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
        )
        out.close()
        self.owned = True
        self.job.assign(self.proc)
        log.info("已拉起 NeteaseCloudMusicApi pid=%s", self.proc.pid)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if _port_open(self.host, self.port):
                return True
            if self.proc.poll() is not None:
                log.warning("NeteaseCloudMusicApi 进程退出，code=%s", self.proc.returncode)
                return False
            time.sleep(0.25)
        return False

    def stop(self) -> None:
        if self.owned and self.proc and self.proc.poll() is None:
            # 先温和结束整棵进程树；JobObject 关闭时还会兜底
            subprocess.run(
                ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                creationflags=CREATE_NO_WINDOW, capture_output=True,
            )
