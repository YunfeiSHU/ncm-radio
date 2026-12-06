"""配置加载：config.yaml + 环境变量覆盖。

环境变量（便于测试与临时切换）：
    NCM_CONFIG   配置文件路径
    NCM_MODE     mock / ncm
    NCM_DB_PATH  数据库路径（相对路径基于项目根目录）
    NCM_PORT     服务端口
    NCM_NCM_API  NeteaseCloudMusicApi 地址
"""

from __future__ import annotations

import copy
import os
import sys
from pathlib import Path
from typing import Any

import yaml

BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = BUNDLE_DIR / "config.yaml"


def default_data_dir() -> Path:
    """可写数据目录：桌面端/打包后落在 %APPDATA%/NcmRadio，开发 CLI 默认项目根目录。"""
    if env_dir := os.environ.get("NCM_DATA_DIR"):
        return Path(env_dir)
    if getattr(sys, "frozen", False):
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "NcmRadio"
    return ROOT_DIR


def user_config_path() -> Path:
    return default_data_dir() / "user_config.yaml"

DEFAULTS: dict[str, Any] = {
    "server": {"host": "127.0.0.1", "port": 8000, "auto_open_browser": True},
    "database": {"path": "data/music_rec.db"},
    "data_source": {
        "mode": "mock",
        "ncm_transport": "direct",
        "ncm_api_base": "http://localhost:3000",
        "request_timeout": 10,
        "min_interval": 0.3,
        "max_interval": 0.8,
        "retries": 2,
        "session_file": "data/session.json",
        "local_music_dir": "",
    },
    "recommend": {
        "default_limit": 10,
        "max_per_artist": 2,
        "rediscover_min_age_days": 60,
        "recent_recommend_hours": 24,
        "explore_rate": 0.2,
        "weights": {
            "artist": 0.40,
            "tag": 0.30,
            "decade": 0.10,
            "popularity": 0.10,
            "explore": 0.10,
        },
    },
    "scenes": {
        "night": {"label": "深夜", "tags": ["深夜", "抒情", "民谣", "爵士", "纯音乐", "R&B", "日语"], "prefer_quiet": True},
        "focus": {"label": "专注", "tags": ["纯音乐", "轻音乐", "电子", "专注", "器乐"], "prefer_quiet": True},
        "commute": {"label": "通勤", "tags": ["流行", "华语", "摇滚", "说唱", "通勤", "英语"], "prefer_quiet": False},
        "workout": {"label": "动感", "tags": ["电子", "摇滚", "说唱", "动感", "运动"], "prefer_quiet": False},
    },
}

_cached: dict[str, Any] | None = None


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _read_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"{path.name} 顶层必须是映射结构")
        return loaded
    except (OSError, ValueError, yaml.YAMLError) as exc:  # pragma: no cover - 配置损坏提示
        raise RuntimeError(f"读取配置文件失败: {path}: {exc}") from exc


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """读取配置并与默认值、用户覆盖配置合并；配置文件缺失时使用默认值。"""
    config_path = Path(path or os.environ.get("NCM_CONFIG", DEFAULT_CONFIG_PATH))
    merged = copy.deepcopy(DEFAULTS)
    if loaded := _read_yaml_dict(config_path):
        merged = _deep_merge(merged, loaded)
    if path is None and not os.environ.get("NCM_CONFIG"):
        if user_loaded := _read_yaml_dict(user_config_path()):
            merged = _deep_merge(merged, user_loaded)

    # 环境变量覆盖
    if mode := os.environ.get("NCM_MODE"):
        merged["data_source"]["mode"] = mode
    if db_path := os.environ.get("NCM_DB_PATH"):
        merged["database"]["path"] = db_path
    if port := os.environ.get("NCM_PORT"):
        try:
            merged["server"]["port"] = int(port)
        except ValueError:
            pass
    if api := os.environ.get("NCM_NCM_API"):
        merged["data_source"]["ncm_api_base"] = api
    return merged


def get_config(reload: bool = False) -> dict[str, Any]:
    """进程内缓存的配置对象。"""
    global _cached
    if _cached is None or reload:
        _cached = load_config()
    return _cached


def save_user_config(patch: dict[str, Any]) -> Path:
    """将用户界面的设置项增量写入 user_config.yaml。"""
    target = user_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    current = _read_yaml_dict(target)
    merged = _deep_merge(current, patch)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(merged, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.replace(target)
    return target


def project_path(value: str | Path) -> Path:
    """把配置里的相对路径解析为数据目录下的绝对路径。"""
    path = Path(value)
    return path if path.is_absolute() else (default_data_dir() / path)


def db_path(config: dict[str, Any] | None = None) -> Path:
    cfg = config or get_config()
    return project_path(cfg["database"]["path"])


def is_mock_mode(config: dict[str, Any] | None = None) -> bool:
    cfg = config or get_config()
    return str(cfg["data_source"].get("mode", "mock")).lower() == "mock"
