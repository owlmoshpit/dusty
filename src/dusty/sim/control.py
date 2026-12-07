"""The local control channel between ``dusty sim up`` and ``dusty sim say|down``.

One unix socket per running simulated mesh: ``<state dir>/sim/<network>.sock``,
mode 0600 in a 0700 directory, so only this user can talk to it. A client
connects, sends one JSON object on one line, reads one JSON object on one line,
and the connection closes.

Requests (``v`` is 1)::

    {"v": 1, "cmd": "ping"}
    {"v": 1, "cmd": "say", "text": "hello", "sender": "Bob", "channel": "dusty"}
    {"v": 1, "cmd": "status"}
    {"v": 1, "cmd": "stop"}

Answers are ``{"ok": true, ...}`` or ``{"ok": false, "error": "..."}``. The
fields of each answer are in docs/design/sim.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
from pathlib import Path
from typing import Awaitable, Callable

from .. import config as _config

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 64 * 1024
MAX_SOCKET_PATH = 100        # AF_UNIX allows about 107 bytes; keep a margin
SOCKET_SUFFIX = ".sock"


class ControlError(RuntimeError):
    """The control socket is missing, unusable, or answered with an error."""


def sim_dir() -> Path:
    """Where ``sim up`` keeps its sockets and state: ``<state dir>/sim``."""
    return _config.state_dir() / "sim"


def socket_path(network: str) -> Path:
    return sim_dir() / f"{network}{SOCKET_SUFFIX}"


def check_socket_path(path: Path) -> Path:
    if len(os.fsencode(str(path))) > MAX_SOCKET_PATH:
        raise ControlError(f"control socket path is too long for a unix socket ({path}); "
                           "point DUSTY_STATE_DIR at a shorter directory")
    return path


def running_sockets() -> list[Path]:
    """Control sockets present in :func:`sim_dir` (some may be stale)."""
    d = sim_dir()
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob(f"*{SOCKET_SUFFIX}") if p.is_socket())


def request(path: Path, obj: dict, timeout: float = 5.0) -> dict:
    """Send one request, return the answer. Raises :class:`ControlError` if nothing
    is listening (no ``sim up`` for that network) or the answer is not JSON."""
    check_socket_path(path)
    data = (json.dumps({"v": PROTOCOL_VERSION, **obj}) + "\n").encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(path))
            s.sendall(data)
            buf = b""
            while not buf.endswith(b"\n") and len(buf) <= MAX_MESSAGE_BYTES:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except (FileNotFoundError, ConnectionRefusedError) as e:
        raise ControlError(f"nothing is listening on {path} ({e.strerror or e})") from None
    except OSError as e:
        raise ControlError(f"control socket {path}: {e}") from None
    try:
        answer = json.loads(buf.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ControlError(f"bad answer from {path}") from None
    if not isinstance(answer, dict):
        raise ControlError(f"bad answer from {path}")
    return answer


def ping(path: Path, timeout: float = 2.0) -> dict | None:
    """The ping answer of a live ``sim up`` at ``path``, or None."""
    try:
        answer = request(path, {"cmd": "ping"}, timeout)
    except ControlError:
        return None
    return answer if answer.get("ok") else None


Handler = Callable[[dict], Awaitable[dict]]


async def serve(path: Path, handler: Handler) -> asyncio.AbstractServer:
    """Listen on ``path`` (mode 0600, directory 0700) and answer each request with
    ``await handler(request)``. Refuses if a live ``sim up`` already owns the path;
    a stale socket file is replaced."""
    check_socket_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if path.exists() or path.is_socket():
        alive = await asyncio.to_thread(ping, path, 1.0)
        if alive is not None:
            raise ControlError(f"`dusty sim up` for {alive.get('network', '?')} is already running "
                               f"(pid {alive.get('pid', '?')}); stop it with `dusty sim down`")
        path.unlink()

    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), 10.0)
                req = json.loads(line.decode("utf-8")) if line else None
                if not isinstance(req, dict):
                    raise ValueError("expected one JSON object")
                if req.get("v", PROTOCOL_VERSION) != PROTOCOL_VERSION:
                    raise ValueError(f"unsupported protocol version {req.get('v')!r}")
            except (ValueError, UnicodeDecodeError, asyncio.LimitOverrunError) as e:
                answer = {"ok": False, "error": f"bad request: {e}"}
            except asyncio.TimeoutError:
                return
            else:
                try:
                    answer = await handler(req)
                except Exception as e:  # noqa: BLE001 - answer the client, keep serving
                    answer = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            writer.write((json.dumps(answer) + "\n").encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    old = os.umask(0o177)          # the socket is created 0600: no window for others
    try:
        server = await asyncio.start_unix_server(on_client, path=str(path), limit=MAX_MESSAGE_BYTES)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    return server


__all__ = ["ControlError", "MAX_SOCKET_PATH", "PROTOCOL_VERSION", "check_socket_path", "ping",
           "request", "running_sockets", "serve", "sim_dir", "socket_path"]
