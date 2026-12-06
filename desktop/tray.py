"""系统托盘菜单（pystray）。"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

import pystray
from pystray import Menu, MenuItem as Item

from desktop import APP_TITLE
from desktop.icon import make_icon

if TYPE_CHECKING:
    from desktop.app import DesktopApp

log = logging.getLogger(__name__)


class Tray:
    def __init__(self, app: "DesktopApp") -> None:
        self.app = app
        self.icon = pystray.Icon("ncmradio", make_icon(64), APP_TITLE, self._menu())
        self._thread: threading.Thread | None = None

    def _scene_items(self):
        def make(key: str, label: str) -> Item:
            return Item(
                label,
                lambda: self.app.run_action(f"scene/{key}"),
                checked=lambda _i: self.app.current_scene == key,
                radio=True,
            )

        scenes = [("", "全部")] + list(self.app.scene_labels.items())
        return [make(k, v) for k, v in scenes]

    def _menu(self) -> Menu:
        a = self.app
        return Menu(
            Item("显示 / 隐藏", lambda: a.toggle_window(), default=True),
            Menu.SEPARATOR,
            Item("播放 / 暂停", lambda: a.run_action("toggle")),
            Item("下一首", lambda: a.run_action("next")),
            Item("喜欢当前歌曲", lambda: a.run_action("like")),
            Item("换一批推荐", lambda: a.run_action("reload")),
            Item("立即同步曲库", lambda: a.sync_now(notify=True)),
            Item("场景", Menu(lambda: self._scene_items())),
            Menu.SEPARATOR,
            Item("打开完整面板", lambda: a.open_dashboard()),
            Item("窗口置顶", lambda: a.set_on_top(not a.on_top), checked=lambda _i: a.on_top),
            Item("开机自启", lambda: a.set_autostart(not a.autostart), checked=lambda _i: a.autostart),
            Item("创建桌面快捷方式", lambda: a.create_shortcut()),
            Menu.SEPARATOR,
            Item("退出", lambda: a.quit()),
        )

    def start(self) -> None:
        self._thread = threading.Thread(target=self.icon.run, name="tray", daemon=True)
        self._thread.start()

    def notify(self, message: str, title: str = APP_TITLE) -> None:
        try:
            self.icon.notify(message, title)
        except Exception:  # pragma: no cover - 部分系统关闭了通知
            log.debug("托盘通知失败", exc_info=True)

    def refresh(self) -> None:
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass
