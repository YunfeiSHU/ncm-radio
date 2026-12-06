"""单实例：首个实例监听本地 IPC，后续实例把命令转发过去后退出。"""

from __future__ import annotations

import getpass
import hashlib
import json
import logging
import secrets
import sys
import threading
from multiprocessing.connection import Client, Listener
from pathlib import Path
from typing import Callable

from desktop.paths import user_dir

log = logging.getLogger(__name__)


def _pipe_address(tag: str) -> str | tuple[str, int]:
    if sys.platform == "win32":
        return rf"\\.\pipe\NcmRadio-{getpass.getuser()}-{tag}"
    return ("127.0.0.1", 0)


class SingleInstance:
    def __init__(self, lock_path: Path | None = None) -> None:
        self.lock_path = lock_path or (user_dir() / "instance.json")
        # 同一 lock 文件对应同一管道名，便于测试隔离
        self._tag = hashlib.md5(str(self.lock_path.resolve()).lower().encode()).hexdigest()[:8]
        self._listener: Listener | None = None
        self._thread: threading.Thread | None = None
        self._stopped = False

    def forward(self, message: str) -> bool:
        """尝试把消息发给已运行的实例；成功返回 True。"""
        try:
            info = json.loads(self.lock_path.read_text(encoding="utf-8"))
            address = info["address"] if isinstance(info["address"], str) else tuple(info["address"])
            conn = Client(address, authkey=bytes.fromhex(info["key"]))
        except (OSError, ValueError, KeyError, EOFError) as exc:
            log.debug("没有可连接的已运行实例：%s", exc)
            return False
        except Exception:  # AuthenticationError 等
            return False
        try:
            conn.send(message)
            return True
        finally:
            conn.close()

    def acquire(self, on_message: Callable[[str], None]) -> None:
        key = secrets.token_bytes(16)
        self._listener = Listener(_pipe_address(self._tag), authkey=key)
        self.lock_path.write_text(json.dumps({"address": self._listener.address, "key": key.hex()}), encoding="utf-8")

        def loop() -> None:
            while not self._stopped:
                try:
                    conn = self._listener.accept()
                except Exception:
                    if self._stopped:
                        break
                    continue
                try:
                    msg = conn.recv()
                    if isinstance(msg, str):
                        on_message(msg)
                except Exception:
                    log.exception("处理实例消息失败")
                finally:
                    conn.close()

        self._thread = threading.Thread(target=loop, name="single-instance", daemon=True)
        self._thread.start()

    def release(self) -> None:
        self._stopped = True
        if self._listener:
            try:
                self._listener.close()
            except OSError:
                pass
        try:
            self.lock_path.unlink()
        except OSError:
            pass
