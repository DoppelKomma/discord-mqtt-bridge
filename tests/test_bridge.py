import asyncio
import json

import pytest

from discord_mqtt_bridge import bridge as B
from discord_mqtt_bridge.config import DEFAULTS, Config


class FakeMqtt:
    def __init__(self, *a, **k):
        self.sent = []

    def pub(self, topic, payload, retain=True):
        self.sent.append((topic, payload, retain))

    def start(self):
        pass

    def stop(self):
        pass


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setattr(B, "MqttSide", FakeMqtt)
    monkeypatch.setattr(B, "get_secret", lambda name: "secret")
    cfg = Config(dict(DEFAULTS, discord_client_id="123", mqtt_host="broker", node_id="pc1",
                      voice_channels={"Lobby": "555"}, users={"Friend": "42"}))
    b = B.Bridge(cfg, B.Status())
    b.scopes = set(B.SCOPE_CHAIN[0])
    b.user_id = "1"
    return b


def test_parse_bool():
    assert B.parse_bool("ON", False) is True
    assert B.parse_bool("off", True) is False
    assert B.parse_bool("TOGGLE", True) is False
    assert B.parse_bool("maybe", True) is None


def test_avatar_default():
    assert B.avatar_url({"id": "100000000000000001"}).startswith("https://cdn.discordapp.com/embed/avatars/")
    assert "/avatars/9/abc.png" in B.avatar_url({"id": "9", "avatar": "abc"})


def test_topics_and_ids(bridge):
    assert bridge.t("state") == "discord_mqtt/pc1/state"
    ent = bridge.build_discovery()
    mute = ent["homeassistant/switch/pc1/mute/config"]
    assert mute["default_entity_id"] == "switch.pc1_mute"
    assert mute["command_topic"] == "discord_mqtt/pc1/mute/set"
    assert mute["availability_topic"] == "discord_mqtt/pc1/availability"
    join = ent["homeassistant/select/pc1/join_channel/config"]
    assert join["options"] == ["Not connected", "Lobby", "Other channel"]
    # configured friend always gets entities
    assert "homeassistant/number/pc1/user_42_volume/config" in ent


def test_german_labels(bridge):
    bridge.L = B.labels("de")
    ent = bridge.build_discovery()
    assert ent["homeassistant/switch/pc1/mute/config"]["name"] == "Stummschalten"


def test_members_get_entities_and_are_removed(bridge):
    bridge.channel = {"id": "555", "name": "Lobby"}
    bridge._member_update({"user": {"id": "77", "username": "bob"}, "volume": 80, "mute": False,
                           "voice_state": {"self_mute": True}})
    bridge._member_update({"user": {"id": "1", "username": "me"}, "voice_state": {}})
    ent = bridge.build_discovery()
    assert "homeassistant/number/pc1/user_77_volume/config" in ent
    assert "homeassistant/number/pc1/user_1_volume/config" not in ent  # never yourself
    assert bridge.user_state["77"]["muted"] is True
    bridge.publish_discovery()
    bridge.members.pop("77")
    bridge.mqtt.sent.clear()
    bridge.publish_discovery()
    sent = {t: p for t, p, _ in bridge.mqtt.sent}
    assert sent["homeassistant/number/pc1/user_77_volume/config"] == ""
    assert sent["discord_mqtt/pc1/user/77"] == ""


def test_discovery_only_sends_changes(bridge):
    bridge.publish_discovery(force=True)
    n = len(bridge.mqtt.sent)
    assert n > 20
    bridge.publish_discovery()
    assert len(bridge.mqtt.sent) == n


def test_voice_settings_state(bridge):
    bridge.apply_voice_settings({
        "mute": True, "deaf": False, "noise_suppression": True,
        "input": {"volume": 55.4, "device_id": "a", "available_devices": [{"id": "a", "name": "Mic"},
                                                                         {"id": "b", "name": "Mic"}]},
        "output": {"volume": 100, "device_id": "x", "available_devices": [{"id": "x", "name": "Speakers"}]},
        "mode": {"type": "PUSH_TO_TALK"},
    })
    s = bridge.state
    assert s["mute"] is True and s["input_volume"] == 55 and s["mode"] == "Push to talk"
    assert [n for _, n in bridge.input_devices] == ["Mic", "Mic (2)"]
    assert s["input_device"] == "Mic"


def test_command_routes(bridge):
    calls = []

    class FakeIPC:
        async def command(self, cmd, args=None, evt=None, timeout=15):
            calls.append((cmd, args))
            return {}

    bridge.ipc = FakeIPC()
    bridge.online = True
    bridge.state = {"mute": False, "deaf": False, "noise_suppression": True}

    async def go():
        await bridge.command("discord_mqtt/pc1/mute/set", "TOGGLE")
        await bridge.command("discord_mqtt/pc1/noise_suppression/set", "ON")  # already on: no call
        await bridge.command("discord_mqtt/pc1/join_channel/set", "Lobby")
        await bridge.command("discord_mqtt/pc1/user/42/volume/set", "150")

    asyncio.run(go())
    assert calls[0] == ("SET_VOICE_SETTINGS", {"mute": True})
    assert calls[1] == ("SELECT_VOICE_CHANNEL", {"channel_id": "555", "force": True})
    assert calls[2] == ("SET_USER_VOICE_SETTINGS", {"user_id": "42", "volume": 150.0})
    assert len(calls) == 3


def test_features_off_remove_entities(bridge):
    bridge.cfg["features"] = {"audio": False, "speaking": False, "user_controls": False, "activity": False}
    ent = bridge.build_discovery()
    assert ent["homeassistant/switch/pc1/noise_suppression/config"] is None
    assert ent["homeassistant/number/pc1/input_volume/config"] is None
    assert ent["homeassistant/binary_sensor/pc1/speaking/config"] is None
    assert ent["homeassistant/text/pc1/activity/config"] is None
    assert "homeassistant/number/pc1/user_42_volume/config" not in ent
    assert ent["homeassistant/switch/pc1/mute/config"] is not None  # always on
    assert ent["homeassistant/sensor/pc1/channel/config"] is not None


def test_old_auto_user_entities_setting():
    cfg = Config(dict(DEFAULTS, auto_user_entities=False))
    assert cfg.feature("user_controls") is False
    assert cfg.feature("audio") is True


def test_mute_while_deafened(bridge):
    bridge.apply_voice_settings({"mute": False, "deaf": True})
    assert bridge.state["mute"] is True and bridge.state["self_mute"] is False
    bridge.apply_voice_settings({"mute": False, "deaf": False})
    assert bridge.state["mute"] is False


def test_unmute_while_deafened_undeafens(bridge):
    calls = []

    class FakeIPC:
        async def command(self, cmd, args=None, evt=None, timeout=15):
            calls.append((cmd, args))
            return {}

    bridge.ipc = FakeIPC()
    bridge.online = True
    bridge.apply_voice_settings({"mute": False, "deaf": True})

    async def go():
        await bridge.command("discord_mqtt/pc1/mute/set", "ON")   # already muted by deafen: nothing
        await bridge.command("discord_mqtt/pc1/mute/set", "OFF")

    asyncio.run(go())
    assert calls == [("SET_VOICE_SETTINGS", {"deaf": False, "mute": False})]


def test_channel_options_grouped_by_server(bridge):
    bridge.favorites = {"Lounge": "1", "Workshop": "2", "General": "3"}
    bridge._index_catalog({"a": {"name": "Harbor", "channels": [{"id": "1", "name": "Lounge"}, {"id": "2", "name": "Workshop"}]},
                           "b": {"name": "Alpha", "channels": [{"id": "3", "name": "General"}]}})
    ent = bridge.build_discovery()
    opts = ent["homeassistant/select/pc1/join_channel/config"]["options"]
    assert opts == ["Not connected", "Alpha › General", "Harbor › Lounge", "Harbor › Workshop", "Other channel"]
    fav = [p for t, p, _ in bridge.mqtt.sent if t == "discord_mqtt/pc1/favorites"][-1]
    assert json.loads(fav)["servers"]["Harbor"][1] == {"channel": "Workshop", "id": "2", "option": "Harbor › Workshop"}
    # one server only: plain names
    bridge.favorites = {"Lounge": "1", "Workshop": "2"}
    opts = bridge.build_discovery()["homeassistant/select/pc1/join_channel/config"]["options"]
    assert opts == ["Not connected", "Lounge", "Workshop", "Other channel"]


def _last(bridge, topic):
    return [p for t, p, _ in bridge.mqtt.sent if t == topic][-1]


def _catalog(bridge):
    bridge.favorites = {"Lounge": "1", "Workshop": "2", "General": "3"}
    bridge._index_catalog({"a": {"name": "Harbor", "channels": [{"id": "1", "name": "Lounge"}, {"id": "2", "name": "Workshop"}]},
                           "b": {"name": "Alpha", "channels": [{"id": "3", "name": "General"}]}})


def test_call_attributes(bridge):
    bridge.L = B.labels("de")
    bridge.publish_channel()
    assert _last(bridge, "discord_mqtt/pc1/call") == {"self_mute": False, "channel": "Nicht verbunden",
                                                     "server": "", "members": ""}
    bridge.channel = {"id": "1", "name": "Lounge", "guild": "Harbor"}
    for uid in ("1", "7", "8"):
        bridge._member_update({"user": {"id": uid, "username": f"u{uid}"}, "voice_state": {}}, publish=False)
    bridge.publish_channel()
    assert _last(bridge, "discord_mqtt/pc1/call") == {"self_mute": False, "channel": "Lounge", "server": "Harbor",
                                                     "members": "3 Personen"}
    ent = bridge.build_discovery()
    assert ent["homeassistant/switch/pc1/deaf/config"]["json_attributes_topic"] == "discord_mqtt/pc1/call"


def test_split_picker(bridge):
    _catalog(bridge)
    ent = bridge.build_discovery()
    assert ent["homeassistant/select/pc1/server/config"] is None  # combined by default
    bridge.cfg["channel_picker"] = "split"
    ent = bridge.build_discovery()
    assert ent["homeassistant/select/pc1/server/config"]["options"] == ["Alpha", "Harbor"]
    assert ent["homeassistant/select/pc1/channel/config"]["options"] == ["Not connected", "General"]

    calls = []

    class FakeIPC:
        async def command(self, cmd, args=None, evt=None, timeout=15):
            calls.append((cmd, args))
            return {}

    bridge.ipc = FakeIPC()
    bridge.online = True
    bridge.state = {"mute": False, "deaf": False}

    async def go():
        await bridge.command("discord_mqtt/pc1/server/set", "Harbor")  # only changes the list
        assert calls == []
        opts = bridge.build_discovery()["homeassistant/select/pc1/channel/config"]["options"]
        assert opts == ["Not connected", "Lounge", "Workshop"]
        assert _last(bridge, "discord_mqtt/pc1/picker") == {"server": "Harbor", "channel": "Not connected"}
        await bridge.command("discord_mqtt/pc1/channel/set", "Workshop")
        await bridge.command("discord_mqtt/pc1/channel/set", "Not connected")

    asyncio.run(go())
    assert calls == [("SELECT_VOICE_CHANNEL", {"channel_id": "2", "force": True}),
                     ("SELECT_VOICE_CHANNEL", {"channel_id": None})]
    bridge.channel = {"id": "2", "name": "Workshop", "guild": "Harbor"}
    bridge.publish_picker()
    assert _last(bridge, "discord_mqtt/pc1/picker") == {"server": "Harbor", "channel": "Workshop"}


def test_members_refetched_after_join(bridge, monkeypatch):
    answers = [{"id": "5", "name": "Lounge", "voice_states": []},
               {"id": "5", "name": "Lounge", "voice_states": [{"user": {"id": "1", "username": "me"}, "voice_state": {}},
                                                             {"user": {"id": "9", "username": "x"}, "voice_state": {}}]}]

    class FakeIPC:
        async def command(self, cmd, args=None, evt=None, timeout=15):
            return answers.pop(0) if cmd == "GET_CHANNEL" else {}

    async def no_sleep(_):
        pass

    monkeypatch.setattr(B.asyncio, "sleep", no_sleep)
    asyncio.run(bridge._on_channel_select(FakeIPC(), "5"))
    assert set(bridge.members) == {"1", "9"}
    assert _last(bridge, "discord_mqtt/pc1/call")["members"] == "2 people"


def test_dynamic_icons(bridge):
    cfg_topic = "homeassistant/switch/pc1/mute/config"
    bridge.apply_voice_settings({"mute": False, "deaf": False})
    assert bridge.build_discovery()[cfg_topic]["icon"] == "mdi:microphone"  # on by default
    bridge.cfg["dynamic_icons"] = False
    assert bridge.build_discovery()[cfg_topic]["icon"] == "mdi:microphone-off"  # static when off
    bridge.cfg["dynamic_icons"] = True
    bridge.publish_discovery()
    bridge.mqtt.sent.clear()
    bridge.apply_voice_settings({"mute": False, "deaf": True})
    sent = {t: p for t, p, _ in bridge.mqtt.sent}
    assert json.loads(sent[cfg_topic])["icon"] == "mdi:microphone-off"
    assert json.loads(sent["homeassistant/switch/pc1/deaf/config"])["icon"] == "mdi:headphones-off"
    assert sum(t.endswith("/config") for t in sent) == 2  # nothing else re-sent
    bridge.mqtt.sent.clear()
    bridge.apply_voice_settings({"input": {"volume": 40}})  # unrelated change: no config
    assert not any(t.endswith("/config") for t, _, _ in bridge.mqtt.sent)


def test_deaf_attributes_include_channel(bridge):
    tpl = bridge.build_discovery()["homeassistant/switch/pc1/deaf/config"]["json_attributes_template"]
    assert "value_json.channel" in tpl and "value_json.server" in tpl and "value_json.members" in tpl
