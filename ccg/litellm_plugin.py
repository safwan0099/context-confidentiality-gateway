"""The gateway's routes as a LiteLLM proxy callback, for teams that already run LiteLLM.

In the proxy config:

    litellm_settings:
      callbacks: ccg.litellm_plugin.hook

and point $CCG_CONFIG at a YAML file with `policy`, `use_ner`, `audit_log`, `session_ttl_seconds` (as in
gateway.yaml) and `private_model`, the LiteLLM model name of the model inside the trust boundary.

Per request the hook blocks it (403), leaves it for the requested model (pass), masks it and restores the
answer (token), or swaps the model for `private_model` (private). The label comes from `metadata.ccg_label`
or the `x-ccg-label` header, the session from `metadata.ccg_session` or `x-ccg-session`.

It covers chat completions only. Every other call type (the Anthropic messages route, responses, embeddings,
moderation, images, audio and the rest) is refused unless `allow_other_calls: true`, because the hook cannot
inspect it.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import time
import uuid
from pathlib import Path

import yaml
from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger
from litellm.types.utils import ModelResponseStream

from .gateway.masking import has_media, mask_request, texts, unmask_message, unmask_stream
from .gateway.policy import decide, load_policy
from .tokenizer import Tokenizer
from .verifier import verify

CHAT = ("completion", "acompletion")


class ConfidentialityHook(CustomLogger):
    def __init__(self, cfg: dict | None = None):
        super().__init__()
        if cfg is None:
            path = os.environ.get("CCG_CONFIG")
            if not path:
                raise RuntimeError("set $CCG_CONFIG to the confidentiality config file")
            cfg = yaml.safe_load(Path(path).read_text())
        if not cfg.get("private_model"):
            raise RuntimeError("the confidentiality config needs private_model")
        self.cfg = cfg
        self.policy = load_policy(cfg.get("policy", {}))
        self.use_ner = cfg.get("use_ner", True)
        need = "gliner" if self.use_ner == "gliner" else "presidio_analyzer" if self.use_ner else None
        if need and importlib.util.find_spec(need) is None:  # never mask without names silently
            raise RuntimeError(f"use_ner is {self.use_ner!r} but {need} is not installed; "
                               "install the matching extra or set use_ner: false")
        self.session_ttl = cfg.get("session_ttl_seconds", 3600)
        self.audit_path = Path(cfg.get("audit_log", "audit.jsonl"))
        self.audit_lock = asyncio.Lock()
        self.sessions: dict[str, tuple[Tokenizer, float]] = {}
        self.calls: dict[str, tuple[Tokenizer, float]] = {}  # token maps of requests in flight

    def _tokenizer(self, session: str | None) -> Tokenizer:
        now = time.time()
        for store in (self.sessions, self.calls):
            for key in [k for k, (_, used) in store.items() if now - used > self.session_ttl]:
                del store[key]
        if session is None:
            return Tokenizer(use_ner=self.use_ner)
        tok = self.sessions.get(session, (Tokenizer(use_ner=self.use_ner), now))[0]
        self.sessions[session] = (tok, now)
        return tok

    async def _audit(self, record: dict) -> None:
        async with self.audit_lock:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a") as f:
                f.write(json.dumps(record) + "\n")

    async def async_pre_call_hook(self, user_api_key_dict, cache, data: dict, call_type):
        if call_type not in CHAT:
            if not self.cfg.get("allow_other_calls"):
                raise HTTPException(403, {"error": f"{call_type} is not inspected by the confidentiality policy; "
                                                   "use chat completions"})
            return data
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        meta.pop("ccg_call", None)  # ours to set, never the caller's
        headers = (data.get("proxy_server_request") or {}).get("headers") or {}
        label = headers.get("x-ccg-label") or meta.get("ccg_label")
        session = headers.get("x-ccg-session") or meta.get("ccg_session")
        if session:  # a session belongs to the key that opened it
            caller = getattr(user_api_key_dict, "token", None) or getattr(user_api_key_dict, "api_key", None) or ""
            session = hashlib.sha256(str(caller).encode()).hexdigest()[:12] + ":" + str(session)
        all_text = "\n\n".join(texts(data))
        decision = decide(all_text, str(label).lower() if label else None, self.policy)
        if label is None and has_media(data):  # images cannot be inspected
            decision.at_least("private", "media")
        record = {"id": uuid.uuid4().hex, "ts": round(time.time(), 3), "endpoint": "litellm", "session": session,
                  "label": decision.label, "decided_route": decision.route, "route": decision.route,
                  "reasons": list(decision.reasons), "stream": bool(data.get("stream")),
                  "outbound_chars": 0, "outbound_sha256": None}

        def sent(payload: str) -> None:
            record["outbound_chars"] = len(payload)
            record["outbound_sha256"] = hashlib.sha256(payload.encode()).hexdigest()

        if decision.route == "block":
            await self._audit({**record, "status": 403})
            raise HTTPException(403, {"error": "This request is blocked by the confidentiality policy."})
        if decision.route == "token":
            tok = self._tokenizer(session)
            # only the parts that are masked are copied; proxy metadata can hold objects that cannot be
            parts = {k: data[k] for k in ("messages", "tools", "response_format") if k in data}
            masked = await asyncio.to_thread(mask_request, parts, tok)
            payload = "\n\n".join(texts(masked))
            verdict = verify(payload, "", tok)
            record["tokens"] = len(tok.forward)
            record["verifier"] = {"ok": verdict.ok, "reasons": verdict.reasons}
            if verdict.ok:
                sent(payload)
                data["messages"] = masked["messages"]
                if "tools" in masked:
                    data["tools"] = masked["tools"]
                data["metadata"] = {**meta, "ccg_call": record["id"]}  # proxy metadata is not sent upstream
                self.calls[record["id"]] = (tok, time.time())
            else:
                record["route"] = "private"
                record["reasons"].append("verifier_failed")
        elif decision.route == "pass":
            sent(all_text)
        if record["route"] == "private":
            data["model"] = self.cfg["private_model"]
        await self._audit(record)
        return data

    def _tok(self, data: dict) -> Tokenizer | None:
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        held = self.calls.pop(str(meta.get("ccg_call", "")), None)
        return held[0] if held else None

    async def async_post_call_success_hook(self, data: dict, user_api_key_dict, response):
        tok = self._tok(data)
        if tok is None:
            return response
        for choice in getattr(response, "choices", None) or []:
            restored = unmask_message(choice.message.model_dump(), tok)
            choice.message.content = restored.get("content")
            for call, new in zip(choice.message.tool_calls or [], restored.get("tool_calls") or []):
                if getattr(call, "function", None) is not None and isinstance(new.get("function"), dict):
                    call.function.arguments = new["function"]["arguments"]
                elif getattr(call, "custom", None) is not None and isinstance(new.get("custom"), dict):
                    call.custom.input = new["custom"]["input"]
        return response

    async def async_post_call_failure_hook(self, request_data: dict, original_exception, user_api_key_dict,
                                           traceback_str=None):
        self._tok(request_data)

    async def async_post_call_streaming_iterator_hook(self, user_api_key_dict, response, request_data: dict):
        tok = self._tok(request_data)
        if tok is None:
            async for chunk in response:
                yield chunk
            return

        async def dicts():
            async for chunk in response:
                yield chunk.model_dump() if hasattr(chunk, "model_dump") else chunk

        async for chunk in unmask_stream(dicts(), tok):
            yield ModelResponseStream(**chunk)


def __getattr__(name: str):
    """`hook` is built on first use, so importing this module needs no config."""
    if name == "hook":
        globals()["hook"] = ConfidentialityHook()
        return globals()["hook"]
    raise AttributeError(name)
