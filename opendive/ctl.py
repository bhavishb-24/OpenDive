"""`opendive ctl <command>`: poke the running OpenDive from a desktop shortcut (v0.4).

Mainly for Wayland desktops without the GlobalShortcuts portal: bind e.g. Super+Space to `opendive ctl palette`
in your desktop's keyboard settings. Works on X11 too. Commands: toggle, palette, text, stop.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
from pathlib import Path
from typing import Callable

log = logging.getLogger("opendive.ctl")
COMMANDS = ("toggle", "palette", "text", "stop")


def socket_path() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/opendive-{os.getuid()}"
    return Path(base) / "opendive.sock"


def send(cmd: str, path: Path | None = None) -> bool:
    if cmd not in COMMANDS:
        raise ValueError(f"unknown command {cmd!r}; use one of {', '.join(COMMANDS)}")
    p = path or socket_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            s.connect(str(p))
            s.sendall(cmd.encode() + b"\n")
        return True
    except OSError:
        return False


class CtlServer:
    """Listens on the socket; handlers run via `dispatch` (GLib.idle_add in the GUI)."""

    def __init__(self, handlers: dict[str, Callable[[], None]], dispatch: Callable[[Callable], None] | None = None,
                 path: Path | None = None):
        self.handlers, self.path = handlers, path or socket_path()
        self.dispatch = dispatch or (lambda fn: fn())
        self._sock: socket.socket | None = None

    def start(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.path.exists():
                if _alive(self.path):
                    log.warning("another OpenDive is already listening on %s", self.path)
                    return False
                self.path.unlink()
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(str(self.path))
            os.chmod(self.path, 0o600)
            s.listen(4)
            self._sock = s
        except OSError as e:
            log.info("ctl socket unavailable: %s", e)
            return False
        threading.Thread(target=self._run, name="opendive-ctl", daemon=True).start()
        return True

    def _run(self) -> None:
        while self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(1)
                try:
                    cmd = conn.recv(64).decode(errors="ignore").strip()
                except OSError:
                    continue
            fn = self.handlers.get(cmd)
            if fn is not None:
                self.dispatch(fn)

    def stop(self) -> None:
        s, self._sock = self._sock, None
        if s is not None:
            try:
                s.close()
            finally:
                try:
                    self.path.unlink()
                except OSError:
                    pass


def _alive(path: Path) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            s.connect(str(path))
        return True
    except OSError:
        return False
