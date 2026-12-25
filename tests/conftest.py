import asyncio
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from opendive import host  # noqa: E402
from opendive.capture import ScreenCapture, StaticBackend  # noqa: E402
from opendive.config import Config  # noqa: E402
from opendive.geometry import Region  # noqa: E402
from opendive.input import DryRunBackend, InputController  # noqa: E402


host.IS_MAC = False          # before the test modules decide what to skip; see linux_host below


class FakeStream:
    def __init__(self, events):
        self.events = events

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for e in self.events:
            await asyncio.sleep(0)
            yield e


class FakeResponses:
    """Scripted stand-in for AsyncOpenAI().responses."""

    def __init__(self, streams=None, plain=None):
        self.streams = list(streams or [])
        self.plain = list(plain or [])
        self.calls = []

    async def create(self, stream=False, **kw):
        self.calls.append({"stream": stream, **kw})
        if stream:
            return FakeStream(self.streams.pop(0))
        item = self.plain.pop(0)
        return item(kw) if callable(item) else item


class FakeClient:
    def __init__(self, streams=None, plain=None):
        self.responses = FakeResponses(streams, plain)


def stream_events(resp_id, items, usage=None):
    evs = [{"type": "response.created", "response": {"id": resp_id}}]
    for it in items:
        evs.append({"type": "response.output_item.done", "item": it})
    evs.append({"type": "response.completed", "response": {"id": resp_id, "usage": usage or {"input_tokens": 1000, "output_tokens": 50}}})
    return evs


def gradient_frame(w=1920, h=1080, seed=0):
    rng = np.random.default_rng(seed)
    img = np.zeros((h, w, 3), np.uint8)
    img[:, :, 0] = np.linspace(0, 255, w, dtype=np.uint8)[None, :]
    img[:, :, 1] = np.linspace(0, 255, h, dtype=np.uint8)[:, None]
    img[:, :, 2] = rng.integers(0, 255, (h, w), dtype=np.uint8) // 8
    return img


@pytest.fixture(autouse=True)
def linux_host(request, monkeypatch):
    """The shared tests describe Linux behaviour (ctrl shortcuts, xdg-open) wherever they run."""
    monkeypatch.setattr(host, "IS_MAC", "mac_host" in request.fixturenames)
    if not request.module.__name__.startswith("test_windows"):
        from opendive import fastpath, intents

        monkeypatch.setattr(host, "IS_WINDOWS", False)
        monkeypatch.setattr(intents, "parse_fast", fastpath.parse_fast)       # not the one of the platform the tests run on


@pytest.fixture
def mac_host():
    """Ask for this fixture to test the macOS behaviour (also works on Linux for the pure parts)."""


@pytest.fixture
def capture():
    cap = ScreenCapture(backend=StaticBackend(gradient_frame()), fps=20)
    cap.grab_now()
    return cap


@pytest.fixture
def dry_input():
    b = DryRunBackend(start=(10, 10))
    return InputController(b, glide_ms=0, type_delay_ms=0)


@pytest.fixture
def cfg():
    c = Config(api_key="test", speed="fastest")
    c.use_atspi = False
    return c
