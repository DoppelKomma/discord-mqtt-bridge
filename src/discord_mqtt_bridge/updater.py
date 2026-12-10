"""Update check against the GitHub releases, and replacing the running exe with a newer one.

Windows can't delete a running exe, but it can rename it: the update moves the running exe to
<name>.old, puts the download in its place and starts it; the new copy deletes the .old file.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import __version__

log = logging.getLogger(__name__)

REPO = "DoppelKomma/discord-mqtt-bridge"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET_NAME = "DiscordMqttBridge.exe"
USER_AGENT = f"discord-mqtt-bridge/{__version__}"
FIRST_CHECK_DELAY = 20      # seconds after start
CHECK_INTERVAL = 24 * 3600  # then once a day


@dataclass
class Release:
    version: str
    page_url: str
    asset_url: str | None
    asset_size: int | None


def parse_version(text: str) -> tuple[int, ...] | None:
    """'v0.3.2' -> (0, 3, 2); None for anything else (pre-release tags and the like)."""
    parts = text.strip().lstrip("vV").split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def is_newer(latest: str, current: str = __version__) -> bool:
    a, b = parse_version(latest), parse_version(current)
    return a is not None and b is not None and a > b


def _get(url: str, timeout: float = 15, accept: str = "application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    return urllib.request.urlopen(req, timeout=timeout)


def fetch_latest() -> Release | None:
    with _get(API_LATEST) as r:
        data = json.loads(r.read().decode("utf-8"))
    tag = data.get("tag_name") or ""
    if data.get("draft") or data.get("prerelease") or parse_version(tag) is None:
        return None
    asset = next((a for a in data.get("assets") or [] if a.get("name") == ASSET_NAME), None)
    return Release(version=tag.lstrip("vV"), page_url=data.get("html_url") or f"https://github.com/{REPO}/releases",
                   asset_url=asset.get("browser_download_url") if asset else None,
                   asset_size=asset.get("size") if asset else None)


def can_install() -> bool:
    """Only the packaged exe can replace itself; from source the update button opens the release page."""
    return bool(getattr(sys, "frozen", False)) and os.name == "nt"


def _exe() -> Path:
    return Path(sys.executable)


def old_path(exe: Path) -> Path:
    return exe.with_name(exe.name + ".old")


def download(rel: Release, dest: Path, progress: Callable[[float], None] | None = None) -> None:
    if not rel.asset_url:
        raise RuntimeError("This release has no exe to download")
    done = 0
    with _get(rel.asset_url, timeout=60, accept="application/octet-stream") as r, dest.open("wb") as f:
        total = rel.asset_size or int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(256 * 1024):
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(min(done / total, 1.0))
    if rel.asset_size and done != rel.asset_size:
        raise RuntimeError(f"Download incomplete ({done} of {rel.asset_size} bytes)")
    with dest.open("rb") as f:
        if f.read(2) != b"MZ":
            raise RuntimeError("The download is not a Windows program")


def install(rel: Release, exe: Path | None = None, progress: Callable[[float], None] | None = None) -> Path:
    """Download the release and swap it in for the exe. Returns the exe path to start."""
    exe = exe or _exe()
    new = exe.with_name(exe.name + ".new")
    old = old_path(exe)
    try:
        download(rel, new, progress)
        if old.exists():
            old.unlink()
        os.replace(exe, old)  # allowed while it runs
        try:
            os.replace(new, exe)
        except OSError:
            os.replace(old, exe)
            raise
    finally:
        if new.exists():
            try:
                new.unlink()
            except OSError:
                pass
    log.info("Installed version %s", rel.version)
    return exe


def restart(exe: Path, minimized: bool) -> None:
    """Start the new exe; it waits for this process (and the onefile launcher) to exit."""
    pids = [os.getpid()]
    if getattr(sys, "frozen", False):
        pids.append(os.getppid())  # the PyInstaller launcher process, which holds the old exe open
    args = [str(exe), "--after-update", ",".join(map(str, pids))] + (["--minimized"] if minimized else [])
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")  # don't reuse this process's unpacked files
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, env=env, close_fds=True, creationflags=flags)


def wait_for_exit(pids: str, timeout: float = 30) -> None:
    if os.name != "nt":
        return
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    deadline = time.monotonic() + timeout
    for pid in (int(p) for p in pids.split(",") if p.strip().isdigit()):
        h = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not h:
            continue  # already gone
        left = max(0, deadline - time.monotonic())
        k32.WaitForSingleObject(ctypes.c_void_p(h), int(left * 1000))
        k32.CloseHandle(ctypes.c_void_p(h))


def cleanup_old() -> None:
    """Delete the exe left over from an update (in the background, in case it's still closing)."""
    if not getattr(sys, "frozen", False):
        return
    old = old_path(_exe())
    if not old.exists():
        return

    def work():
        for _ in range(30):
            try:
                old.unlink()
                log.info("Removed %s", old.name)
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(2)
        log.warning("Could not remove %s", old)

    threading.Thread(target=work, daemon=True).start()


class Updater:
    """Keeps track of the newest release; checks once after start and then daily while enabled."""

    def __init__(self, enabled: Callable[[], bool]):
        self.enabled = enabled
        self.available: Release | None = None
        self.checked_at: float | None = None
        self.error: str | None = None
        self.checking = False
        self.listeners: list[Callable[[], None]] = []
        self._wake = threading.Event()

    def _changed(self):
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:
                log.exception("Update listener failed")

    def check_now(self) -> Release | None:
        self.checking = True
        self._changed()
        try:
            latest = fetch_latest()
            self.available = latest if latest and is_newer(latest.version) else None
            self.error = None
            if self.available:
                log.info("Version %s is available", self.available.version)
        except Exception as e:
            self.error = str(e) or type(e).__name__
            log.info("Update check failed: %s", self.error)
        finally:
            self.checked_at = time.time()
            self.checking = False
            self._changed()
        return self.available

    def start(self) -> None:
        def loop():
            if self._wake.wait(FIRST_CHECK_DELAY):
                self._wake.clear()
            while True:
                if self.enabled():
                    self.check_now()
                self._wake.wait(CHECK_INTERVAL)
                self._wake.clear()

        threading.Thread(target=loop, daemon=True, name="update-check").start()
