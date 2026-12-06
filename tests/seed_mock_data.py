"""一键写入模拟数据：python tests/seed_mock_data.py

生成 data/music_rec.db，包含 60 首已收藏 + 80 首未收藏候选，可离线调试推荐算法。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import db_path  # noqa: E402
from app.db import Database  # noqa: E402
from app.engine.profiler import UserProfiler  # noqa: E402
from app.mock_data import seed_mock_data  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="写入本地模拟听歌数据")
    parser.add_argument("--db", default=str(db_path()), help="数据库路径（默认读取 config.yaml）")
    parser.add_argument("--favorites", type=int, default=60, help="已收藏歌曲数量")
    parser.add_argument("--candidates", type=int, default=80, help="未收藏候选歌曲数量")
    parser.add_argument("--keep", action="store_true", help="保留已有数据（默认先清空）")
    args = parser.parse_args()

    db = Database(args.db)
    stats = seed_mock_data(db, favorites=args.favorites, candidates=args.candidates, reset=not args.keep)
    profile = UserProfiler(db).build_profile()
    summary = UserProfiler(db).get_profile_summary()

    print(f"[OK] 数据库: {db.path}")
    print(f"[OK] 已收藏 {stats['favorites']} 首 / 候选 {stats['candidates']} 首 / 曲库共 {db.count_songs()} 首")
    print(f"[OK] 画像: {profile['total_collected']} 首收藏, Top 歌手 {summary['top_artists'][0]['name'] if summary['top_artists'] else '-'}")
    print("[NEXT] python run.py  然后浏览器打开 http://127.0.0.1:8000")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    raise SystemExit(main())
