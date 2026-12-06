"""Windows 原生能力（纯 ctypes，无需 pywin32）。

- JobObject：子进程（Node API 等）随主进程一起退出，杜绝残留
- HotkeyThread：RegisterHotKey 全局快捷键，无需管理员权限
- 注册表：开机自启、ncmradio:// 协议
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import wintypes
from typing import Callable

log = logging.getLogger(__name__)
IS_WIN = sys.platform == "win32"

if IS_WIN:
    import winreg

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)


# --------------------------------------------------------------------- Job Object
class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC_LIMIT),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JobObject:
    """关闭句柄（含主进程崩溃）时自动杀掉所有加入的子进程。"""

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JobObjectExtendedLimitInformation = 9

    def __init__(self) -> None:
        self.handle = None
        if not IS_WIN:
            return
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            log.warning("CreateJobObject 失败：%s", ctypes.get_last_error())
            return
        info = _EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            wintypes.HANDLE(handle), self.JobObjectExtendedLimitInformation,
            ctypes.byref(info), ctypes.sizeof(info),
        )
        if not ok:
            log.warning("SetInformationJobObject 失败：%s", ctypes.get_last_error())
        self.handle = handle

    def assign(self, popen) -> bool:
        if not self.handle:
            return False
        proc_handle = getattr(popen, "_handle", None)
        if proc_handle is None:
            return False
        ok = kernel32.AssignProcessToJobObject(wintypes.HANDLE(self.handle), wintypes.HANDLE(int(proc_handle)))
        if not ok:
            log.warning("AssignProcessToJobObject 失败：%s", ctypes.get_last_error())
        return bool(ok)

    def close(self) -> None:
        if self.handle:
            kernel32.CloseHandle(wintypes.HANDLE(self.handle))
            self.handle = None


# --------------------------------------------------------------------- 全局快捷键
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
_VK_NAMES = {"LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "SPACE": 0x20}


def parse_hotkey(text: str) -> tuple[int, int]:
    """'Ctrl+Alt+M' -> (modifiers, vk)。"""
    mods, vk = MOD_NOREPEAT, 0
    for part in [p.strip().upper() for p in text.split("+") if p.strip()]:
        if part in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif part == "ALT":
            mods |= MOD_ALT
        elif part == "SHIFT":
            mods |= MOD_SHIFT
        elif part == "WIN":
            mods |= MOD_WIN
        elif part in _VK_NAMES:
            vk = _VK_NAMES[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part)
        elif part.startswith("F") and part[1:].isdigit():
            vk = 0x70 + int(part[1:]) - 1
        else:
            raise ValueError(f"无法识别的按键：{part}")
    if not vk:
        raise ValueError(f"快捷键缺少主键：{text}")
    return mods, vk


class HotkeyThread(threading.Thread):
    """在独立线程中注册热键并运行消息循环。"""

    def __init__(self, bindings: dict[str, Callable[[], None]]) -> None:
        super().__init__(name="hotkeys", daemon=True)
        self.bindings = bindings
        self.registered: list[str] = []
        self.failed: list[str] = []
        self._thread_id = 0
        self._ready = threading.Event()

    def run(self) -> None:
        if not IS_WIN:
            self._ready.set()
            return
        self._thread_id = kernel32.GetCurrentThreadId()
        callbacks: dict[int, Callable[[], None]] = {}
        for idx, (combo, cb) in enumerate(self.bindings.items(), start=1):
            try:
                mods, vk = parse_hotkey(combo)
            except ValueError as exc:
                log.warning("%s", exc)
                self.failed.append(combo)
                continue
            if user32.RegisterHotKey(None, idx, mods, vk):
                callbacks[idx] = cb
                self.registered.append(combo)
            else:
                self.failed.append(combo)
                log.warning("快捷键 %s 注册失败（可能被其他程序占用）", combo)
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in callbacks:
                try:
                    callbacks[msg.wParam]()
                except Exception:  # pragma: no cover
                    log.exception("快捷键回调异常")
        for idx in callbacks:
            user32.UnregisterHotKey(None, idx)

    def wait_ready(self, timeout: float = 2.0) -> None:
        self._ready.wait(timeout)

    def stop(self) -> None:
        if IS_WIN and self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)


# --------------------------------------------------------------------- 注册表
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def get_autostart(name: str) -> bool:
    if not IS_WIN:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, name)
            return True
    except OSError:
        return False


def set_autostart(name: str, command: str | None) -> None:
    """command 为 None 时移除自启。"""
    if not IS_WIN:
        return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if command:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass


def register_url_scheme(scheme: str, command: str, description: str, icon: str | None = None) -> None:
    """在 HKCU 注册自定义协议（无需管理员），command 中用 "%1" 接收 URL。"""
    if not IS_WIN:
        return
    base = rf"Software\Classes\{scheme}"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, f"URL:{description}")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    if icon:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\DefaultIcon") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, icon)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\shell\open\command") as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)


def set_app_user_model_id(app_id: str) -> None:
    """让任务栏显示独立图标分组，而不是 python.exe。"""
    if IS_WIN:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        except (AttributeError, OSError):
            pass


def style_frameless_window(hwnd: int) -> None:
    """为无边框窗口启用 Win11 DWM 原生圆角与亚克力材质（Win10 自动降级忽略）。"""
    if not IS_WIN or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        dwm_hwnd = wintypes.HWND(int(hwnd))
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33 -> DWMWCP_ROUND = 2
        corner = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(dwm_hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
        # DWMWA_SYSTEMBACKDROP_TYPE = 38 -> DWMSBT_TRANSIENTWINDOW = 3 (Acrylic)
        backdrop = ctypes.c_int(3)
        dwmapi.DwmSetWindowAttribute(dwm_hwnd, 38, ctypes.byref(backdrop), ctypes.sizeof(backdrop))
    except (AttributeError, OSError, ValueError):
        pass
