"""Asking for music: the right words are looked for, and Spotify's own play button is pressed. Nothing here touches the Mac."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from opendive import host
from opendive.fastpath import FastExecutor, NeedsModel, music_query, parse_fast
from opendive.intents import IntentRunner, split_clauses
from opendive.platforms.macos import spotify

APP = "/Applications/Spotify.app"


@pytest.fixture
def mac(monkeypatch):
    from opendive.platforms.macos import apps

    monkeypatch.setattr(host, "IS_MAC", True)
    monkeypatch.setattr(apps, "installed", lambda: {"spotify": APP, "safari": "/Applications/Safari.app"})


@pytest.mark.parametrize("said, want", [
    ("some drake", "drake"), ("drake", "drake"), ("any song by sabrina carpenter", "sabrina carpenter"),
    ("some songs by drake", "drake"), ("something by drake", "drake"), ("a song by drake", "drake"), ("a drake song", "drake"),
    ("any sabrina carpenter song", "sabrina carpenter"), ("some drake songs", "drake"), ("songs by adele", "adele"),
    ("me some drake", "drake"), ("some more drake", "drake"), ("music by hans zimmer", "hans zimmer"),
    ("any song of taylor swift", "taylor swift"), ("some love songs", "love songs"), ("some christmas music", "christmas music"),
    # any music will do
    ("some music", ""), ("any song", ""), ("a song", ""), ("something", ""), ("music", ""), ("some good music", ""), ("songs", ""),
    # real titles stay whole
    ("some nights", "some nights"), ("someone like you", "someone like you"), ("something just like this", "something just like this"),
    ("a thousand years", "a thousand years"), ("hello by adele", "hello by adele"), ("music of the night", "music of the night"),
    ("something in the orange", "something in the orange"), ("telugu music", "telugu music"), ("the box", "the box"),
])
def test_the_words_around_the_music_are_not_searched_for(said, want):
    assert music_query(said) == want


def steps(text, front=""):
    r = IntentRunner(None, NS(front_app=lambda: front))
    r._kick = lambda: None
    r.new_group()
    for c in split_clauses(text, final=True):
        r.submit(c.text)
    return [i.fast.steps if i.fast else None for i in r.queue]


def plays(q):
    link = (APP, "spotify:search:" + q.replace(" ", "%20"))
    return [("applink", link), ("spotify_play", (q, link))]


@pytest.mark.parametrize("text, front, want", [
    ("open spotify and play some drake", "", plays("drake")), ("play some drake", "spotify", plays("drake")),
    ("open spotify and play any song by sabrina carpenter", "", plays("sabrina carpenter")),
    ("play any song by sabrina carpenter", "safari", plays("sabrina carpenter")),               # clearly music, wherever you are
    ("put on some drake on spotify", "", plays("drake")), ("put on some drake", "spotify", plays("drake")),
    ("open spotify and play any song", "", [("activate", "spotify"), ("spotify_play", ("", None))]),
    ("search up drake", "spotify", plays("drake")[:1]), ("search up some drake on spotify", "", plays("drake")[:1]),
    ("play some music", "safari", [("media", "play")]), ("play the next song", "spotify", [("media", "next")]),
    ("play the previous song", "spotify", [("media", "previous")]), ("play it again", "spotify", [("media", "play")]),
    ("play some chess", "safari", None), ("play the music video for hello", "safari", None),
    ("search up cats", "safari", [("url", "https://www.google.com/search?q=cats")]),
])
def test_what_a_request_does(mac, text, front, want):
    assert steps(text, front)[-1] == want


def test_nothing_starts_before_the_sentence_is_over(mac):
    assert parse_fast("play some music").open_ended and parse_fast("play some drake on spotify").open_ended


# ---------------------------------------------------------------- the button

RESULTS = ["Play Daily Mix 1", "Play Drake", "Play One Dance by Drake, Wizkid, Kyla", "Play This Is Drake", "Play"]


@pytest.mark.parametrize("q, want", [
    ("drake", "Play Drake"), ("one dance", "Play One Dance by Drake, Wizkid, Kyla"), ("one dance by drake", "Play One Dance by Drake, Wizkid, Kyla"),
    ("this is drake", "Play This Is Drake"), ("wizkid", "Play One Dance by Drake, Wizkid, Kyla"), ("adele", None),
])
def test_the_button_that_fits(q, want):
    hit = spotify.best(RESULTS, q)
    assert (RESULTS[hit[0]] if hit else None) == want


def test_accents_and_case_do_not_matter():
    assert spotify.rank("Beyonc\u00e9", "beyonce") == 0 and spotify.rank("Don\u2019t Stop by Queen", "dont stop") == 0


class Snap:
    """Spotify's buttons, one list per look; pressing one starts it unless it is `dead`."""
    available = True

    def __init__(self, *looks, dead=False):
        self.looks, self.dead, self.pressed, self.t = list(looks), dead, [], 0.0

    def buttons(self, pid):
        names = self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]
        if self.pressed and not self.dead:
            names = [n.replace("Play", "Pause", 1) if n == self.pressed[-1] else n for n in names]
        return [(n, n) for n in names]

    def press(self, el):
        self.pressed.append(el)
        return True

    def run(self, q, **kw):
        return spotify.play(q, self, pid_of=lambda: 1, clock=lambda: self.t, sleep=lambda s: setattr(self, "t", self.t + s), **kw)


def test_it_waits_for_the_results_and_presses_once():
    s = Snap(["Play Daily Mix 1"], ["Play Daily Mix 1"], RESULTS)
    assert s.run("drake") == "playing Drake" and s.pressed == ["Play Drake"] and s.t < 1.5


def test_a_loose_match_waits_for_a_better_one():
    s = Snap(["Play One Dance by Drake"], RESULTS)
    assert s.run("drake") == "playing Drake"


def test_what_already_plays_is_left_alone():
    s = Snap(["Pause Drake", "Pause"])
    assert "already" in s.run("drake") and s.pressed == []


def test_carry_on_with_any_music():
    s = Snap(["Play Daily Mix 1", "Play"])
    assert s.run("") == "playing" and s.pressed == ["Play"]


def test_the_search_is_sent_again_once_when_spotify_was_still_starting():
    s, sent = Snap([]), []
    with pytest.raises(NeedsModel):
        s.run("drake", again=lambda: sent.append(1))
    assert sent == [1] and s.pressed == []


def test_it_never_claims_music_that_did_not_start():
    s = Snap(RESULTS, dead=True)
    with pytest.raises(NeedsModel):
        s.run("drake")
    assert s.pressed == ["Play Drake"]                       # and does not hammer the button


def test_stop_ends_the_wait():
    s = Snap([])
    assert s.run("drake", stopped=lambda: True) == "stopped"


def test_the_model_gets_the_clean_request_when_the_button_is_not_there(mac):
    tasks = []

    class Fast(FastExecutor):
        def _host_op(self, op, arg):
            if op == "spotify_play":
                e = NeedsModel("no button")
                e.task = f"play {arg[0]}"
                raise e
            return True

    class Engine:
        async def run_task(self, text, *a, **kw):
            tasks.append(text)
            return NS(status="done", summary="ok", seconds=0)

    async def go():
        r = IntentRunner(Engine(), Fast(None))
        r.new_group()
        r.submit("play some drake on spotify")
        await r.wait_idle()
    asyncio.run(go())
    assert tasks == ["play drake"]
