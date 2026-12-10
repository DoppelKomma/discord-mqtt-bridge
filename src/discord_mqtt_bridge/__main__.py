"""Entry point: tray icon + settings window + bridge thread.

    discord-mqtt-bridge               open the window (setup wizard on first run)
    discord-mqtt-bridge --minimized   start hidden in the tray (used for autostart)
    discord-mqtt-bridge --headless    no GUI, just the bridge (logs to the console too)
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading

from . import APP_NAME, __version__, system, updater
from .bridge import BridgeRunner
from .config import Config, data_dir, log_dir

log = logging.getLogger("discord_mqtt_bridge")


def run_headless() -> int:
    runner = BridgeRunner()
    problems = runner.start()
    if problems:
        print("Not set up yet: " + "; ".join(problems) + ". Run without --headless to open the setup wizard.")
        return 2
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    while not stop.wait(1):
        if not runner.running:
            break
    runner.stop()
    return 0


def run_gui(minimized: bool) -> int:
    import pystray

    from .gui import App
    from .icon import make_tray_icon

    runner = BridgeRunner()
    upd = updater.Updater(enabled=lambda: Config.load().get("check_updates", True))
    app = App(runner, start_minimized=minimized, updater=upd)
    icons = {k: make_tray_icon(64, k) for k in ("ok", "warn", "error", "off")}

    def on_ui(fn):
        return lambda *_: app.ui_queue.put(fn)

    def quit_all(*_):
        tray.stop()
        app.ui_queue.put(app.quit)

    menu = pystray.Menu(
        pystray.MenuItem("Open", on_ui(app.show), default=True),
        pystray.MenuItem(lambda _: f"Update to {upd.available.version}" if upd.available else "Update",
                         on_ui(app.start_update), visible=lambda _: upd.available is not None),
        pystray.MenuItem("Restart bridge", lambda *_: threading.Thread(target=runner.restart, daemon=True).start()),
        pystray.MenuItem("Open log folder", lambda *_: system.open_path(log_dir())),
        pystray.MenuItem("Open data folder", lambda *_: system.open_path(data_dir())),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", quit_all),
    )
    tray = pystray.Icon("discord-mqtt-bridge", icons["off"], APP_NAME, menu)

    def tray_state():
        s = runner.status.snapshot()
        if not s["running"]:
            return "off", f"{APP_NAME}: {s['discord']}"
        if s["discord_ok"] and s["mqtt_ok"]:
            return "ok", f"{APP_NAME}: connected" + (f" – {s['channel']}" if s["channel"] else "")
        if s["error"] and not s["discord_ok"] and s["discord"] in ("Error", "Retrying"):
            return "error", f"{APP_NAME}: {s['discord']}"
        return "warn", f"{APP_NAME}: Discord {s['discord'].lower()}, MQTT {s['mqtt'].lower()}"

    last = [None]

    def poll_tray():
        key, tip = tray_state()
        if (key, tip) != last[0]:
            last[0] = (key, tip)
            tray.icon = icons[key]
            tray.title = tip[:127]
        app.root.after(1000, poll_tray)

    notified = set()

    def on_update_change():
        try:
            tray.update_menu()
            if upd.available and upd.available.version not in notified:
                notified.add(upd.available.version)
                tray.notify(f"Version {upd.available.version} is available. Update from the tray menu.", APP_NAME)
        except Exception as e:
            log.debug("Tray update: %s", e)

    upd.listeners.append(on_update_change)
    tray.run_detached()
    upd.start()
    app.root.after(500, poll_tray)
    try:
        app.run()
    finally:
        try:
            tray.stop()
        except Exception:
            pass
        runner.stop()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="discord-mqtt-bridge", description=APP_NAME)
    ap.add_argument("--minimized", action="store_true", help="start hidden in the tray")
    ap.add_argument("--headless", action="store_true", help="run without GUI")
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--after-update", metavar="PIDS", help=argparse.SUPPRESS)
    args = ap.parse_args()

    system.setup_logging(debug_console=args.headless)
    if args.after_update:
        updater.wait_for_exit(args.after_update)  # the old version is still closing
    if not system.single_instance():
        log.info("Already running; exiting")
        if not args.minimized and not args.headless:
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, f"{APP_NAME} is already running. Look for its tray icon.",
                                                 APP_NAME, 0x40)
            except Exception:
                pass
        return 1
    log.info("%s %s starting", APP_NAME, __version__)
    updater.cleanup_old()
    return run_headless() if args.headless else run_gui(args.minimized)


if __name__ == "__main__":
    sys.exit(main())
