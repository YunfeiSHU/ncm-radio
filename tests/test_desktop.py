"""桌面端外壳的无界面单元测试（不启动 WebView / 托盘）。"""

from __future__ import annotations

import sys
import time

import httpx
import pytest

from desktop.app import normalize_message
from desktop.paths import Settings, launch_command
from desktop.server import EmbeddedServer
from desktop.single_instance import SingleInstance
from desktop.winutil import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, JobObject, parse_hotkey


@pytest.fixture()
def app(db, config):
    from app.main import create_app

    return create_app(db=db, config=config, auto_seed=False)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("ncmradio://next", "next"),
        ('"ncmradio://toggle/"', "toggle"),
        ("NCMRADIO:Dashboard", "dashboard"),
        ("ncmradio://", "show"),
        ("toggle_window", "toggle_window"),
    ],
)
def test_normalize_message(raw, expected):
    assert normalize_message(raw) == expected


def test_parse_hotkey():
    mods, vk = parse_hotkey("Ctrl+Alt+M")
    assert mods == MOD_CONTROL | MOD_ALT | MOD_NOREPEAT and vk == ord("M")
    assert parse_hotkey("ctrl+alt+right")[1] == 0x27
    assert parse_hotkey("Ctrl+F5")[1] == 0x74
    with pytest.raises(ValueError):
        parse_hotkey("Ctrl+Alt")


def test_settings_roundtrip(tmp_path):
    path = tmp_path / "desktop.json"
    s = Settings(path)
    assert s.get("width") == 360 and s.get("height") == 176
    s.update(close_to_tray=False, x=10)
    again = Settings(path)
    assert again.get("close_to_tray") is False and again.get("x") == 10

    # V1 旧尺寸配置升级到 V2 自动重置为紧凑尺寸
    path.write_text('{"width": 456, "height": 780, "x": 100}', encoding="utf-8")
    upgraded = Settings(path)
    assert upgraded.get("ui_version") == 2
    assert upgraded.get("width") == 360 and upgraded.get("height") == 176
    assert upgraded.get("x") == 100


def test_launch_command_quotes_args():
    cmd = launch_command(['"%1"'])
    assert cmd.endswith(' "%1"')
    assert "NcmRadio.pyw" in cmd


def test_single_instance_forwarding(tmp_path):
    lock = tmp_path / "instance.json"
    first = SingleInstance(lock)
    assert first.forward("show") is False  # 尚无实例
    received: list[str] = []
    first.acquire(received.append)
    try:
        assert SingleInstance(lock).forward("next") is True
        for _ in range(50):
            if received:
                break
            time.sleep(0.02)
        assert received == ["next"]
    finally:
        first.release()
    assert not lock.exists()
    assert SingleInstance(lock).forward("show") is False


def test_embedded_server_lifecycle(app):
    server = EmbeddedServer(app, port=0)
    server.start()
    try:
        assert server.port > 0
        resp = httpx.get(f"{server.url}/api/health", timeout=5)
        assert resp.status_code == 200 and resp.json()["ok"] is True
        assert httpx.get(f"{server.url}/mini", timeout=5).status_code == 200
    finally:
        server.stop()
    with pytest.raises(httpx.HTTPError):
        httpx.get(f"{server.url}/api/health", timeout=1)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_job_object_kills_children():
    import subprocess

    job = JobObject()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    assert job.assign(proc)
    t0 = time.monotonic()
    job.close()
    proc.wait(timeout=5)
    assert time.monotonic() - t0 < 5.0


def test_setup_logging_tolerates_permission_error(monkeypatch, tmp_path):
    import logging
    from desktop import app as desktop_app

    monkeypatch.setattr(desktop_app, "log_dir", lambda: tmp_path)

    def deny(*_args, **_kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr(desktop_app, "RotatingFileHandler", deny)
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        desktop_app.setup_logging(debug=False)
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)
                h.close()
