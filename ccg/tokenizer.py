"""Reversible tokenisation: the off-the-shelf baseline.

Detection is deliberately not an oracle. It uses regexes plus, if installed,
Presidio's NER, because the point of the baseline is to measure what an ordinary
tokenising proxy misses.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

PATTERNS = {
    "EMAIL": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "IBAN": re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b"),
    "PHONE": re.compile(r"\+\d{9,14}\b|(?<![\w.,])\(?0\d{2,5}\)?[\s-]\d{3,4}[\s-]?\d{3,4}(?![\w.])"),
    "MONEY": re.compile(r"(?:USD|US\$|\$|GBP|£|EUR|€)\s?\d[\d,]*(?:\.\d+)?"),
}
NER_TYPES = {"PERSON": "PERSON", "ORGANIZATION": "ORG", "PHONE_NUMBER": "PHONE", "IBAN_CODE": "IBAN", "EMAIL_ADDRESS": "EMAIL"}
TOKEN = re.compile(r"\[\[([A-Z]+)_(\d+)\]\]")


def _presidio():
    try:
        from presidio_analyzer import AnalyzerEngine
        from presidio_analyzer.nlp_engine import NlpEngineProvider
    except ImportError:
        return None
    provider = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": "en_core_web_lg"}]})
    return AnalyzerEngine(nlp_engine=provider.create_engine())


@dataclass
class Tokenizer:
    """Session-scoped: the same value always maps to the same token, and the map never leaves."""
    use_ner: bool = True
    forward: dict = field(default_factory=dict)
    reverse: dict = field(default_factory=dict)
    _engine: object = field(default=None, repr=False)
    _engine_loaded: bool = field(default=False, repr=False)

    def _token(self, kind: str, value: str) -> str:
        if value not in self.forward:
            tok = f"[[{kind}_{len(self.forward) + 1}]]"
            self.forward[value] = tok
            self.reverse[tok] = value
        return self.forward[value]

    def _spans(self, text: str) -> list[tuple[int, int, str]]:
        spans = [(m.start(), m.end(), kind) for kind, rx in PATTERNS.items() for m in rx.finditer(text)]
        if self.use_ner:
            if not self._engine_loaded:
                self._engine, self._engine_loaded = _presidio(), True
            if self._engine is not None:
                for r in self._engine.analyze(text=text, language="en", entities=list(NER_TYPES)):
                    if r.score >= 0.5:
                        spans.append((r.start, r.end, NER_TYPES[r.entity_type]))
        spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
        out, end = [], -1
        for s in spans:
            if s[0] >= end:
                out.append(s)
                end = s[1]
        return out

    def mask(self, text: str) -> str:
        # values already known in this session are masked wherever they recur
        for value in sorted(self.forward, key=len, reverse=True):
            text = text.replace(value, self.forward[value])
        parts, pos = [], 0
        for start, end, kind in self._spans(text):
            if TOKEN.search(text[max(0, start - 2):end + 2]):
                continue
            parts.append(text[pos:start])
            parts.append(self._token(kind, text[start:end]))
            pos = end
        parts.append(text[pos:])
        return "".join(parts)

    def unmask(self, text: str) -> str:
        return TOKEN.sub(lambda m: self.reverse.get(m.group(0), m.group(0)), text)
