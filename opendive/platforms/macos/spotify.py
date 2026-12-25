"""Start music in the Spotify app without the model: press the play button that belongs to what was asked for.

Spotify names its buttons "Play Drake" (an artist, album or playlist) and "Play Espresso by Sabrina Carpenter" (a song)."""
from __future__ import annotations

import logging
import re
import time
import unicodedata

from ...fastpath import NeedsModel

log = logging.getLogger("opendive.macos.spotify")

BUNDLE = "com.spotify.client"
_SMALL = {"by", "the", "a", "an", "and", "of", "song", "songs", "music", "track", "tracks", "tunes", "playlist", "album"}


def _words(s: str) -> list[str]:
    s = "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))
    return re.findall(r"\w+", re.sub(r"['\u2019]", "", s))


def rank(name: str, q: str) -> int | None:
    """How well "Drake" or "Espresso by Sabrina Carpenter" fits the request: 0 exactly, 1 all its words are there, None not."""
    have, want = _words(name), _words(q)
    key = [w for w in want if w not in _SMALL] or want
    title = _words(name.rsplit(" by ", 1)[0])
    if want and want in (have, title) or key in ([w for w in have if w not in _SMALL], title):
        return 0
    return 1 if key and set(key) <= set(have) else None


def best(names: list[str], q: str) -> tuple[int, int] | None:
    """(index, rank) of the button to press. Buttons are in reading order, so the first good one wins."""
    found = [(r, i) for i, n in enumerate(names) if n.startswith("Play ") and (r := rank(n[5:], q)) is not None]
    return (min(found)[1], min(found)[0]) if found else None


def play(q: str, snapper, pid_of=None, stopped=lambda: False, again=lambda: None, timeout: float = 7.0,
         sleep=time.sleep, clock=time.monotonic) -> str:
    """Wait for the search results, press play, and make sure it plays. q == "": carry on with what was playing.

    Returns what to tell the user. Raises NeedsModel when the buttons cannot be found: then the model looks for them."""
    pid_of = pid_of or _pid
    if snapper is None or not snapper.available:
        raise NeedsModel("no access to Spotify's buttons")
    t0, asked_again, close, seen = clock(), False, None, 0
    while clock() - t0 < timeout:
        if stopped():
            return "stopped"
        pid = pid_of()
        found = snapper.buttons(pid) if pid else []
        names = [n for n, _ in found]
        seen = max(seen, len(names))
        if q:
            if any(n.startswith("Pause ") and rank(n[6:], q) == 0 for n in names):
                return f"{q} is already playing"
            hit = best(names, q)
        else:
            if "Pause" in names and "Play" not in names:
                return "it's already playing"
            hit = (names.index("Play"), 0) if "Play" in names else None
        # an exact hit at once; for a looser one, give the rest of the results a moment to appear
        if hit and (hit[1] == 0 or close == names[hit[0]]):
            name, el = found[hit[0]]
            before = sum(n.startswith("Pause") for n in names)
            if snapper.press(el) and _started(snapper, pid, name, before, sleep, clock):
                log.info("spotify: playing after %.1f s", clock() - t0)
                return f"playing {name[5:]}" if q else "playing"
            raise NeedsModel("pressed play in Spotify, but nothing started")
        close = names[hit[0]] if hit else None
        if not asked_again and not hit and clock() - t0 > 2.5:
            asked_again = True                           # Spotify forgets a search it gets while it is still starting
            again()
        sleep(0.25)
    raise NeedsModel(f"no fitting play button in Spotify ({seen} buttons seen)")


def _started(snapper, pid: int, name: str, before: int, sleep, clock) -> bool:
    """Its button (or the big one at the bottom) turns into Pause."""
    end = clock() + 2.5
    while clock() < end:
        sleep(0.2)
        names = [n for n, _ in snapper.buttons(pid)]
        if "Pause " + name[5:] in names or sum(n.startswith("Pause") for n in names) > before:
            return True
    return False


def _pid() -> int | None:
    from AppKit import NSRunningApplication

    a = NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE)
    return int(a[0].processIdentifier()) if a else None
