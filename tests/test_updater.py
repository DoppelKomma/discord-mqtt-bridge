import io
import json

import pytest

from discord_mqtt_bridge import updater


def test_parse_version():
    assert updater.parse_version("v0.3.2") == (0, 3, 2)
    assert updater.parse_version("1.10") == (1, 10)
    assert updater.parse_version("v1.0.0-beta") is None


def test_is_newer():
    assert updater.is_newer("0.3.10", "0.3.9")
    assert updater.is_newer("1.0", "0.9.9")
    assert not updater.is_newer("0.3.2", "0.3.2")
    assert not updater.is_newer("0.3.1", "0.3.2")
    assert not updater.is_newer("nightly", "0.3.2")


class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes, headers=None):
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def release_json(tag="v9.9.9", assets=True):
    return json.dumps({
        "tag_name": tag, "html_url": "https://example.invalid/release", "draft": False, "prerelease": False,
        "assets": [{"name": "DiscordMqttBridge.exe", "browser_download_url": "https://example.invalid/exe",
                    "size": 6}] if assets else [],
    }).encode()


def test_fetch_latest(monkeypatch):
    monkeypatch.setattr(updater, "_get", lambda url, **kw: FakeResponse(release_json()))
    rel = updater.fetch_latest()
    assert rel.version == "9.9.9" and rel.asset_url == "https://example.invalid/exe" and rel.asset_size == 6


def test_fetch_latest_without_exe(monkeypatch):
    monkeypatch.setattr(updater, "_get", lambda url, **kw: FakeResponse(release_json(assets=False)))
    rel = updater.fetch_latest()
    assert rel.asset_url is None and rel.page_url == "https://example.invalid/release"


def test_updater_check(monkeypatch):
    monkeypatch.setattr(updater, "_get", lambda url, **kw: FakeResponse(release_json("v0.0.1")))
    u = updater.Updater(enabled=lambda: True)
    assert u.check_now() is None and u.error is None and u.checked_at
    monkeypatch.setattr(updater, "_get", lambda url, **kw: FakeResponse(release_json("v99.0")))
    assert u.check_now().version == "99.0"


def test_updater_check_error(monkeypatch):
    def boom(url, **kw):
        raise OSError("offline")
    monkeypatch.setattr(updater, "_get", boom)
    u = updater.Updater(enabled=lambda: True)
    assert u.check_now() is None and u.error == "offline"


def test_install_swaps_exe(tmp_path, monkeypatch):
    exe = tmp_path / "DiscordMqttBridge.exe"
    exe.write_bytes(b"MZold!")
    monkeypatch.setattr(updater, "_get", lambda url, **kw: FakeResponse(b"MZnew!"))
    rel = updater.Release("9.9.9", "https://example.invalid", "https://example.invalid/exe", 6)
    seen = []
    assert updater.install(rel, exe=exe, progress=seen.append) == exe
    assert exe.read_bytes() == b"MZnew!"
    assert updater.old_path(exe).read_bytes() == b"MZold!"
    assert not exe.with_name(exe.name + ".new").exists()
    assert seen[-1] == 1.0


@pytest.mark.parametrize("payload", [b"MZne", b"XXnew!"])
def test_install_rejects_bad_download(tmp_path, monkeypatch, payload):
    exe = tmp_path / "DiscordMqttBridge.exe"
    exe.write_bytes(b"MZold!")
    monkeypatch.setattr(updater, "_get", lambda url, **kw: FakeResponse(payload))
    rel = updater.Release("9.9.9", "https://example.invalid", "https://example.invalid/exe", 6)
    with pytest.raises(RuntimeError):
        updater.install(rel, exe=exe)
    assert exe.read_bytes() == b"MZold!"
    assert not updater.old_path(exe).exists()
    assert not exe.with_name(exe.name + ".new").exists()
