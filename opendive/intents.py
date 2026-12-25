"""Early start + multi-intent queue (v0.3).

"open youtube, ummm ... and then search for lofi"  ->  YouTube opens during the "ummm" (fast path, no model),
the rest is queued and runs next. "no wait, open gmail instead" cancels what is still pending/running and
replaces it.

  * split_clauses(text)   -> clauses with offsets and whether each one is already complete
  * EarlyStarter          -> feeds on the live partial transcript, emits each clause once it is complete
  * IntentRunner          -> sequential queue: fast-path clauses run instantly, others go to the action engine
                             (early-started engine tasks run with confirm_clicks=True: they never click until
                             the target is confirmed against the current frame)
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from . import host
from .fastpath import _LEAD as _POLITE
from .fastpath import FastAction, NeedsModel, normalize, tidy
from .fastpath import parse_here as parse_fast

log = logging.getLogger("opendive.intents")

VERBS = {
    "open", "close", "go", "search", "find", "play", "click", "double", "right", "type", "write", "press", "hit", "scroll",
    "switch", "show", "launch", "start", "send", "reply", "delete", "remove", "select", "copy", "paste", "save", "turn",
    "set", "mute", "unmute", "maximize", "minimize", "create", "make", "add", "move", "drag", "download", "upload",
    "read", "check", "look", "put", "take", "bring", "navigate", "visit", "enter", "fill", "sign", "log", "pause",
    "resume", "refresh", "reload", "zoom", "new", "compose", "email", "book", "buy", "order", "watch", "listen",
    "google", "remind", "quit", "rename", "empty", "install", "run", "volume", "change", "drop", "pin", "unpin", "sort", "share",
    "print", "lock", "minimise", "maximise", "subscribe", "like", "skip", "mark", "archive", "star", "upvote",
}
CORRECTION = re.compile(r"^(?:(?:no+[\s,]+)?wait|no no|nope|no+|actually|sorry|i mean|scratch that|cancel that|forget that|"
                        r"not that|never ?mind that|instead|oops)\b[\s,.!]*(?:(?:actually|i mean|instead)\b[\s,]*)?", re.I)
_FILLER = r"(?:u+m+|u+h+|e+r+m+|e+h+|hmm+|ah+|like|you know)"
# delimiter candidates; " and " only counts when an action verb follows
_DELIM = re.compile(r"\s*(?:[,;]|\.(?=\s|$)|!|\?)\s*|\s+(?:and then|and also|then|after that|afterwards|and)\s+|"
                    r"\s+" + _FILLER + r"\b[\s,.]*|\s+(?=(?:no wait|no no|actually|i mean|scratch that|sorry|instead)\b)", re.I)
_ONLY_FILLER = re.compile(r"^(?:[\s,.;!?]|" + _FILLER + r"\b|and\b|then\b|so\b)*$", re.I)
_LEADING_JOIN = re.compile(r"^(?:[\s,.;!?]|" + _FILLER + r"\b|and then\b|and also\b|then\b|after that\b|and\b|so\b|also\b)+", re.I)

# "remind me in ten minutes to call Mom and send the report": what follows is content, not something to do now
WHOLE = re.compile(r"^(?:(?:hey|ok|okay|please|now|so|also|can you|could you|opendive)[\s,]+)*(?:"
                   r"remind me\b|set (?:an?|the|my) (?:\w+ )?(?:reminder|timer|alarm)\b|when(?:ever)? i say\b|"
                   r"(?:every|each) (?:day|morning|noon|afternoon|evening|night|week|weekday|monday|tuesday|wednesday|thursday|"
                   r"friday|saturday|sunday)\b|in (?:an?|half an|\d+|[a-z]+(?:[ -][a-z]+)?) (?:second|minute|hour)s?\b|"
                   r"at (?:\d|noon\b|midnight\b|(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b)|"
                   r"tomorrow\b|tonight\b|(?:save|create|make|add|edit|change) (?:an?|this|that|the|my) (?:\w+ )?routine\b)", re.I)


# everything after these is the user's own words: "text mom sorry i'm late and send my love" is one message, not three jobs
_OWN_WORDS = re.compile(r"(?:remind me|(?:text|message|imessage|email|e-mail)|send (?:an? )?(?:text|message|imessage|email|e-mail)(?: message)? to)"
                        r" (?!(?:editor|field|box)\b)\S+ \S", re.I)
_UNFINISHED = re.compile(r"\b(?:the|an?|my|your|for|to|of|with|at|from|called|named|and|or)$", re.I)


def _own_words(s: str) -> bool:
    return bool(_OWN_WORDS.match(_POLITE.sub("", tidy(s))))


@dataclass
class Clause:
    text: str
    start: int           # offset in the analysed text
    end: int
    complete: bool       # a delimiter (comma, filler, "and then"...) followed it, or the text is final
    correction: bool = False


def _first_word(s: str) -> str:
    m = re.match(r"\s*(?:please\s+|can you\s+|could you\s+|now\s+)*([a-z']+)", s.lower())
    return m.group(1) if m else ""


def split_clauses(text: str, final: bool = False) -> list[Clause]:
    """Split a (possibly partial) utterance into action clauses.

    A delimiter is a boundary when what follows starts with an action verb or a correction, or is only
    fillers so far ("open youtube, ummm" -> 'open youtube' is complete)."""
    out: list[Clause] = []
    if not text:
        return out
    pos = 0
    start = 0
    n = len(text)
    for m in _DELIM.finditer(text):
        if m.start() < pos:
            continue
        if _own_words(text[start:]):
            break
        rest = text[m.end():]
        head = text[start:m.start()]
        if WHOLE.match(text[start:].lstrip(" ,")):
            break
        if not head.strip() or _ONLY_FILLER.match(head):
            start = m.end()
            pos = m.end()
            continue
        lj = _LEADING_JOIN.match(rest)
        rest2 = rest[lj.end():] if lj else rest
        nxt = _first_word(rest2)
        corr = bool(CORRECTION.match(rest2.lstrip(" ,")))
        boundary = not rest2.strip() or nxt in VERBS or corr or _own_words(rest2)
        if not boundary:
            continue
        out.append(Clause(head.strip(" ,"), start, m.start(), True))
        start = m.end()
        pos = m.end()
    tail = text[start:]
    if tail.strip() and not _ONLY_FILLER.match(tail):
        lead = _LEADING_JOIN.match(tail)
        off = lead.end() if lead else 0
        out.append(Clause(tail[off:].strip(" ,"), start + off, n, final))
    res: list[Clause] = []
    carry = False
    for c in out:
        cm = None if _own_words(c.text) else CORRECTION.match(c.text)
        while cm and cm.end() > 0:
            c.correction = True
            c.text = c.text[cm.end():].strip(" ,")
            cm = CORRECTION.match(c.text)
        if c.correction and not c.text:
            if c.complete:
                carry = True             # "no, wait, ..." -> the next clause is the correction
                continue
            res.append(c)                # partial "nope" at the very end: still a correction signal
            continue
        c.correction = c.correction or carry
        carry = False
        res.append(c)
    return res


class EarlyStarter:
    """Watches one utterance as it is transcribed; returns each clause once, as soon as it is complete.

    Fast-path clauses may also start when the last clause has been stable for `stable_s` (no delimiter yet)."""

    def __init__(self, models_fn: Callable[[], list] | None = None, stable_s: float = 0.35, fast_enabled: bool = True):
        self.models_fn = models_fn or (lambda: [])
        self.stable_s = stable_s
        self.fast_enabled = fast_enabled
        self.reset()

    def reset(self) -> None:
        self.consumed = 0          # chars of the utterance already handed out
        self._last_tail = ""
        self._tail_since = 0.0
        self.emitted: list[Clause] = []

    def feed(self, utterance: str, final: bool = False, now: float | None = None) -> list[Clause]:
        now = time.monotonic() if now is None else now
        rest = utterance[self.consumed:]
        ready: list[Clause] = []
        for c in split_clauses(rest, final):
            fast_ok = False
            if not c.complete and self.fast_enabled and c.text:
                fa = parse_fast(c.text, self.models_fn())
                if fa is not None:
                    if c.text != self._last_tail:
                        self._last_tail, self._tail_since = c.text, now
                    fast_ok = not fa.open_ended and now - self._tail_since >= self.stable_s
            if not (c.complete or fast_ok):
                break
            if not c.correction and not self._actionable(c.text):
                if c.complete and not normalize(c.text):
                    self.consumed += c.end            # just "hey opendive," / "okay so,": skip it
                    return ready + self.feed(utterance, final, now)
                break                                 # unclear clause: leave the rest to the voice model's delegation
            ready.append(c)
            self.emitted.append(c)
            self.consumed += c.end
            self._last_tail = ""
            return ready + self.feed(utterance, final, now)
        return ready

    def _actionable(self, text: str) -> bool:
        t = normalize(text)
        if not t or len(t) < 3:
            return False
        if parse_fast(text, self.models_fn()) is not None:
            return True
        return _first_word(t) in VERBS and len(t.split()) >= 2 and not _UNFINISHED.search(t)    # "open the, uh"

    def remaining(self, utterance: str) -> str:
        return utterance[self.consumed:].strip()

    def poll_after_s(self) -> float:
        """How long until a stable-tail fast clause would become ready (for a timer)."""
        return self.stable_s + 0.02 if self._last_tail else 0.0


def contextual_fast(text: str, fa: FastAction | None, last_site: str, last_app: str = "") -> FastAction | None:
    """'open youtube ... and search for lofi' -> search YouTube, not Google. Same for 'open spotify and play drake'.

    After opening some other app, 'search for x' means inside that app, which only the model can do."""
    from .fastpath import APP_SEARCH, BROWSERS, _app_cmd, music_query, search_in

    if last_app and fa is not None and fa.steps[0][0] == "type":
        return None                                      # where it goes in that app (a new note?) needs a look
    if fa is not None and fa.site:                       # it names the place itself
        return fa
    m = re.fullmatch(r"(?:and )?(?:(?P<play>play|put on)|search up|search|look up|find)(?: for)? (?P<q>.+?)(?: there| on it| in it)?",
                     normalize(text))
    if not m:
        return fa
    play = bool(m.group("play"))
    if fa is not None and fa.kind == "media" and not (last_app == "spotify" and music_query(m.group("q")) == ""):
        return fa                                        # "play the next song" is not something to look for
    if last_site and (not play or last_site in ("youtube", "you tube", "spotify")):
        found = search_in(last_site, m.group("q"), play, web=not last_app)      # stay where it was opened
        if found is not None:
            return found
    if host.IS_MAC and play and not last_site and re.search(r"\b(?:songs?|music|tracks?)\b", m.group("q")) and "video" not in m.group("q"):
        return search_in("spotify", m.group("q"), True) or fa if _app_cmd("spotify") else fa      # clearly music
    if last_app and last_app not in BROWSERS and last_app not in APP_SEARCH and not normalize(text).startswith("google "):
        return None
    return fa


# --------------------------------------------------------------------------- queue

@dataclass
class Intent:
    text: str
    fast: FastAction | None
    early: bool = False
    group: int = 0
    status: str = "pending"        # pending | running | done | failed | cancelled
    summary: str = ""
    created: float = field(default_factory=time.monotonic)
    started_ms: float = 0.0        # latency from submit to first effect
    context: str = ""


ReportCb = Callable[[int, str, str], Any]     # (group, status, summary)
ProgressCb = Callable[[str, bool], Awaitable[None] | None]


class IntentRunner:
    """Sequential multi-intent queue shared by voice (early start + delegation) and typed requests."""

    def __init__(self, engine: Any, fast: Any = None, capture: Any = None, ui: Any = None,
                 report: ReportCb | None = None, settle_s: float = 2.5):
        self.engine = engine
        self.fast = fast
        self.capture = capture
        self.ui = ui
        self.report = report
        self.settle_s = settle_s
        self.queue: list[Intent] = []
        self.history: list[Intent] = []
        self._worker: asyncio.Task | None = None
        self._current: Intent | None = None
        self._group = 0
        self._group_results: dict[int, list[str]] = {}
        self.progress: ProgressCb | None = None
        self.metrics: list[dict] = []
        # v0.4: local commands (teach mode "watch me" / "do <skill>") checked before fast-path and the model;
        # returns None (not ours), a reply string, or an awaitable resolving to (status, summary)
        self.intercept = None

    # -- groups (one utterance / one delegation)
    def new_group(self) -> int:
        self._group += 1
        return self._group

    @property
    def group(self) -> int:
        return self._group

    @property
    def busy(self) -> bool:
        return self._current is not None or bool(self.queue)

    def pending_in(self, group: int) -> bool:
        return any(i.group == group for i in self.queue) or (self._current is not None and self._current.group == group)

    def ran_in(self, group: int) -> bool:
        return self.pending_in(group) or any(i.group == group for i in self.history)

    # -- submit / cancel
    def submit(self, text: str, early: bool = False, group: int | None = None, context: str = "",
               models: list | None = None, use_fast: bool = True) -> Intent:
        fa = parse_fast(text, models or []) if (use_fast and self.fast is not None) else None
        g = self._group if group is None else group
        if use_fast and self.fast is not None:
            fa = contextual_fast(text, fa, *self._last_place(g))
        it = Intent(text.strip(), fa, early, g, context=context)
        self.queue.append(it)
        self._kick()
        return it

    def _last_place(self, group: int) -> tuple[str, str]:
        """(site, app) opened last in this request, or the music app that is in front already."""
        for it in reversed(self.history + ([self._current] if self._current else []) + self.queue):
            if it.group == group and it.fast is not None and (it.fast.site or it.fast.app):
                return it.fast.site, it.fast.app
        front = getattr(self.fast, "front_app", lambda: "")()
        return ("spotify", "spotify") if front == "spotify" else ("", "")

    def cancel_all(self, reason: str = "superseded") -> int:
        n = 0
        gate = getattr(self.engine, "gate", None)
        if gate is not None and gate.waiting:
            gate.answer(False)                           # a later "yes" must not send something given up on
        for it in self.queue:
            it.status = "cancelled"
            self.history.append(it)
            n += 1
        self.queue.clear()
        if self._current is not None and self._current.fast is None:
            self.engine.cancel()
            n += 1
        return n

    def cancel_last(self) -> str | None:
        """A spoken correction: drop the newest pending intent, else stop the running engine task."""
        if self.queue:
            it = self.queue.pop()
            it.status = "cancelled"
            self.history.append(it)
            return it.text
        cur = self._current
        if cur is not None and cur.fast is None:
            self.engine.cancel()
            return cur.text
        return None

    async def wait_idle(self, timeout: float = 10.0) -> None:
        if self._worker is not None and not self._worker.done():
            await asyncio.wait({self._worker}, timeout=timeout)

    def _kick(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.ensure_future(self._pump())

    # -- worker
    async def _pump(self) -> None:
        last_fast_opened = 0.0
        while self.queue:
            it = self.queue.pop(0)
            self._current = it
            it.status = "running"
            try:
                handled = self.intercept(it.text) if self.intercept is not None else None
                if handled is not None:
                    if inspect.isawaitable(handled):
                        st, summary = await handled
                    else:
                        st, summary = "done", str(handled)
                        if self.ui is not None and summary:
                            self.ui.toast(summary)
                    it.status, it.summary = ("done" if st in ("done", "needs_input") else st), summary
                elif it.fast is not None and it.fast.kind == "send":
                    it.status, it.summary = await self._send(it.fast)
                elif it.fast is not None:
                    t0 = time.monotonic()
                    label = await asyncio.to_thread(self.fast.execute, it.fast)
                    it.started_ms = (t0 - it.created) * 1000
                    ms = (time.monotonic() - t0) * 1000
                    self.metrics.append({"kind": "fast", "text": it.text, "queue_ms": it.started_ms, "exec_ms": ms})
                    it.status, it.summary = "done", label
                    if self.ui is not None:
                        self.ui.toast(label)
                    if it.fast.opens_window:
                        last_fast_opened = time.monotonic()
                    if it.fast.follow_up:
                        self.queue.insert(0, Intent(it.fast.follow_up, None, True, it.group, context=it.context))
                else:
                    if last_fast_opened and self.capture is not None:
                        # an app/page was just opened: let it appear before the model looks at the screen
                        await asyncio.to_thread(self._wait_screen_change, last_fast_opened)
                        last_fast_opened = 0.0
                    ctx = it.context
                    done = [h.summary for h in self.history[-4:] if h.status == "done" and h.group == it.group]
                    if done:
                        ctx = (ctx + "\n" if ctx else "") + "Already done just now: " + "; ".join(done)
                    t0 = time.monotonic()
                    # own child task: engine.cancel() cancels just this task, never the queue worker
                    child = asyncio.ensure_future(self.engine.run_task(
                        it.text, ctx, self.progress, **({"confirm_clicks": True} if it.early else {})))
                    try:
                        res = await asyncio.shield(child)
                    except asyncio.CancelledError:
                        child.cancel()
                        raise
                    self.metrics.append({"kind": "engine", "text": it.text, "queue_ms": (t0 - it.created) * 1000,
                                         "seconds": getattr(res, "seconds", 0.0), "early": it.early})
                    it.status = "done" if res.status in ("done", "needs_input") else res.status
                    it.summary = res.summary
                    if res.status in ("failed", "denied"):
                        # don't run follow-ups of a failed step blind
                        for q in [q for q in self.queue if q.group == it.group]:
                            q.status = "cancelled"
                            self.queue.remove(q)
                            self.history.append(q)
            except asyncio.CancelledError:
                it.status = "cancelled"
                raise
            except NeedsModel as e:
                log.info("not a quick one after all: %s", e)
                it.status = "done"
                self.queue.insert(0, Intent(getattr(e, "task", "") or it.text, None, it.early, it.group, context=it.context))
            except Exception as e:
                log.exception("intent failed: %s", it.text)
                it.status, it.summary = "failed", f"Couldn't do that: {str(e)[:120]}"
            finally:
                self.history.append(it)
                del self.history[:-60]
                self._current = None
            if it.status != "cancelled" and it.summary:
                self._group_results.setdefault(it.group, []).append((it.fast is None, it.summary))
            if not self.pending_in(it.group):
                self._finish_group(it.group)

    async def _send(self, fa: FastAction) -> tuple[str, str]:
        """Find out who it goes to, show the exact words, and send only after a yes."""
        draft = await asyncio.to_thread(self.fast.draft, fa)
        if isinstance(draft, str):                       # a question or a problem, in words
            return "done", draft
        if not await self.engine.ask_user(f'send this to {draft.to}? "{draft.body}"'):
            return "done", "okay, i didn't send it"
        return "done", await asyncio.to_thread(self.fast.send, draft)

    def _finish_group(self, group: int) -> None:
        res = self._group_results.pop(group, [])
        items = [h for h in self.history if h.group == group]
        if not items or all(h.status == "cancelled" for h in items):
            status = "cancelled"
        elif any(h.status in ("failed", "denied") for h in items):
            status = "failed"
        else:
            status = "done"
        if host.IS_MAC and any(engine for engine, _ in res):
            res = [r for r in res if r[0]]           # the instant steps were already shown as toasts
        summary = " ".join(dict.fromkeys(r.strip() for _, r in res if r.strip()))
        if self.report is not None:
            try:
                self.report(group, status, summary)
            except Exception:
                log.exception("intent report failed")

    def _wait_screen_change(self, since: float) -> None:
        cap = self.capture
        try:
            from .capture import frame_difference

            base = cap.latest_or_grab()
            if hasattr(cap, "boost"):
                cap.boost(self.settle_s)
            deadline = since + self.settle_s
            while time.monotonic() < deadline:
                f = cap.wait_newer(base.id, timeout=0.25)
                if f is not None and f.id != base.id and frame_difference(base, f) > 2.0:
                    cap.wait_settled(time.monotonic(), 0.8, max(0.2, deadline - time.monotonic()), 0.05)
                    return
        except Exception as e:
            log.debug("screen-change wait skipped: %s", e)
