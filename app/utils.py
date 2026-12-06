"""通用小工具：时间、JSON、歌名归一化。"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

# 括号类内容：中英文圆括号、方括号、书名号、尖括号
_BRACKET_RE = re.compile(r"[\(（\[【《<].*?[\)）\]】》>]")
# 版本/后缀关键词（归一化时剥离，用于识别同曲不同版本）
_VERSION_RE = re.compile(
    r"(live|remix|acoustic|inst(?:rumental)?|伴奏|纯音乐版|现场版|翻唱|cover|demo|"
    r"remaster(?:ed)?|版|片段|剪辑|完整版)",
    re.IGNORECASE,
)
# 非字母、非数字、非 CJK 字符
_PUNCT_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff\u3040-\u30ff]+")


def now_iso() -> str:
    """本地时区的 ISO 时间字符串（秒级精度，排序友好）。"""
    return datetime.now().isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


def days_since(value: str | None) -> float | None:
    dt = parse_iso(value)
    if dt is None:
        return None
    return max(0.0, (datetime.now() - dt).total_seconds() / 86400.0)


def hours_since(value: str | None) -> float | None:
    dt = parse_iso(value)
    if dt is None:
        return None
    return max(0.0, (datetime.now() - dt).total_seconds() / 3600.0)


def safe_json_list(value: Any) -> list[str]:
    """把数据库里的 JSON 文本安全转成字符串列表。"""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, (tuple, set)):
        return [str(v) for v in value]
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        return [str(value)] if str(value).strip() else []
    if isinstance(data, list):
        return [str(v) for v in data]
    if isinstance(data, str):
        return [data]
    return []


def normalize_title(name: str) -> str:
    """歌名归一化：去掉括号版本信息、标点与大小写差异。"""
    text = str(name or "")
    text = _BRACKET_RE.sub(" ", text)
    text = _VERSION_RE.sub(" ", text)
    text = _PUNCT_RE.sub(" ", text.casefold())
    return " ".join(text.split())


def artist_key(artist_names: Any) -> str:
    """歌手组合归一化键，用于“同名同歌手”去重。"""
    names = safe_json_list(artist_names) if not isinstance(artist_names, str) else [artist_names]
    return "|".join(sorted(normalize_title(n) for n in names if str(n).strip()))


def dedupe_key(name: str, artist_names: Any) -> str:
    """标准化歌名 + 歌手名，作为跨版本去重键。"""
    return f"{normalize_title(name)}::{artist_key(artist_names)}"


def decade_of(year: int | None) -> str:
    """年代标签：1990s / 2000s / 2010s / 2020s；未知返回 unknown。"""
    if not year or year < 1900:
        return "unknown"
    return f"{(int(year) // 10) * 10}s"
