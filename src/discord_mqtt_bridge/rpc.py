"""Discord local RPC client (IPC pipe / socket) and the OAuth2 token endpoint."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

REDIRECT_URI = "http://localhost"
TOKEN_URL = "https://discord.com/api/oauth2/token"
USER_AGENT = "discord-mqtt-bridge/0.1"


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


class Closed(Exception):
    """The RPC connection is gone."""


class TokenInvalid(Exception):
    """Code or refresh token rejected: a new authorization is needed."""


class Transient(Exception):
    """Network or server problem: try again later."""


# --------------------------------------------------------------------------- OAuth

def _token_request(client_id: str, client_secret: str, fields: dict) -> dict:
    body = urllib.parse.urlencode({"client_id": client_id, "client_secret": client_secret, **fields}).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            tok = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get("error", "?")
        except Exception:
            err = "?"
        if e.code in (400, 401):
            raise TokenInvalid(f"token endpoint HTTP {e.code} ({err})") from None
        raise Transient(f"token endpoint HTTP {e.code} ({err})") from None
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise Transient(f"token endpoint unreachable: {e}") from None
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 604800))
    return tok


def exchange_code(client_id: str, client_secret: str, code: str) -> dict:
    return _token_request(client_id, client_secret,
                          {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI})


def refresh_tokens(client_id: str, client_secret: str, refresh_token: str) -> dict:
    return _token_request(client_id, client_secret, {"grant_type": "refresh_token", "refresh_token": refresh_token})


# --------------------------------------------------------------------------- IPC

def _unix_socket_paths(n: int) -> list[str]:
    bases = [os.environ.get(k) for k in ("XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP")] + ["/tmp"]
    out = []
    for b in filter(None, bases):
        for sub in ("", "app/com.discordapp.Discord", "snap.discord", ".flatpak/com.discordapp.Discord/xdg-run"):
            out.append(str(Path(b, sub, f"discord-ipc-{n}")))
    return out


class DiscordIPC:
    """One connection to Discord's local RPC server. Commands are matched to replies by nonce."""

    def __init__(self, on_event):
        self.on_event = on_event
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.pending: dict[str, asyncio.Future] = {}
        self.read_task: asyncio.Task | None = None
        self.closed = asyncio.Event()
        self.ready_user: dict = {}

    async def _open(self, n: int):
        loop = asyncio.get_running_loop()
        if sys.platform == "win32":
            reader = asyncio.StreamReader(limit=2**22)
            proto = asyncio.StreamReaderProtocol(reader)
            transport, _ = await loop.create_pipe_connection(lambda: proto, rf"\\?\pipe\discord-ipc-{n}")
            return reader, asyncio.StreamWriter(transport, proto, reader, loop)
        for path in _unix_socket_paths(n):
            if os.path.exists(path):
                return await asyncio.open_unix_connection(path, limit=2**22)
        raise FileNotFoundError(path)

    async def connect(self, client_id: str) -> None:
        last = None
        for n in range(10):
            try:
                self.reader, self.writer = await self._open(n)
            except (FileNotFoundError, PermissionError, OSError) as e:
                last = e
                continue
            self._send(0, {"v": 1, "client_id": client_id})
            op, data = await asyncio.wait_for(self._read_frame(), 15)
            if op == 1 and data.get("evt") == "READY":
                self.ready_user = data.get("data", {}).get("user", {})
                log.info("Connected to Discord IPC %s (%s)", n, self.ready_user.get("username", "?"))
                self.read_task = asyncio.create_task(self._read_loop())
                return
            self.close()
            raise RpcError(data.get("code"), f"handshake refused: {data.get('message')}")
        raise FileNotFoundError(f"Discord is not running (no IPC endpoint: {last})")

    def _send(self, op: int, payload: dict) -> None:
        raw = json.dumps(payload).encode()
        self.writer.write(struct.pack("<ii", op, len(raw)) + raw)

    async def _read_frame(self):
        op, length = struct.unpack("<ii", await self.reader.readexactly(8))
        raw = await self.reader.readexactly(length)
        return op, json.loads(raw) if raw else {}

    async def _read_loop(self):
        try:
            while True:
                op, data = await self._read_frame()
                if op == 1:
                    nonce = data.get("nonce")
                    fut = self.pending.pop(nonce, None) if nonce else None
                    if fut is not None:
                        if not fut.done():
                            if data.get("evt") == "ERROR":
                                d = data.get("data", {})
                                fut.set_exception(RpcError(d.get("code"), d.get("message")))
                            else:
                                fut.set_result(data.get("data"))
                    elif data.get("cmd") == "DISPATCH":
                        try:
                            self.on_event(data.get("evt"), data.get("data") or {})
                        except Exception:
                            log.exception("Event handler failed for %s", data.get("evt"))
                elif op == 3:  # ping
                    self._send(4, data)
                elif op == 2:
                    log.info("Discord closed the RPC connection: %s", data.get("message", data))
                    break
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as e:
            log.info("Discord connection lost: %s", e.__class__.__name__)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("RPC read loop failed")
        finally:
            self.close()

    async def command(self, cmd: str, args: dict | None = None, evt: str | None = None, timeout: float = 15):
        if self.closed.is_set():
            raise Closed()
        nonce = str(uuid.uuid4())
        fut = asyncio.get_running_loop().create_future()
        self.pending[nonce] = fut
        msg = {"cmd": cmd, "args": args or {}, "nonce": nonce}
        if evt:
            msg["evt"] = evt
        self._send(1, msg)
        closed_wait = asyncio.create_task(self.closed.wait())
        try:
            done, _ = await asyncio.wait({fut, closed_wait}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            closed_wait.cancel()
            self.pending.pop(nonce, None)
        if fut in done:
            return fut.result()
        if not fut.done():
            fut.cancel()
        if self.closed.is_set():
            raise Closed()
        raise TimeoutError(f"{cmd} timed out")

    def close(self) -> None:
        if self.writer is not None:
            try:
                self.writer.close()
            except Exception:
                pass
        self.closed.set()
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(Closed())
        self.pending.clear()
