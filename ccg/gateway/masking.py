"""Masking and restoring OpenAI-format chat payloads, including tool calls and streams."""
from __future__ import annotations

import copy
import json
import re

from ..tokenizer import TOKEN, Tokenizer

# a tail that could still grow into a [[TYPE_N]] token
PARTIAL = re.compile(r"\[(\[([A-Z]+(_(\d+(\])?)?)?)?)?$")


def texts(body: dict) -> list[str]:
    """Every piece of message text in a request, in order."""
    out = []
    for m in body.get("messages", []):
        c = m.get("content")
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list):
            out += [p["text"] for p in c if isinstance(p, dict) and isinstance(p.get("text"), str)]
        out += [_args(tc)[0].get(_args(tc)[1]) or "" for tc in m.get("tool_calls") or []]
    # tool definitions leave with the request too, so policy and verifier must see them
    out += [json.dumps(t, sort_keys=True) for t in body.get("tools") or []]
    out += _strings(body.get("response_format"))  # a response schema leaves too
    return out


def _strings(node) -> list[str]:
    """Keys and string values of a JSON structure, unescaped so the detectors read them as written."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for k, v in node.items() for s in [str(k), *_strings(v)]]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


def _args(call: dict) -> tuple[dict, str]:
    """Where a tool call keeps its text: function.arguments, or custom.input for a custom tool."""
    if isinstance(call.get("function"), dict):
        return call["function"], "arguments"
    return (call["custom"], "input") if isinstance(call.get("custom"), dict) else ({}, "arguments")


def has_media(body: dict) -> bool:
    """True when a message carries a part that is not text, such as an image."""
    return any(not (isinstance(p, dict) and p.get("type") == "text")
               for m in body.get("messages", []) if isinstance(m.get("content"), list) for p in m["content"])


def map_texts(body: dict, fn) -> dict:
    body = copy.deepcopy(body)
    for m in body.get("messages", []):
        c = m.get("content")
        if isinstance(c, str):
            m["content"] = fn(c)
        elif isinstance(c, list):
            for p in c:
                if isinstance(p, dict) and isinstance(p.get("text"), str):
                    p["text"] = fn(p["text"])
        for tc in m.get("tool_calls") or []:
            holder, key = _args(tc)
            if holder.get(key):
                holder[key] = fn(holder[key])
    for t in body.get("tools") or []:
        f = t.get("function") if isinstance(t, dict) else None
        if isinstance(f, dict):
            _descriptions(f, fn)
    return body


def _descriptions(node, fn) -> None:
    """Apply `fn` to every description in a tool definition, including those of its parameters."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "description" and isinstance(v, str):
                node[k] = fn(v)
            elif k == "properties" and isinstance(v, dict):  # its keys are parameter names, not schema keywords
                for schema in v.values():
                    _descriptions(schema, fn)
            elif k not in ("enum", "const", "default", "examples"):  # allowed values are data, not documentation
                _descriptions(v, fn)
    elif isinstance(node, list):
        for v in node:
            _descriptions(v, fn)


def _identifiers(body: dict) -> set[str]:
    """Tool names, parameter names and the fixed values a parameter allows. They cannot be masked without breaking the call, and the client application
    defines them, so a detector hit on one is not treated as a private value."""
    out = set()

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "properties" and isinstance(v, dict):
                    out.update(map(str, v))
                elif k == "enum" and isinstance(v, list):
                    out.update(x for x in v if isinstance(x, str))
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for t in body.get("tools") or []:
        f = t.get("function") if isinstance(t, dict) else None
        if isinstance(f, dict):
            out.add(str(f.get("name")))
            walk(f.get("parameters"))
    return out


def mask_request(body: dict, tok: Tokenizer) -> dict:
    tok.keep = _identifiers(body)  # this request's tools only, so a tool dropped later keeps no exemption
    # the second pass masks a value in the texts that came before the one where it was first detected
    return map_texts(map_texts(body, tok.mask), tok.sweep)


def _restore(tok: Tokenizer, in_json: bool):
    def sub(m: re.Match) -> str:
        value = tok.reverse.get(m.group(0), m.group(0))
        return json.dumps(value)[1:-1] if in_json else value
    return sub


def unmask_text(text: str, tok: Tokenizer, in_json: bool = False) -> str:
    return TOKEN.sub(_restore(tok, in_json), text)


def unmask_message(message: dict, tok: Tokenizer) -> dict:
    message = copy.deepcopy(message)
    if isinstance(message.get("content"), str):
        message["content"] = unmask_text(message["content"], tok)
    for tc in message.get("tool_calls") or []:
        holder, key = _args(tc)
        if holder.get(key):  # function arguments are JSON, a custom tool's input is plain text
            holder[key] = unmask_text(holder[key], tok, in_json=key == "arguments")
    return message


class StreamUnmasker:
    """Restores tokens in a text stream, holding back a tail that may be an unfinished token."""

    def __init__(self, tok: Tokenizer, in_json: bool = False):
        self.tok, self.in_json, self.buf = tok, in_json, ""

    def feed(self, text: str) -> str:
        self.buf = unmask_text(self.buf + text, self.tok, self.in_json)
        m = PARTIAL.search(self.buf)
        cut = m.start() if m else len(self.buf)
        out, self.buf = self.buf[:cut], self.buf[cut:]
        return out

    def flush(self) -> str:
        out, self.buf = self.buf, ""
        return out


async def unmask_stream(chunks, tok: Tokenizer):
    """Wraps a stream of OpenAI chunk dicts, restoring tokens in content and tool-call arguments."""
    content: dict[int, StreamUnmasker] = {}
    args: dict[tuple[int, int], StreamUnmasker] = {}

    def drain(idx: int) -> dict:
        delta = {}
        if idx in content and (rest := content[idx].flush()):
            delta["content"] = rest
        calls = [{"index": t, "function": {"arguments": rest}}
                 for (i, t), um in args.items() if i == idx and (rest := um.flush())]
        if calls:
            delta["tool_calls"] = calls
        return delta

    last = None
    async for chunk in chunks:
        last = chunk
        for choice in chunk.get("choices", []):
            idx, delta = choice.get("index", 0), choice.get("delta") or {}
            if isinstance(delta.get("content"), str):
                delta["content"] = content.setdefault(idx, StreamUnmasker(tok)).feed(delta["content"])
            for tc in delta.get("tool_calls") or []:
                fn = tc.get("function") or {}
                if isinstance(fn.get("arguments"), str):
                    um = args.setdefault((idx, tc.get("index", 0)), StreamUnmasker(tok, in_json=True))
                    fn["arguments"] = um.feed(fn["arguments"])
            if choice.get("finish_reason"):
                rest = drain(idx)
                if rest:
                    yield {**chunk, "choices": [{"index": idx, "delta": rest, "finish_reason": None}]}
        yield chunk
    # a stream that ended without a finish_reason may still hold text
    for idx in set(content) | {i for i, _ in args}:
        rest = drain(idx)
        if rest and last is not None:
            yield {**last, "choices": [{"index": idx, "delta": rest, "finish_reason": None}]}
