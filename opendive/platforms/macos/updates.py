"""Finds, checks and installs new versions of the downloaded app (packaging/macos/build_dmg.sh).

The newest GitHub release that has an OpenDive-mac.dmg is offered. Nothing is downloaded before the user says so. Before
it may replace the running app a download has to match the SHA-256 GitHub lists for it, be an intact OpenDive.app of
exactly the promised version, and start. If the running app is signed with a certificate, the new one must be signed with
the same one: that is what stops a hijacked release, and it is also why macOS keeps the permissions.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ... import __version__
from ...config import config_dir

log = logging.getLogger("opendive.macos.updates")

FEED = "https://api.github.com/repos/bhavishb-24/OpenDive/releases?per_page=20"
FILES = "https://github.com/bhavishb-24/OpenDive/releases/download/"
PAGE = "https://github.com/bhavishb-24/OpenDive/releases/latest"
ASSET = "OpenDive-mac.dmg"
BUNDLE_ID = "org.opendive.OpenDive"
MAX_SIZE = 1_000_000_000
EVERY_S = 24 * 3600
STAGE = ".OpenDive-update-"                    # next to the app, so the swap is a rename on one disk


class UpdateError(Exception):
    """Its text is shown to the user."""


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str
    notes: tuple = ()


def numbers(version: str) -> tuple | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?", version.strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


def bullets(text: str, limit: int = 4) -> tuple:
    """The first list items of the release notes, without markdown."""
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"\s*[-*]\s+(.+)", line)
        if m:
            s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(1))
            s = re.sub(r"[*`_]{1,2}(\S(?:.*?\S)?)[*`_]{1,2}", r"\1", s).strip()
            out.append(s[:1].upper() + s[1:])
    return tuple(out[:limit])


def newest(feed: list, current: str = __version__) -> Release | None:
    """The highest final version above `current` that can be installed. Releases without a Mac file are skipped."""
    best, best_v = None, numbers(current) or (0, 0, 0)
    for r in feed:
        v = numbers(str(r.get("tag_name", "")))
        if v is None or v <= best_v or r.get("draft") or r.get("prerelease"):
            continue
        for a in r.get("assets", []):
            url, digest = str(a.get("browser_download_url", "")), str(a.get("digest") or "")
            if (a.get("name") == ASSET and url.startswith(FILES) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                    and 0 < int(a.get("size", 0)) <= MAX_SIZE):
                best, best_v = Release(".".join(map(str, v)), url, int(a["size"]), digest[7:], bullets(r.get("body"))), v
    return best


def fetch_feed() -> list:
    import httpx

    r = httpx.get(FEED, headers={"Accept": "application/vnd.github+json", "User-Agent": "OpenDive"}, timeout=15,
                  follow_redirects=True)
    r.raise_for_status()
    return r.json()


def download(rel: Release, to: Path, progress: Callable[[float], None], stopped: Callable[[], bool]) -> bool:
    """False when it was cancelled."""
    import httpx

    h, got = hashlib.sha256(), 0
    try:
        with httpx.stream("GET", rel.url, headers={"User-Agent": "OpenDive"}, timeout=30, follow_redirects=True) as r:
            r.raise_for_status()
            with open(to, "wb") as f:
                for chunk in r.iter_bytes(1 << 18):
                    if stopped():
                        return False
                    got += len(chunk)
                    if got > rel.size:
                        break
                    h.update(chunk)
                    f.write(chunk)
                    progress(got / rel.size)
    except httpx.HTTPError as e:
        raise UpdateError("The download stopped. Check your internet and try again.") from e
    if got != rel.size or h.hexdigest() != rel.sha256:
        raise UpdateError("The download arrived damaged, so I didn't install it. Try again.")
    return True


def _run(*cmd, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, cwd="/")


def requirement(app: Path) -> str:
    """The rule macOS recognises this app by. Without a certificate it names one exact build, so no update can meet it."""
    m = re.search(r"designated => (.+)", _run("/usr/bin/codesign", "-d", "-r-", app).stdout)
    return m.group(1).strip() if m else ""


def keeps_permissions(rule: str) -> bool:
    return bool(rule) and not rule.startswith("cdhash")


def inspect(new: Path, rel: Release, running: Path) -> None:
    """Raise unless `new` may take the place of `running`."""
    if _run("/usr/bin/codesign", "--verify", "--deep", "--strict", new).returncode != 0:
        raise UpdateError("The new version is damaged, so I didn't install it.")
    with open(new / "Contents/Info.plist", "rb") as f:
        info = plistlib.load(f)
    if info.get("CFBundleIdentifier") != BUNDLE_ID or numbers(str(info.get("CFBundleShortVersionString"))) != numbers(rel.version):
        raise UpdateError("The download isn't the version it says it is, so I didn't install it.")
    rule = requirement(running)
    if keeps_permissions(rule) and _run("/usr/bin/codesign", "--verify", f"-R={rule}", new).returncode != 0:
        raise UpdateError("The new version isn't signed by the makers of this one, so I didn't install it.")
    # as if started from Finder: nothing of the Python that runs this may leak into it
    env = [f"{k}={v}" for k, v in os.environ.items() if k in ("HOME", "USER", "TMPDIR", "LANG")]
    r = _run("/usr/bin/env", "-i", *env, "PATH=/usr/bin:/bin", new / "Contents/MacOS/OpenDive", "version")
    if r.returncode != 0 or numbers((r.stdout.strip().splitlines() or [""])[-1]) != numbers(rel.version):
        raise UpdateError("The new version doesn't start on this Mac, so I kept the old one.")


def unpack(dmg: Path, into: Path) -> Path:
    mnt = into / "disk"
    mnt.mkdir()
    if _run("/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mnt, dmg).returncode != 0:
        raise UpdateError("I couldn't open the download. Try again.")
    try:
        new = into / "OpenDive.app"
        if _run("/usr/bin/ditto", mnt / "OpenDive.app", new).returncode != 0:
            raise UpdateError("There isn't enough free space for the update.")
        return new
    finally:
        if _run("/usr/bin/hdiutil", "detach", mnt).returncode != 0:
            _run("/usr/bin/hdiutil", "detach", "-force", mnt)


def cannot_install(app: str | None) -> str:
    """Why this copy cannot replace itself, or ''."""
    if app is None or not (Path(app) / "Contents/Resources/python").is_dir():
        return "You built this copy yourself. Run git pull, then ./install-mac.sh."
    if "/AppTranslocation/" in app or app.startswith("/Volumes/"):
        return "Move OpenDive to your Applications folder first, then open it from there."
    if not os.access(Path(app).parent, os.W_OK) or not os.access(app, os.W_OK):
        return "This Mac account can't change apps. Ask its owner to update OpenDive."
    return ""


# Waits for the app to quit, swaps the two, and opens whichever one is in place. The old one goes back if a step fails.
SWAP = """while kill -0 "$1" 2>/dev/null; do sleep 0.1; done
if mv "$2" "$4"; then mv "$3" "$2" || mv "$4" "$2"; fi
exec /usr/bin/open "$2"
"""


def swap_after_quit(app: Path, new: Path, pid: int) -> None:
    subprocess.Popen(["/bin/sh", "-c", SWAP, "sh", str(pid), str(app), str(new), str(new.parent / "old.app")],
                     start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Memory:
    """What has to survive a restart: when we last looked, what the user was told about, what is being installed."""

    def __init__(self, path: Path | None = None):
        self.path = path or config_dir() / "updates.json"

    def read(self) -> dict:
        try:
            d = json.loads(self.path.read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def write(self, **kw) -> None:
        d = {k: v for k, v in {**self.read(), **kw}.items() if v is not None}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d))
            tmp.replace(self.path)
        except OSError as e:
            log.warning("could not save the update state: %s", e)


class Updater:
    """state: idle, checking, current, available, downloading, installing, ready (quit now), error.
    `changed` runs through `post`, which brings it to the main thread."""

    def __init__(self, app: str | None, changed: Callable[[], None], post: Callable, memory: Memory | None = None,
                 fetch=fetch_feed, version: str = __version__):
        self.app, self.changed, self.post = app, changed, post
        self.memory, self.fetch, self.version = memory or Memory(), fetch, version
        self.state, self.release, self.progress, self.error = "idle", None, 0.0, ""
        self._stop = threading.Event()
        self._work: threading.Thread | None = None

    def _set(self, state: str, **kw) -> None:
        self.state = state
        for k, v in kw.items():
            setattr(self, k, v)
        self.post(self.changed)

    @property
    def busy(self) -> bool:
        return self.state in ("checking", "downloading", "installing", "ready")

    @property
    def blocked(self) -> str:
        return cannot_install(self.app)

    def after_start(self) -> str:
        """Clean up after an update. "updated", "failed" or "" when there was none."""
        want = self.memory.read().get("installing")
        if self.app:
            for d in Path(self.app).parent.glob(STAGE + "*"):
                shutil.rmtree(d, ignore_errors=True)
        if not want:
            return ""
        self.memory.write(installing=None)
        return "updated" if want == self.version else "failed"

    def due(self) -> bool:
        return abs(time.time() - float(self.memory.read().get("checked", 0))) >= EVERY_S

    def news(self) -> bool:
        """True once per version: time to send a notification."""
        if self.release is None or self.memory.read().get("told") == self.release.version:
            return False
        self.memory.write(told=self.release.version)
        return True

    def _start(self, fn) -> None:
        self._work = threading.Thread(target=fn, name="opendive-update", daemon=True)
        self._work.start()

    def check(self) -> None:
        if self.busy:
            return
        self._set("checking", error="")
        self._start(self._check)

    def _check(self) -> None:
        try:
            rel = newest(self.fetch(), self.version)
        except Exception as e:                                  # offline, rate limit, an unexpected answer
            log.info("update check failed: %s", type(e).__name__)
            self._set("error", error="I couldn't check for updates. Are you online?")
            return
        self.memory.write(checked=time.time())
        self._set("available" if rel else "current", release=rel)

    def cancel(self) -> None:
        self._stop.set()

    def install(self) -> None:
        if self.busy or self.release is None or self.blocked:
            return
        self._stop.clear()
        self._set("downloading", progress=0.0, error="")
        self._start(self._install)

    def _install(self) -> None:
        rel, app, work = self.release, Path(self.app), None
        try:
            work = Path(tempfile.mkdtemp(prefix=STAGE, dir=app.parent))
            if not download(rel, work / ASSET, self._progress, self._stop.is_set):
                self._set("available")
                return
            self._set("installing", progress=1.0)
            new = unpack(work / ASSET, work)
            (work / ASSET).unlink()
            inspect(new, rel, app)
            self.memory.write(installing=rel.version)
            swap_after_quit(app, new, os.getpid())
            work = None                                         # the next start removes it
            self._set("ready")
        except UpdateError as e:
            self._set("error", error=str(e))
        except Exception:
            log.exception("update failed")
            self._set("error", error="Something went wrong and nothing was changed. Try again.")
        finally:
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)

    def _progress(self, part: float) -> None:
        if part - self.progress >= 0.005 or part >= 1:
            self._set("downloading", progress=part)
