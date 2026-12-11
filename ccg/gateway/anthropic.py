"""Translation between the Anthropic Messages API and the OpenAI chat format used internally."""
from __future__ import annotations

import json
import uuid

STOP = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use", "content_filter": "refusal"}


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def to_openai(body: dict) -> dict:
    messages = []
    if body.get("system"):
        messages.append({"role": "system", "content": _text(body["system"])})
    for m in body.get("messages", []):
        content = m.get("content")
        if isinstance(content, str):
            messages.append({"role": m["role"], "content": content})
            continue
        text, calls, results, parts, images = [], [], [], [], False
        for b in content or []:
            if b.get("type") == "text":
                text.append(b["text"])
                parts.append({"type": "text", "text": b["text"]})
            elif b.get("type") == "image":
                src = b.get("source") or {}
                url = src.get("url") or f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"
                parts.append({"type": "image_url", "image_url": {"url": url}})
                images = True
            elif b.get("type") == "tool_use":
                calls.append({"id": b["id"], "type": "function",
                              "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {})}})
            elif b.get("type") == "tool_result":
                results.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": _text(b.get("content"))})
        messages += results  # tool results must directly follow the assistant turn that asked for them
        if text or calls or images:
            msg = {"role": m["role"], "content": "\n".join(text) if text else None}
            if images:
                msg["content"] = parts  # keeps each caption next to its image
            if calls:
                msg["tool_calls"] = calls
            messages.append(msg)
    out = {"messages": messages, "stream": bool(body.get("stream"))}
    for src, dst in (("max_tokens", "max_tokens"), ("temperature", "temperature"), ("top_p", "top_p"),
                     ("stop_sequences", "stop"), ("metadata", "metadata")):
        if body.get(src) is not None:
            out[dst] = body[src]
    if body.get("tools"):
        out["tools"] = [{"type": "function", "function": {
            "name": t["name"], "description": t.get("description", ""), "parameters": t.get("input_schema", {})}}
            for t in body["tools"]]
    choice = body.get("tool_choice") or {}
    if choice.get("type") == "any":
        out["tool_choice"] = "required"
    elif choice.get("type") == "tool":
        out["tool_choice"] = {"type": "function", "function": {"name": choice["name"]}}
    elif choice.get("type") in ("auto", "none"):
        out["tool_choice"] = choice["type"]
    return out


def from_openai(resp: dict, model: str) -> dict:
    choice = resp["choices"][0]
    msg = choice["message"]
    content = []
    if msg.get("content"):
        content.append({"type": "text", "text": msg["content"]})
    for tc in msg.get("tool_calls") or []:
        try:
            args = json.loads(tc["function"].get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {"_raw": tc["function"].get("arguments")}
        content.append({"type": "tool_use", "id": tc["id"], "name": tc["function"]["name"], "input": args})
    usage = resp.get("usage") or {}
    return {"id": "msg_" + uuid.uuid4().hex[:24], "type": "message", "role": "assistant", "model": model,
            "content": content, "stop_reason": STOP.get(choice.get("finish_reason"), "end_turn"),
            "stop_sequence": None,
            "usage": {"input_tokens": usage.get("prompt_tokens", 0), "output_tokens": usage.get("completion_tokens", 0)}}


async def stream_events(chunks, model: str):
    """OpenAI chunk dicts in, Anthropic (event, data) pairs out."""
    yield "message_start", {"type": "message_start", "message": {
        "id": "msg_" + uuid.uuid4().hex[:24], "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}}
    index, open_kind, open_tool, stop, usage = -1, None, None, "end_turn", {}

    def close():
        return "content_block_stop", {"type": "content_block_stop", "index": index}

    async for chunk in chunks:
        usage = chunk.get("usage") or usage
        for choice in chunk.get("choices", []):
            delta = choice.get("delta") or {}
            if delta.get("content"):
                if open_kind != "text":
                    if open_kind:
                        yield close()
                    index, open_kind = index + 1, "text"
                    yield "content_block_start", {"type": "content_block_start", "index": index,
                                                  "content_block": {"type": "text", "text": ""}}
                yield "content_block_delta", {"type": "content_block_delta", "index": index,
                                              "delta": {"type": "text_delta", "text": delta["content"]}}
            for tc in delta.get("tool_calls") or []:
                fn = tc.get("function") or {}
                if open_kind != "tool" or tc.get("index", 0) != open_tool:
                    if open_kind:
                        yield close()
                    index, open_kind, open_tool = index + 1, "tool", tc.get("index", 0)
                    yield "content_block_start", {"type": "content_block_start", "index": index, "content_block": {
                        "type": "tool_use", "id": tc.get("id") or "toolu_" + uuid.uuid4().hex[:24],
                        "name": fn.get("name", ""), "input": {}}}
                if fn.get("arguments"):
                    yield "content_block_delta", {"type": "content_block_delta", "index": index, "delta": {
                        "type": "input_json_delta", "partial_json": fn["arguments"]}}
            if choice.get("finish_reason"):
                stop = STOP.get(choice["finish_reason"], "end_turn")
    if open_kind:
        yield close()
    yield "message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                            "usage": {"output_tokens": usage.get("completion_tokens", 0)}}
    yield "message_stop", {"type": "message_stop"}
