"""Live plan in the pill (v0.4).

The action model calls `update_plan` with up to 6 short step labels and their status; teach-mode replay feeds its
own step names. The overlay shows at most MAX_VISIBLE rows of the checklist under the pill.
Pure data + logic here (unit-tested); drawing lives in skin.paint_plan / scene.
"""
from __future__ import annotations

from dataclasses import dataclass, field

MAX_STEPS = 6
MAX_VISIBLE = 4
MAX_WORDS = 6
STATUSES = ("pending", "active", "done", "failed")

PLAN_TOOL = {
    "type": "function",
    "name": "update_plan",
    "description": "Show the user a tiny live checklist for a task that needs several steps (skip it for one-step "
                   "tasks). Call it once at the start with every step pending except the first active, then again "
                   "whenever a step completes or fails. Labels: at most 6 words each, plain words, no punctuation.",
    "parameters": {
        "type": "object",
        "properties": {"steps": {"type": "array", "items": {
            "type": "object",
            "properties": {"label": {"type": "string"}, "status": {"type": "string", "enum": list(STATUSES)}},
            "required": ["label", "status"], "additionalProperties": False}}},
        "required": ["steps"], "additionalProperties": False,
    },
    "strict": True,
}

PLAN_PROMPT = """
## Live plan
For tasks that need three or more distinct steps, call update_plan first (labels of at most 6 words, first step \
active) and update it as steps finish, in the same turn as your next actions. Never call it for simple one or two \
step requests."""


def clean_label(text: str) -> str:
    words = str(text or "").replace("\n", " ").split()
    out = " ".join(words[:MAX_WORDS]).strip(" .;:,")
    return out[:48] or "Step"


@dataclass
class PlanStep:
    label: str
    status: str = "pending"


@dataclass
class Plan:
    steps: list[PlanStep] = field(default_factory=list)
    outcome: str = ""                 # "" while running | done | failed | cancelled

    @classmethod
    def from_args(cls, args: dict) -> "Plan":
        raw = args.get("steps") if isinstance(args, dict) else None
        steps = []
        for s in (raw or [])[:MAX_STEPS]:
            if isinstance(s, dict):
                st = s.get("status") if s.get("status") in STATUSES else "pending"
                steps.append(PlanStep(clean_label(s.get("label", "")), st))
            elif isinstance(s, str):
                steps.append(PlanStep(clean_label(s)))
        p = cls(steps)
        p.normalise()
        return p

    @classmethod
    def from_labels(cls, labels: list[str]) -> "Plan":
        p = cls([PlanStep(clean_label(x)) for x in labels[:MAX_STEPS]])
        p.normalise()
        return p

    def normalise(self) -> None:
        """Exactly one active step while running: the first non-finished one if the model forgot to mark it."""
        if self.outcome:
            return
        actives = [s for s in self.steps if s.status == "active"]
        for s in actives[1:]:
            s.status = "pending"
        if not actives:
            for s in self.steps:
                if s.status == "pending":
                    s.status = "active"
                    break

    @property
    def visible(self) -> bool:
        return len(self.steps) >= 2           # a one-step "plan" is noise: no checklist

    def advance(self, index: int, ok: bool = True) -> None:
        """Replay helper: mark step `index` done/failed and activate the next."""
        if 0 <= index < len(self.steps):
            self.steps[index].status = "done" if ok else "failed"
            if not ok:
                return                         # a failed step stops the run: later steps stay pending
            for s in self.steps[index + 1:]:
                if s.status == "pending":
                    s.status = "active"
                    break

    def finish(self, outcome: str) -> None:
        self.outcome = outcome
        for s in self.steps:
            if s.status == "active":
                s.status = "done" if outcome == "done" else "failed" if outcome == "failed" else "pending"

    def window(self, n: int = MAX_VISIBLE) -> list[tuple[int, PlanStep]]:
        """Rows to show: keep the active step in view, with one finished step above it when there is room."""
        if len(self.steps) <= n:
            return list(enumerate(self.steps))
        cur = next((i for i, s in enumerate(self.steps) if s.status in ("active", "failed")),
                   len(self.steps) - 1)
        start = max(0, min(cur - 1, len(self.steps) - n))
        return [(i, self.steps[i]) for i in range(start, start + n)]

    def signature(self) -> tuple:
        return tuple((s.label, s.status) for s in self.steps) + (self.outcome,)
