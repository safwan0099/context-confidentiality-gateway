"""Policy engine: maps a request to one of four routes.

A label (set by a trusted connector) picks the starting route. Content detectors can only make
the route stricter, never looser, and anything unlabelled or unknown gets the default route.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ..tokenizer import PATTERNS, secret_spans

ROUTES = ["pass", "token", "private", "block"]  # least to most strict
DEFAULT_LABELS = {"public": "pass", "internal": "token", "confidential": "private",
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


def load_policy(policy: dict) -> dict:
    """Merges a packaged preset (policy.preset: legal | finance | code) under the configured policy."""
    name = policy.get("preset")
    if not name:
        return _checked(policy)
    path = Path(__file__).parent.parent / "policies" / f"{name}.yaml"
    if not re.fullmatch(r"\w+", name) or not path.exists():
        raise ValueError(f"unknown policy preset: {name}")
    base = yaml.safe_load(path.read_text())
    return _checked({**base, **policy, "labels": {**base.get("labels", {}), **policy.get("labels", {})},
                     "escalate": base.get("escalate", []) + policy.get("escalate", [])})


def _checked(policy: dict) -> dict:
    """Refuses to start on a route that does not exist, such as the removed `delegate`."""
    named = [policy.get("default_route", "private"), policy.get("secrets_route", "private"),
             *policy.get("labels", {}).values(), *(r.get("route") for r in policy.get("escalate", []))]
    unknown = sorted({str(r) for r in named if r not in ROUTES})
    if unknown:
        raise ValueError(f"unknown route in policy: {', '.join(unknown)} (routes: {', '.join(ROUTES)})")
    return policy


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
    for i, rule in enumerate(policy.get("escalate", [])):
        if re.search(rule["pattern"], text, re.I):
            d.at_least(rule["route"], f"escalate:{i}")
    if secret_spans(text):
        d.at_least(policy.get("secrets_route", "private"), "detector:SECRET")
    if d.route == "pass":
        for kind in ("EMAIL", "IBAN", "PHONE"):
            if PATTERNS[kind].search(text):
                d.at_least("token", f"detector:{kind}")
    return d
