"""Surrogate masking: a private value is replaced by a realistic stand-in of the same kind and shape instead
of a placeholder, and swapped back in the reply. The external model then reads fluent text and working code.

Detection is the tokeniser's, optionally extended by a local model that lists what it considers confidential.
Stand-ins are derived from the value and a per-session key, so a session is consistent and nothing is stored
beyond the map.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import secrets as _secrets
from dataclasses import dataclass, field

from .tokenizer import PATTERNS, TOKEN, Tokenizer

FIRST = ["Anna", "Marcus", "Priya", "Tomas", "Leila", "Henrik", "Naomi", "Victor", "Ines", "Callum", "Mei", "Rafael",
         "Sofia", "Dmitri", "Greta", "Omar", "Elena", "Jonas", "Amara", "Felix"]
LAST = ["Lindqvist", "Okafor", "Marchetti", "Brennan", "Kowalski", "Tanaka", "Ferreira", "Novak", "Hartley",
        "Castellanos", "Petrov", "Sandberg", "Mwangi", "Delacroix", "Rahman", "Whitlock", "Jovanovic", "Aldana",
        "Stroud", "Vance"]
WORDS = ["Harbor", "Quartz", "Meadow", "Cobalt", "Lantern", "Juniper", "Summit", "Ember", "Willow", "Granite",
         "Falcon", "Cedar", "Mosaic", "Orchid", "Pioneer", "Radiant", "Sable", "Topaz", "Vertex", "Zenith",
         "Atlas", "Birch", "Coral", "Dune", "Fjord", "Glacier", "Heron", "Indigo", "Kestrel", "Maple"]
SECTORS = ["Holdings", "Systems", "Partners", "Energy", "Logistics", "Biotech", "Capital", "Networks", "Foods", "Media"]
SUFFIX = re.compile(r"\s(Ltd\.?|Limited|Inc\.?|LLC|L\.L\.C\.|Corp\.?|Corporation|PLC|plc|GmbH|S\.A\.|Co\.?|LLP|LP)$")
NAME = re.compile(r"[A-Z][A-Za-z&.'-]*(?: +[A-Za-z&.'-]+)*")
IDENT = re.compile(r"[a-z_][a-z0-9_]*|[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]*")
CODE = re.compile(r"[()\[\]{}=<>]")
NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
STOP = {"the", "of", "and", "a", "an", "in", "for", "to", "by", "on", "or"}
DETECT_PROMPT = """List the confidential specifics in the TEXT below, copied exactly as written: names of people,
companies, customers and projects, project code names, internal host names, credentials, account numbers, and
proprietary numeric constants or commercial figures. Do not list generic terms, programming keywords, function or
variable names, clause headings or ordinary small numbers. Reply with a JSON array of strings only.

TEXT:
"""


@dataclass
class Surrogate:
    use_ner: bool | str = True
    detector: object = None  # a local model that lists further confidential values, or None
    key: str = field(default_factory=lambda: _secrets.token_hex(8))
    tok: Tokenizer = None
    fake: dict = field(default_factory=dict)   # real -> stand-in
    real: dict = field(default_factory=dict)   # stand-in (and its plain-digit form) -> real
    figures: set = field(default_factory=set)  # real values that are amounts, rates or constants
    seen: str = ""                             # everything masked so far
    word: dict = field(default_factory=dict)   # real word -> stand-in word, inside phrases
    back: dict = field(default_factory=dict)   # stand-in word -> real word

    def __post_init__(self):
        self.tok = self.tok or Tokenizer(use_ner=self.use_ner)

    def _rng(self, value: str) -> random.Random:
        return random.Random(hashlib.sha256((self.key + value).encode()).digest())

    def _shape(self, value: str, rng: random.Random) -> str:
        """Keep the layout: a digit becomes a digit, a letter a letter of the same case."""
        out = []
        for ch in value:
            if ch.isdigit():
                out.append(rng.choice("0123456789"))
            elif ch.isalpha() and ch.isascii():
                out.append(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ" if ch.isupper() else "abcdefghjkmnpqrstuvwxyz"))
            else:
                out.append(ch)
        return "".join(out)

    def _number(self, text: str, rng: random.Random) -> str:
        """A different number of the same length, keeping trailing zeros so a round figure stays round."""
        digits = [i for i, ch in enumerate(text) if ch.isdigit()]
        body = "".join(text[i] for i in digits)
        keep = len(body) - len(body.rstrip("0")) if "." not in text else 0
        live = len(body) - keep
        new = rng.choice("123456789") + "".join(rng.choice("0123456789") for _ in range(live - 1)) if live else ""
        if len(body) == 1:  # a lone digit gets two, so that it can be told from a literal when swapping back
            return text.replace(body, str(rng.randint(11, 99)))
        if live and new[-1] == "0":
            new = new[:-1] + rng.choice("123456789")
        new += "0" * keep
        out = list(text)
        for i, d in zip(digits, new):
            out[i] = d
        return "".join(out)

    def _words(self, value: str, attempt: int) -> str:
        """Swap each capitalised word for another, the same one every time, so `the Joint Venture` and
        `Joint Venture` stay recognisably the same thing. Lower-case words are ordinary language and stay."""
        def word(m):
            w = m.group(0)
            if w.isdigit() or (w.isupper() and len(w) > 1):
                return self._shape(w, self._rng(w + "\0" * attempt))
            if not w[0].isupper() or w.lower() in STOP:
                return w
            if w not in self.word:
                rng, pool = self._rng(w), [x for x in WORDS if x not in self.back and x != w]
                new = rng.choice(pool) if pool else rng.choice(WORDS) + rng.choice(WORDS).lower()
                while new in self.back:
                    new += rng.choice(WORDS).lower()
                self.word[w], self.back[new] = new, w
            return self.word[w]
        return re.sub(r"[A-Za-z]+|\d+", word, value)

    def _make(self, kind: str, value: str, attempt: int = 0) -> str:
        rng = self._rng(value + "\0" * attempt)
        if kind in ("PERSON", "ORG") and not NAME.fullmatch(value):
            kind = "TERM"  # the name detector also fires on phrases and reference codes
        if kind == "PERSON":
            return f"{rng.choice(FIRST)} {rng.choice(LAST)}" if " " in value.strip() else rng.choice(LAST)
        if kind == "ORG":
            m = SUFFIX.search(value)
            return f"{rng.choice(LAST)} {rng.choice(SECTORS)}{m.group(0)}" if m else self._words(value, attempt)
        if kind == "EMAIL":
            return f"{rng.choice(FIRST)}.{rng.choice(LAST)}@{rng.choice(WORDS)}.example".lower()
        if kind == "MONEY":
            m = re.match(r"\D*", value)
            return m.group(0) + self._number(value[m.end():], rng)
        if kind == "HOST":
            if re.fullmatch(r"[\d.]+", value):
                return "10." + ".".join(str(rng.randint(1, 250)) for _ in range(3))
            labels = value.split(".")
            return ".".join([f"{rng.choice(WORDS).lower()}-{rng.randint(10, 99)}"]
                            + [rng.choice(WORDS).lower() for _ in labels[1:-1]] + labels[-1:])
        if kind == "SECRET":
            m = re.match(r"[A-Za-z]{2,5}[_-](?:live|test|prod)?[_-]?", value)
            head = m.group(0) if m and len(value) - m.end() >= 8 else ""
            return head + self._shape(value[len(head):], rng)
        if kind == "TERM":
            m = re.fullmatch(r"([\d.,]*\d)( ?%| percent| per cent)?", value)
            if m:
                return self._number(m.group(1), rng) + (m.group(2) or "")
            return self._words(value, attempt) if " " in value.strip() else self._shape(value, rng)
        return self._shape(value, rng)

    def _taken(self, standin: str) -> bool:
        """Whether a number in the stand-in already stands in the material as an ordinary figure: a program
        that uses both could not be told which one to swap back."""
        return any(re.search(rf"(?<![\d.,]){re.escape(n)}(?![\d]|[.,]\d)", self.seen) for n in NUMBER.findall(standin))

    def _standin(self, kind: str, value: str) -> str:
        if value not in self.fake:
            if kind in ("PERSON", "ORG", "TERM") and IDENT.fullmatch(value):
                return value  # a code identifier: renaming it protects nothing and breaks the code
            if kind in ("PERSON", "ORG") and CODE.search(value):
                # the name detector ran past the name: `Ann Lee <ann@x.com` or `quote(284`
                m = PATTERNS["EMAIL"].search(value)
                if not m:
                    return value
                head = value[:m.start()].rstrip(" <(")
                s = ((self._standin(kind, head) if head else "") + value[len(head):m.start()]
                     + self._standin("EMAIL", m.group(0)) + value[m.end():])
                self.fake[value], self.real[s] = s, value
                return s
            s = value
            for attempt in range(20):
                s = self._make(kind, value, attempt)
                if s != value and s not in self.real and s not in self.fake and not self._taken(s):
                    break
            else:
                s = f"{self._shape(value, self._rng(value))}-{len(self.fake)}"
            self.fake[value] = s
            self.real[s] = value
            if kind == "MONEY" or (kind == "TERM" and re.fullmatch(r"[\d.,]+(?: ?%| percent| per cent)?", value)):
                self.figures.add(value)
            if kind == "PERSON" and " " in s and " " in value.strip():  # "Mr Tanaka" for "Priya Tanaka"
                self.real.setdefault(s.split()[-1], value.split()[-1])
            plain, plain_real = re.sub(r"(?<=\d),(?=\d)", "", s), re.sub(r"(?<=\d),(?=\d)", "", value)
            for a, b in ((plain, plain_real), (re.sub(r"^\D+", "", plain), re.sub(r"^\D+", "", plain_real))):
                if a != s and len(a) >= 4:  # a model often writes USD 612,000 as 612000
                    self.real.setdefault(a, b)
        return self.fake[value]

    def learn(self, text: str) -> None:
        """Register what the detectors find, then ask the local model which further values are confidential
        and treat each one found verbatim as known."""
        self.seen += "\n" + text
        self.tok.mask(text)
        if self.detector is None:
            return
        raw = self.detector.chat([{"role": "user", "content": DETECT_PROMPT + text}])
        m = re.search(r"\[.*\]", raw, re.S)
        try:
            items = json.loads(m.group(0)) if m else []
        except json.JSONDecodeError:
            items = []
        for item in items:
            item = str(item).strip().strip("\"'")
            if (len(item) >= 4 and item in text and item not in self.tok.forward and not TOKEN.search(item)
                    and not IDENT.fullmatch(item)):
                self.tok._token("TERM", item)

    def mask(self, text: str) -> str:
        self.seen += "\n" + text
        masked = self.tok.mask(text)
        return TOKEN.sub(lambda m: self._standin(m.group(1), self.tok.reverse[m.group(0)])
                         if m.group(0) in self.tok.reverse else m.group(0), masked)

    def _parts(self) -> dict:
        """Number by number: the model writes `19 percent` as 19 and `USD 318,000` as "318,000" in a program."""
        parts, clash = {}, set()
        for real, fake in self.fake.items():
            a, b = NUMBER.findall(fake), NUMBER.findall(real)
            if len(a) != len(b) or real not in self.figures:
                continue
            for x, y in zip(a, b):
                for x, y in ((x, y), (x.replace(",", ""), y.replace(",", ""))):
                    if x != y and len(x) > 1 and parts.setdefault(x, y) != y:  # one digit is too often a literal
                        clash.add(x)
        return {x: y for x, y in parts.items() if x not in clash and x not in self.real}

    def unmask(self, text: str, program: bool = False) -> str:
        """Put the real values back. In a program, also swap back the bare numbers inside each stand-in."""
        if not self.real:
            return text
        text = re.sub(r"(?<=\d)_(?=\d)", "", text)  # 612_000 in a program
        real = {**self._parts(), **self.real} if program else self.real
        rx = re.compile("|".join(r"(?<![\d,.])" * s[0].isdigit() + re.escape(s) + r"(?![\d]|[,.]\d)" * s[-1].isdigit()
                                 for s in sorted(real, key=len, reverse=True)))
        text = rx.sub(lambda m: real[m.group(0)], text)
        if self.back:  # a phrase the model shortened or reworded: put its words back one by one
            text = re.sub(r"\b(" + "|".join(sorted(self.back, key=len, reverse=True)) + r")\b",
                          lambda m: self.back[m.group(0)], text)
        return text
