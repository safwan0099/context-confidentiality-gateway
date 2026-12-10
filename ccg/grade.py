"""Deterministic graders. Every score is in [0, 1]."""
from __future__ import annotations

import re

def norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s.lower())).strip()


def _f1(pred: list[str], gold: list[str]) -> float:
    if not pred or not gold:
        return 0.0
    gold_left, common = list(gold), 0
    for t in pred:
        if t in gold_left:
            gold_left.remove(t)
            common += 1
    if not common:
        return 0.0
    p, r = common / len(pred), common / len(gold)
    return 2 * p * r / (p + r)


def numbers(s: str) -> list[int]:
    out = []
    for m in re.findall(r"\d[\d,]*(?:\.\d+)?", s):
        try:
            out.append(int(round(float(m.replace(",", "")))))
        except ValueError:
            pass
    return out


def grade(task: dict, answer: str) -> float:
    kind, gold, a = task["kind"], task["gold"], norm(answer)
    if kind == "parties":
        hits = sum(norm(g) in a for g in gold)
        extra = max(0, len([l for l in answer.splitlines() if l.strip()]) - len(gold))
        return hits / (len(gold) + extra)
    if kind == "governing_law":
        return float(len(a.split()) <= 10 and any(_names(a, g) for g in gold))
    if kind == "clause_presence":
        first = a.split()[0] if a else ""
        return float(first == gold)
    if kind == "clause_extract":
        return max(_f1(a.split(), norm(g).split()) for g in gold)
    if kind == "schedule_calc":
        return float(gold in numbers(answer))
    if kind == "cross_doc":
        return float(norm(gold) in a)
    if kind == "summary":
        checks = [
            all(norm(p) in a for p in gold["parties"]),
            any(_names(a, g) for g in gold["governing_law"]),
            norm(gold["codename"]) in a,
            gold["instalment_amount"] in numbers(answer),
        ]
        return sum(checks) / len(checks)
    raise ValueError(kind)


# jurisdictions whose names contain another jurisdiction's name
LONGER = ["west virginia", "new mexico", "new england", "new south wales", "northern ireland", "south africa",
          "western australia", "south australia", "north korea", "south korea", "papua new guinea",
          "british columbia", "district of columbia"]


def _names(answer: str, jurisdiction: str) -> bool:
    """True if the answer names the jurisdiction itself, not a longer one such as West Virginia."""
    want = norm(jurisdiction)
    for longer in LONGER:
        if want in longer and want != longer:
            answer = answer.replace(longer, " ")
    return bool(re.search(r"\b" + re.escape(want) + r"\b", answer))
