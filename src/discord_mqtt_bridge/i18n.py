"""Home Assistant entity names and state texts. The GUI itself is English."""

LABELS = {
    "en": {
        "mute": "Mute", "deaf": "Deafen",
        "noise_suppression": "Noise suppression (standard)", "echo_cancellation": "Echo cancellation",
        "automatic_gain_control": "Automatic gain control",
        "input_volume": "Input volume", "output_volume": "Output volume", "mode": "Input mode",
        "input_device": "Input device", "output_device": "Output device",
        "in_voice": "In voice channel", "channel": "Voice channel", "members": "Channel members",
        "speaking": "You are speaking", "anyone_speaking": "Someone is speaking",
        "connection": "Voice connection", "ping": "Ping",
        "join_channel": "Join voice channel", "leave_channel": "Disconnect",
        "user_volume": "{name} volume", "user_mute": "{name} local mute",
        "notification": "Notification", "activity": "Status text",
        "video": "Toggle camera", "screenshare": "Toggle screen share",
        "not_connected": "Not connected", "other_channel": "Other channel", "private_call": "Private call",
        "server": "Server", "channel_pick": "Channel", "people_one": "1 person", "people_many": "{n} people",
        "modes": {"VOICE_ACTIVITY": "Voice activity", "PUSH_TO_TALK": "Push to talk"},
        "conn": {"DISCONNECTED": "Disconnected", "AWAITING_ENDPOINT": "Waiting for server",
                 "AUTHENTICATING": "Authenticating", "CONNECTING": "Connecting", "CONNECTED": "Connected",
                 "VOICE_DISCONNECTED": "Disconnected", "VOICE_CONNECTING": "Connecting",
                 "VOICE_CONNECTED": "Connected", "NO_ROUTE": "No route", "ICE_CHECKING": "ICE check"},
    },
    "de": {
        "mute": "Stummschalten", "deaf": "Ein- und Ausgabe deaktivieren",
        "noise_suppression": "Rauschunterdrückung (Standard)", "echo_cancellation": "Echounterdrückung",
        "automatic_gain_control": "Automatische Verstärkung",
        "input_volume": "Mikrofonlautstärke", "output_volume": "Ausgabelautstärke", "mode": "Eingabemodus",
        "input_device": "Mikrofon", "output_device": "Ausgabegerät",
        "in_voice": "Im Sprachkanal", "channel": "Sprachkanal", "members": "Kanal-Teilnehmer",
        "speaking": "Du sprichst", "anyone_speaking": "Jemand spricht",
        "connection": "Sprachverbindung", "ping": "Ping",
        "join_channel": "Sprachkanal wählen", "leave_channel": "Verbindung trennen",
        "user_volume": "{name} Lautstärke", "user_mute": "{name} lokal stumm",
        "notification": "Benachrichtigung", "activity": "Discord-Status",
        "video": "Kamera umschalten", "screenshare": "Bildschirmübertragung umschalten",
        "not_connected": "Nicht verbunden", "other_channel": "Anderer Kanal", "private_call": "Privatanruf",
        "server": "Server", "channel_pick": "Kanal", "people_one": "1 Person", "people_many": "{n} Personen",
        "modes": {"VOICE_ACTIVITY": "Sprachaktivierung", "PUSH_TO_TALK": "Push-to-Talk"},
        "conn": {"DISCONNECTED": "Getrennt", "AWAITING_ENDPOINT": "Warte auf Server",
                 "AUTHENTICATING": "Authentifiziere", "CONNECTING": "Verbinde", "CONNECTED": "Verbunden",
                 "VOICE_DISCONNECTED": "Getrennt", "VOICE_CONNECTING": "Verbinde",
                 "VOICE_CONNECTED": "Verbunden", "NO_ROUTE": "Keine Route", "ICE_CHECKING": "ICE-Prüfung"},
    },
}

LANGUAGES = {"en": "English", "de": "Deutsch"}


def labels(lang: str) -> dict:
    return LABELS.get(lang, LABELS["en"])
