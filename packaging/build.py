"""生成图标并调用 PyInstaller 构建 dist/NcmRadio/NcmRadio.exe。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from desktop.icon import make_icon  # noqa: E402


def main() -> int:
    dist_dir = ROOT / "dist" / "NcmRadio"
    if dist_dir.exists():
        import shutil

        try:
            shutil.rmtree(dist_dir)
        except OSError as exc:
            print(f"[ERROR] 无法清理 {dist_dir}（可能仍有 NcmRadio.exe 正在运行）: {exc}")
            return 1

    ico = Path(__file__).resolve().parent / "app.ico"
    make_icon(256).save(ico, sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    spec = Path(__file__).resolve().parent / "ncmradio.spec"
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(spec)]
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode != 0:
        return res.returncode
    exe = ROOT / "dist" / "NcmRadio" / "NcmRadio.exe"
    if sys.platform == "win32" and exe.parent.is_dir():
        # 若工作目录继承了 Low Mandatory Level，重建产物需恢复为 Medium 才能被正常进程加载
        subprocess.run(
            ["icacls", str(exe.parent), "/setintegritylevel", "Medium", "/T", "/Q"],
            capture_output=True,
        )
    print(f"[OK] 构建完成: {exe} (exists={exe.is_file()})")
    return 0 if exe.is_file() else 1


if __name__ == "__main__":
    sys.exit(main())
