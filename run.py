"""一键启动：python run.py

启动 FastAPI 服务，并在 1 秒后自动打开浏览器。
"""

from __future__ import annotations

import sys
import threading
import webbrowser

import uvicorn

from app.config import get_config
from app.main import create_app


def main() -> None:
    # Windows 控制台默认 GBK，强制 UTF-8 避免中文乱码
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

    config = get_config()
    host = str(config["server"].get("host", "127.0.0.1"))
    port = int(config["server"].get("port", 8000))
    display_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = f"http://{display_host}:{port}"

    print("=" * 56)
    print("  网易云私人电台 · 本地双轨推荐")
    print(f"  地址: {url}")
    print(f"  模式: {config['data_source'].get('mode', 'mock')}")
    print("  按 Ctrl+C 停止服务")
    print("=" * 56)

    no_browser = "--no-browser" in sys.argv[1:]
    if config["server"].get("auto_open_browser", True) and not no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    uvicorn.run(create_app(), host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
