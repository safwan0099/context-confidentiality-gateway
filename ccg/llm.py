"""Model clients. Every call is cached on disk and logged, and calls to the
external role are recorded as outbound payloads for the leak metrics."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

PROVIDERS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "aisa": ("https://api.aisa.one/v1", "AISA_API_KEY"),
    "ollama": ("http://localhost:11434/v1", None),
}
# every paid call appends its cost here; a call is refused once the total reaches CCG_BUDGET_USD
LEDGER = Path(".cache/spend.jsonl")
_LEDGER_LOCK = threading.Lock()
_RESERVED = [0.0]  # USD held by calls in flight


def spent() -> float:
    if not LEDGER.exists():
        return 0.0
    return sum(json.loads(line)["usd"] for line in LEDGER.read_text().splitlines() if line.strip())


class BudgetExhausted(RuntimeError):
    pass


# seconds of model time spent by the current thread, excluding rate-limit waits; cached calls replay theirs
METER = threading.local()


def _spend(seconds: float) -> None:
    METER.seconds = getattr(METER, "seconds", 0.0) + seconds


class QuotaExhausted(RuntimeError):
    pass


@dataclass
class Model:
    """An OpenAI-compatible chat model. `external=True` marks it as outside the trust boundary."""
    provider: str
    name: str
    external: bool
    min_interval: float = 0.0
    cache_dir: Path = Path(".cache/llm")
    base_url: str | None = None
    max_tokens: int | None = None
    price: tuple | None = None  # USD per million input and output tokens
    send_temperature: bool = True  # some hosted models reject the parameter
    extra: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _last: float = field(default=0.0, repr=False)

    def _key(self, messages, temperature) -> str:
        blob = json.dumps([self.provider, self.name, messages, temperature, self.extra], sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def chat(self, messages: list[dict], temperature: float = 0.0, outbound: list | None = None) -> str:
        if self.external and outbound is not None:
            outbound.append("\n\n".join(m["content"] for m in messages))
            METER.sent = getattr(METER, "sent", []) + [outbound[-1]]
        path = self.cache_dir / (self._key(messages, temperature) + ".json")
        if path.exists():
            hit = json.loads(path.read_text())
            _spend(hit.get("seconds", 0.0))
            return hit["text"]
        try:
            text, seconds = self._call(messages, temperature)
        except BudgetExhausted:  # refused before sending, so nothing left the boundary
            if self.external and outbound is not None:
                outbound.pop()
                METER.sent = METER.sent[:-1]
            raise
        _spend(seconds)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": self.name, "text": text, "seconds": round(seconds, 3)}))
        return text

    def _call(self, messages, temperature) -> tuple[str, float]:
        base, env = PROVIDERS[self.provider]
        base = self.base_url or base
        headers = {"Authorization": f"Bearer {os.environ[env]}"} if env else {}
        body = {"model": self.name, "messages": messages, **self.extra}
        if self.send_temperature:
            body["temperature"] = temperature
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        delay = 5.0
        for _ in range(8):
            with self._lock:
                wait = self.min_interval - (time.time() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.time()
            budget = float(os.environ.get("CCG_BUDGET_USD", "0"))
            # reserve a worst-case cost for this call so concurrent workers cannot overshoot the cap together
            hold = 0.0
            if self.price and budget:
                chars = sum(len(m["content"]) for m in messages)
                out_cap = self.max_tokens or self.extra.get("max_completion_tokens") or 4000
                hold = (chars / 3 * self.price[0] + out_cap * self.price[1]) / 1e6
                with _LEDGER_LOCK:
                    if spent() + _RESERVED[0] + hold > budget:
                        raise BudgetExhausted(f"spend cap of ${budget:.2f} reached")
                    _RESERVED[0] += hold
            t0 = time.time()
            try:
                r = httpx.post(f"{base}/chat/completions", headers=headers, json=body, timeout=600)
            finally:
                with _LEDGER_LOCK:
                    _RESERVED[0] -= hold
            seconds = time.time() - t0
            if r.status_code == 429 and "per day" in r.text.lower():
                raise QuotaExhausted(f"{self.provider}/{self.name}: daily quota exhausted")
            if r.status_code in (413, 429) and "too large" in r.text.lower():
                raise RuntimeError(f"{self.provider}/{self.name}: request too large: {r.text[:300]}")
            if r.status_code in (429, 500, 502, 503, 504):
                retry = r.headers.get("retry-after")
                time.sleep(min(float(retry), 90) if retry and retry.replace(".", "").isdigit() else delay)
                delay = min(delay * 2, 90)
                continue
            r.raise_for_status()
            if self.price:
                u = r.json().get("usage") or {}
                usd = (u.get("prompt_tokens", 0) * self.price[0] + u.get("completion_tokens", 0) * self.price[1]) / 1e6
                with _LEDGER_LOCK:
                    LEDGER.parent.mkdir(parents=True, exist_ok=True)
                    with LEDGER.open("a") as f:
                        f.write(json.dumps({"model": self.name, "usd": round(usd, 6), "in": u.get("prompt_tokens", 0),
                                            "out": u.get("completion_tokens", 0)}) + "\n")
            text = r.json()["choices"][0]["message"]["content"] or ""
            return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip(), seconds
        raise RuntimeError(f"{self.provider}/{self.name}: still rate-limited after retries")


@dataclass
class FakeModel:
    """Deterministic stand-in for tests and dry runs."""
    external: bool
    reply: object = "ok"
    name: str = "fake"

    def chat(self, messages, temperature: float = 0.0, outbound: list | None = None) -> str:
        if self.external and outbound is not None:
            outbound.append("\n\n".join(m["content"] for m in messages))
            METER.sent = getattr(METER, "sent", []) + [outbound[-1]]
        return self.reply(messages) if callable(self.reply) else self.reply
