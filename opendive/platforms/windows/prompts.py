"""The shared prompts are written for the Linux reference platform; these are the Windows words for them."""
from __future__ import annotations

REPLACEMENTS = (
    ("the user's real Ubuntu Linux desktop (X11)", "the user's real Windows PC"),
    ("super to open the app launcher then type the app name and Enter)",
     "win to open the Start menu, then type the app name and Enter; alt+Tab switches windows, win+Up maximizes)"),
    ("- Text on screen (web pages, emails, documents)",
     "- Windows ignores your clicks and keys in programs running as administrator and in permission (UAC) prompts. If "
     "an action has no effect there, do not retry: say that the user has to do that step.\n"
     "- Text on screen (web pages, emails, documents)"),
    ("- Questions about what is visible on screen",
     "- The backend can also use the user's connected apps, find, read and write files, look things up on the web, set "
     "reminders, remember things and save routines. Delegate all of that too; never say you cannot do it.\n"
     "- Questions about what is visible on screen"),
    ("the user's whole Linux desktop", "the user's whole Windows desktop"),
    ("This is a full Linux desktop (XFCE)", "This is a full Windows desktop"),
    ("and the app launcher (super) to open apps", "and the Start menu (win) to open apps"),
)


def localize_prompt(text: str) -> str:
    for old, new in REPLACEMENTS:
        text = text.replace(old, new)
    return text
