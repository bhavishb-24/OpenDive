"""Connected apps against a real MCP server on this machine: sign-in in the "browser", access key, renewal, removal."""
import asyncio
import json
import secrets
import socket
import threading
import time
import urllib.request

import pytest

pytest.importorskip("mcp.client.oauth")
uvicorn = pytest.importorskip("uvicorn")

from opendive.platforms.windows import connections as C  # noqa: E402


class Provider:
    """The smallest sign-in service that follows the rules: says yes unless `deny`."""

    def __init__(self):
        self.clients, self.codes, self.access, self.refresh = {}, {}, {}, {}
        self.deny, self.refreshed, self.lifetime = False, 0, 3600

    async def get_client(self, cid):
        return self.clients.get(cid)

    async def register_client(self, info):
        self.clients[info.client_id] = info

    async def authorize(self, client, params):
        from mcp.server.auth.provider import AuthorizationCode, construct_redirect_uri

        if self.deny:
            return construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state)
        code = secrets.token_hex(16)
        self.codes[code] = AuthorizationCode(code=code, scopes=params.scopes or [], expires_at=time.time() + 60,
                                             client_id=client.client_id, code_challenge=params.code_challenge,
                                             redirect_uri=params.redirect_uri,
                                             redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                                             resource=params.resource)
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    def _tokens(self, client, scopes, resource):
        from mcp.server.auth.provider import AccessToken, RefreshToken
        from mcp.shared.auth import OAuthToken

        a, r = "a" + secrets.token_hex(8), "r" + secrets.token_hex(8)
        self.access[a] = AccessToken(token=a, client_id=client.client_id, scopes=scopes, resource=resource,
                                     expires_at=int(time.time()) + self.lifetime)
        self.refresh[r] = RefreshToken(token=r, client_id=client.client_id, scopes=scopes)
        return OAuthToken(access_token=a, token_type="Bearer", expires_in=self.lifetime, refresh_token=r, scope=" ".join(scopes))

    async def load_authorization_code(self, client, code):
        return self.codes.get(code)

    async def exchange_authorization_code(self, client, code):
        del self.codes[code.code]
        self.resource = code.resource
        return self._tokens(client, code.scopes, code.resource)

    async def load_refresh_token(self, client, token):
        return self.refresh.get(token)

    async def exchange_refresh_token(self, client, token, scopes, *a, **k):
        del self.refresh[token.token]
        self.refreshed += 1
        return self._tokens(client, scopes, self.resource)

    async def load_access_token(self, token):
        return self.access.get(token)

    async def revoke_token(self, token):
        self.access.clear()
        self.refresh.clear()




@pytest.fixture
def server():
    from mcp.server import MCPServer
    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
    from mcp.types import ToolAnnotations

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{s.getsockname()[1]}"
    p = Provider()
    m = MCPServer("Todo", auth_server_provider=p, log_level="ERROR", auth=AuthSettings(
        issuer_url=base, resource_server_url=f"{base}/mcp", client_registration_options=ClientRegistrationOptions(enabled=True)))
    tasks = []

    @m.tool(annotations=ToolAnnotations(read_only_hint=True))
    def list_tasks() -> str:
        """All tasks"""
        return ", ".join(tasks) or "none"

    @m.tool()
    def add_task(text: str) -> str:
        """Add a task"""
        tasks.append(text)
        return "x" * 20000 if text == "long" else f"added {text}"

    srv = uvicorn.Server(uvicorn.Config(m.streamable_http_app(), log_level="error"))
    t = threading.Thread(target=srv.run, kwargs={"sockets": [s]}, daemon=True)
    t.start()
    end = time.monotonic() + 10
    while not srv.started and time.monotonic() < end:
        time.sleep(0.02)
    p.url = f"{base}/mcp"
    yield p
    srv.should_exit = True
    t.join(5)


async def browser(url):
    """What the user's browser does: follow the redirects."""
    threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=10).read(), daemon=True).start()


def test_sign_in_use_renew_remove(server, tmp_path):
    seen = []

    async def go():
        c = C.Connections(tmp_path, on_change=lambda: seen.append(c.public()), open_url=browser)
        assert await c.connect(name="My Todo", url=server.url) == ""
        assert seen[0][0]["status"] == "connecting" and c.public() == [
            {"id": "my-todo", "name": "My Todo", "tools": 2, "ask": True, "status": ""}]
        # after a restart: still signed in, no browser
        opened = []

        async def no_browser(url):
            opened.append(url)
        c = C.Connections(tmp_path, open_url=no_browser)
        app = c.find("my todo")
        assert c.tool(app, "list_tasks")["reads"] and not c.tool(app, "add_task")["reads"]
        assert await c.call(app, "add_task", {"text": "milk"}) == "added milk"
        assert await c.call(app, "list_tasks", {}) == "milk"
        assert (await c.call(app, "add_task", {})).startswith("error")
        assert "[cut: 8000 more" in await c.call(app, "add_task", {"text": "long"})
        # the access token stops working: renewed silently
        server.access.clear()
        assert await c.call(app, "list_tasks", {}) == "milk, long" and server.refreshed == 1
        # the user took the permission away on the service's page: says so, and does not open a browser in mid-task
        server.access.clear()
        server.refresh.clear()
        assert "connect it again" in await c.call(app, "list_tasks", {})
        assert "connect it again" in c.public()[0]["status"] and not opened
        # nothing readable on disk
        disk = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p.name != "connections.key")
        assert not any(t.encode() in disk for t in [*server.access, *server.refresh])
        await c.remove("my-todo")
        assert c.public() == [] and json.loads((tmp_path / "connections.json").read_text())["apps"] == []
    asyncio.run(go())


def test_declined_and_unreachable(server, tmp_path):
    async def go():
        server.deny = True
        c = C.Connections(tmp_path, open_url=browser)
        assert await c.connect(name="Todo", url=server.url) == "The sign-in was declined."
        assert c.apps == {} and c.public()[0]["status"] == "The sign-in was declined."
        assert "cannot be reached" in await c.connect(name="Gone", url="http://127.0.0.1:9/mcp")
        assert "https://" in await c.connect(name="Bad", url="http://example.com/mcp")
        assert "paste the access key" in await c.connect(service="github")
        await c.remove("todo")
        assert "todo" not in c.status
    asyncio.run(go())


def test_access_key(server, tmp_path):
    from mcp.server.auth.provider import AccessToken

    server.access["my-key"] = AccessToken(token="my-key", client_id="me", scopes=[], resource=server.url)

    async def go():
        c = C.Connections(tmp_path)
        assert "did not accept" in await c.connect(name="Todo", url=server.url, key="wrong")
        assert await c.connect(name="Todo", url=server.url, key="my-key") == ""
        assert await C.Connections(tmp_path).call(c.find("todo"), "list_tasks", {}) == "none"
        assert "my-key" not in json.dumps(c.public())
    asyncio.run(go())


def test_addresses():
    for ok in ("https://mcp.notion.com/mcp", "http://192.168.1.5:8123/api/mcp", "http://homeassistant.local:8123/api/mcp",
               "http://localhost:3000/mcp", *[s.url for s in C.CATALOG]):
        assert C.check_url(ok) == ok
    for bad in ("http://mcp.notion.com/mcp", "ftp://x.com", "notion.com", "https://me:pw@x.com/", "http://8.8.8.8/mcp", ""):
        with pytest.raises(C.ConnectError):
            C.check_url(bad)
