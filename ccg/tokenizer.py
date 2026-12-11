"""Reversible tokenisation: the off-the-shelf baseline.

Detection is deliberately not an oracle. It uses regexes plus, if installed,
Presidio's NER, because the point of the baseline is to measure what an ordinary
tokenising proxy misses.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache

from . import secrets

PATTERNS = {
    "EMAIL": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "IBAN": re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b"),
    "PHONE": re.compile(r"(?<![\w.,-])(?:\+\d{1,3}\s?(?:\(0\))?\s?\d{2,5}|\(?0\d{2,5}\)?)[\s-]?\d{3,4}[\s-]?\d{3,4}(?!\w)"),
    "MONEY": re.compile(r"(?:USD|US\$|\$|GBP|£|EUR|€)\s?\d[\d,]*(?:\.\d+)?"),
    # credentials: private key blocks and the common provider key shapes
    "SECRET": re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"
        r"|\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}\b|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}\b"
        r"|\bxox[baprs]-[A-Za-z0-9-]{10,}\b|\bAIza[0-9A-Za-z_-]{30,}\b|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}",
        re.S),
    # reference codes such as ABC-1234-XY or KEY-QXZRTPLM: hyphen-joined upper-case groups that hold a digit
    # or a run of four consonants, which ordinary hyphenated words do not
    # internal hosts and private addresses. A bare `threading.local` is code, not a host, so a name
    # needs a digit or hyphen, or to sit in a URL or string
    "HOST": re.compile(
        r"(?:(?<=//)|(?<=@)|(?<=[\"'])|\b(?=[\w.-]*[\d-]))(?<![\w.-])[A-Za-z0-9](?:[\w-]*\.)+(?:internal|corp|local|lan)\b(?![\w(]|\.\w|-\w)"
        r"|(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d]|\.\d)"),
    "CODE": re.compile(r"\b(?=[A-Z0-9-]*(?:\d|[B-DF-HJ-NP-TV-Z]{4}))[A-Z0-9]{2,}(?:-[A-Z0-9]{2,})+\b"),
}
# a quoted literal assigned to a name holding a credential word, unless the name ends in a word that
# describes the credential rather than holding it (TOKEN_TYPE = "Bearer", token_url = "..."). The
# values of the fetch option `credentials` are not secrets either. A heuristic: it errs towards masking. Group 1 is the literal
ASSIGNED_SECRET = re.compile(
    r"(?i)(?:password|passwd|pwd|secret|token|api[_-]?key|credential)\w*"
    r"(?<!type)(?<!url)(?<!uri)(?<!field)(?<!name)(?<!header)(?<!file)(?<!path)(?<!endpoint)(?<!prefix)(?<!param)"
    r"(?<!label)(?<!length)(?<!policy)(?<!hint)[\"']?\s*[:=]\s*[\"'](?!(?:include|same-origin)[\"'])([^\"'\s]{6,})[\"']")
NER_TYPES = {"PERSON": "PERSON", "ORGANIZATION": "ORG", "PHONE_NUMBER": "PHONE", "IBAN_CODE": "IBAN", "EMAIL_ADDRESS": "EMAIL"}


def secret_spans(text: str) -> list[tuple[int, int]]:
    """Credentials: the built-in shapes plus the Gitleaks rule set."""
    return ([m.span() for m in PATTERNS["SECRET"].finditer(text)] + [m.span(1) for m in ASSIGNED_SECRET.finditer(text)]
            + [(a, b) for a, b, _ in secrets.find(text)])


TOKEN = re.compile(r"\[\[([A-Z]+)_(\d+)\]\]")


@lru_cache(maxsize=1)
def _presidio():
    try:
        from presidio_analyzer import AnalyzerEngine
        from presidio_analyzer.nlp_engine import NlpEngineProvider
    except ImportError:
        return None
    provider = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": "en_core_web_lg"}]})
    return AnalyzerEngine(nlp_engine=provider.create_engine())


GLINER_LABELS = {"person": "PERSON", "company": "ORG", "organization": "ORG", "project code name": "CODENAME"}


@lru_cache(maxsize=1)
def _gliner():
    try:
        from gliner import GLiNER
    except ImportError as e:  # chosen explicitly, so never fall back to masking no names
        raise RuntimeError('use_ner is "gliner" but GLiNER is not installed: pip install ".[gliner]"') from e
    return GLiNER.from_pretrained(os.environ.get("CCG_GLINER_MODEL", "urchade/gliner_medium-v2.1"))


def _gliner_spans(text: str) -> list[tuple[int, int, str]]:
    """GLiNER reads at most 384 words and punctuation marks at a time and drops the rest, so the text
    goes through in overlapping windows counted in those units."""
    units = [m.start() for m in re.finditer(r"\w+(?:[-_]\w+)*|\S", text)]
    if not units:
        return []
    size, step = 300, 250
    bounds = [(units[i], units[i + size] if i + size < len(units) else len(text))
              for i in range(0, max(1, len(units) - (size - step)), step)]
    found = _gliner().batch_predict_entities([text[a:b] for a, b in bounds], list(GLINER_LABELS), threshold=0.5)
    return [(a + e["start"], a + e["end"], GLINER_LABELS[e["label"]]) for (a, _), ents in zip(bounds, found) for e in ents]


@lru_cache(maxsize=4096)
def whole(value: str) -> re.Pattern:
    """Where `value` occurs. A value of up to four characters only counts as a whole word, so that `max` is
    not found in `maximum`; a longer one counts anywhere, including inside a longer identifier."""
    if len(value) > 4:  # but a number is not found inside a longer number: $1000 is not part of $10000
        before = r"(?<![0-9])" if value[0].isdigit() else ""
        after = r"(?![0-9]|[,.][0-9])" if value[-1].isdigit() else ""
        return re.compile(before + re.escape(value) + after)
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])")


@dataclass
class Tokenizer:
    """Session-scoped: the same value always maps to the same token, and the map never leaves."""
    use_ner: bool | str = True  # True: Presidio with spaCy; "gliner": GLiNER; False: patterns only
    forward: dict = field(default_factory=dict)
    reverse: dict = field(default_factory=dict)
    keep: set = field(default_factory=set)  # strings never tokenised, such as the names of the caller's tools

    def _token(self, kind: str, value: str) -> str:
        if value not in self.forward:
            tok = f"[[{kind}_{len(self.forward) + 1}]]"
            self.forward[value] = tok
            self.reverse[tok] = value
        return self.forward[value]

    def _spans(self, text: str) -> list[tuple[int, int, str]]:
        spans = [(m.start(), m.end(), kind) for kind, rx in PATTERNS.items() for m in rx.finditer(text)]
        spans += [(*m.span(1), "SECRET") for m in ASSIGNED_SECRET.finditer(text)]
        spans += [(a, b, "SECRET") for a, b, _ in secrets.find(text)]
        if self.use_ner == "gliner":
            spans += _gliner_spans(text)
        elif self.use_ner:
            engine = _presidio()
            if engine is not None:
                for r in engine.analyze(text=text, language="en", entities=list(NER_TYPES)):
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
        text = self.sweep(text)
        parts, pos = [], 0
        for start, end, kind in self._spans(text):
            if TOKEN.search(text[max(0, start - 2):end + 2]) or text[start:end] in self.keep:
                continue
            parts.append(text[pos:start])
            parts.append(self._token(kind, text[start:end]))
            pos = end
        parts.append(text[pos:])
        return "".join(parts)

    def sweep(self, text: str) -> str:
        """Mask the values already known in this session wherever they recur."""
        known = sorted((v for v in self.forward if v not in self.keep), key=len, reverse=True)
        parts = re.split(r"(\[\[[A-Z]+_\d+\]\])", text)  # odd parts are tokens already placed
        for i in range(0, len(parts), 2):
            for value in known:
                if value in parts[i]:
                    parts[i] = whole(value).sub(lambda _: self.forward[value], parts[i])
        return "".join(parts)

    def unmask(self, text: str) -> str:
        return TOKEN.sub(lambda m: self.reverse.get(m.group(0), m.group(0)), text)
