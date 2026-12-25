"""Which action model a task starts with. The cheap model costs a tenth but clicks less precisely, so it gets the work
that needs no clicking, and hands over when it meets some."""
from __future__ import annotations

import re

from .commands import classify_intent
from .config import Config, model_info

LIGHT_MODEL = "gpt-6-luna"
STUCK_STEPS = 14                                  # saver: the cheap model gets this many turns
STUCK_MISSES = 3                                  # ... or this many clicks without effect

# questions, and work for the tools without a mouse
_LIGHT = re.compile(
    r"^(?:(?:hey|ok|okay|please|so|and|now|opendive|can you|could you|would you)[\s,]+)*(?:"
    r"what|who|whose|when|why|which|how|where|is|are|was|were|do i|does|did|will|"
    r"explain|summari[sz]e|translate|tell me|read|look up|find out|find my|find the file|google|"
    r"remind|remember|forget|when i say|every (?:day|morning|evening|week)|in (?:an?|\d+|\w+) (?:minute|hour)s?|"
    r"(?:set|save|create|delete|cancel|make) (?:an?|the|my|this|that)?\s*(?:\w+ )?(?:reminder|routine|alarm|timer|note))\b", re.I)
_MOUSE = re.compile(r"\b(?:click|scroll|drag|type (?:in|into|it)|press|select|fill (?:in|out)|open)\b", re.I)


def is_light(task: str, tool_words: tuple[str, ...] = ()) -> bool:
    """Probably done without touching the mouse?"""
    if classify_intent(task) == "guide":
        return False
    t = task.lower()
    if any(re.search(rf"\b{re.escape(w.lower())}\b", t) for w in tool_words if w):
        return True
    return bool(_LIGHT.match(task.strip())) and not _MOUSE.search(task)


def start_light(cfg: Config, task: str, tool_words: tuple[str, ...] = ()) -> bool:
    if cfg.cost_mode not in ("balanced", "saver") or cfg.provider != "openai":
        return False
    main, light = model_info(cfg.action_model), model_info(LIGHT_MODEL)
    if main is None or main.price_in <= light.price_in or LIGHT_MODEL not in cfg.models:
        return False
    return cfg.cost_mode == "saver" or is_light(task, tool_words)
