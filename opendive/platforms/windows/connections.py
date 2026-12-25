"""Connected apps (Notion, Todoist, GitHub, ... ) over MCP, the open protocol these services offer for assistants.

The user signs in on the service's own page in the browser. Tokens stay on this PC, encrypted for this Windows user.
OpenDive talks to the service directly; the action model only sees tool names, arguments and results.
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import ipaddress
import json
import logging
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("opendive.windows.connections")

SIGN_IN_S = 300
CALL_S = 60
MAX_RESULT = 12000                                # characters handed to the model


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    url: str
    about: str
    key_help: str = ""                            # set: the service wants an access key instead of a sign-in


CATALOG = [
    Service("zapier", "Zapier", "https://mcp.zapier.com/api/v1/connect",
            "Gmail, Google Calendar, Slack, Outlook and thousands more, through your Zapier account."),
    Service("notion", "Notion", "https://mcp.notion.com/mcp", "Find, read and write your pages."),
    Service("todoist", "Todoist", "https://ai.todoist.net/mcp", "Add, find and finish tasks."),
    Service("linear", "Linear", "https://mcp.linear.app/mcp", "Issues and projects."),
    Service("canva", "Canva", "https://mcp.canva.com/mcp", "Find, create and export designs."),
    Service("airtable", "Airtable", "https://mcp.airtable.com/mcp", "Read and update your bases."),
    Service("granola", "Granola", "https://mcp.granola.ai/mcp", "Search your meeting notes."),
    Service("stripe", "Stripe", "https://mcp.stripe.com/", "Customers, payments and invoices."),
    Service("wix", "Wix", "https://mcp.wix.com/mcp", "Your Wix sites."),
    Service("monday", "monday.com", "https://mcp.monday.com/mcp", "Boards and tasks.",
            "Personal API token (monday.com → your picture → Developers)"),
    Service("github", "GitHub", "https://api.githubcopilot.com/mcp/", "Repositories, issues and pull requests.",
            "Personal access token (github.com → Settings → Developer settings)"),
]


class ConnectError(Exception):
    """Text for the user."""


# --------------------------------------------------------------------------- secrets

def _dpapi(data: bytes, protect: bool) -> bytes:
    class Blob(ctypes.Structure):
        _fields_ = [("n", ctypes.c_uint32), ("p", ctypes.c_void_p)]
    buf = ctypes.create_string_buffer(data, len(data))
    src, dst = Blob(len(data), ctypes.addressof(buf)), Blob()
    dll = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = dll.CryptProtectData if protect else dll.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):      # 1 = never show a window
        raise OSError(ctypes.get_last_error(), "Windows could not protect the sign-in data")
    try:
        return ctypes.string_at(dst.p, dst.n)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(dst.p)


def seal(text: str) -> str:
    if os.name != "nt":
        return "plain:" + text
    return "dpapi:" + base64.b64encode(_dpapi(text.encode(), True)).decode()


def unseal(s: str) -> str:
    kind, _, v = s.partition(":")
    return v if kind == "plain" else _dpapi(base64.b64decode(v), False).decode()


def check_url(url: str) -> str:
    """The address, or ConnectError. Keys only travel encrypted, except to this PC or a device at home."""
    u = urlsplit(url.strip())
    host = u.hostname or ""
    if u.scheme == "https" and host and not u.username:
        return url.strip()
    if u.scheme == "http" and host and not u.username:
        try:
            ip = ipaddress.ip_address(host)
            local = ip.is_private or ip.is_loopback
        except ValueError:
            local = host == "localhost" or host.endswith(".local")
        if local:
            return url.strip()
    raise ConnectError("The address has to start with https://")


def explain(e: BaseException) -> str:
    """One sentence for the window."""
    if isinstance(e, ConnectError):
        return str(e)
    while getattr(e, "exceptions", None):        # an exception group
        e = e.exceptions[0]
    if isinstance(e, ImportError):
        return "A part of OpenDive is missing. Please run its installer again."
    name, text = type(e).__name__, str(e)
    if getattr(e, "reason", "") == "access_denied":
        return "The sign-in was declined."
    if name == "PreRegistrationRequiredError":
        return "This service only accepts apps it knows. Use an access key if it offers one, or connect it through Zapier."
    if isinstance(e, asyncio.TimeoutError) or getattr(e, "reason", "") == "expired":
        return "Nobody answered in time. Please try again."
    if name in ("AuthorizationRequiredError", "AuthorizationFailedError") or "401" in text or "403" in text:
        return "The service did not accept the sign-in. Please connect it again."
    if name in ("ConnectError", "ConnectTimeout", "ConnectionClosedError") or isinstance(e, OSError):
        return "The service cannot be reached. Check the address and your internet connection."
    return f"That did not work: {text[:140] or name}"


# --------------------------------------------------------------------------- connections

class Connections:
    def __init__(self, folder: Path, on_change=None, open_url=None):
        self.folder, self.on_change, self.open_url = folder, on_change, open_url
        self.path = folder / "connections.json"
        self.apps: dict[str, dict] = {}
        self.status: dict[str, str] = {}           # id -> "connecting" | error text; missing = fine
        self._signing: dict[str, asyncio.Task] = {}
        self._oauth: dict[bool, object] = {}
        try:
            self.apps = {a["id"]: a for a in json.loads(self.path.read_text(encoding="utf-8"))["apps"]}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("connected apps cannot be read: %s", e)

    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(fd, "w", encoding="utf-8") as f:
            json.dump({"apps": list(self.apps.values())}, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()

    def public(self) -> list[dict]:
        """For the window: never a key."""
        out = [{"id": a["id"], "name": a["name"], "tools": len(a["tools"]), "ask": a["ask"],
                "status": self.status.get(a["id"], "")} for a in self.apps.values()]
        return out + [{"id": i, "name": "", "tools": 0, "ask": True, "status": s}
                      for i, s in self.status.items() if i not in self.apps]

    # -- the MCP library (imported late: it takes a moment)
    def _oauth_app(self, interactive: bool):
        if interactive not in self._oauth:
            from mcp.client.oauth import FileOAuthStore, OAuthApp, authorize_in_browser

            keyfile = self.folder / "connections.key"
            try:
                key = unseal(keyfile.read_text(encoding="ascii"))
            except (OSError, ValueError):          # first use, or copied from another PC: sign in again
                key = secrets.token_hex(32)
                self.folder.mkdir(parents=True, exist_ok=True)
                fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with open(fd, "w", encoding="ascii") as f:
                    f.write(seal(key))

            async def sign_in(auth, challenge):
                await authorize_in_browser(auth, challenge, open_url=self.open_url, timeout=SIGN_IN_S)
            self._oauth[interactive] = OAuthApp("OpenDive", store=FileOAuthStore(self.folder / "sign-ins", encryption_key=key),
                                                authorization_handler=sign_in if interactive else None)
        return self._oauth[interactive]

    def _client(self, app: dict, interactive: bool = False):
        from mcp import Client
        from mcp.client.oauth import BearerAuth

        if app.get("key"):
            auth = BearerAuth(unseal(app["key"]), allow_insecure_http=True)     # check_url: http only at home
        else:
            auth = self._oauth_app(interactive).auth(app["url"], user_id="me")
        return Client(app["url"], auth=auth, validate_tool_results=False, read_timeout_seconds=CALL_S)

    async def _list(self, app: dict, interactive: bool = False) -> list[dict]:
        tools, cursor = [], None
        async with self._client(app, interactive) as c:
            for _ in range(20):
                r = await c.list_tools(cursor=cursor)
                for t in r.tools:
                    tools.append({"name": t.name, "about": " ".join((t.description or t.title or "").split())[:600],
                                  "schema": t.input_schema or {"type": "object"},
                                  "reads": bool(t.annotations and t.annotations.read_only_hint)})
                cursor = r.next_cursor
                if not cursor:
                    break
        return tools

    async def connect(self, service: str = "", name: str = "", url: str = "", key: str = "") -> str:
        """Sign in and remember the app. Returns "" or what went wrong."""
        s = next((x for x in CATALOG if x.id == service), None)
        name = s.name if s else " ".join(name.split())[:40]
        cid = s.id if s else re.sub(r"\W+", "-", name.lower()).strip("-")
        if not cid:
            return "Please give the app a name."
        old = self._signing.pop(cid, None)
        if old is not None:
            old.cancel()                           # clicked again: a new sign-in page
        self._signing[cid] = asyncio.current_task()
        self.status[cid] = "connecting"
        self._changed()
        try:
            app = {"id": cid, "name": name, "url": check_url(s.url if s else url), "ask": True, "tools": []}
            if key.strip():
                app["key"] = seal(key.strip())
            elif s and s.key_help:
                raise ConnectError("Please paste the access key first.")
            app["tools"] = await asyncio.wait_for(self._list(app, interactive=True), SIGN_IN_S + 30)
            if cid in self.apps:
                app["ask"] = self.apps[cid]["ask"]
            self.apps[cid] = app
            self.status.pop(cid, None)
            self._save()
            return ""
        except asyncio.CancelledError:
            raise
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            log.info("connecting %s failed: %s", cid, type(e).__name__)
            self.status[cid] = explain(e)
            return self.status[cid]
        finally:
            if self._signing.get(cid) is asyncio.current_task():
                del self._signing[cid]
            self._changed()

    async def remove(self, cid: str) -> None:
        task = self._signing.pop(cid, None)
        if task is not None:
            task.cancel()
        self.status.pop(cid, None)
        app = self.apps.pop(cid, None)
        if app is not None:
            self._save()
            if not app.get("key"):
                try:
                    await self._oauth_app(False).auth(app["url"], user_id="me").delete_tokens()
                except Exception as e:
                    log.warning("sign-in of %s not deleted: %s", cid, type(e).__name__)
        self._changed()

    def set_ask(self, cid: str, ask: bool) -> None:
        if cid in self.apps:
            self.apps[cid]["ask"] = bool(ask)
            self._save()
            self._changed()

    # -- for the action model
    def find(self, name: str) -> dict | None:
        n = name.strip().lower()
        return next((a for a in self.apps.values() if n in (a["id"], a["name"].lower())), None)

    @staticmethod
    def tool(app: dict, name: str) -> dict | None:
        return next((t for t in app["tools"] if t["name"] == name), None)

    async def call(self, app: dict, tool: str, args: dict) -> str:
        try:
            async with self._client(app) as c:
                r = await c.call_tool(tool, args, read_timeout_seconds=CALL_S)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            why = explain(e)
            if "connect it again" in why and app["id"] in self.apps:
                self.status[app["id"]] = why
                self._changed()
            return f"error: {why}"
        parts = [getattr(x, "text", None) or f"[{getattr(x, 'type', 'data')}]" for x in r.content]
        if r.structured_content and not any(getattr(x, "text", None) for x in r.content):
            parts.append(json.dumps(r.structured_content, ensure_ascii=False))
        text = "\n".join(parts).strip() or "ok"
        if len(text) > MAX_RESULT:
            text = text[:MAX_RESULT] + f"\n[cut: {len(text) - MAX_RESULT} more characters]"
        return ("error: " if r.is_error else "") + text
