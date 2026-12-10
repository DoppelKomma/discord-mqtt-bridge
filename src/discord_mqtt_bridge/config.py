"""Settings (config.json in the app data folder) and secrets (OS credential store via keyring)."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import keyring
import keyring.errors

from . import APP_ID

KEYRING_SERVICE = "discord-mqtt-bridge"

DEFAULTS: dict = {
    "discord_client_id": "",
    "mqtt_host": "",
    "mqtt_port": 1883,
    "mqtt_username": "",
    "mqtt_tls": False,
    "mqtt_client_id": "",          # empty: "discord-mqtt-bridge-<node_id>"
    "node_id": "discord",          # entity ids become <domain>.<node_id>_<key>
    "device_name": "Discord",
    "base_topic": "",              # empty: "discord_mqtt/<node_id>"
    "discovery_prefix": "homeassistant",
    "language": "en",              # entity names: "en" or "de"
    "voice_channels": {},          # label -> channel id, options of the "join channel" select
    "users": {},                   # label -> user id, always get volume/mute entities
    "channel_picker": "combined",  # "combined": one join select; "split": also server + channel selects
    "dynamic_icons": True,         # mute/deaf icon follows the state (re-sends their discovery config)
    "features": {},                # feature key -> bool; missing keys are on (see FEATURES)
    "speak_hang": 1.5,             # seconds "speaking" stays on after someone stops
    "debug": False,                # log raw Discord events
    "check_updates": True,         # look for a newer release on GitHub once a day
}

# feature key -> (title, description); all on by default. Mute and deafen are always on.
FEATURES: dict[str, tuple[str, str]] = {
    "audio": ("Audio settings", "Noise suppression, echo cancellation, gain control, volumes, input mode and audio devices"),
    "channel": ("Voice channel", "Current channel, who is in it, joining and leaving channels"),
    "speaking": ("Speaking indicators", "Whether you or someone else is speaking (changes often: consider "
                                        "excluding these from the recorder)"),
    "connection": ("Connection and ping", "Voice connection state and ping"),
    "user_controls": ("Per-person controls", "Volume and local mute for everyone in your voice channel"),
    "notifications": ("Notifications", "Discord notifications as an event entity (the message text ends "
                                        "up in Home Assistant's history)"),
    "activity": ("Status text", "A text entity whose value is shown on your Discord profile"),
    "video": ("Camera and screen share", "Buttons that toggle your camera and screen share (no state available)"),
}

NODE_ID_RE = re.compile(r"^[a-z0-9_]+$")


def data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    d = base / APP_ID
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_file() -> Path:
    return data_dir() / "config.json"


def catalog_file() -> Path:
    return data_dir() / "discord-catalog.json"


def log_dir() -> Path:
    d = data_dir() / "logs"
    d.mkdir(exist_ok=True)
    return d


class Config(dict):
    """config.json merged over DEFAULTS. Secrets are not stored here."""

    @classmethod
    def load(cls) -> "Config":
        cfg = cls(json.loads(json.dumps(DEFAULTS)))
        try:
            cfg.update(json.loads(config_file().read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        return cfg

    def save(self) -> None:
        path = config_file()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    # derived values
    def feature(self, key: str) -> bool:
        f = self.get("features") or {}
        if key == "user_controls" and key not in f and "auto_user_entities" in self:  # older config
            return bool(self["auto_user_entities"])
        return bool(f.get(key, True))

    @property
    def base_topic(self) -> str:
        return (self.get("base_topic") or f"discord_mqtt/{self['node_id']}").strip("/")

    @property
    def mqtt_client_id(self) -> str:
        return self.get("mqtt_client_id") or f"discord-mqtt-bridge-{self['node_id']}"

    def problems(self) -> list[str]:
        """What is missing or invalid before the bridge can run."""
        p = []
        if not str(self.get("discord_client_id", "")).isdigit():
            p.append("Discord Client ID is missing")
        if not get_secret("discord_client_secret"):
            p.append("Discord Client Secret is missing")
        if not self.get("mqtt_host"):
            p.append("MQTT broker is missing")
        if not NODE_ID_RE.match(self.get("node_id", "")):
            p.append("Entity ID prefix may only contain a-z, 0-9 and _")
        return p


# --------------------------------------------------------------------------- secrets

def get_secret(name: str) -> str | None:
    try:
        return keyring.get_password(KEYRING_SERVICE, name)
    except keyring.errors.KeyringError:
        return None


def set_secret(name: str, value: str | None) -> None:
    if value:
        keyring.set_password(KEYRING_SERVICE, name, value)
    else:
        try:
            keyring.delete_password(KEYRING_SERVICE, name)
        except keyring.errors.PasswordDeleteError:
            pass


def get_tokens() -> dict | None:
    raw = get_secret("discord_tokens")
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def set_tokens(tok: dict | None) -> None:
    if tok is None:
        set_secret("discord_tokens", None)
        return
    keep = {k: tok[k] for k in ("access_token", "refresh_token", "expires_at", "scope", "requested") if k in tok}
    set_secret("discord_tokens", json.dumps(keep))
