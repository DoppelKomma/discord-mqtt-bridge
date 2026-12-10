"""The bridge: Discord RPC state and commands <-> MQTT, with Home Assistant discovery."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import ssl
import threading
import time

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from . import __version__
from .config import Config, catalog_file, get_secret, get_tokens, set_tokens
from .i18n import labels
from .rpc import (Closed, DiscordIPC, RpcError, TokenInvalid, Transient, exchange_code, refresh_tokens)

log = logging.getLogger(__name__)

# tried in order; a step is skipped only when Discord rejects a scope
SCOPE_CHAIN = [
    ["rpc", "rpc.voice.read", "rpc.voice.write", "rpc.notifications.read", "rpc.video.write", "rpc.screenshare.write"],
    ["rpc", "rpc.voice.read", "rpc.voice.write", "rpc.notifications.read"],
    ["rpc", "rpc.voice.read", "rpc.voice.write"],
    ["rpc", "rpc.voice.read"],
]
CHANNEL_EVENTS = ["VOICE_STATE_CREATE", "VOICE_STATE_UPDATE", "VOICE_STATE_DELETE", "SPEAKING_START", "SPEAKING_STOP"]
BOOL_SETTINGS = ("mute", "deaf", "noise_suppression", "echo_cancellation", "automatic_gain_control")


class AuthDeclined(Exception):
    pass


class Status:
    """Thread-safe status snapshot for the GUI and tray."""

    def __init__(self):
        self._lock = threading.Lock()
        self._d = {"running": False, "discord": "Stopped", "discord_ok": False, "mqtt": "Not connected",
                   "mqtt_ok": False, "user": None, "mode": None, "channel": None, "error": None}

    def update(self, **kw):
        with self._lock:
            self._d.update(kw)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._d)


def display_name(vs: dict) -> str:
    u = vs.get("user") or {}
    return vs.get("nick") or u.get("global_name") or u.get("username") or str(u.get("id", "?"))


def avatar_url(user: dict) -> str:
    uid = str(user.get("id", "0"))
    if user.get("avatar"):
        return f"https://cdn.discordapp.com/avatars/{uid}/{user['avatar']}.png?size=128"
    return f"https://cdn.discordapp.com/embed/avatars/{(int(uid) >> 22) % 6 if uid.isdigit() else 0}.png"


def parse_bool(payload: str, current: bool | None) -> bool | None:
    p = payload.strip().upper()
    if p == "ON":
        return True
    if p == "OFF":
        return False
    if p == "TOGGLE":
        return not current
    return None


# --------------------------------------------------------------------------- MQTT side

class MqttSide:
    def __init__(self, cfg: Config, bridge: "Bridge"):
        self.bridge = bridge
        c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=cfg.mqtt_client_id, clean_session=True)
        if cfg.get("mqtt_username"):
            c.username_pw_set(cfg["mqtt_username"], get_secret("mqtt_password") or None)
        if cfg.get("mqtt_tls"):
            c.tls_set_context(ssl.create_default_context())
        c.will_set(bridge.t("availability"), "offline", qos=1, retain=True)
        c.reconnect_delay_set(1, 60)
        c.on_connect = self.on_connect
        c.on_disconnect = self.on_disconnect
        c.on_message = self.on_message
        self.c = c
        c.connect_async(cfg["mqtt_host"], int(cfg.get("mqtt_port") or 1883), keepalive=30)

    def start(self):
        self.c.loop_start()

    def stop(self):
        try:
            self.c.publish(self.bridge.t("availability"), "offline", qos=1, retain=True).wait_for_publish(3)
        except Exception:
            pass
        self.c.disconnect()
        self.c.loop_stop()

    def pub(self, topic: str, payload, retain: bool = True):
        if not isinstance(payload, str):
            payload = json.dumps(payload, ensure_ascii=False)
        self.c.publish(topic, payload, qos=1, retain=retain)

    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.warning("MQTT connect refused: %s", reason_code)
            self.bridge.status.update(mqtt=f"Refused: {reason_code}", mqtt_ok=False)
            return
        log.info("MQTT connected")
        self.bridge.status.update(mqtt="Connected", mqtt_ok=True)
        b = self.bridge
        client.subscribe([(b.t("+/set"), 1), (b.t("+/press"), 1), (b.t("user/+/+/set"), 1), (b.t("activity"), 1)])
        b.publish_discovery(force=True)
        b.publish_all()

    def on_disconnect(self, client, userdata, flags, reason_code, properties):
        (log.warning if reason_code.is_failure else log.info)("MQTT disconnected: %s", reason_code)
        self.bridge.status.update(mqtt="Reconnecting", mqtt_ok=False)

    def on_message(self, client, userdata, msg):
        payload = msg.payload.decode(errors="replace").strip()
        b = self.bridge
        if msg.topic == b.t("activity"):  # our own retained status text: restore it after a restart
            b.threadsafe(b.restore_activity(payload))
            return
        if msg.retain:  # never replay stale commands
            return
        b.threadsafe(b.command(msg.topic, payload))


# --------------------------------------------------------------------------- bridge

class Bridge:
    def __init__(self, cfg: Config, status: Status):
        self.cfg = cfg
        self.status = status
        self.L = labels(cfg.get("language", "en"))
        self.base = cfg.base_topic
        self.node = cfg["node_id"]
        self.device = {"identifiers": [self.node], "name": cfg.get("device_name") or "Discord",
                       "manufacturer": "Discord MQTT Bridge", "model": "discord-mqtt-bridge",
                       "sw_version": __version__}
        self.favorites: dict[str, str] = dict(cfg.get("voice_channels") or {})
        self.channel_info: dict[str, tuple[str, str]] = {}  # channel id -> (server, channel), from the catalog
        self.join_map: dict[str, str] = {}  # select option -> channel id
        self.fav_groups: dict[str, list[dict]] = {}  # server -> favourite channels
        self.picked_server: str | None = None  # split picker: last chosen server
        self.load_catalog()
        self.users: dict[str, str] = dict(cfg.get("users") or {})
        self.client_id = str(cfg["discord_client_id"])
        self.client_secret = get_secret("discord_client_secret") or ""
        self.lock = threading.Lock()
        self.online = False
        self.state: dict | None = None
        self.scopes: set[str] = set()
        self.user_id: str | None = None
        self.ipc: DiscordIPC | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.authorize_not_before = 0.0
        self.authorize_backoff = 300.0
        self.input_devices: list[tuple[str, str]] = []
        self.output_devices: list[tuple[str, str]] = []
        self.channel: dict | None = None
        self.members: dict[str, dict] = {}
        self.speaking: set[str] = set()
        self.speak_timers: dict[str, asyncio.TimerHandle] = {}
        self.sub_channel: str | None = None
        self.channel_lock = asyncio.Lock()
        self.guild_names: dict[str, str] = {}
        self.conn = {"state": self.L["not_connected"], "ping": None}
        self.conn_published = 0.0
        self.user_state: dict[str, dict] = {}
        self.activity = ""
        self.discovery_sent: dict[str, str] = {}
        self.published_user_ids: set[str] = set()
        self.built_user_ids: set[str] = set()
        self.mqtt = MqttSide(cfg, self)

    def t(self, sub: str) -> str:
        return f"{self.base}/{sub}"

    def on(self, feature: str) -> bool:
        return self.cfg.feature(feature)

    def can(self, scope: str) -> bool:
        return scope in self.scopes

    # ------------------------------------------------------------- publishing
    def snapshot(self):
        with self.lock:
            return self.online, dict(self.state) if self.state else None

    def publish_all(self):
        online, state = self.snapshot()
        if state is not None:
            self.mqtt.pub(self.t("state"), state)
        self.publish_channel()
        self.publish_speaking()
        self.mqtt.pub(self.t("connection"), self.conn if self.on("connection") else "")
        for feature in ("channel", "speaking", "activity"):  # turned off: drop old retained state
            if not self.on(feature):
                self.mqtt.pub(self.t(feature), "")
        if not self.on("channel"):
            self.mqtt.pub(self.t("favorites"), "")
        if not (self.on("channel") and self.cfg.get("channel_picker") == "split"):
            self.mqtt.pub(self.t("picker"), "")
        for uid, st in list(self.user_state.items()):
            self.mqtt.pub(self.t(f"user/{uid}"), st)
        self.mqtt.pub(self.t("availability"), "online" if online else "offline")

    def set_online(self, online: bool):
        with self.lock:
            changed = online != self.online
            self.online = online
        if changed:
            self.mqtt.pub(self.t("availability"), "online" if online else "offline")

    def publish_discovery(self, force=False):
        entities = self.build_discovery()
        for topic, cfg in entities.items():  # only send configs that changed (all of them on MQTT connect)
            payload = json.dumps(cfg, ensure_ascii=False) if cfg is not None else ""
            if force or self.discovery_sent.get(topic) != payload:
                self.discovery_sent[topic] = payload
                self.mqtt.pub(topic, payload)
        for uid in self.published_user_ids - self.built_user_ids:  # people who left: drop their retained state
            self.mqtt.pub(self.t(f"user/{uid}"), "")
            self.user_state.pop(uid, None)
        self.published_user_ids = set(self.built_user_ids)

    def build_discovery(self) -> dict:
        L, node, prefix = self.L, self.node, self.cfg.get("discovery_prefix") or "homeassistant"
        avail = self.t("availability")
        ent: dict[str, dict | None] = {}

        def add(comp, key, name, **extra):
            ent[f"{prefix}/{comp}/{node}/{key}/config"] = {
                "name": name, "unique_id": f"{node}_{key}", "default_entity_id": f"{comp}.{node}_{key}",
                **extra, "availability_topic": avail, "device": self.device,
            }

        def remove(comp, key):
            ent[f"{prefix}/{comp}/{node}/{key}/config"] = None

        def add_if(feature, comp, key, *args, **extra):
            if self.on(feature):
                add(comp, key, *args, **extra)
            else:
                remove(comp, key)

        st = self.t("state")
        # Home Assistant has no icon template for MQTT entities; with dynamic_icons the config is re-sent
        # with the matching icon whenever mute/deaf changes (see apply_voice_settings).
        dyn, cur = self.cfg.get("dynamic_icons", True), self.state or {}
        mute_icon = ("mdi:microphone-off" if cur.get("mute") else "mdi:microphone") if dyn else "mdi:microphone-off"
        deaf_icon = ("mdi:headphones-off" if cur.get("deaf") else "mdi:headphones") if dyn else "mdi:headphones-off"
        add("switch", "mute", L["mute"], icon=mute_icon, state_topic=st, command_topic=self.t("mute/set"),
            value_template="{{ 'ON' if value_json.mute else 'OFF' }}", json_attributes_topic=self.t("call"),
            # explicit: Home Assistant keeps an old attributes template when an update just leaves it out
            json_attributes_template="{{ value_json | tojson }}")
        add("switch", "deaf", L["deaf"], icon=deaf_icon, state_topic=st, command_topic=self.t("deaf/set"),
            value_template="{{ 'ON' if value_json.deaf else 'OFF' }}", json_attributes_topic=self.t("call"),
            json_attributes_template="{{ {'channel': value_json.channel, 'server': value_json.server, "
                                     "'members': value_json.members} | tojson }}")
        for key, icon in (("noise_suppression", "mdi:waveform"), ("echo_cancellation", "mdi:surround-sound"),
                          ("automatic_gain_control", "mdi:tune-vertical")):
            add_if("audio", "switch", key, L[key], icon=icon, state_topic=st, entity_category="config",
                value_template="{{ 'ON' if value_json.%s else 'OFF' }}" % key, command_topic=self.t(f"{key}/set"))
        for key, icon, hi in (("input_volume", "mdi:microphone", 100), ("output_volume", "mdi:volume-high", 200)):
            add_if("audio", "number", key, L[key], icon=icon, min=0, max=hi, step=1, mode="slider", unit_of_measurement="%",
                state_topic=st, value_template="{{ value_json.%s }}" % key, command_topic=self.t(f"{key}/set"))
        add_if("audio", "select", "mode", L["mode"], icon="mdi:gesture-tap-button", options=list(L["modes"].values()),
            state_topic=st, value_template="{{ value_json.mode }}", command_topic=self.t("mode/set"))
        for key, icon, devs in (("input_device", "mdi:microphone-settings", self.input_devices),
                                ("output_device", "mdi:speaker", self.output_devices)):
            if devs:
                add_if("audio", "select", key, L[key], icon=icon, options=[n for _, n in devs], state_topic=st,
                    value_template="{{ value_json.%s }}" % key, command_topic=self.t(f"{key}/set"),
                    entity_category="config")
        ch, sp, cn = self.t("channel"), self.t("speaking"), self.t("connection")
        add_if("channel", "binary_sensor", "in_voice", L["in_voice"], icon="mdi:account-voice", state_topic=ch,
            value_template="{{ 'ON' if value_json.connected else 'OFF' }}")
        add_if("channel", "sensor", "channel", L["channel"], icon="mdi:volume-source", state_topic=ch, json_attributes_topic=ch,
            value_template="{{ value_json.channel if value_json.connected else '%s' }}" % L["not_connected"])
        add_if("channel", "sensor", "members", L["members"], icon="mdi:account-group", state_topic=ch, state_class="measurement",
            value_template="{{ value_json.count }}", json_attributes_topic=ch,
            json_attributes_template="{{ {'members': value_json.members} | tojson }}")
        add_if("speaking", "binary_sensor", "speaking", L["speaking"], icon="mdi:account-voice", state_topic=sp,
            value_template="{{ 'ON' if value_json.self else 'OFF' }}", json_attributes_topic=sp,
            json_attributes_template="{{ {'speaking': value_json.users} | tojson }}")
        add_if("speaking", "binary_sensor", "anyone_speaking", L["anyone_speaking"], icon="mdi:account-multiple", state_topic=sp,
            value_template="{{ 'ON' if value_json.users else 'OFF' }}")
        add_if("connection", "sensor", "connection", L["connection"], icon="mdi:lan-connect", state_topic=cn,
            value_template="{{ value_json.state }}", entity_category="diagnostic")
        add_if("connection", "sensor", "ping", L["ping"], icon="mdi:timer-outline", state_topic=cn, unit_of_measurement="ms",
            state_class="measurement", value_template="{{ value_json.ping }}", entity_category="diagnostic")
        add_if("channel", "select", "join_channel", L["join_channel"], icon="mdi:phone-in-talk",
            options=[L["not_connected"], *self.join_options(), L["other_channel"]], state_topic=ch,
            value_template="{{ value_json.select }}", command_topic=self.t("join_channel/set"),
            json_attributes_topic=self.t("favorites"))
        split = self.on("channel") and self.cfg.get("channel_picker") == "split"
        if split:
            pk = self.t("picker")
            add("select", "server", L["server"], icon="mdi:server", options=list(self.fav_groups) or ["-"],
                state_topic=pk, value_template="{{ value_json.server }}", command_topic=self.t("server/set"))
            add("select", "channel", L["channel_pick"], icon="mdi:volume-source",
                options=[L["not_connected"], *[c["channel"] for c in self.fav_groups.get(self._picked(), [])]],
                state_topic=pk, value_template="{{ value_json.channel }}", command_topic=self.t("channel/set"))
        else:
            remove("select", "server")
            remove("select", "channel")
        add_if("channel", "button", "leave_channel", L["leave_channel"], icon="mdi:phone-hangup",
            command_topic=self.t("leave_channel/press"))

        # per user: configured friends (always) + everyone currently in your voice channel
        per_user = {uid: label for label, uid in self.users.items()}
        if not self.on("user_controls"):
            per_user = {}
        else:
            for uid, m in list(self.members.items()):
                if uid != self.user_id and uid not in per_user:
                    per_user[uid] = m["name"]
        for uid in self.published_user_ids - per_user.keys():
            remove("number", f"user_{uid}_volume")
            remove("switch", f"user_{uid}_mute")
        self.built_user_ids = set(per_user)
        for uid, label in per_user.items():
            ut = self.t(f"user/{uid}")
            extra = {"json_attributes_topic": ut}
            if uid in self.members:
                extra["entity_picture"] = self.members[uid]["avatar"]
            add("number", f"user_{uid}_volume", L["user_volume"].format(name=label), icon="mdi:account-voice",
                min=0, max=200, step=1, mode="slider", unit_of_measurement="%", state_topic=ut,
                value_template="{{ value_json.volume }}", command_topic=self.t(f"user/{uid}/volume/set"), **extra)
            add("switch", f"user_{uid}_mute", L["user_mute"].format(name=label), icon="mdi:account-off",
                state_topic=ut, value_template="{{ 'ON' if value_json.mute else 'OFF' }}",
                command_topic=self.t(f"user/{uid}/mute/set"), **extra)

        if self.can("rpc.notifications.read") and self.on("notifications"):
            add("event", "notification", L["notification"], icon="mdi:message-badge",
                state_topic=self.t("notification"), event_types=["notification"])
        else:
            remove("event", "notification")
        add_if("activity", "text", "activity", L["activity"], icon="mdi:card-text-outline", min=0, max=128, mode="text",
            state_topic=self.t("activity"), command_topic=self.t("activity/set"))
        for key, icon, scope in (("video", "mdi:webcam", "rpc.video.write"),
                                 ("screenshare", "mdi:monitor-share", "rpc.screenshare.write")):
            if self.can(scope) and self.on("video"):
                add("button", key, L[key], icon=icon, command_topic=self.t(f"{key}/press"))
            else:
                remove("button", key)
        return ent

    # ------------------------------------------------------------- voice settings
    def apply_voice_settings(self, d: dict):
        s = dict(self.state or {})
        for k in BOOL_SETTINGS:
            if k in d:
                s["self_mute" if k == "mute" else k] = bool(d[k])
        # Discord reports mute=false while deafened, but deafening also mutes you (its app shows it so)
        s["mute"] = bool(s.get("self_mute") or s.get("deaf"))
        devices_changed = False
        for side, attr in (("input", "input_devices"), ("output", "output_devices")):
            sd = d.get(side) or {}
            if "volume" in sd:
                s[f"{side}_volume"] = round(float(sd["volume"]))
            if "available_devices" in sd:
                devs, seen = [], {}
                for dev in sd["available_devices"]:
                    name = dev.get("name") or dev.get("id")
                    seen[name] = seen.get(name, 0) + 1
                    devs.append((dev.get("id"), name if seen[name] == 1 else f"{name} ({seen[name]})"))
                if devs != getattr(self, attr):
                    setattr(self, attr, devs)
                    devices_changed = True
            if "device_id" in sd:
                s[f"{side}_device"] = next((n for i, n in getattr(self, attr) if i == sd["device_id"]), sd["device_id"])
        mode = (d.get("mode") or {}).get("type")
        if mode:
            s["mode"] = self.L["modes"].get(mode, mode)
        if devices_changed:
            self.publish_discovery()
        with self.lock:
            if s == self.state:
                return
            old = self.state or {}
            self.state = s
        mute_changed = (old.get("mute"), old.get("deaf")) != (s.get("mute"), s.get("deaf"))
        if mute_changed:
            log.info("Voice state: mute=%s deaf=%s", s.get("mute"), s.get("deaf"))
        self.mqtt.pub(self.t("state"), s)
        if mute_changed and self.cfg.get("dynamic_icons", True):
            self.publish_discovery()  # only the mute/deaf configs differ, so only they are re-sent
        self.publish_call()

    # ------------------------------------------------------------- channel
    async def update_channel(self, ipc: DiscordIPC, ch: dict | None):
        async with self.channel_lock:
            new_id = ch.get("id") if ch else None
            if self.sub_channel and self.sub_channel != new_id:
                for evt in CHANNEL_EVENTS:
                    try:
                        await ipc.command("UNSUBSCRIBE", {"channel_id": self.sub_channel}, evt=evt)
                    except (RpcError, TimeoutError):
                        pass
                self.sub_channel = None
            if new_id and self.sub_channel != new_id:
                for evt in CHANNEL_EVENTS:
                    try:
                        await ipc.command("SUBSCRIBE", {"channel_id": new_id}, evt=evt)
                    except (RpcError, TimeoutError) as e:
                        log.warning("SUBSCRIBE %s failed: %s", evt, e)
                self.sub_channel = new_id
            guild = None
            gid = ch.get("guild_id") if ch else None
            if gid:
                guild = self.guild_names.get(gid)
                if guild is None:
                    try:
                        guild = (await ipc.command("GET_GUILD", {"guild_id": gid})).get("name")
                        self.guild_names[gid] = guild
                    except (RpcError, TimeoutError):
                        guild = None
            self.channel = {"id": new_id, "name": (ch.get("name") or self.L["private_call"]) if ch else None,
                            "guild_id": gid, "guild": guild}
            self.members = {}
            for vs in (ch or {}).get("voice_states") or []:
                self._member_update(vs, publish=False)
            self.clear_speaking()
            where = f"{guild or '-'} / {self.channel['name']}" if new_id else None
            log.info("Voice channel: %s", where or "none")
            self.status.update(channel=where)
            if new_id and guild:
                self.picked_server = guild  # the split picker follows you to the server you joined
            self.publish_channel()
            self.publish_speaking()
            self.publish_discovery()
            self.publish_picker()  # again, now that the channel select has this server's options

    def _member_update(self, vs: dict, publish=True):
        u = vs.get("user") or {}
        uid = str(u.get("id"))
        v = vs.get("voice_state") or {}
        m = self.members[uid] = {
            "id": uid, "name": display_name(vs), "avatar": avatar_url(u),
            "deafened": bool(v.get("self_deaf") or v.get("deaf")),
        }
        m["muted"] = bool(v.get("self_mute") or v.get("mute") or m["deafened"])
        if uid != self.user_id and ("volume" in vs or "mute" in vs) and self.on("user_controls"):
            st = {"volume": round(float(vs.get("volume", 100))), "mute": bool(vs.get("mute", False)),
                  "name": m["name"], "avatar": m["avatar"], "muted": m["muted"], "deafened": m["deafened"],
                  "in_call": True}
            if self.user_state.get(uid) != st:
                self.user_state[uid] = st
                self.mqtt.pub(self.t(f"user/{uid}"), st)
        if publish:
            self.publish_channel()
            self.publish_discovery()

    def _picked(self) -> str | None:
        """Server shown in the split picker: the last chosen one (joining a channel sets it), else the one
        you're in, else the first."""
        if self.picked_server in self.fav_groups:
            return self.picked_server
        guild = (self.channel or {}).get("guild") if (self.channel or {}).get("id") else None
        if guild in self.fav_groups:
            return guild
        return next(iter(self.fav_groups), None)

    def publish_call(self):
        """Call summary for the mute/deaf switch attributes (tile cards show them with state_content)."""
        ch = self.channel or {}
        connected = bool(ch.get("id")) and self.on("channel")
        n = len(self.members)
        people = "" if not connected else self.L["people_one"] if n == 1 else self.L["people_many"].format(n=n)
        payload = {"self_mute": bool((self.state or {}).get("self_mute")),
                   "channel": ch.get("name") if connected else self.L["not_connected"],
                   "server": (ch.get("guild") or "") if connected else "", "members": people}
        if payload != getattr(self, "_call_sent", None):
            self._call_sent = payload
            self.mqtt.pub(self.t("call"), payload)

    def publish_picker(self):
        if not (self.on("channel") and self.cfg.get("channel_picker") == "split"):
            return
        server = self._picked()
        cid = (self.channel or {}).get("id")
        name = next((c["channel"] for c in self.fav_groups.get(server, []) if c["id"] == cid), None)
        self.mqtt.pub(self.t("picker"), {"server": server or "-", "channel": name or self.L["not_connected"]})

    def publish_channel(self):
        self.publish_call()
        self.publish_picker()
        if not self.on("channel"):
            return
        ch = self.channel or {}
        members = sorted(self.members.values(), key=lambda m: m["name"].lower())
        cid = ch.get("id")
        label = next((k for k, v in self.join_map.items() if v == cid), None) if cid else self.L["not_connected"]
        self.mqtt.pub(self.t("channel"), {
            "connected": bool(cid), "channel_id": cid, "channel": ch.get("name"), "guild_id": ch.get("guild_id"),
            "guild": ch.get("guild"), "count": len(members), "members": [m["name"] for m in members],
            "member_details": members, "select": label or self.L["other_channel"],
        })

    def publish_speaking(self):
        if not self.on("speaking"):
            return
        names = sorted(self.members.get(u, {}).get("name", u) for u in self.speaking)
        self.mqtt.pub(self.t("speaking"), {"self": self.user_id in self.speaking, "users": names})

    def clear_speaking(self):
        for t in self.speak_timers.values():
            t.cancel()
        self.speak_timers.clear()
        self.speaking = set()

    def _speak_end(self, uid: str):
        self.speak_timers.pop(uid, None)
        if uid in self.speaking:
            self.speaking.discard(uid)
            self.publish_speaking()

    # ------------------------------------------------------------- events
    def on_event(self, evt: str, data: dict):
        if self.cfg.get("debug") and evt not in ("SPEAKING_START", "SPEAKING_STOP", "VOICE_CONNECTION_STATUS"):
            log.info("DEBUG %s %s", evt, json.dumps(data, ensure_ascii=False)[:3000])
        ipc = self.ipc
        if evt == "VOICE_SETTINGS_UPDATE":
            self.apply_voice_settings(data)
        elif evt == "VOICE_CHANNEL_SELECT":
            if ipc is not None:
                asyncio.create_task(self._on_channel_select(ipc, data.get("channel_id")))
        elif evt in ("VOICE_STATE_CREATE", "VOICE_STATE_UPDATE"):
            self._member_update(data)
        elif evt == "VOICE_STATE_DELETE":
            uid = str((data.get("user") or {}).get("id"))
            self.members.pop(uid, None)
            self.speaking.discard(uid)
            if uid in self.users.values() and uid in self.user_state:  # permanent friend left: keep entities
                self.user_state[uid] = {**self.user_state[uid], "in_call": False, "muted": False, "deafened": False}
                self.mqtt.pub(self.t(f"user/{uid}"), self.user_state[uid])
            self.publish_channel()
            self.publish_discovery()
        elif evt == "SPEAKING_START" and self.on("speaking"):
            uid = str(data.get("user_id"))
            t = self.speak_timers.pop(uid, None)
            if t:
                t.cancel()
            if uid not in self.speaking:
                self.speaking.add(uid)
                self.publish_speaking()
        elif evt == "SPEAKING_STOP" and self.on("speaking"):
            uid = str(data.get("user_id"))
            t = self.speak_timers.pop(uid, None)
            if t:
                t.cancel()
            hang = float(self.cfg.get("speak_hang", 1.5))
            self.speak_timers[uid] = asyncio.get_running_loop().call_later(hang, self._speak_end, uid)
        elif evt == "VOICE_CONNECTION_STATUS" and self.on("connection"):
            st = self.L["conn"].get(data.get("state"), data.get("state"))
            ping = data.get("average_ping")
            ping = round(ping) if isinstance(ping, (int, float)) and ping > 0 else None
            changed = st != self.conn["state"]
            self.conn = {"state": st, "ping": ping}
            if changed or time.monotonic() - self.conn_published > 30:
                self.conn_published = time.monotonic()
                self.mqtt.pub(self.t("connection"), self.conn)
        elif evt == "NOTIFICATION_CREATE" and self.on("notifications"):
            author = (data.get("message") or {}).get("author") or {}
            self.mqtt.pub(self.t("notification"), {
                "event_type": "notification", "title": data.get("title"), "body": data.get("body"),
                "channel_id": data.get("channel_id"), "author": author.get("global_name") or author.get("username"),
            }, retain=False)

    async def _on_channel_select(self, ipc: DiscordIPC, channel_id):
        try:
            ch = await ipc.command("GET_CHANNEL", {"channel_id": channel_id}) if channel_id else None
            await self.update_channel(ipc, ch)
            # Right after joining, Discord often lists the channel without you (and, when the join came
            # from us, without anyone): ask again until you show up, adding whoever is missing.
            for delay in (1.0, 2.0, 4.0):
                if not channel_id or self.user_id in self.members:
                    break
                await asyncio.sleep(delay)
                if (self.channel or {}).get("id") != channel_id:
                    break
                ch = await ipc.command("GET_CHANNEL", {"channel_id": channel_id})
                missing = [vs for vs in ch.get("voice_states") or []
                           if str((vs.get("user") or {}).get("id")) not in self.members]
                for vs in missing:
                    self._member_update(vs, publish=False)
                if missing:
                    self.publish_channel()
                    self.publish_discovery()
        except (RpcError, Closed, TimeoutError) as e:
            log.warning("Channel update failed: %s", e)

    # ------------------------------------------------------------- commands from MQTT
    def threadsafe(self, coro):
        if self.loop is None or self.loop.is_closed():
            coro.close()
            return
        self.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._guard(coro)))

    async def _guard(self, coro):
        try:
            await coro
        except (RpcError, Closed, TimeoutError) as e:
            log.warning("Command failed: %s", e)
        except Exception:
            log.exception("Command crashed")

    async def command(self, topic: str, payload: str):
        sub = topic[len(self.base) + 1:].split("/")
        online, state = self.snapshot()
        ipc = self.ipc
        if not online or ipc is None or state is None:
            log.warning("Ignoring %s: Discord not connected", topic)
            return
        L = self.L
        if sub[0] == "user" and len(sub) == 4:
            uid, what = sub[1], sub[2]
            if not self.on("user_controls"):
                return log.warning("Ignoring %s: per-person controls are turned off", topic)
            if not self.can("rpc.voice.write"):
                return log.warning("Ignoring %s: no rpc.voice.write", topic)
            cur = self.user_state.get(uid, {"volume": 100, "mute": False})
            if what == "volume":
                args = {"user_id": uid, "volume": max(0.0, min(200.0, float(payload)))}
            elif what == "mute":
                v = parse_bool(payload, cur.get("mute"))
                if v is None:
                    return log.warning("Ignoring %s: bad payload %r", topic, payload)
                args = {"user_id": uid, "mute": v}
            else:
                return
            res = await ipc.command("SET_USER_VOICE_SETTINGS", args) or {}
            st = {**cur, "volume": round(float(res.get("volume", args.get("volume", cur["volume"])))),
                  "mute": bool(res.get("mute", args.get("mute", cur["mute"])))}
            self.user_state[uid] = st
            self.mqtt.pub(self.t(f"user/{uid}"), st)
            log.info("Set user %s: volume=%s mute=%s", uid, st["volume"], st["mute"])
            return

        key = sub[0]
        need = {"activity": "activity", "join_channel": "channel", "leave_channel": "channel", "video": "video",
                "server": "channel", "channel": "channel",
                "screenshare": "video", "mute": None, "deaf": None}.get(key, "audio")
        if need and not self.on(need):
            return log.warning("Ignoring %s: feature %r is turned off", topic, need)
        if key == "activity":
            self.activity = payload[:128]
            await self.apply_activity(ipc)
            self.mqtt.pub(self.t("activity"), self.activity)
            return
        if key == "join_channel":
            self.join_options()  # current option -> channel id map
            if payload == L["not_connected"]:
                await ipc.command("SELECT_VOICE_CHANNEL", {"channel_id": None})
            elif payload in self.join_map:
                await ipc.command("SELECT_VOICE_CHANNEL", {"channel_id": self.join_map[payload], "force": True},
                                  timeout=20)
            else:
                self.publish_channel()  # snap the select back
                return
            log.info("Voice channel select: %s", payload)
            return
        if key == "server":
            self.join_options()
            if payload in self.fav_groups:
                self.picked_server = payload
                self.publish_discovery()  # the channel select's options follow the server
            self.publish_picker()
            return
        if key == "channel":
            self.join_options()
            if payload == L["not_connected"]:
                await ipc.command("SELECT_VOICE_CHANNEL", {"channel_id": None})
                log.info("Left voice channel")
                return
            cid = next((c["id"] for c in self.fav_groups.get(self._picked(), []) if c["channel"] == payload), None)
            if cid is None:
                self.publish_picker()  # snap back
                return
            await ipc.command("SELECT_VOICE_CHANNEL", {"channel_id": cid, "force": True}, timeout=20)
            log.info("Voice channel select: %s / %s", self._picked(), payload)
            return
        if key == "leave_channel":
            await ipc.command("SELECT_VOICE_CHANNEL", {"channel_id": None})
            log.info("Left voice channel")
            return
        if key in ("video", "screenshare"):
            cmd = "TOGGLE_VIDEO" if key == "video" else "TOGGLE_SCREENSHARE"
            await ipc.command(cmd, {"pid": os.getpid()} if key == "screenshare" else {})
            log.info("%s sent", cmd)
            return

        if not self.can("rpc.voice.write"):
            return log.warning("Ignoring %s: read-only (no rpc.voice.write)", topic)
        args = None
        if key in BOOL_SETTINGS:
            v = parse_bool(payload, state.get(key))
            if v is not None and v == state.get(key):
                return  # already so; also keeps OFF from switching Krisp to "None"
            if key == "mute" and v is False and state.get("deaf"):
                args = {"deaf": False, "mute": False}  # like clicking the mic in Discord while deafened
            elif v is not None:
                args = {key: v}
        elif key in ("input_volume", "output_volume"):
            side = key.split("_")[0]
            args = {side: {"volume": max(0.0, min(100.0 if side == "input" else 200.0, float(payload)))}}
        elif key == "mode":
            mode = next((k for k, v in L["modes"].items() if v == payload or k == payload.upper()), None)
            if mode:
                args = {"mode": {"type": mode}}
        elif key in ("input_device", "output_device"):
            side = key.split("_")[0]
            devs = self.input_devices if side == "input" else self.output_devices
            dev_id = next((i for i, n in devs if n == payload or i == payload), None)
            if dev_id:
                args = {side: {"device_id": dev_id}}
        if args is None:
            return log.warning("Ignoring %s: bad payload %r", topic, payload)
        try:
            res = await ipc.command("SET_VOICE_SETTINGS", args)
        except RpcError as e:
            if key in ("mute", "deaf"):
                log.warning("Discord refused SET_VOICE_SETTINGS (%s); switching to read-only", e)
                self.scopes.discard("rpc.voice.write")
                self.publish_discovery()
            raise
        log.info("Set %s=%s", key, payload)
        if res:
            self.apply_voice_settings(res)

    async def restore_activity(self, text: str):
        if text == self.activity or not self.on("activity"):
            return
        self.activity = text[:128]
        if self.ipc is not None and self.snapshot()[0]:
            await self.apply_activity(self.ipc)

    async def apply_activity(self, ipc: DiscordIPC):
        text = self.activity.strip()
        args = {"pid": os.getpid()}
        if len(text) >= 2:
            args["activity"] = {"details": text, "instance": False}
        elif text:
            log.warning("Status text must be at least 2 characters; clearing it")
        await ipc.command("SET_ACTIVITY", args)
        log.info("Discord status %s", f"set: {text!r}" if "activity" in args else "cleared")

    # ------------------------------------------------------------- auth
    async def _authorize(self, ipc: DiscordIPC) -> dict:
        log.info("Requesting authorization in Discord")
        self.status.update(discord="Click 'Authorize' in Discord", discord_ok=False)
        last = None
        for scopes in SCOPE_CHAIN:
            try:
                res = await ipc.command("AUTHORIZE", {"client_id": self.client_id, "scopes": scopes}, timeout=600)
            except RpcError as e:
                if "scope" in str(e).lower():
                    log.warning("Discord rejected scopes %s (%s); trying fewer", ",".join(scopes), e)
                    last = e
                    continue
                raise AuthDeclined(str(e)) from None
            except TimeoutError:
                raise AuthDeclined("no answer within 10 minutes") from None
            try:
                tok = await asyncio.to_thread(exchange_code, self.client_id, self.client_secret, res["code"])
            except TokenInvalid as e:
                raise AuthDeclined(f"{e} (check the Client Secret and the redirect http://localhost)") from None
            tok["requested"] = SCOPE_CHAIN[0]
            set_tokens(tok)
            log.info("Authorized (%s)", tok.get("scope", ""))
            return tok
        raise AuthDeclined(f"all scope sets rejected: {last}")

    async def _refresh(self, tok: dict) -> dict:
        new = await asyncio.to_thread(refresh_tokens, self.client_id, self.client_secret, tok["refresh_token"])
        new["requested"] = tok.get("requested")
        set_tokens(new)
        log.info("OAuth token refreshed")
        return new

    async def authenticate(self, ipc: DiscordIPC) -> None:
        tok = get_tokens()
        if tok and tok.get("expires_at", 0) - time.time() < 86400:
            try:
                tok = await self._refresh(tok)
            except TokenInvalid as e:
                log.warning("Refresh rejected (%s); need new authorization", e)
                tok = None
            except Transient as e:
                if tok.get("expires_at", 0) < time.time():
                    raise
                log.warning("Refresh failed (%s); using current token", e)
        if tok and tok.get("requested") != SCOPE_CHAIN[0]:
            try:
                tok = await self._authorize(ipc)
            except AuthDeclined as e:
                log.warning("Extra permissions not granted (%s); continuing with the old ones", e)
                tok["requested"] = SCOPE_CHAIN[0]
                set_tokens(tok)
        if tok:
            try:
                return self._authenticated(await ipc.command("AUTHENTICATE", {"access_token": tok["access_token"]}))
            except RpcError as e:
                log.warning("AUTHENTICATE rejected (%s); trying refresh", e)
                try:
                    tok = await self._refresh(tok)
                    return self._authenticated(await ipc.command("AUTHENTICATE",
                                                                 {"access_token": tok["access_token"]}))
                except (TokenInvalid, RpcError) as e2:
                    log.warning("Token unusable (%s); need new authorization", e2)

        wait = self.authorize_not_before - time.time()
        if wait > 0:
            raise Transient(f"authorization declined; asking again in {int(wait // 60) + 1} min")
        try:
            tok = await self._authorize(ipc)
        except AuthDeclined as e:
            self.authorize_not_before = time.time() + self.authorize_backoff
            self.authorize_backoff = min(self.authorize_backoff * 2, 3600)
            raise Transient(f"authorization failed: {e}") from None
        self.authorize_backoff = 300.0
        return self._authenticated(await ipc.command("AUTHENTICATE", {"access_token": tok["access_token"]}))

    def _authenticated(self, res: dict):
        self.scopes = set(res.get("scopes", []))
        user = res.get("user") or {}
        self.user_id = str(user.get("id"))
        mode = "read+write" if self.can("rpc.voice.write") else "read-only"
        log.info("Authenticated as %s; scopes=%s; mode=%s", user.get("username", "?"), ",".join(sorted(self.scopes)), mode)
        self.status.update(user=user.get("global_name") or user.get("username"), mode=mode)

    async def keep_token_fresh(self):
        while True:
            await asyncio.sleep(3600)
            tok = get_tokens()
            if tok and tok.get("expires_at", 0) - time.time() < 86400:
                try:
                    await self._refresh(tok)
                except (TokenInvalid, Transient) as e:
                    log.warning("Background refresh failed: %s", e)

    def load_catalog(self):
        try:
            self._index_catalog(json.loads(catalog_file().read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass

    def _index_catalog(self, cat: dict):
        self.channel_info = {c["id"]: (g.get("name") or "?", c["name"])
                             for g in cat.values() for c in g.get("channels") or []}

    def join_options(self) -> list[str]:
        """Favourite channels as select options, sorted by server. With channels from more than one server
        each option is "Server › Channel". Also builds join_map and publishes the grouped favourites."""
        favs = []
        for i, (label, cid) in enumerate(self.favorites.items()):
            server, name = self.channel_info.get(cid, ("", label))
            favs.append((server.lower(), i, server, name, cid))
        favs.sort()
        multi = len({f[2] for f in favs}) > 1
        self.join_map, groups = {}, {}
        for _, _, server, name, cid in favs:
            option = f"{server} › {name}" if multi and server else name
            while option in self.join_map:  # same name twice: keep both selectable
                option += " "
            self.join_map[option] = cid
            groups.setdefault(server or "?", []).append({"channel": name, "id": cid, "option": option})
        self.fav_groups = groups
        payload = json.dumps({"servers": groups}, ensure_ascii=False)
        if payload != getattr(self, "_favorites_sent", None):
            self._favorites_sent = payload
            self.mqtt.pub(self.t("favorites"), payload)
        return list(self.join_map)

    async def write_catalog(self, ipc: DiscordIPC):
        """All servers and their voice channels, for picking favourites in the GUI."""
        try:
            guilds = (await ipc.command("GET_GUILDS")).get("guilds", [])
            cat = {}
            for g in guilds:
                self.guild_names[g["id"]] = g.get("name")
                try:
                    chans = (await ipc.command("GET_CHANNELS", {"guild_id": g["id"]})).get("channels", [])
                except (RpcError, TimeoutError):
                    continue
                cat[g["id"]] = {"name": g.get("name") or g["id"],
                                "channels": [{"id": c["id"], "name": c["name"]} for c in chans
                                             if c.get("type") in (2, 13)]}
            self._index_catalog(cat)
            self.publish_discovery()
            path = catalog_file()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(cat, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
            log.info("Wrote voice channel catalog (%d servers)", len(cat))
        except (RpcError, Closed, TimeoutError, OSError) as e:
            log.warning("Catalog failed: %s", e)

    # ------------------------------------------------------------- main loop
    async def session(self, ipc: DiscordIPC):
        self.status.update(discord="Connecting", discord_ok=False)
        await ipc.connect(self.client_id)
        await self.authenticate(ipc)
        self.ipc = ipc
        vs = await ipc.command("GET_VOICE_SETTINGS")
        if self.cfg.get("debug"):
            log.info("DEBUG GET_VOICE_SETTINGS %s", json.dumps(vs, ensure_ascii=False)[:3000])
        self.apply_voice_settings(vs)
        await ipc.command("SUBSCRIBE", evt="VOICE_SETTINGS_UPDATE")
        for evt in ("VOICE_CHANNEL_SELECT",) + (("VOICE_CONNECTION_STATUS",) if self.on("connection") else ()) + (
                ("NOTIFICATION_CREATE",) if self.can("rpc.notifications.read") and self.on("notifications") else ()):
            try:
                await ipc.command("SUBSCRIBE", evt=evt)
            except RpcError as e:
                log.warning("SUBSCRIBE %s failed: %s", evt, e)
        await self.update_channel(ipc, await ipc.command("GET_SELECTED_VOICE_CHANNEL"))
        self.publish_discovery()
        self.set_online(True)
        self.status.update(discord="Connected", discord_ok=True, error=None)
        if self.activity and self.on("activity"):
            try:
                await self.apply_activity(ipc)
            except RpcError as e:
                log.warning("SET_ACTIVITY failed: %s", e)
        asyncio.create_task(self.write_catalog(ipc))
        await ipc.closed.wait()

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.mqtt.start()
        refresher = asyncio.create_task(self.keep_token_fresh())
        delay = 2.0
        try:
            while True:
                ipc = DiscordIPC(self.on_event)
                started = time.monotonic()
                sleep_for = None
                try:
                    await self.session(ipc)
                    self.status.update(discord="Discord closed the connection", discord_ok=False)
                except FileNotFoundError:
                    sleep_for = 10.0  # Discord not running: check every 10 s
                    delay = 2.0
                    self.status.update(discord="Waiting for Discord to start", discord_ok=False)
                except (Transient, RpcError, Closed, TimeoutError, OSError, asyncio.IncompleteReadError) as e:
                    log.warning("Discord session ended: %s", e)
                    self.status.update(discord="Retrying", discord_ok=False, error=str(e))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.exception("Unexpected error in Discord session")
                    self.status.update(discord="Error", discord_ok=False, error=str(e))
                finally:
                    self.ipc = None
                    self.set_online(False)
                    ipc.close()
                    self.sub_channel = None
                    self.clear_speaking()
                    self.conn = {"state": self.L["not_connected"], "ping": None}
                    self.status.update(channel=None)
                if time.monotonic() - started > 60:
                    delay = 2.0
                if sleep_for:
                    await asyncio.sleep(sleep_for)
                else:
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 60.0)
        finally:
            refresher.cancel()
            self.mqtt.stop()


# --------------------------------------------------------------------------- runner for the GUI

class BridgeRunner:
    """Runs a Bridge in a background thread with its own event loop; can be stopped and restarted."""

    def __init__(self):
        self.status = Status()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self.bridge: Bridge | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> list[str]:
        """Start with the saved config. Returns the config problems instead if it can't run."""
        if self.running:
            return []
        cfg = Config.load()
        problems = cfg.problems()
        if problems:
            self.status.update(running=False, discord="Not set up", discord_ok=False, error="; ".join(problems))
            return problems
        self.status.update(running=True, discord="Starting", error=None, mqtt="Connecting", mqtt_ok=False)
        self._thread = threading.Thread(target=self._thread_main, args=(cfg,), name="bridge", daemon=True)
        self._thread.start()
        return []

    def _thread_main(self, cfg: Config):
        if os.name == "nt":
            loop = asyncio.ProactorEventLoop()  # named pipes need the Proactor loop
        else:
            loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            self.bridge = Bridge(cfg, self.status)
            self._task = loop.create_task(self.bridge.run())
            loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.exception("Bridge crashed")
            self.status.update(error=str(e))
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            self._loop = self._task = None
            self.status.update(running=False, discord="Stopped", discord_ok=False, mqtt="Not connected",
                               mqtt_ok=False, channel=None)
            log.info("Bridge stopped")

    def stop(self, timeout: float = 8.0):
        loop, task = self._loop, self._task
        if loop and task and not loop.is_closed():
            loop.call_soon_threadsafe(task.cancel)
        if self._thread:
            self._thread.join(timeout)
        self._thread = None

    def restart(self) -> list[str]:
        self.stop()
        return self.start()

    def reauthorize(self) -> list[str]:
        """Forget the Discord tokens and connect again; Discord then asks to authorize."""
        self.stop()
        set_tokens(None)
        return self.start()
