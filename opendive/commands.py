"""Local, instant commands and intent hints (no model round trip).

  * "switch to luna", "use terra", "use gpt-6-luna", "change model to terra"  -> model switch
  * "fastest mode", "switch to fast mode", "default speed", "normal speed"     -> speed switch
  * "where is the save button?", "show me where X is", "how do I ..."          -> GUIDE intent (point, don't click)

Commands are matched conservatively: the whole utterance must be short and the model name must be
the last word(s), so "switch to the Luna tab in Firefox" is still a normal task.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import KNOWN_MODELS


@dataclass
class Command:
    kind: str        # "model" | "speed" | "faster" (the quick model) | "quit"
    value: str


def _norm(text: str) -> str:
    t = (text or "").strip().lower()
    t = re.sub(r"[\s]+", " ", t)
    return t.strip(" .!?,;:")


def model_aliases(models: list[str], include_known: bool = True) -> dict[str, str]:
    """alias -> model id. 'luna', 'gpt 6 luna', 'gpt-6-luna', 'gpt six luna' ..."""
    out: dict[str, str] = {}
    for m in list(models) + (list(KNOWN_MODELS) if include_known else []):
        mid = m.strip()
        if not mid:
            continue
        low = mid.lower()
        out[low] = mid
        out[low.replace("-", " ")] = mid
        out[low.replace("-", " ").replace(".", " point ")] = mid
        out[low.replace("-", " ").replace(".", " ")] = mid
        info = KNOWN_MODELS.get(mid)
        if info:
            out[info.label.lower()] = mid
        else:
            tail = low.split("-")[-1]
            if tail.isalpha() and len(tail) >= 3:
                out.setdefault(tail, mid)
    out = {k.replace(" six ", " 6 "): v for k, v in out.items()}
    return out


_LEAD = r"(?:(?:hey|ok|okay|please|now|can you|could you|opendive)[, ]+)*"
_QUIT = re.compile(_LEAD + r"(?:quit|exit|close|shut down|turn off) (?:open ?dive|yourself)(?: please| now)?$")
_MODEL_RX = re.compile(
    _LEAD + r"(?:switch|change|swap|set|go|move|flip)(?: back)?(?: over)?(?: the)?(?: action)?(?: model)?(?: (?:to|over to|into))? "
    r"(?:the )?(?P<m>.+?)(?: model)?(?: please)?$"
    r"|" + _LEAD + r"use(?: the)? (?P<m2>.+?)(?: model)?(?: (?:for actions|from now on|instead))?(?: please)?$")
_SPEED_FAST = re.compile(_LEAD + r"(?:(?:switch|change|set|go)(?: (?:to|speed to))? )?(?:the )?(?:fastest|fast|turbo)(?: mode| speed)?(?: please)?$"
                         r"|" + _LEAD + r"speed(?: mode)? (?:to )?(?:fastest|fast)$")
_SPEED_DEFAULT = re.compile(_LEAD + r"(?:(?:switch|change|set|go)(?: back)?(?: (?:to|speed to))? )?(?:the )?(?:default|normal|accurate|precise|standard)(?: mode| speed)(?: please)?$"
                            r"|" + _LEAD + r"speed(?: mode)? (?:to )?(?:default|normal)$")

_FASTER = re.compile(_LEAD + r"(?:use|switch(?: over)? to|change to|go with|pick) (?:the |a )?(?:faster|quicker|fastest|quick|fast) (?:model|one|ai)(?: please)?")


def parse_command(text: str, models: list[str] | None = None, include_known: bool = True) -> Command | None:
    t = _norm(text)
    t = t.replace("gpt six", "gpt 6").replace("g p t", "gpt")
    if not t or len(t.split()) > 9:
        return None
    if _QUIT.fullmatch(t):
        return Command("quit", "")
    if _SPEED_FAST.fullmatch(t):
        return Command("speed", "fastest")
    if _SPEED_DEFAULT.fullmatch(t):
        return Command("speed", "default")
    if _FASTER.fullmatch(t):
        return Command("faster", "")
    m = _MODEL_RX.fullmatch(t)
    if m:
        name = (m.group("m") or m.group("m2") or "").strip()
        aliases = model_aliases(list(models or []), include_known)
        if name in aliases:
            return Command("model", aliases[name])
    return None


# --------------------------------------------------------------------------- guide vs act

_GUIDE = re.compile(
    r"^(?:(?:hey|ok|okay|so|um|uh|please|opendive)[, ]+)*(?:"
    r"where(?:'s| is| are| do| can| would| should)\b"
    r"|(?:can|could) you (?:show|point|tell) me (?:where|how|which)\b"
    r"|show me (?:where|how|which)\b"
    r"|point (?:to|at|out)\b"
    r"|how (?:do|can|would|should) i\b"
    r"|which (?:button|icon|menu|tab|setting|option|one)\b"
    r"|(?:teach|walk) me\b"
    r"|help me find\b"
    r"|what does (?:this|that|the) .{1,40} (?:do|mean)\b"
    r"|i can'?t find\b"
    r")", re.I)
_ACT = re.compile(r"\b(?:and|then) (?:click|open|press|do|type|turn|change|set|enable|disable|close|delete|send|go)\b"
                  r"|\b(?:do it|for me|click it|open it|press it)\b", re.I)


def classify_intent(text: str) -> str:
    """'guide' when the user wants to be SHOWN something (no clicking), else 'act'."""
    t = " ".join((text or "").split())
    if not t:
        return "act"
    if _GUIDE.search(t) and not _ACT.search(t):
        return "guide"
    return "act"
