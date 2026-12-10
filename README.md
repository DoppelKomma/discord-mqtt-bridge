# <img src="docs/icon.png" alt="" width="36" align="top"> Discord MQTT Bridge

A Windows tray app that connects the Discord desktop app to Home Assistant over MQTT. Your mute and deafen state, voice channel, audio settings and more show up as entities via MQTT discovery, and most of them can be controlled from Home Assistant.

> Not affiliated with Discord. It uses Discord's local RPC interface, which isn't officially supported and may change.

## Install

1. Download `DiscordMqttBridge.exe` from the [latest release](../../releases/latest).
2. Run it and follow the setup wizard. The exe isn't code-signed, so Windows may show "Windows protected your PC" the first time: click **More info**, then **Run anyway**.

You need Windows 10/11, the Discord desktop app, and an MQTT broker connected to Home Assistant (e.g. the Mosquitto add-on). Discord only allows voice control for apps you own, so the wizard has you create your own application in the [Developer Portal](https://discord.com/developers/applications). Its name is shown on your profile if you use the status text.

Afterwards the app runs in the tray; click the icon for the settings.

<img src="docs/app-wizard.png" alt="Setup wizard, MQTT step" width="400"> <img src="docs/app-features.png" alt="Features tab in the settings" width="400">

**Updating:** the app checks GitHub for a new release once a day and offers it in the tray menu and on the Status tab; one click downloads it and restarts the app. Settings and tokens are kept. The daily check can be turned off on the Status tab.

<details>
<summary><b>Uninstalling</b></summary>

Untick **Start with Windows** on the Status tab, quit the app and delete the exe. To remove everything, also delete `%APPDATA%\DiscordMqttBridge` and the `discord-mqtt-bridge` entries in Credential Manager (Windows Credentials). The entities disappear from Home Assistant once you delete the device there.

</details>

## Entities

Mute and deafen, voice channel and who's in it, audio settings and devices, speaking indicators, volume and mute for each person, notifications, your status text, camera and screen share. Entity names can be English or German. In the app you can turn off the parts you don't need, and choose between one channel list or separate server and channel selects.

<details>
<summary><b>All entities</b></summary>

With the default entity ID prefix `discord`:

| Entity | |
|---|---|
| `switch.discord_mute`, `switch.discord_deaf` | Mute and deafen. Deafening also counts as muted, like in Discord. Attributes: `channel`, `server`, `members` |
| `switch.discord_noise_suppression`, `_echo_cancellation`, `_automatic_gain_control` | Voice processing (noise suppression = Discord's "Standard"; Krisp isn't available) |
| `number.discord_input_volume`, `number.discord_output_volume` | Mic and output volume |
| `select.discord_mode` | Voice activity / push to talk |
| `select.discord_input_device`, `select.discord_output_device` | Audio devices |
| `binary_sensor.discord_in_voice` | In a voice channel |
| `sensor.discord_channel`, `sensor.discord_members` | Current channel and who's in it |
| `binary_sensor.discord_speaking`, `binary_sensor.discord_anyone_speaking` | Speaking indicators |
| `sensor.discord_connection`, `sensor.discord_ping` | Voice connection and ping |
| `select.discord_join_channel`, `button.discord_leave_channel` | Join one of your favourite channels, or disconnect |
| `select.discord_server`, `select.discord_channel` | Optional: pick server and channel separately |
| `number.discord_user_<id>_volume`, `switch.discord_user_<id>_mute` | Volume and local mute for each person in your channel |
| `event.discord_notification` | Discord notifications |
| `text.discord_activity` | Status text on your profile ("Playing <app name>") |
| `button.discord_video`, `button.discord_screenshare` | Toggle camera / screen share |

</details>

## Dashboard card

[`examples/dashboard-card.yaml`](examples/dashboard-card.yaml) uses only built-in cards. Add it via **Dashboard > Edit > Add card > Manual**. If you use a prefix other than `discord`, replace it in the entity IDs.

<img src="docs/dashboard-card.png" alt="Example card" width="400">

## Limitations

- Camera and screen share have no readable state. Screen share only starts when Discord detects a game.
- Krisp can't be read or controlled.
- Windows only.

## Feedback

Feedback is very welcome! Whether something doesn't work, you have an idea or a feature you're missing, or you just want to say you're using it, I'd love to hear from you. [Open an issue](../../issues/new) any time.

## Details

<details>
<summary><b>Files</b></summary>

- Settings: `%APPDATA%\DiscordMqttBridge\config.json`
- Secrets and tokens: Windows Credential Manager (`discord-mqtt-bridge`)
- Log: `%APPDATA%\DiscordMqttBridge\logs\bridge.log`

</details>

<details>
<summary><b>MQTT topics</b></summary>

Base topic `discord_mqtt/<prefix>`:

| Topic | Payload |
|---|---|
| `…/availability` | `online` / `offline` |
| `…/state` | `mute`, `self_mute`, `deaf`, `noise_suppression`, `echo_cancellation`, `automatic_gain_control`, `input_volume`, `output_volume`, `input_device`, `output_device`, `mode` |
| `…/channel` | `connected`, `channel`, `guild`, `count`, `members`, `member_details` |
| `…/call` | `self_mute`, `channel`, `server`, `members` |
| `…/speaking` | `self`, `users` |
| `…/favorites` | `servers` → `channel`, `id`, `option` |
| `…/picker` | `server`, `channel` |
| `…/connection` | `state`, `ping` |
| `…/notification` | event, not retained |
| `…/user/<id>` | `volume`, `mute`, `name`, `avatar`, `muted`, `deafened`, `in_call` |
| `…/<key>/set` | `ON` / `OFF` / `TOGGLE`, a number, or an option |
| `…/user/<id>/volume/set`, `…/user/<id>/mute/set` | per person |
| `…/leave_channel/press`, `…/video/press`, `…/screenshare/press` | any payload |

All JSON except availability. Retained commands are ignored.

</details>

<details>
<summary><b>Development</b></summary>

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python -m discord_mqtt_bridge
```

`--minimized` starts in the tray, `--headless` runs without the GUI. Tests: `pytest`. Build: `pwsh -File packaging\build.ps1`.

</details>

## License

MIT
