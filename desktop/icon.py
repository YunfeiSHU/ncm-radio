"""程序图标：用 PIL 现画，避免额外资源文件；同时导出 .ico 供快捷方式 / 协议使用。"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from desktop.paths import user_dir


def make_icon(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = size // 5
    d.rounded_rectangle((0, 0, size - 1, size - 1), radius=r, fill=(220, 44, 44, 255))
    s = size / 256
    # 八分音符
    d.ellipse((70 * s, 150 * s, 130 * s, 200 * s), fill="white")
    d.rectangle((116 * s, 60 * s, 130 * s, 178 * s), fill="white")
    d.polygon([(116 * s, 60 * s), (190 * s, 82 * s), (190 * s, 116 * s), (130 * s, 96 * s)], fill="white")
    return img


def ensure_ico() -> Path:
    path = user_dir() / "app.ico"
    if not path.exists():
        make_icon(256).save(path, sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return path
