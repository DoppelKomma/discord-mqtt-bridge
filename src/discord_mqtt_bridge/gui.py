"""Setup wizard and settings window (CustomTkinter)."""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import webbrowser

import customtkinter as ctk
from PIL import ImageTk

from . import APP_NAME, __version__, system, updater
from .config import FEATURES, NODE_ID_RE, Config, catalog_file, data_dir, get_secret, log_dir, set_secret
from .i18n import LANGUAGES
from .icon import make_icon, save_ico
from .rpc import REDIRECT_URI

log = logging.getLogger(__name__)

PICKERS = {"combined": "One list", "split": "Server + channel"}
PORTAL_URL = "https://discord.com/developers/applications"
PAD = {"padx": 12, "pady": 6}
MUTED = ("gray40", "gray65")
OK, WARN, BAD = ("#2e7d32", "#66bb6a"), ("#b26a00", "#ffb74d"), ("#c62828", "#ef5350")


HELP = {
    "client_id": "The number shown as Client ID on the OAuth2 page of your Discord application. "
                 "It identifies your app to Discord; it isn't secret.",
    "client_secret": "The secret from the OAuth2 page (Reset Secret). The app uses it to get and renew its "
                     "access token. Keep it private. If it leaks, reset it in the Developer Portal.",
    "mqtt_host": "IP address or host name of your MQTT broker. With the Home Assistant Mosquitto add-on "
                 "this is the address of your Home Assistant machine, e.g. 192.168.1.10.",
    "mqtt_port": "1883 is the usual port without TLS, 8883 with TLS.",
    "mqtt_username": "An MQTT user the broker accepts. With the Mosquitto add-on you can use a Home "
                     "Assistant user or add a login in the add-on's configuration.",
    "mqtt_password": "Password of that MQTT user. Stored in the Windows Credential Manager, not in a file.",
    "mqtt_tls": "Encrypts the connection to the broker. Only turn this on if your broker is set up for TLS "
                "(usually port 8883) with a valid certificate. On a home network without TLS set up, leave it off.",
    "device_name": "Name of the device in Home Assistant that holds all entities. Entity names are "
                   "shown with this in front, e.g. \"Discord Mute\".",
    "node_id": "Start of every entity ID: with \"discord\" you get switch.discord_mute, "
               "sensor.discord_channel and so on. If you run the app on several PCs, give each its own "
               "prefix (e.g. discord_laptop), otherwise they overwrite each other. Changing it later "
               "creates new entities.",
    "language": "Language of the entity names and state texts in Home Assistant "
                "(e.g. \"Mute\" or \"Stumm\"). This window stays English.",
    "channel_picker": "How you join channels from Home Assistant. \"One list\": a single select with all your "
                      "favourite channels. \"Server + channel\": additionally a Server select and a Channel select; "
                      "picking a server only changes the channel list, picking a channel joins it. Both use the "
                      "channels ticked on the Voice channels tab.",
    "dynamic_icons": "Shows a crossed-out microphone or headphones on the mute and deafen switches only while "
                     "they are on. Home Assistant can't change MQTT icons by itself, so the app re-sends the "
                     "switch's configuration on every change (a workaround, but harmless at this rate). Works on "
                     "every dashboard. An icon you set yourself in Home Assistant takes precedence.",
    "base_topic": "MQTT topic under which the app publishes its state and listens for commands, e.g. "
                  "discord_mqtt/discord/state. Leave empty for the default. Only change it if you use "
                  "these topics in your own automations or need a particular layout.",
    "discovery_prefix": "Topic prefix Home Assistant listens to for MQTT discovery. It's \"homeassistant\" "
                        "unless you changed it in the MQTT integration settings.",
    "debug": "Writes every raw event from Discord to the log. Useful for troubleshooting; "
             "leave it off otherwise, because the log grows quickly.",
}


class Tooltip:
    """Small popup shown while the mouse is over a widget."""

    def __init__(self, widget, text: str, wrap: int = 340):
        self.widget, self.text, self.wrap = widget, text, wrap
        self.tip = None
        self.after_id = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<Button-1>", self._show, add="+")

    def _schedule(self, _=None):
        self._cancel()
        self.after_id = self.widget.after(250, self._show)

    def _cancel(self):
        if self.after_id:
            self.widget.after_cancel(self.after_id)
            self.after_id = None

    def _show(self, _=None):
        self._cancel()
        if self.tip is not None:
            return
        x = self.widget.winfo_rootx() + self.widget.winfo_width() + 6
        y = self.widget.winfo_rooty()
        self.tip = tip = ctk.CTkToplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.attributes("-topmost", True)
        dark = ctk.get_appearance_mode() == "Dark"
        frame = ctk.CTkFrame(tip, corner_radius=6, border_width=1,
                             fg_color="#2b2b2b" if dark else "#fdfdf6",
                             border_color="#555555" if dark else "#bbbbbb")
        frame.pack()
        ctk.CTkLabel(frame, text=self.text, justify="left", wraplength=self.wrap,
                     font=ctk.CTkFont(size=12)).pack(padx=10, pady=8)
        tip.update_idletasks()
        sw = tip.winfo_screenwidth()
        if x + tip.winfo_width() > sw:
            x = max(0, self.widget.winfo_rootx() - tip.winfo_width() - 6)
        tip.geometry(f"+{x}+{y}")

    def _hide(self, _=None):
        self._cancel()
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


class App:
    def __init__(self, runner, start_minimized: bool = False, updater=None):
        self.runner = runner
        self.updater = updater
        self._updating = False
        self._upd_label = self._upd_btn = None
        self.cfg = Config.load()
        self.ui_queue: queue.Queue = queue.Queue()  # callables from other threads, run on the Tk thread
        ctk.set_appearance_mode("system")
        self.root = ctk.CTk()
        self.root.title(APP_NAME)
        self.root.geometry("760x600")
        self.root.minsize(680, 520)
        self._icon_img = ImageTk.PhotoImage(make_icon(64))
        self.root.iconphoto(True, self._icon_img)
        if os.name == "nt":  # without an .ico of our own, CustomTkinter puts its logo on the window
            try:
                ico = data_dir() / "icon.ico"
                save_ico(ico)
                self.root.iconbitmap(default=str(ico))
                # Tk only passes 16 and 32 px to Windows, which the taskbar scales up on high-DPI screens;
                # hand Windows the icon at the sizes it asks for (after CustomTkinter's own icon step)
                self.root.after(300, lambda: self._set_native_icons(ico))
            except Exception as e:
                log.warning("Window icon: %s", e)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)

        self._make_vars()
        self.container = ctk.CTkFrame(self.root, fg_color="transparent")
        self.container.pack(fill="both", expand=True)
        self.status_widgets: dict = {}
        self.log_box = None

        if self.cfg.problems():
            self.show_wizard()
        else:
            self.show_main()
            self.runner.start()
        if start_minimized and not self.cfg.problems():
            self.root.withdraw()
        self.root.after(300, self._tick)

    def _set_native_icons(self, ico):
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetParent.restype = wintypes.HWND
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                          ctypes.c_int, ctypes.c_int, wintypes.UINT]
            user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            hwnd = user32.GetParent(self.root.winfo_id())
            try:  # sizes for the monitor the window is on (can differ from the main screen)
                dpi = user32.GetDpiForWindow(hwnd) or 96
            except AttributeError:
                dpi = 96
            for which, metric in ((1, 11), (0, 49)):  # ICON_BIG/SM_CXICON, ICON_SMALL/SM_CXSMICON
                try:
                    size = user32.GetSystemMetricsForDpi(metric, dpi)
                except AttributeError:
                    size = user32.GetSystemMetrics(metric)
                handle = user32.LoadImageW(None, str(ico), 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
                if handle:
                    user32.SendMessageW(hwnd, 0x80, which, handle)  # WM_SETICON
        except Exception as e:
            log.warning("Window icon: %s", e)

    # ------------------------------------------------------------- variables
    def _make_vars(self):
        c = self.cfg
        S, B = ctk.StringVar, ctk.BooleanVar
        self.v = {
            "discord_client_id": S(value=str(c["discord_client_id"])),
            "discord_client_secret": S(value=get_secret("discord_client_secret") or ""),
            "mqtt_host": S(value=c["mqtt_host"]),
            "mqtt_port": S(value=str(c["mqtt_port"])),
            "mqtt_username": S(value=c["mqtt_username"]),
            "mqtt_password": S(value=get_secret("mqtt_password") or ""),
            "mqtt_tls": B(value=bool(c["mqtt_tls"])),
            "device_name": S(value=c["device_name"]),
            "node_id": S(value=c["node_id"]),
            "base_topic": S(value=c.get("base_topic") or ""),
            "discovery_prefix": S(value=c["discovery_prefix"]),
            "language": S(value=LANGUAGES.get(c["language"], "English")),
            "channel_picker": S(value=PICKERS.get(c.get("channel_picker"), PICKERS["combined"])),
            **{f"feature_{k}": B(value=c.feature(k)) for k in FEATURES},
            "debug": B(value=bool(c["debug"])),
            "dynamic_icons": B(value=bool(c.get("dynamic_icons", True))),
        }
        self.favorites: dict[str, str] = dict(c.get("voice_channels") or {})

    def _collect(self) -> list[str]:
        """Copy the form into self.cfg and the keyring. Returns validation errors (nothing saved then)."""
        v = {k: var.get() for k, var in self.v.items()}
        errors = []
        cid = v["discord_client_id"].strip()
        if not cid.isdigit():
            errors.append("Client ID must be the number shown in the Developer Portal.")
        if not v["discord_client_secret"].strip():
            errors.append("Client Secret is missing.")
        if not v["mqtt_host"].strip():
            errors.append("MQTT broker host is missing.")
        try:
            port = int(v["mqtt_port"])
        except ValueError:
            errors.append("MQTT port must be a number.")
            port = 1883
        node = v["node_id"].strip().lower()
        if not NODE_ID_RE.match(node):
            errors.append("Entity ID prefix may only contain a-z, 0-9 and _.")
        if errors:
            return errors
        lang = next((k for k, n in LANGUAGES.items() if n == v["language"]), "en")
        self.cfg.update({
            "discord_client_id": cid, "mqtt_host": v["mqtt_host"].strip(), "mqtt_port": port,
            "mqtt_username": v["mqtt_username"].strip(), "mqtt_tls": v["mqtt_tls"],
            "device_name": v["device_name"].strip() or "Discord", "node_id": node,
            "base_topic": v["base_topic"].strip().strip("/"),
            "discovery_prefix": v["discovery_prefix"].strip() or "homeassistant",
            "language": lang, "debug": v["debug"], "dynamic_icons": v["dynamic_icons"],
            "channel_picker": next((k for k, n in PICKERS.items() if n == v["channel_picker"]), "combined"),
            "features": {k: bool(v[f"feature_{k}"]) for k in FEATURES},
            "voice_channels": self.favorites,
        })
        self.cfg.pop("auto_user_entities", None)  # replaced by features.user_controls
        self.cfg.save()
        set_secret("discord_client_secret", v["discord_client_secret"].strip())
        set_secret("mqtt_password", v["mqtt_password"])
        return []

    # ------------------------------------------------------------- shared form pages
    def _heading(self, parent, text, sub=None):
        ctk.CTkLabel(parent, text=text, font=ctk.CTkFont(size=20, weight="bold"), anchor="w").pack(
            fill="x", padx=12, pady=(12, 2))
        if sub:
            ctk.CTkLabel(parent, text=sub, text_color=MUTED, anchor="w", justify="left", wraplength=640).pack(
                fill="x", padx=12, pady=(0, 8))

    def _grid(self, parent):
        g = ctk.CTkFrame(parent, fg_color="transparent")
        g.pack(fill="x", padx=4)
        g.grid_columnconfigure(1, weight=1)
        return g

    def _row(self, g, r, label, widget, hint=None, info=None):
        ctk.CTkLabel(g, text=label, anchor="w").grid(row=r, column=0, sticky="w", **PAD)
        widget.grid(row=r, column=1, sticky="ew", **PAD)
        if info:
            i = ctk.CTkLabel(g, text="ⓘ", text_color=MUTED, cursor="hand2", font=ctk.CTkFont(size=16))
            i.grid(row=r, column=2, sticky="w", padx=(0, 12))
            Tooltip(i, HELP[info])
        if hint:
            ctk.CTkLabel(g, text=hint, text_color=MUTED, anchor="w", font=ctk.CTkFont(size=12)).grid(
                row=r + 1, column=1, sticky="w", padx=12, pady=(0, 4))

    def page_discord(self, parent):
        self._heading(parent, "Discord application",
                      "Discord only gives voice control to an app you own, so you create a small private app "
                      "once. It's free and takes two minutes:")
        steps = ("1. Open the Developer Portal and click New Application (any name, e.g. \"Home Assistant\").\n"
                 "2. Go to OAuth2, copy the Client ID, then click Reset Secret and copy the Client Secret.\n"
                 "3. Under Redirects, add the address below and click Save Changes.")
        ctk.CTkLabel(parent, text=steps, anchor="w", justify="left", wraplength=640).pack(fill="x", padx=12)
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=8)
        ctk.CTkButton(bar, text="Open Developer Portal", command=lambda: webbrowser.open(PORTAL_URL)).pack(side="left")
        red = ctk.CTkEntry(bar, width=180)
        red.insert(0, REDIRECT_URI)
        red.configure(state="readonly")
        red.pack(side="left", padx=(16, 6))
        ctk.CTkButton(bar, text="Copy", width=60, command=lambda: self._copy(REDIRECT_URI)).pack(side="left")
        g = self._grid(parent)
        self._row(g, 0, "Client ID", ctk.CTkEntry(g, textvariable=self.v["discord_client_id"]),
                  info="client_id")
        self._row(g, 2, "Client Secret", ctk.CTkEntry(g, textvariable=self.v["discord_client_secret"], show="•"),
                  "Stored in the Windows Credential Manager, not in a file.", info="client_secret")

    def page_mqtt(self, parent):
        self._heading(parent, "MQTT broker",
                      "The broker Home Assistant uses, e.g. the Mosquitto add-on. Create a separate MQTT user "
                      "for this app if you can.")
        g = self._grid(parent)
        self._row(g, 0, "Host", ctk.CTkEntry(g, textvariable=self.v["mqtt_host"], placeholder_text="192.168.1.10"),
                  info="mqtt_host")
        self._row(g, 2, "Port", ctk.CTkEntry(g, textvariable=self.v["mqtt_port"], width=100),
                  info="mqtt_port")
        self._row(g, 4, "Username", ctk.CTkEntry(g, textvariable=self.v["mqtt_username"]),
                  info="mqtt_username")
        self._row(g, 6, "Password", ctk.CTkEntry(g, textvariable=self.v["mqtt_password"], show="•"),
                  info="mqtt_password")
        self._row(g, 8, "", ctk.CTkCheckBox(g, text="Use TLS", variable=self.v["mqtt_tls"]), info="mqtt_tls")
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=8)
        result = ctk.CTkLabel(bar, text="", anchor="w")
        ctk.CTkButton(bar, text="Test connection", command=lambda: self._test_mqtt(result)).pack(side="left")
        result.pack(side="left", padx=12)

    def page_ha(self, parent):
        self._heading(parent, "Home Assistant",
                      "Entities are created automatically through MQTT discovery under one device.")
        g = self._grid(parent)
        self._row(g, 0, "Device name", ctk.CTkEntry(g, textvariable=self.v["device_name"]),
                  info="device_name")
        self._row(g, 2, "Entity ID prefix", ctk.CTkEntry(g, textvariable=self.v["node_id"]),
                  "e.g. discord gives switch.discord_mute. Use a different one per PC.", info="node_id")
        self._row(g, 4, "Entity language", ctk.CTkOptionMenu(g, values=list(LANGUAGES.values()),
                                                             variable=self.v["language"]), info="language")
        self._row(g, 6, "Channel picker", ctk.CTkOptionMenu(g, values=list(PICKERS.values()),
                                                            variable=self.v["channel_picker"]), info="channel_picker")
        self._row(g, 8, "", ctk.CTkCheckBox(g, text="Dynamic mute/deafen icons", variable=self.v["dynamic_icons"]),
                  info="dynamic_icons")
        adv = ctk.CTkFrame(parent, fg_color="transparent")
        adv.pack(fill="x", pady=(10, 0))
        ctk.CTkLabel(adv, text="Advanced", font=ctk.CTkFont(weight="bold"), anchor="w").pack(fill="x", padx=12)
        g2 = self._grid(adv)
        self._row(g2, 0, "Base topic", ctk.CTkEntry(g2, textvariable=self.v["base_topic"],
                                                    placeholder_text="discord_mqtt/<entity ID prefix>"),
                  info="base_topic")
        self._row(g2, 2, "Discovery prefix", ctk.CTkEntry(g2, textvariable=self.v["discovery_prefix"]),
                  info="discovery_prefix")
        self._row(g2, 4, "", ctk.CTkCheckBox(g2, text="Log raw Discord events (debug)", variable=self.v["debug"]), info="debug")

    def page_features(self, parent):
        self._heading(parent, "Features",
                      "Choose what appears in Home Assistant. Mute and deafen are always included. "
                      "Turning something off removes its entities.")
        for key, (title, desc) in FEATURES.items():
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=(6, 0))
            ctk.CTkCheckBox(row, text=title, variable=self.v[f"feature_{key}"],
                            font=ctk.CTkFont(weight="bold")).pack(anchor="w")
            ctk.CTkLabel(row, text=desc, text_color=MUTED, anchor="w", justify="left", wraplength=600,
                         font=ctk.CTkFont(size=12)).pack(anchor="w", padx=(28, 0))

    def page_channels(self, parent):
        self._heading(parent, "Voice channels",
                      "Channels you tick become options of the \"Join voice channel\" select in Home Assistant.")
        try:
            catalog = json.loads(catalog_file().read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            catalog = {}
        servers = sorted((s for s in catalog.values() if s.get("channels")), key=lambda s: s["name"].lower())
        if not servers:
            ctk.CTkLabel(parent, text="No servers yet. They appear here once the bridge has connected to Discord.",
                         text_color=MUTED).pack(padx=12, pady=12, anchor="w")
            return
        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=4)
        body.grid_columnconfigure(0, weight=2, uniform="c")
        body.grid_columnconfigure(1, weight=3, uniform="c")
        body.grid_rowconfigure(1, weight=1)
        search = ctk.StringVar()
        ctk.CTkEntry(body, textvariable=search, placeholder_text="Search servers").grid(
            row=0, column=0, sticky="ew", padx=(0, 8), pady=(0, 6))
        title = ctk.CTkLabel(body, text="", anchor="w", font=ctk.CTkFont(weight="bold"))
        title.grid(row=0, column=1, sticky="ew")
        server_list = ctk.CTkScrollableFrame(body)
        server_list.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        channel_list = ctk.CTkScrollableFrame(body)
        channel_list.grid(row=1, column=1, sticky="nsew")
        chosen = ctk.CTkLabel(parent, text="", anchor="w", justify="left", wraplength=640, text_color=MUTED)
        chosen.pack(fill="x", padx=12, pady=(4, 8))
        buttons = {}
        current = {"name": None}

        def refresh_chosen():
            chosen.configure(text="Selected: " + (", ".join(self.favorites) or "none"))

        def count(server):
            ids = {c["id"] for c in server["channels"]}
            return sum(1 for v in self.favorites.values() if v in ids)

        def label(server):
            n = count(server)
            return f"{server['name']}  ({n})" if n else server["name"]

        def show(server):
            current["name"] = server["name"]
            title.configure(text=server["name"])
            for b in buttons.values():
                b.configure(fg_color="transparent")
            if server["name"] in buttons:
                buttons[server["name"]].configure(fg_color=("gray75", "gray30"))
            for w in channel_list.winfo_children():
                w.destroy()
            for ch in server["channels"]:
                cid = ch["id"]
                var = ctk.BooleanVar(value=cid in self.favorites.values())

                def toggle(cid=cid, ch=ch, var=var, server=server):
                    for k, v in list(self.favorites.items()):
                        if v == cid:
                            del self.favorites[k]
                    if var.get():
                        name = ch["name"]
                        if name in self.favorites:
                            name = f"{ch['name']} ({server['name']})"
                        self.favorites[name] = cid
                    refresh_chosen()
                    if server["name"] in buttons:
                        buttons[server["name"]].configure(text=label(server))

                ctk.CTkCheckBox(channel_list, text=ch["name"], variable=var, command=toggle).pack(anchor="w", pady=2)

        def fill(*_):
            q = search.get().strip().lower()
            for w in server_list.winfo_children():
                w.destroy()
            buttons.clear()
            matches = [s for s in servers if q in s["name"].lower()]
            for server in matches[:80]:
                b = ctk.CTkButton(server_list, text=label(server), anchor="w", fg_color="transparent",
                                  text_color=("gray10", "gray90"), hover_color=("gray80", "gray25"),
                                  command=lambda s=server: show(s))
                b.pack(fill="x", pady=1)
                buttons[server["name"]] = b
            if len(matches) > 80:
                ctk.CTkLabel(server_list, text=f"{len(matches) - 80} more, refine the search",
                             text_color=MUTED).pack(anchor="w", pady=4)
            if matches and current["name"] not in {s["name"] for s in matches}:
                show(matches[0])
            elif current["name"] in buttons:
                buttons[current["name"]].configure(fg_color=("gray75", "gray30"))

        search.trace_add("write", fill)
        first = next((s for s in servers if count(s)), servers[0])  # start on a server you already use
        fill()
        show(first)
        refresh_chosen()

    # ------------------------------------------------------------- wizard
    def _clear(self):
        for w in self.container.winfo_children():
            w.destroy()
        self.status_widgets = {}
        self.log_box = None

    def show_wizard(self):
        self._clear()
        pages = [self._wizard_welcome, self.page_discord, self.page_mqtt, self.page_ha, self.page_features,
                 self._wizard_finish]
        state = {"i": 0}
        body = ctk.CTkFrame(self.container, fg_color="transparent")
        body.pack(fill="both", expand=True)
        nav = ctk.CTkFrame(self.container, fg_color="transparent")
        nav.pack(fill="x", padx=12, pady=12)
        step = ctk.CTkLabel(nav, text="", text_color=MUTED)
        back = ctk.CTkButton(nav, text="Back", width=90, fg_color="transparent", border_width=1,
                             text_color=("gray10", "gray90"))
        nxt = ctk.CTkButton(nav, text="Next", width=120)
        err = ctk.CTkLabel(nav, text="", text_color=BAD)
        step.pack(side="left")
        err.pack(side="left", padx=12)
        nxt.pack(side="right")
        back.pack(side="right", padx=8)

        def render():
            for w in body.winfo_children():
                w.destroy()
            err.configure(text="")
            pages[state["i"]](body)
            step.configure(text=f"Step {state['i'] + 1} of {len(pages)}")
            back.configure(state="normal" if state["i"] > 0 else "disabled")
            nxt.configure(text="Save and connect" if state["i"] == len(pages) - 1 else "Next")

        def page_errors() -> str:
            i = state["i"]
            if i == 1 and (not self.v["discord_client_id"].get().strip().isdigit()
                           or not self.v["discord_client_secret"].get().strip()):
                return "Enter the Client ID and Client Secret."
            if i == 2 and not self.v["mqtt_host"].get().strip():
                return "Enter the broker host."
            if i == 3 and not NODE_ID_RE.match(self.v["node_id"].get().strip().lower()):
                return "Entity ID prefix: only a-z, 0-9 and _."
            return ""

        def go_next():
            e = page_errors()
            if e:
                err.configure(text=e)
                return
            if state["i"] < len(pages) - 1:
                state["i"] += 1
                render()
                return
            errors = self._collect()
            if errors:
                err.configure(text=errors[0])
                return
            self.show_main()
            self.runner.restart()

        def go_back():
            state["i"] = max(0, state["i"] - 1)
            render()

        nxt.configure(command=go_next)
        back.configure(command=go_back)
        render()

    def _wizard_welcome(self, parent):
        self._heading(parent, f"Welcome to {APP_NAME}")
        text = ("This app connects the Discord desktop app on this PC to Home Assistant through MQTT.\n\n"
                "You get your mute and deafen state as switches, your voice channel, who is in it and "
                "who is speaking, your audio devices and volumes, notifications, and buttons to join or "
                "leave channels.\n\n"
                "You need:\n"
                "  • the Discord desktop app on this PC\n"
                "  • an MQTT broker that Home Assistant uses (e.g. the Mosquitto add-on)\n"
                "  • two minutes to create a private Discord application\n\n"
                "This project isn't affiliated with or endorsed by Discord.")
        ctk.CTkLabel(parent, text=text, anchor="w", justify="left", wraplength=640).pack(fill="x", padx=12)

    def _wizard_finish(self, parent):
        self._heading(parent, "Authorize in Discord")
        text = ("When you click Save and connect, Discord shows a window asking whether this app may "
                "read and control your voice settings. Click Authorize there.\n\n"
                "You only do this once; the app renews its access by itself. It then keeps running in the "
                "system tray. Right-click the tray icon to open these settings again.")
        ctk.CTkLabel(parent, text=text, anchor="w", justify="left", wraplength=640).pack(fill="x", padx=12)
        if system.autostart_supported():
            var = ctk.BooleanVar(value=True)
            self._wizard_autostart = var
            ctk.CTkCheckBox(parent, text="Start with Windows", variable=var).pack(anchor="w", padx=12, pady=16)

    # ------------------------------------------------------------- main window
    def show_main(self):
        self._clear()
        if getattr(self, "_wizard_autostart", None) is not None:
            try:
                system.set_autostart(self._wizard_autostart.get())
            except OSError as e:
                log.warning("Autostart: %s", e)
            self._wizard_autostart = None
        tabs = ctk.CTkTabview(self.container, command=self._reload_channels)
        tabs.pack(fill="both", expand=True, padx=8, pady=(4, 0))
        for name in ("Status", "Discord", "MQTT", "Home Assistant", "Features", "Voice channels", "Log"):
            tabs.add(name)
        self._status_tab(tabs.tab("Status"))
        for name, page in (("Discord", self.page_discord), ("MQTT", self.page_mqtt),
                           ("Home Assistant", self.page_ha), ("Features", self.page_features)):
            frame = ctk.CTkScrollableFrame(tabs.tab(name), fg_color="transparent")
            frame.pack(fill="both", expand=True)
            page(frame)
        self._log_tab(tabs.tab("Log"))
        self.tabs = tabs
        self._catalog_mtime = None
        self._reload_channels(force=True)
        bar = ctk.CTkFrame(self.container, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=10)
        self.save_msg = ctk.CTkLabel(bar, text="", anchor="w")
        self.save_msg.pack(side="left")
        ctk.CTkButton(bar, text="Save and restart", command=self._save).pack(side="right")

    def _catalog_stamp(self):
        try:
            return catalog_file().stat().st_mtime
        except OSError:
            return None

    def _reload_channels(self, force: bool = False):
        """(Re)build the voice channels tab when the catalog file changed (the bridge writes it on connect)."""
        tabs = getattr(self, "tabs", None)
        if tabs is None:
            return
        stamp = self._catalog_stamp()
        if not force and stamp == self._catalog_mtime:
            return
        self._catalog_mtime = stamp
        holder = tabs.tab("Voice channels")
        for w in holder.winfo_children():
            w.destroy()
        frame = ctk.CTkFrame(holder, fg_color="transparent")
        frame.pack(fill="both", expand=True)
        self.page_channels(frame)

    def _status_tab(self, parent):
        g = self._grid(parent)
        rows = [("discord", "Discord"), ("user", "Account"), ("mode", "Access"), ("mqtt", "MQTT"),
                ("channel", "Voice channel"), ("error", "Last problem")]
        for r, (key, label) in enumerate(rows):
            ctk.CTkLabel(g, text=label, anchor="w", text_color=MUTED).grid(row=r, column=0, sticky="w", **PAD)
            val = ctk.CTkLabel(g, text="–", anchor="w", justify="left", wraplength=480)
            val.grid(row=r, column=1, sticky="w", **PAD)
            self.status_widgets[key] = val
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=16)
        ctk.CTkButton(bar, text="Restart bridge", command=self._restart).pack(side="left")
        ctk.CTkButton(bar, text="Authorize again", fg_color="transparent", border_width=1,
                      text_color=("gray10", "gray90"), command=self._reauth).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="Open data folder", fg_color="transparent", border_width=1,
                      text_color=("gray10", "gray90"), command=lambda: system.open_path(data_dir())).pack(side="left")
        if system.autostart_supported():
            var = ctk.BooleanVar(value=system.autostart_enabled())

            def toggle():
                try:
                    system.set_autostart(var.get())
                except OSError as e:
                    log.warning("Autostart: %s", e)
                    var.set(system.autostart_enabled())

            ctk.CTkCheckBox(parent, text="Start with Windows", variable=var, command=toggle).pack(
                anchor="w", padx=12)
        if self.updater is not None:
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=(16, 4))
            ctk.CTkLabel(row, text=f"Version {__version__}", text_color=MUTED).pack(side="left")
            self._upd_label = ctk.CTkLabel(row, text="", anchor="w")
            self._upd_label.pack(side="left", padx=12)
            self._upd_btn = ctk.CTkButton(row, text="Check now", width=150, command=self._update_button)
            self._upd_btn.pack(side="right")
            upd_var = ctk.BooleanVar(value=self.cfg.get("check_updates", True))

            def toggle_updates():
                cfg = Config.load()
                cfg["check_updates"] = upd_var.get()
                cfg.save()
                self.cfg["check_updates"] = upd_var.get()

            ctk.CTkCheckBox(parent, text="Check for updates once a day", variable=upd_var,
                            command=toggle_updates).pack(anchor="w", padx=12, pady=(4, 12))
            self.updater.listeners.append(lambda: self.ui_queue.put(self._refresh_update))
            self._refresh_update()
        else:
            ctk.CTkLabel(parent, text=f"Version {__version__}", text_color=MUTED).pack(anchor="w", padx=12, pady=12)

    # ------------------------------------------------------------- updates
    def _refresh_update(self):
        if self._upd_label is None or self._updating:
            return
        u = self.updater
        if u.checking:
            self._upd_label.configure(text="Checking for updates…", text_color=MUTED)
            self._upd_btn.configure(text="Check now", state="disabled")
        elif u.available:
            self._upd_label.configure(text=f"Version {u.available.version} is available", text_color=OK)
            label = f"Update to {u.available.version}" if updater.can_install() else "Open release page"
            self._upd_btn.configure(text=label, state="normal")
        else:
            if u.error:
                text, color = "Couldn't check for updates", WARN
            elif u.checked_at:
                text, color = "Up to date", MUTED
            else:
                text, color = "", MUTED
            self._upd_label.configure(text=text, text_color=color)
            self._upd_btn.configure(text="Check now", state="normal")

    def _update_button(self):
        if self.updater.available:
            self.start_update()
        else:
            threading.Thread(target=self.updater.check_now, daemon=True).start()

    def start_update(self):
        rel = self.updater.available if self.updater else None
        if rel is None or self._updating:
            return
        if not updater.can_install() or not rel.asset_url:
            webbrowser.open(rel.page_url)
            return
        self._updating = True
        minimized = self.root.state() == "withdrawn"

        def say(text, color=MUTED):
            if self._upd_label is not None:
                self._upd_label.configure(text=text, text_color=color)

        if self._upd_btn is not None:
            self._upd_btn.configure(state="disabled")
        say(f"Downloading {rel.version}…")

        def work():
            try:
                exe = updater.install(rel, progress=lambda f: self.ui_queue.put(
                    lambda: say(f"Downloading {rel.version}… {round(f * 100)} %")))
                updater.restart(exe, minimized)
            except Exception as e:
                log.warning("Update failed: %s", e)

                def failed():
                    self._updating = False
                    say(f"Update failed: {e}", BAD)
                    if self._upd_btn is not None:
                        self._upd_btn.configure(state="normal")
                self.ui_queue.put(failed)
                return
            self.ui_queue.put(lambda: say("Restarting…"))
            self.ui_queue.put(self.quit)

        threading.Thread(target=work, daemon=True).start()

    def _log_tab(self, parent):
        box = ctk.CTkTextbox(parent, font=ctk.CTkFont(family="Consolas", size=12), wrap="none")
        box.pack(fill="both", expand=True, padx=4, pady=4)
        box.configure(state="disabled")
        self.log_box = box
        self._log_size = -1

    def _refresh_log(self):
        if self.log_box is None or getattr(self, "tabs", None) is None or self.tabs.get() != "Log":
            return
        path = log_dir() / "bridge.log"
        try:
            size = path.stat().st_size
            if size == self._log_size:
                return
            self._log_size = size
            with path.open("rb") as f:
                f.seek(max(0, size - 60_000))
                text = f.read().decode("utf-8", errors="replace")
        except FileNotFoundError:
            text = ""
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.insert("end", text)
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    # ------------------------------------------------------------- actions
    def _save(self):
        errors = self._collect()
        if errors:
            self.save_msg.configure(text=errors[0], text_color=BAD)
            return
        self.save_msg.configure(text="Saved. Restarting…", text_color=MUTED)
        self._in_thread(self.runner.restart, lambda _: self.save_msg.configure(text="Saved"))

    def _restart(self):
        self._in_thread(self.runner.restart)

    def _reauth(self):
        self._in_thread(self.runner.reauthorize)

    def _in_thread(self, fn, done=None):
        def work():
            res = fn()
            if done:
                self.ui_queue.put(lambda: done(res))
        threading.Thread(target=work, daemon=True).start()

    def _copy(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _test_mqtt(self, label):
        label.configure(text="Testing…", text_color=MUTED)
        host, port = self.v["mqtt_host"].get().strip(), self.v["mqtt_port"].get().strip()
        user, pw, tls = self.v["mqtt_username"].get().strip(), self.v["mqtt_password"].get(), self.v["mqtt_tls"].get()

        def work():
            import ssl
            import paho.mqtt.client as mqtt
            from paho.mqtt.enums import CallbackAPIVersion
            done = threading.Event()
            result = {"msg": "No answer from the broker", "ok": False}

            def on_connect(c, u, f, rc, p):
                result.update(ok=not rc.is_failure, msg="Connected" if not rc.is_failure else f"Refused: {rc}")
                done.set()

            c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id="discord-mqtt-bridge-test")
            if user:
                c.username_pw_set(user, pw or None)
            if tls:
                c.tls_set_context(ssl.create_default_context())
            c.on_connect = on_connect
            try:
                c.connect(host, int(port or 1883), keepalive=10)
                c.loop_start()
                done.wait(6)
                c.loop_stop()
                c.disconnect()
            except Exception as e:
                result["msg"] = f"Can't connect: {e}"
            self.ui_queue.put(lambda: label.configure(text=result["msg"], text_color=OK if result["ok"] else BAD))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------- window and polling
    def show(self):
        self.root.deiconify()
        if os.name == "nt" and (data_dir() / "icon.ico").exists():
            self.root.after(50, lambda: self._set_native_icons(data_dir() / "icon.ico"))
        self.root.lift()
        self.root.focus_force()

    def hide(self):
        self.root.withdraw()

    def quit(self):
        self.root.quit()

    def _tick(self):
        while True:
            try:
                self.ui_queue.get_nowait()()
            except queue.Empty:
                break
        if self.status_widgets:
            s = self.runner.status.snapshot()
            dc = self.status_widgets
            dc["discord"].configure(text=s["discord"], text_color=OK if s["discord_ok"] else WARN)
            dc["mqtt"].configure(text=s["mqtt"], text_color=OK if s["mqtt_ok"] else WARN)
            dc["user"].configure(text=s["user"] or "–")
            dc["mode"].configure(text=s["mode"] or "–")
            dc["channel"].configure(text=s["channel"] or "–")
            dc["error"].configure(text=s["error"] or "–")
        self._refresh_log()
        if getattr(self, "tabs", None) is not None and self.status_widgets and self.tabs.get() != "Voice channels":
            self._reload_channels()  # not while the user is ticking boxes there
        self.root.after(700, self._tick)

    def run(self):
        self.root.mainloop()
