"""桌面端路径与设置持久化（%APPDATA%/NcmRadio）。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
from pathlib import Path
from typing import Any

from desktop import APP_NAME

ROOT_DIR = Path(__file__).resolve().parent.parent
FROZEN = bool(getattr(sys, "frozen", False))


def user_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_dir() -> Path:
    path = user_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


SETTINGS_DEFAULTS: dict[str, Any] = {
    "ui_version": 2,
    "x": None,
    "y": None,
    "width": 360,
    "height": 176,
    "on_top": False,
    "hotkeys": True,
    "close_to_tray": True,
    "auto_sync_hours": 6,
}


class Settings:
    """线程安全的小型 JSON 设置存储。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (user_dir() / "desktop.json")
        self._lock = threading.Lock()
        self.data: dict[str, Any] = dict(SETTINGS_DEFAULTS)
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
                if int(loaded.get("ui_version") or 1) < 2:
                    self.data["ui_version"] = 2
                    self.data["width"] = SETTINGS_DEFAULTS["width"]
                    self.data["height"] = SETTINGS_DEFAULTS["height"]
        except (OSError, ValueError):
            pass

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def update(self, **values: Any) -> None:
        with self._lock:
            self.data.update(values)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)


def launch_command(extra: list[str] | None = None) -> str:
    """生成用于注册表（自启/协议）的启动命令行。"""
    if FROZEN:
        parts = [sys.executable]
    else:
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")
        parts = [str(pythonw if pythonw.is_file() else exe), str(ROOT_DIR / "NcmRadio.pyw")]
    parts += extra or []
    return " ".join(f'"{p}"' if not p.startswith('"') else p for p in parts)


def migrate_legacy_data(legacy_root: Path | None = None, target_dir: Path | None = None) -> dict[str, bool]:
    """首次切换到 %APPDATA%/NcmRadio 时，自动迁移项目目录下的历史数据库与会话，并加密 Cookie。"""
    src_data = (legacy_root or ROOT_DIR) / "data"
    dst_root = target_dir or user_dir()
    dst_data = dst_root / "data"
    result = {"db_migrated": False, "session_migrated": False, "cookie_encrypted": False}
    if not src_data.is_dir() or src_data.resolve() == dst_data.resolve():
        return result
    dst_data.mkdir(parents=True, exist_ok=True)

    for suffix in ("music_rec.db", "music_rec.db-wal", "music_rec.db-shm"):
        src_file = src_data / suffix
        dst_file = dst_data / suffix
        if src_file.is_file() and not dst_file.exists():
            shutil.copy2(src_file, dst_file)
            if suffix == "music_rec.db":
                result["db_migrated"] = True

    src_sess = src_data / "session.json"
    dst_sess = dst_data / "session.json"
    if src_sess.is_file() and not dst_sess.exists():
        shutil.copy2(src_sess, dst_sess)
        result["session_migrated"] = True

    if dst_sess.is_file():
        try:
            payload = json.loads(dst_sess.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("cookie") and not payload.get("cookie_enc"):
                from app.dpapi import protect_text

                payload["cookie_enc"] = protect_text(str(payload.pop("cookie")))
                dst_sess.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                result["cookie_encrypted"] = True
        except Exception:
            pass
    return result
