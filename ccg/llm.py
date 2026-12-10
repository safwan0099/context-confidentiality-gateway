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
}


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
    extra: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _last: float = field(default=0.0, repr=False)

    def _key(self, messages, temperature) -> str:
        blob = json.dumps([self.provider, self.name, messages, temperature, self.extra], sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def chat(self, messages: list[dict], temperature: float = 0.0, outbound: list | None = None) -> str:
        if self.external and outbound is not None:
            outbound.append("\n\n".join(m["content"] for m in messages))
        path = self.cache_dir / (self._key(messages, temperature) + ".json")
        if path.exists():
            return json.loads(path.read_text())["text"]
        text = self._call(messages, temperature)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": self.name, "text": text}))
        return text

    def _call(self, messages, temperature) -> str:
        base, env = PROVIDERS[self.provider]
        base = self.base_url or base
        headers = {"Authorization": f"Bearer {os.environ[env]}"}
        body = {"model": self.name, "messages": messages, "temperature": temperature, **self.extra}
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        delay = 5.0
        for _ in range(8):
            with self._lock:
                wait = self.min_interval - (time.time() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.time()
            r = httpx.post(f"{base}/chat/completions", headers=headers, json=body, timeout=180)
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
            text = r.json()["choices"][0]["message"]["content"] or ""
            return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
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
        return self.reply(messages) if callable(self.reply) else self.reply
