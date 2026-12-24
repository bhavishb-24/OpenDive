"""'text mom i'm on my way': who that is, and sending it once the user has said yes."""
from __future__ import annotations

import logging
import re
import subprocess
import urllib.parse
from dataclasses import dataclass

from ...fastpath import FastAction, NeedsModel

log = logging.getLogger("opendive.macos.people")

_ELSEWHERE = re.compile(r"\b(?:on|in|via|using|through|with) (?:discord|whats ?app|instagram|insta|slack|telegram|snapchat|snap|teams|signal|"
                        r"messenger|facebook|twitter|x|linkedin|gmail|outlook|skype|roblox)\b", re.I)
_HEAD = re.compile(r"(?:(?P<k>text|message|imessage|email|e-mail)|send (?:an? )?(?P<k2>text|message|imessage|email|e-mail)(?: message)? to)"
                   r" (?!(?:editor|field|box|me|messages?|to|the|an?|this|that|it)\b)(?:my )?(?P<x>\S.*)", re.I | re.S)
_SAYS = re.compile(r"^(?:[,:]\s*|(?:and )?(?:say(?:ing)?|tell(?:ing)? (?:him|her|them)|that says)(?: that)?\b[\s,:]*|that (?=i\b|i'|we|he|she|they|the))", re.I)
_SEND = """on run argv
tell application "Messages"
send (item 2 of argv) to participant (item 1 of argv) of (1st account whose service type = iMessage)
end tell
end run"""


@dataclass(frozen=True)
class Person:
    names: tuple[str, ...]            # lower case: full name, first name, last name, nickname
    show: str
    phones: tuple[str, ...] = ()      # best one first
    mails: tuple[str, ...] = ()


@dataclass(frozen=True)
class Draft:
    to: str
    handle: str
    body: str


def parse_message(words: str) -> FastAction | None:
    m = _HEAD.fullmatch(words.strip())
    if not m or len(m["x"].split()) < 2 or _ELSEWHERE.search(words):
        return None                                       # nothing to say yet, or another app: for the model
    mail = "mail" in (m["k"] or m["k2"]).lower()
    return FastAction("Email" if mail else "Message", "open" if mail else "send",
                      [("email" if mail else "message", m["x"].strip())], open_ended=True)


def pick(text: str, people: list[Person], mail: bool = False) -> tuple[list[Person], str]:
    """The longest name at the start of the text that someone has, and the words after it."""
    parts = text.split(" ")
    for n in range(min(4, len(parts)), 0, -1):
        name = " ".join(parts[:n]).lower().strip(" ,:.")
        hits = [p for p in people if name in p.names and (p.mails if mail else p.phones or p.mails)]
        if hits:
            exact = [p for p in hits if p.names[0] == name]
            return exact or hits, _SAYS.sub("", " ".join(parts[n:]).lstrip(" ,:")).strip()
    number = re.match(r"\+?[\d][\d ()\-.]{6,}\d", text)
    if number and not mail:
        return [Person((), number[0], (number[0],))], _SAYS.sub("", text[number.end():].lstrip(" ,:")).strip()
    return [], text


def find(text: str, mail: bool = False) -> Draft | str:
    hits, body = pick(text, contacts(), mail)
    if not hits:
        raise NeedsModel("nobody in Contacts has that name")
    if len(hits) > 1:
        return f"i know {len(hits)} people called that: {', '.join(p.show for p in hits[:4])}. say it again with the full name"
    if not body and not mail:
        return f"what should i say to {hits[0].show}? say it like: text {hits[0].show} i'm on my way"
    p = hits[0]
    return Draft(p.show, (p.mails if mail else p.phones or p.mails)[0], body)


def send(d: Draft, run=subprocess.run) -> str:
    """The words travel as an argument, never as part of the script."""
    handle = d.handle if "@" in d.handle else re.sub(r"[^\d+]", "", d.handle)
    r = run(["osascript", "-e", _SEND, handle, d.body], capture_output=True, text=True, timeout=90)
    if r.returncode:
        log.warning("Messages: %s", (r.stderr or "").strip()[:200])
        if "-1743" in (r.stderr or ""):
            return "i'm not allowed to use messages yet. turn on messages for opendive under privacy, automation in system settings"
        return f"messages wouldn't send it to {d.to}. nothing went out"
    return f"sent it to {d.to}"


def mail_link(d: Draft) -> str:
    return f"mailto:{urllib.parse.quote(d.handle, safe='@')}" + (f"?body={urllib.parse.quote(d.body)}" if d.body else "")


def contacts() -> list[Person]:
    from .later import may_ask
    from .permissions import wait_for

    if not may_ask("NSContactsUsageDescription"):
        raise NeedsModel("not running as the app")
    import Contacts as C

    store = C.CNContactStore.alloc().init()
    if not wait_for(lambda done: store.requestAccessForEntityType_completionHandler_(C.CNEntityTypeContacts, lambda ok, err: done(ok))):
        raise NeedsModel("Contacts is not allowed")
    keys = [C.CNContactGivenNameKey, C.CNContactFamilyNameKey, C.CNContactNicknameKey, C.CNContactOrganizationNameKey,
            C.CNContactPhoneNumbersKey, C.CNContactEmailAddressesKey]
    out: list[Person] = []

    def one(c, stop):
        first, last, nick, org = (str(x() or "").strip() for x in (c.givenName, c.familyName, c.nickname, c.organizationName))
        full = " ".join(p for p in (first, last) if p) or org or nick
        phones = sorted(c.phoneNumbers(), key=lambda v: not re.search("mobile|iphone", str(v.label() or ""), re.I))
        out.append(Person(tuple(dict.fromkeys(n.lower() for n in (full, first, nick, last) if n)), full,
                          tuple(str(v.value().stringValue()) for v in phones), tuple(str(v.value()) for v in c.emailAddresses())))
    store.enumerateContactsWithFetchRequest_error_usingBlock_(C.CNContactFetchRequest.alloc().initWithKeysToFetch_(keys), None, one)
    return out
