# Discord MQTT Bridge

Shows your Discord voice state in Home Assistant and lets Home Assistant control it: mute, deafen, volumes, audio devices, joining and leaving voice channels, per-person volume, and more. It runs as a small tray app next to the Discord desktop app and talks to Home Assistant through MQTT discovery, so the entities appear by themselves.

> Not affiliated with or endorsed by Discord. It uses Discord's local RPC interface, which Discord doesn't officially support for third-party apps and may change at any time.

## What you get in Home Assistant

All entities belong to one device (default name "Discord"). With the default entity ID prefix `discord`:

| Entity | What it does |
|---|---|
| `switch.discord_mute`, `switch.discord_deaf` | Your mute and deafen state, switchable. Like in Discord, deafening also shows you as muted, and unmuting while deafened undeafens you (the plain mute flag is in the `self_mute` attribute) |
| `switch.discord_noise_suppression`, `_echo_cancellation`, `_automatic_gain_control` | Voice processing (noise suppression is Discord's "Standard" mode; Krisp can't be read or set) |
| `number.discord_input_volume`, `number.discord_output_volume` | Mic 0–100 %, output 0–200 % |
| `select.discord_mode` | Voice activity or push to talk |
| `select.discord_input_device`, `select.discord_output_device` | Audio devices |
| `binary_sensor.discord_in_voice` | In a voice channel |
| `sensor.discord_channel`, `sensor.discord_members` | Current channel and server, who's in it (attributes include avatars and mute state) |
| `binary_sensor.discord_speaking`, `binary_sensor.discord_anyone_speaking` | Speaking indicators |
| `sensor.discord_connection`, `sensor.discord_ping` | Voice connection state and ping |
| `select.discord_join_channel`, `button.discord_leave_channel` | Join one of your favourite channels or disconnect. With favourites on several servers, options read "Server › Channel"; the `servers` attribute lists them grouped by server for custom cards |
| `number.discord_user_<id>_volume`, `switch.discord_user_<id>_mute` | Per-person volume and local mute, created automatically for everyone in your channel |
| `event.discord_notification` | Discord notifications (title, body, author) |
| `text.discord_activity` | A custom status text shown on your profile |
| `button.discord_video`, `button.discord_screenshare` | Toggle camera / Go Live (Discord reports no state for these) |

Entity names are available in English and German.

On the **Features** page you choose which of these you want: audio settings, voice channel, speaking indicators, connection and ping, per-person controls, notifications, status text, camera and Go Live. Mute and deafen are always included. Turning a feature off removes its entities from Home Assistant.

## Install

1. Download `DiscordMqttBridge.exe` from the [latest release](../../releases/latest) and put it anywhere (e.g. `%LOCALAPPDATA%\Programs\DiscordMqttBridge`).
2. Start it. A setup wizard opens.

Requirements: Windows 10/11, the Discord desktop app, and an MQTT broker that Home Assistant uses (for example the Mosquitto add-on with the MQTT integration).

## Setup

The wizard walks you through it:

1. **Create a Discord application.** Discord only grants voice control to an app's own developer, so everyone creates their own small private app (free, two minutes):
   - Open the [Developer Portal](https://discord.com/developers/applications) and click **New Application**.
   - Under **OAuth2**, copy the **Client ID**, click **Reset Secret** and copy the **Client Secret**.
   - Under **Redirects**, add `http://localhost` and save.
2. **MQTT broker:** host, port, username and password. Use **Test connection** to check.
3. **Home Assistant:** device name, entity ID prefix and the language of the entity names. Use a different prefix per PC if you run it on several.
4. **Authorize:** click **Save and connect**, then **Authorize** in the window Discord shows. This happens once; the app renews its access by itself.

Afterwards the app sits in the tray. Double-click the icon to open the settings; the **Voice channels** tab lets you tick the channels for the join select.

## Where things are stored

- Settings: `%APPDATA%\DiscordMqttBridge\config.json`
- Client secret, MQTT password and Discord tokens: Windows Credential Manager (service `discord-mqtt-bridge`)
- Log: `%APPDATA%\DiscordMqttBridge\logs\bridge.log`

"Start with Windows" adds an entry under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`.

## MQTT topics

Base topic `discord_mqtt/<prefix>` (configurable):

| Topic | Payload |
|---|---|
| `…/availability` | `online` / `offline` (retained, last will) |
| `…/state` | JSON: `mute` (also true while deafened), `self_mute`, `deaf`, `noise_suppression`, `echo_cancellation`, `automatic_gain_control`, `input_volume`, `output_volume`, `input_device`, `output_device`, `mode` |
| `…/channel` | JSON: `connected`, `channel`, `guild`, `count`, `members`, `member_details` |
| `…/speaking` | JSON: `self`, `users` |
| `…/favorites` | JSON: `servers` → list of `channel`, `id`, `option` |
| `…/connection` | JSON: `state`, `ping` |
| `…/notification` | JSON event (not retained) |
| `…/user/<id>` | JSON: `volume`, `mute`, `name`, `avatar`, `muted`, `deafened`, `in_call` |
| `…/<key>/set` | `ON` / `OFF` / `TOGGLE` for switches, numbers for volumes, option text for selects |
| `…/user/<id>/volume/set`, `…/user/<id>/mute/set` | per person |
| `…/leave_channel/press`, `…/video/press`, `…/screenshare/press` | any payload |

Retained command messages are ignored, so a stale retained `set` can't replay after a restart.

## Limitations

- Camera and screen share have no readable state; the buttons only toggle. Go Live only works when Discord has detected a game.
- Krisp noise suppression can't be read or controlled.
- Windows only for now. The Discord side also works on macOS and Linux in principle (Unix sockets), but it isn't tested there and "Start with Windows" doesn't exist there.

## Running from source

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python -m discord_mqtt_bridge
```

`--minimized` starts in the tray, `--headless` runs without GUI (after setup). Build the exe with `pwsh -File packaging\build.ps1`. Tests: `pytest`.

## License

MIT
