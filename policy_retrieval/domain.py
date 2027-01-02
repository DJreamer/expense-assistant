"""Internal identifiers and recoverable failures."""

from dataclasses import dataclass, field
from typing import Literal

Fee = Literal["HOTEL", "TRAIN", "FLIGHT", "LOCAL_TRANSPORT", "MEAL_ALLOWANCE"]
Plan = Literal["STRUCTURED", "LEXICAL", "HYBRID", "COMBINED", "COMPLETE"]
Topic = Literal[
    "standard",
    "water",
    "provided",
    "nights",
    "flight",
    "boarding",
    "booking",
    "station",
    "driver",
    "meals",
    "log",
    "approval",
    "deadline",
    "xml",
    "invoice",
    "overspend",
    "refund",
    "taxi",
    "time",
    "general",
    "city",
    "unknown",
    "scope",
    "date",
    "article",
    "budget",
    "lost",
    "grade",
    "rail",
]


class PolicyError(Exception):
    def __init__(self, code="DEPENDENCY_UNAVAILABLE", status=503):
        self.code = code
        self.status = status
        super().__init__(code)


@dataclass(frozen=True)
class Target:
    topic: Topic
    fee: Fee
    query: str
    plan: Plan


@dataclass
class Trace:
    plans: list[dict] = field(default_factory=list)
    calls: int = 0
    tokens: int = 0
    warnings: list[dict] = field(default_factory=list)
    elapsed_ms: float = 0

    def warn(self, code, item_id=None, retryable=False):
        note = {"code": code, "item_id": item_id, "retryable": retryable}
        if note not in self.warnings:
            self.warnings.append(note)
