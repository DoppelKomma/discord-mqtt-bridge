"""OS integration: logging, single instance, start with Windows, opening folders."""
from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import threading
from pathlib import Path

from . import APP_ID
from .config import log_dir

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def setup_logging(debug_console: bool = False) -> Path:
    path = log_dir() / "bridge.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(fh)
    if debug_console and sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    log = logging.getLogger("discord_mqtt_bridge")
    sys.excepthook = lambda t, v, tb: log.critical("Uncaught exception", exc_info=(t, v, tb))
    threading.excepthook = lambda a: log.critical("Uncaught thread exception",
                                                  exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    return path


_mutex = None


def single_instance() -> bool:
    """False if another copy is already running (Windows only; elsewhere always True)."""
    global _mutex
    if os.name != "nt":
        return True
    import ctypes
    k32 = ctypes.windll.kernel32
    _mutex = k32.CreateMutexW(None, False, f"Local\\{APP_ID}")
    return k32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def launch_command() -> str:
    """Command line that starts this app hidden in the tray."""
    if getattr(sys, "frozen", False):  # PyInstaller exe
        return f'"{sys.executable}" --minimized'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.exists() else Path(sys.executable)
    return f'"{exe}" -m discord_mqtt_bridge --minimized'


def autostart_supported() -> bool:
    return os.name == "nt"


def autostart_enabled() -> bool:
    if not autostart_supported():
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_ID)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    if not autostart_supported():
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, APP_ID, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(k, APP_ID)
            except OSError:
                pass


def open_path(path: Path) -> None:
    if os.name == "nt":
        os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])
