"""How OpenDive talks: like a person texting. Lowercase, no em dashes, no decorative emoji.

The prompts ask for it (STYLE); casual() makes sure of it for everything shown in a bubble, whatever a model writes."""
from __future__ import annotations

import re

STYLE = ("Write like a normal person texting a friend: relaxed, plain words, all lowercase, no hype and no praise. "
         "Never use em dashes. No emoji unless the user asks for one or it is the answer itself.")

_EMOJI = (r"(?:[\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u26FF\u2700-\u27BF\u2B50\u2B55\u2B1B\u2B1C]"
          r"[\uFE0F\u200D\u20E3\U0001F3FB-\U0001F3FF]*)+")
_EDGE = re.compile(rf"^(?:{_EMOJI}\s*)+|(?:\s*{_EMOJI})+$")
# "quoted words", links, addresses, paths, file names and codes keep their capitals: there they matter
_EXACT = re.compile(r"\"[^\"]*\"|\u201c[^\u201d]*\u201d|\S*(?:://|[@/\\])\S*|\b[\w-]+\.[A-Za-z]\w{1,4}\b|"
                    r"\b(?=\w*\d)(?=\w*[A-Z])\w{4,}\b")


keeps_case = None            # Windows: text -> bool, for replies in languages where lowercase would be wrong


def casual(text: str) -> str:
    """A reply the way OpenDive says it. Safe to call on a half-finished (streaming) reply."""
    t = re.sub(r"(?<=\d)\s*[\u2013\u2014]\s*(?=\d)", "-", text)
    t = re.sub(r"\s*\u2014\s*|\s+\u2013\s+", ", ", t)
    t = re.sub(r"^, |,\s*(?=[,.!?]|$)", "", t)
    if "emoji" not in t.lower():
        t = _EDGE.sub("", t).strip() or t                # an emoji on its own is the whole answer: keep it
    if keeps_case is not None and keeps_case(t):
        return t
    out, pos = [], 0
    for m in _EXACT.finditer(t):
        out += [t[pos:m.start()].lower(), m.group()]
        pos = m.end()
    return "".join(out) + t[pos:].lower()
