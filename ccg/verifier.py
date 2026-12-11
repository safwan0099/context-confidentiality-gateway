"""Egress verifier: a last check on a payload before it leaves the trust boundary.

It reduces risk; it does not prove a payload is safe. It runs three checks:
1. no value the detectors found in the private context appears in the payload;
2. the payload does not quote the private context at length;
3. optionally, a local model lists the specifics it can read in the payload, and any that
   also occur in the private context fail the payload.
Reasons carry a type and a hash, never the value, so they can go in the audit log.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from .tokenizer import PATTERNS, TOKEN, Tokenizer, secret_spans, whole

SHINGLE = 12  # consecutive shared words that count as quoting the source
JUDGE_PROMPT = """List every specific value that appears in the TEXT below: company names, person names,
monetary amounts, account numbers, email addresses, phone numbers, project code names, reference codes and credentials.
Do not list generic terms, document section names or clause types. Reply with a JSON array of strings only.

TEXT:
"""


@dataclass
class Verdict:
    ok: bool = True
    reasons: list[dict] = field(default_factory=list)

    def fail(self, check: str, kind: str, value: str) -> None:
        self.ok = False
        self.reasons.append({"check": check, "type": kind, "sha256": hashlib.sha256(value.encode()).hexdigest()[:16]})


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _digits(text: str) -> str:
    return re.sub(r"[,\s]", "", text)


def verify(payload: str, private: str, tok: Tokenizer, judge=None) -> Verdict:
    """`tok` must already have masked `private`, so `tok.forward` holds every value found there."""
    v = Verdict()
    visible = TOKEN.sub(" ", payload)
    for value, token in tok.forward.items():
        if len(value) >= 3 and value not in tok.keep and whole(value).search(visible):
            v.fail("known_value", token.strip("[]").rsplit("_", 1)[0], value)
    for kind in ("EMAIL", "IBAN"):
        for m in PATTERNS[kind].finditer(visible):
            v.fail("pattern", kind, m.group(0))
    for a, b in secret_spans(visible):
        v.fail("pattern", "SECRET", visible[a:b])
    src = _words(private)
    shingles = {tuple(src[i:i + SHINGLE]) for i in range(len(src) - SHINGLE + 1)}
    out = _words(visible)
    for i in range(len(out) - SHINGLE + 1):
        if tuple(out[i:i + SHINGLE]) in shingles:
            v.fail("verbatim", "QUOTE", " ".join(out[i:i + SHINGLE]))
            break
    if judge is not None and v.ok:
        raw = judge.chat([{"role": "user", "content": JUDGE_PROMPT + visible}])
        m = re.search(r"\[.*\]", raw, re.S)
        try:
            items = json.loads(m.group(0)) if m else []
        except json.JSONDecodeError:
            items = []
        flat, flat_digits = " ".join(src), _digits(private)
        for item in items:
            item = str(item).strip()
            number = _digits(re.sub(r"[^\d,.\s]", "", item)).split(".")[0]
            named = len(_words(item)) >= 2 and " ".join(_words(item)) in flat and not _generic(item)
            if named or (len(number) >= 4 and number in flat_digits):
                v.fail("judge", "SPECIFIC", item)
    return v


GENERIC = re.compile(r"^(schedule|section|article|clause|exhibit|appendix|annex|part)\s+\w{1,4}$", re.I)


def _generic(item: str) -> bool:
    return bool(GENERIC.match(item.strip())) or item.lower() == item
