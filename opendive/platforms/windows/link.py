"""Connection between OpenDive (tray, overlay, backend) and its window, which is a separate process.

JSON messages over a named pipe that only knows the random key handed to the window in its environment.
  app -> window: {"state": {...}}, {"log": {id, who, text}}, {"show": page}, {"restarting": true}, {"bye": true}
  window -> app: {"do": name, "value": ...}
"""
from __future__ import annotations

import collections
import json
import logging
import os
import queue
import secrets
import sys
import tempfile
import threading
import time
from multiprocessing.connection import Client, Listener
from typing import Callable

log = logging.getLogger("opendive.windows.link")

ENV = "OPENDIVE_LINK"
GAP_S = 1.6                     # a pause this long starts a new line in the activity list


def _new_address() -> str:
    name = f"opendive-{secrets.token_hex(8)}"
    return rf"\\.\pipe\{name}" if sys.platform == "win32" else os.path.join(tempfile.gettempdir(), name)


class AppLink:
    def __init__(self, on_command: Callable[[str, object], None]):
        self.on_command = on_command
        old = os.environ.pop(ENV, "")            # restarted: the open window comes back to the same address
        self.address, key = old.rsplit("|", 1) if old else (_new_address(), secrets.token_hex(24))
        self.env = {ENV: f"{self.address}|{key}"}
        self.state: dict = {}
        self.log: collections.deque = collections.deque(maxlen=60)
        self._conns: dict[object, queue.Queue] = {}
        self._lock = threading.Lock()
        self._id = 0
        self._last_at = 0.0
        self._listener = self._listen(bytes.fromhex(key), wait_s=8.0 if old else 0.0)
        self._closed = False
        threading.Thread(target=self._accept, name="opendive-link", daemon=True).start()

    def _listen(self, key: bytes, wait_s: float) -> Listener:
        end = time.monotonic() + wait_s
        while True:
            try:
                return Listener(self.address, authkey=key)
            except OSError:                      # the OpenDive we replace has not let go of the name yet
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)

    @property
    def connected(self) -> bool:
        return bool(self._conns)

    def send(self, msg: dict) -> None:
        with self._lock:
            for q in self._conns.values():
                q.put(msg)

    def update(self, **state) -> None:
        with self._lock:
            new = {k: v for k, v in state.items() if self.state.get(k) != v}
            self.state.update(new)
        if new:
            self.send({"state": new})

    def say(self, who: str, text: str, more: bool = False, append: bool = False) -> None:
        """One line of the activity list. more: the text is still growing; append: text is the next piece."""
        now = time.monotonic()
        with self._lock:
            last = self.log[-1] if self.log else None
            if last and last["who"] == who and last.get("more") and (append is False or now - self._last_at < GAP_S):
                last["text"] = last["text"] + text if append else text
                last["more"] = more
            else:
                if not text.strip():
                    return
                if last and {who, last["who"]} == {"note", "opendive"} and last["text"] == text and now - self._last_at < 3:
                    last["who"] = "opendive"     # an answer that is also shown as a bubble: one line
                else:
                    self._id += 1
                    last = {"id": self._id, "who": who, "text": text, "more": more}
                    self.log.append(last)
            self._last_at = now
            msg = {"log": dict(last)}
        self.send(msg)

    def _accept(self) -> None:
        while not self._closed:
            try:
                c = self._listener.accept()
            except Exception as e:               # wrong key, or closed
                if self._closed:
                    return
                log.warning("window connection refused: %s", e)
                time.sleep(0.2)
                continue
            if self._closed:
                c.close()
                return
            q: queue.Queue = queue.Queue()
            with self._lock:
                q.put({"state": dict(self.state)})
                for entry in self.log:
                    q.put({"log": dict(entry)})
                self._conns[c] = q
            threading.Thread(target=self._write, args=(c, q), daemon=True).start()
            threading.Thread(target=self._read, args=(c,), daemon=True).start()

    def _write(self, c, q) -> None:
        while (msg := q.get()) is not None:
            try:
                c.send_bytes(json.dumps(msg).encode())
            except (OSError, ValueError):
                return

    def _read(self, c) -> None:
        try:
            while True:
                m = json.loads(c.recv_bytes(1 << 20))
                self.on_command(str(m.get("do", "")), m.get("value"))
        except (EOFError, OSError, ValueError):
            pass
        with self._lock:
            q = self._conns.pop(c, None)
        if q is not None:
            q.put(None)

    def close(self, restarting: bool = False) -> None:
        self._closed = True
        self.send({"restarting": True} if restarting else {"bye": True})
        end = time.monotonic() + 0.5             # let the writers finish
        while time.monotonic() < end and any(not q.empty() for q in list(self._conns.values())):
            time.sleep(0.02)
        time.sleep(0.05)
        for c in [self._listener, *self._conns]:
            try:
                c.close()
            except OSError:
                pass


class WindowLink(threading.Thread):
    """The window's side. on_message(dict) is called on this thread; {"lost": true} when OpenDive is gone."""

    def __init__(self, spec: str, on_message: Callable[[dict], None], retry_s: float = 40.0):
        super().__init__(name="opendive-window-link", daemon=True)
        self.address, key = spec.rsplit("|", 1)
        self.key = bytes.fromhex(key)
        self.on_message, self.retry_s = on_message, retry_s
        self._c = None

    def do(self, name: str, value=None) -> bool:
        try:
            self._c.send_bytes(json.dumps({"do": name, "value": value}).encode())
            return True
        except (AttributeError, OSError, ValueError):
            return False

    def run(self) -> None:
        end = time.monotonic() + self.retry_s
        while time.monotonic() < end:
            try:
                self._c = Client(self.address, authkey=self.key)
            except Exception:
                time.sleep(0.25)
                continue
            heard = restarting = False
            try:
                while not restarting:
                    m = json.loads(self._c.recv_bytes(1 << 20))
                    heard = True
                    self.on_message(m)
                    restarting = bool(m.get("restarting"))
                    if m.get("bye"):
                        break
            except (EOFError, OSError, ValueError):
                pass
            self._c.close()
            self._c = None
            if restarting:
                end = time.monotonic() + self.retry_s
                time.sleep(1.0)
            elif heard:
                break
            else:                                # the old OpenDive on its way out
                time.sleep(0.25)
        self.on_message({"lost": True})
