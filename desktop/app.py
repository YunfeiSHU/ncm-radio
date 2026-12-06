"""桌面端主程序：单实例 → 内嵌服务 → 原生窗口 + 托盘 + 全局快捷键。

用法：
    pythonw NcmRadio.pyw                 正常启动
    pythonw NcmRadio.pyw --minimized     启动后只驻留托盘（开机自启用）
    pythonw NcmRadio.pyw ncmradio://next 发给已运行实例：show/hide/toggle/next/like/reload/dashboard/scene/<key>/quit
    python  NcmRadio.pyw --debug         开启 WebView 开发者工具与控制台日志
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from logging.handlers import RotatingFileHandler
from typing import Any

from desktop import APP_NAME, APP_TITLE, URL_SCHEME
from desktop.paths import FROZEN, ROOT_DIR, Settings, launch_command, log_dir, migrate_legacy_data, user_dir
from desktop.single_instance import SingleInstance
from desktop import winutil

log = logging.getLogger("desktop")

HOTKEYS = {
    "Ctrl+Alt+M": "toggle_window",
    "Ctrl+Alt+P": "toggle",
    "Ctrl+Alt+Right": "next",
    "Ctrl+Alt+L": "like",
}
JS_ACTIONS = {"toggle": "togglePlay()", "next": "next()", "like": "like()", "reload": "reload()"}


def setup_logging(debug: bool) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    try:
        handler = RotatingFileHandler(log_dir() / "desktop.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    except OSError:
        root.addHandler(logging.NullHandler())
    if sys.stdout is None or sys.stderr is None:  # pythonw / 打包后无控制台
        try:
            stream = open(log_dir() / "console.log", "a", encoding="utf-8", buffering=1)
        except OSError:
            stream = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    elif debug:
        root.addHandler(logging.StreamHandler())
    log.info("启动桌面端 argv=%s frozen=%s", sys.argv[1:], FROZEN)


def normalize_message(arg: str) -> str:
    """'ncmradio://scene/night/' -> 'scene/night'。"""
    text = arg.strip().strip('"')
    if text.lower().startswith(f"{URL_SCHEME}:"):
        text = text[len(URL_SCHEME) + 1:]
    return text.strip("/").lower() or "show"


class Bridge:
    """暴露给前端的 window.pywebview.api。属性全部私有，避免 pywebview 递归序列化。"""

    def __init__(self, app: "DesktopApp") -> None:
        self._app = app

    def get_state(self) -> dict[str, Any]:
        return {"desktop": True, "on_top": self._app.on_top, "autostart": self._app.autostart,
                "hotkeys": self._app.hotkeys_registered}

    def toggle_on_top(self) -> bool:
        self._app.set_on_top(not self._app.on_top)
        return self._app.on_top

    def open_dashboard(self) -> None:
        self._app.open_dashboard()

    def hide_window(self) -> None:
        self._app.hide_window()

    def report_now_playing(self, title: str, artist: str) -> None:
        self._app.on_now_playing(title, artist)

    def report_scene(self, scene: str) -> None:
        self._app.current_scene = scene or ""
        if self._app.tray:
            self._app.tray.refresh()


class DesktopApp:
    def __init__(self, argv: list[str]) -> None:
        self.argv = argv
        self.debug = "--debug" in argv
        self.start_hidden = "--minimized" in argv
        self.settings = Settings()
        self.instance = SingleInstance()
        self.job = winutil.JobObject()
        self.window = None
        self.dashboard = None
        self.server = None
        self.ncm = None
        self.tray = None
        self.hotkeys: winutil.HotkeyThread | None = None
        self.hotkeys_registered: list[str] = []
        self.visible = not self.start_hidden
        self.page_ready = threading.Event()
        self.quitting = False
        self._stop_event = threading.Event()
        self._sync_lock = threading.Lock()
        self.on_top = bool(self.settings.get("on_top"))
        self.autostart = winutil.get_autostart(APP_NAME)
        self.current_scene = ""
        self.scene_labels: dict[str, str] = {}

    # ------------------------------------------------------------- 启动
    def run(self) -> int:
        pending = [normalize_message(a) for a in self.argv if a.lower().startswith(f"{URL_SCHEME}:")]
        if self.instance.forward(pending[0] if pending else "show"):
            return 0
        setup_logging(self.debug)
        self.instance.acquire(self.handle_message)
        winutil.set_app_user_model_id(f"{APP_NAME}.Desktop")
        self._register_shell_integration()

        os.environ.setdefault("NCM_DATA_DIR", str(user_dir()))
        if not FROZEN:
            os.chdir(ROOT_DIR)  # 兼容命令行开发模式下 config.yaml 的相对路径
            migrated = migrate_legacy_data(ROOT_DIR, user_dir())
            if any(migrated.values()):
                log.info("已迁移历史数据到 %%APPDATA%%：%s", migrated)
        else:
            os.chdir(user_dir())
            migrate_legacy_data(None, user_dir())
        from app.config import get_config

        config = get_config()
        self.scene_labels = {k: v.get("label", k) for k, v in (config.get("scenes") or {}).items()}

        from app.main import create_app

        self.server = self._start_server(create_app(config=config), config)
        ds = config["data_source"]
        if str(ds.get("mode", "")).lower() == "ncm" and str(ds.get("ncm_transport", "direct")).lower() == "http":
            threading.Thread(target=self._ensure_ncm_api, args=(config,), name="ncm-api", daemon=True).start()
        threading.Thread(target=self._auto_sync_loop, name="auto-sync", daemon=True).start()

        import webview

        # 允许托盘/快捷键在无用户手势时直接出声
        os.environ.setdefault(
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
            "--disable-features=ElasticOverscroll --autoplay-policy=no-user-gesture-required",
        )
        s = self.settings
        self.window = webview.create_window(
            APP_TITLE, f"{self.server.url}/mini", js_api=Bridge(self),
            width=int(s.get("width") or 456), height=int(s.get("height") or 780),
            x=s.get("x"), y=s.get("y"), min_size=(380, 560),
            on_top=self.on_top, hidden=self.start_hidden, background_color="#0e0e13",
        )
        self.window.events.closing += self._on_closing
        self.window.events.loaded += lambda: self.page_ready.set()

        for msg in pending:
            threading.Thread(target=self.handle_message, args=(msg,), daemon=True).start()

        from desktop.icon import ensure_ico

        webview.start(
            self._on_gui_started, gui="edgechromium", debug=self.debug, private_mode=False,
            storage_path=str(user_dir() / "webview"), icon=str(ensure_ico()),
        )
        self._shutdown()
        return 0

    def _start_server(self, fastapi_app, config):
        from desktop.server import EmbeddedServer

        host = "127.0.0.1"
        # 端口固定化：localStorage 按 origin 存，尽量复用上次端口
        for port in (int(self.settings.get("port") or 0), 0):
            try:
                server = EmbeddedServer(fastapi_app, host=host, port=port)
                break
            except OSError:
                continue
        server.start()
        if server.port != self.settings.get("port"):
            self.settings.update(port=server.port)
        return server

    def _ensure_ncm_api(self, config) -> None:
        from desktop.ncm_api import NcmApiService

        self.ncm = NcmApiService(str(config["data_source"].get("ncm_api_base", "http://localhost:3000")), self.job)
        ok = self.ncm.ensure()
        self.page_ready.wait(30)
        self.eval_js("window.ncmRadio && window.ncmRadio.refreshStatus()")
        if not ok and self.tray:
            self.tray.notify("网易云 HTTP 代理未就绪：请安装 Node.js 或在配置中切换为 direct 直连模式")

    def _on_gui_started(self) -> None:
        from desktop.tray import Tray

        self.tray = Tray(self)
        self.tray.start()
        if self.settings.get("hotkeys", True):
            bindings = {combo: (lambda a=action: self.handle_message(a)) for combo, action in HOTKEYS.items()}
            self.hotkeys = winutil.HotkeyThread(bindings)
            self.hotkeys.start()
            self.hotkeys.wait_ready()
            self.hotkeys_registered = self.hotkeys.registered
            if self.hotkeys.failed:
                self.tray.notify(f"以下快捷键被占用：{', '.join(self.hotkeys.failed)}")
        if self.start_hidden:
            self.tray.notify("已在托盘运行，Ctrl+Alt+M 呼出")

    def _register_shell_integration(self) -> None:
        try:
            from desktop.icon import ensure_ico

            winutil.register_url_scheme(URL_SCHEME, launch_command(['"%1"']), APP_TITLE, str(ensure_ico()))
            if self.autostart:  # 程序位置变化时刷新自启命令
                winutil.set_autostart(APP_NAME, launch_command(["--minimized"]))
        except OSError:
            log.exception("注册协议/自启失败")

    # ------------------------------------------------------------- 命令分发
    def handle_message(self, msg: str) -> None:
        msg = normalize_message(msg)
        log.info("命令：%s", msg)
        if msg == "show":
            self.show_window()
        elif msg == "hide":
            self.hide_window()
        elif msg == "toggle_window":
            self.toggle_window()
        elif msg == "dashboard":
            self.open_dashboard()
        elif msg == "quit":
            self.quit()
        else:
            self.run_action(msg)

    def run_action(self, action: str) -> None:
        if action.startswith("scene/"):
            key = action.split("/", 1)[1]
            if key in ("all", ""):
                key = ""
            if key and key not in self.scene_labels:
                return
            self.current_scene = key
            self.eval_js(f"window.ncmRadio && window.ncmRadio.setScene({json.dumps(key)})")
            if self.tray:
                self.tray.refresh()
        elif action in JS_ACTIONS:
            self.eval_js(f"window.ncmRadio && window.ncmRadio.{JS_ACTIONS[action]}")
        else:
            self.show_window()

    def eval_js(self, script: str) -> None:
        if not self.window or not self.page_ready.wait(15):
            return
        try:
            self.window.evaluate_js(script)
        except Exception:
            log.exception("执行前端脚本失败：%s", script)

    # ------------------------------------------------------------- 窗口
    def show_window(self) -> None:
        if not self.window:
            return
        self.window.show()
        self.window.restore()
        self.visible = True

    def hide_window(self) -> None:
        if self.window:
            self._save_geometry()
            self.window.hide()
            self.visible = False

    def toggle_window(self) -> None:
        self.hide_window() if self.visible else self.show_window()

    def set_on_top(self, value: bool) -> None:
        self.on_top = value
        if self.window:
            self.window.on_top = value
        self.settings.update(on_top=value)
        if self.tray:
            self.tray.refresh()

    def set_autostart(self, value: bool) -> None:
        winutil.set_autostart(APP_NAME, launch_command(["--minimized"]) if value else None)
        self.autostart = winutil.get_autostart(APP_NAME)
        if self.tray:
            self.tray.refresh()

    def open_dashboard(self) -> None:
        import webview

        if self.dashboard is not None:
            self.dashboard.show()
            self.dashboard.restore()
            return
        self.dashboard = webview.create_window(
            f"{APP_TITLE} · 完整面板", f"{self.server.url}/", width=1280, height=860,
            min_size=(900, 600), background_color="#0e0e13",
        )

        def on_closed() -> None:
            self.dashboard = None
            self.eval_js("window.ncmRadio && window.ncmRadio.refreshStatus()")

        self.dashboard.events.closed += on_closed

    def on_now_playing(self, title: str, artist: str) -> None:
        if self.tray:
            text = f"{title} - {artist}" if artist else title
            self.tray.icon.title = f"{APP_TITLE}\n{text}"[:127]

    def create_shortcut(self) -> None:
        from desktop.icon import ensure_ico

        if FROZEN:
            target, args, work_dir = sys.executable, "", os.path.dirname(sys.executable)
        else:
            exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            target = exe if os.path.isfile(exe) else sys.executable
            args = f'"{ROOT_DIR / "NcmRadio.pyw"}"'
            work_dir = str(ROOT_DIR)
        ps = (
            "$d=[Environment]::GetFolderPath('Desktop');"
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d '网易云随心听.lnk'));"
            f"$s.TargetPath='{target}';$s.Arguments='{args}';$s.WorkingDirectory='{work_dir}';"
            f"$s.IconLocation='{ensure_ico()}';$s.Description='网易云随心听 · 桌面电台';$s.Save()"
        )
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if self.tray:
            self.tray.notify("桌面快捷方式已创建" if res.returncode == 0 else "创建快捷方式失败，详见日志")
        if res.returncode != 0:
            log.error("创建快捷方式失败：%s", res.stderr.decode("gbk", "replace"))

    def _save_geometry(self) -> None:
        w = self.window
        try:
            if w and w.width and w.height and w.x > -10000:  # 最小化时坐标为 -32000
                self.settings.update(x=w.x, y=w.y, width=w.width, height=w.height)
        except Exception:
            pass

    def _on_closing(self):
        if self.quitting or not self.settings.get("close_to_tray", True):
            self._save_geometry()
            return True
        self.hide_window()
        if not self.settings.get("tray_hint_shown") and self.tray:
            self.tray.notify("已最小化到托盘，右键托盘图标可退出")
            self.settings.update(tray_hint_shown=True)
        return False

    def sync_now(self, *, notify: bool = True) -> None:
        if not self.server:
            return
        threading.Thread(target=self._do_sync, kwargs={"notify": notify}, name="manual-sync", daemon=True).start()

    def _do_sync(self, *, notify: bool = False) -> None:
        if not self.server or not self._sync_lock.acquire(blocking=False):
            return
        try:
            import requests

            resp = requests.post(f"{self.server.url}/api/sync", json={"fetch_candidates": True}, timeout=120)
            if resp.status_code != 200:
                return
            data = resp.json()
            if data.get("ok"):
                self.eval_js("window.ncmRadio && window.ncmRadio.refreshStatus()")
                if notify and self.tray:
                    self.tray.notify(
                        f"同步完成：收藏 {data.get('favorite_count', 0)} 首 · 候选 {data.get('candidate_count', 0)} 首"
                    )
            elif notify and self.tray and data.get("message"):
                self.tray.notify(str(data["message"]))
        except Exception:
            log.debug("后台同步失败", exc_info=True)
        finally:
            self._sync_lock.release()

    def _auto_sync_loop(self) -> None:
        hours = max(1.0, float(self.settings.get("auto_sync_hours") or 6))
        interval_sec = hours * 3600.0
        # 启动 8 秒后检查是否超过周期未同步
        if self._stop_event.wait(8.0):
            return
        while not self._stop_event.is_set():
            try:
                import requests
                from datetime import datetime

                st = requests.get(f"{self.server.url}/api/status", timeout=5).json()
                last = st.get("last_sync_at")
                due = True
                if last:
                    try:
                        age = (datetime.now() - datetime.fromisoformat(last)).total_seconds()
                        due = age >= interval_sec
                    except ValueError:
                        due = True
                if due and (st.get("mode") != "ncm" or st.get("ncm_logged_in")):
                    self._do_sync(notify=bool(st.get("library_count", 0)))
            except Exception:
                log.debug("定时同步检查失败", exc_info=True)
            if self._stop_event.wait(interval_sec):
                break

    # ------------------------------------------------------------- 退出
    def quit(self) -> None:
        self.quitting = True
        self._stop_event.set()
        self._save_geometry()
        for win in (self.dashboard, self.window):
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass

    def _shutdown(self) -> None:
        log.info("正在退出")
        self._stop_event.set()
        if self.hotkeys:
            self.hotkeys.stop()
        if self.tray:
            self.tray.stop()
        if self.server:
            self.server.stop()
        if self.ncm:
            self.ncm.stop()
        self.job.close()
        self.instance.release()


def main() -> int:
    argv = sys.argv[1:]
    try:
        return DesktopApp(argv).run()
    except Exception:
        if not logging.getLogger().handlers:
            setup_logging("--debug" in argv)
        log.exception("桌面端启动失败")
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, f"启动失败，日志位于：\n{log_dir()}", APP_TITLE, 0x10)
        except Exception:
            pass
        return 1
