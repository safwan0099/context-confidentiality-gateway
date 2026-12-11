"""Policy engine: maps a request to one of five routes.

A label (set by a trusted connector) picks the starting route. Content detectors can only make
the route stricter, never looser, and anything unlabelled or unknown gets the default route.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..tokenizer import PATTERNS, secret_spans

ROUTES = ["pass", "token", "delegate", "private", "block"]  # least to most strict
DEFAULT_LABELS = {"public": "pass", "internal": "token", "confidential": "delegate",
                  "restricted": "private", "prohibited": "block"}


@dataclass
class Decision:
    route: str
    label: str | None
    reasons: list[str] = field(default_factory=list)

    def at_least(self, route: str, reason: str) -> None:
        if ROUTES.index(route) > ROUTES.index(self.route):
            self.route = route
            self.reasons.append(reason)


def decide(text: str, label: str | None, policy: dict) -> Decision:
    labels = {**DEFAULT_LABELS, **policy.get("labels", {})}
    default = policy.get("default_route", "private")
    if label is None:
        d = Decision(default, None, ["unlabelled"])
    elif label in labels:
        d = Decision(labels[label], label, [f"label:{label}"])
    else:
        d = Decision(default, label, ["unknown_label"])
    for i, pattern in enumerate(policy.get("block_patterns", [])):
        if re.search(pattern, text, re.I):
            d.at_least("block", f"block_pattern:{i}")
    if secret_spans(text):
        d.at_least(policy.get("secrets_route", "private"), "detector:SECRET")
    if d.route == "pass":
        for kind in ("EMAIL", "IBAN", "PHONE"):
            if PATTERNS[kind].search(text):
                d.at_least("token", f"detector:{kind}")
    return d
