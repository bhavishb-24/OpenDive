"""Replies read like a person wrote them."""
import pytest

from opendive.wording import casual


@pytest.mark.parametrize("said,shown", [
    ("Your score of 465 beats 94% of players\u2014fantastic job! \U0001F3C6", "your score of 465 beats 94% of players, fantastic job!"),
    ("On it \u2014 opening Settings \u2699\ufe0f", "on it, opening settings"),
    ("Open 9\u201317 today", "open 9-17 today"),
    ("\U0001F44D\U0001F3FD", "\U0001F44D\U0001F3FD"),                                      # the whole answer
    ("The trophy emoji is \U0001F3C6", "the trophy emoji is \U0001F3C6"),                  # what was asked for
    ("Saved as Trip-Plan.PDF in /Users/Me/Docs", "saved as Trip-Plan.PDF in /Users/Me/Docs"),
    ("It's at https://Example.com/AbC", "it's at https://Example.com/AbC"),
    ("The code is G7KX92", "the code is G7KX92"),
    ('Say "Done, call it Test"', 'say "Done, call it Test"'),
    ("Wait \u2014", "wait"), ("", ""),
])
def test_casual(said, shown):
    assert casual(said) == shown
    assert casual(shown) == shown


def test_every_bubble_goes_through_it():
    from opendive.scene import OverlayScene

    s = OverlayScene(show_cost=False)
    for kind in ("reply", "toast"):
        s.add_bubble("Done \u2014 it's Open \u2705", 1.0, kind)
    assert [b.text for b in s.bubbles] == ["done, it's open"] * 2


def test_no_prompt_asks_for_emoji():
    from opendive import elements, engine, gemini, live

    for p in (live.LIVE_INSTRUCTIONS, gemini.GEMINI_LIVE_INSTRUCTIONS, engine.BACKEND_PROMPT, elements.PROMPT):
        assert "all lowercase" in p and "emoji is welcome" not in p and "emoji are fine" not in p
