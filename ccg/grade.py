"""Deterministic graders. Every score is in [0, 1]."""
from __future__ import annotations

import re

STOP = {"the", "of", "state", "commonwealth", "laws", "law", "and", "province", "republic", "in", "a"}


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
        words = [w for w in a.split() if w not in STOP]
        if not words or len(words) > 8:
            return 0.0
        return float(any(all(w in norm(g).split() for w in words) for g in gold))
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
            any(w in a for g in gold["governing_law"] for w in _jurisdiction_words(g)),
            norm(gold["codename"]) in a,
            gold["instalment_amount"] in numbers(answer),
        ]
        return sum(checks) / len(checks)
    raise ValueError(kind)


def _jurisdiction_words(clause: str) -> list[str]:
    m = re.findall(r"(?:State|Commonwealth|Province|laws) of (?:the )?([A-Z][a-z]+(?: [A-Z][a-z]+)?)", clause)
    return [norm(x) for x in m] or [norm(clause)]
