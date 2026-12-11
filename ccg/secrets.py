"""Credential detection using the Gitleaks default rule set (MIT, see rules/GITLEAKS_LICENSE).

The rules are written for Go's regex engine. Rules that Python cannot compile are skipped and
counted in SKIPPED, so the coverage is visible instead of assumed.
"""
from __future__ import annotations

import math
import re
import warnings
from collections import Counter
from functools import lru_cache
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

RULES_FILE = Path(__file__).parent / "rules" / "gitleaks.toml"
SKIPPED: list[str] = []


def _compile(pattern: str):
    pattern = pattern.replace(r"\z", r"\Z")
    # Go allows a global flag anywhere; Python only at the start
    for flag in ("(?i)", "(?s)", "(?m)"):
        if flag in pattern[1:] and not pattern.startswith(flag):
            head, tail = pattern.split(flag, 1)
            pattern = head + "(?" + flag[2] + ":" + tail + ")"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return re.compile(pattern)


def entropy(s: str) -> float:
    counts = Counter(s)
    return -sum(n / len(s) * math.log2(n / len(s)) for n in counts.values()) if s else 0.0


@lru_cache(maxsize=1)
def rules() -> list[dict]:
    out = []
    for r in tomllib.loads(RULES_FILE.read_text())["rules"]:
        if "regex" not in r:
            continue
        try:
            allow = [_compile(x) for a in r.get("allowlists", []) for x in a.get("regexes", [])]
            out.append({"id": r["id"], "regex": _compile(r["regex"]), "entropy": r.get("entropy", 0.0),
                        "keywords": [k.lower() for k in r.get("keywords", [])], "allow": allow,
                        "stopwords": [w for a in r.get("allowlists", []) for w in a.get("stopwords", [])]})
        except (re.error, Warning):
            SKIPPED.append(r["id"])
    return out


def find(text: str) -> list[tuple[int, int, str]]:
    """(start, end, rule id) of each credential found; the span is the secret itself when the rule captures it."""
    low = text.lower()
    spans = []
    for r in rules():
        if r["keywords"] and not any(k in low for k in r["keywords"]):
            continue
        for m in r["regex"].finditer(text):
            group = next((i for i in range(1, (m.lastindex or 0) + 1) if m.group(i)), 0)
            secret = m.group(group)
            if entropy(secret) < r["entropy"]:
                continue
            if any(a.search(secret) or a.search(m.group(0)) for a in r["allow"]):
                continue
            if any(w in secret.lower() for w in r["stopwords"]):
                continue
            spans.append((m.start(group), m.end(group), r["id"]))
    return spans
