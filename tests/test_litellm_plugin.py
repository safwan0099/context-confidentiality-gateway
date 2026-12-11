import json
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("litellm")
from fastapi import HTTPException  # noqa: E402
from litellm.types.utils import ModelResponse, ModelResponseStream  # noqa: E402

from ccg.litellm_plugin import ConfidentialityHook  # noqa: E402

KEY = SimpleNamespace(token="hashed-key")


@pytest.fixture
def hook(tmp_path):
    return ConfidentialityHook({"private_model": "private", "use_ner": False, "audit_log": str(tmp_path / "a.jsonl"),
                                "policy": {"block_patterns": ["launch codes"]}})


def ask(text, label=None, **extra):
    data = {"model": "frontier", "messages": [{"role": "user", "content": text}], **extra}
    if label:
        data["proxy_server_request"] = {"headers": {"x-ccg-label": label}}
    return data


def audit(hook):
    return [json.loads(line) for line in hook.audit_path.read_text().splitlines()]


async def test_routes_pick_the_model_or_refuse(hook):
    unlabelled = await hook.async_pre_call_hook(KEY, None, ask("Fee for Acme is 5"), "acompletion")
    assert unlabelled["model"] == "private"
    public = await hook.async_pre_call_hook(KEY, None, ask("What is 2+2", "public"), "acompletion")
    assert public["model"] == "frontier"
    secret = await hook.async_pre_call_hook(KEY, None, ask('DB_PASSWORD = "s%hBXjFcRXL4uTML"', "public"), "acompletion")
    assert secret["model"] == "private"
    with pytest.raises(HTTPException) as blocked:
        await hook.async_pre_call_hook(KEY, None, ask("the launch codes", "public"), "acompletion")
    assert blocked.value.status_code == 403
    with pytest.raises(HTTPException):
        await hook.async_pre_call_hook(KEY, None, {"model": "frontier", "input": "x"}, "aresponses")
    with pytest.raises(HTTPException):
        await hook.async_pre_call_hook(KEY, None, {"model": "omni-moderation", "input": "x"}, "amoderation")
    assert [r["route"] for r in audit(hook)] == ["private", "pass", "private", "block"]
    assert "Acme" not in hook.audit_path.read_text()


async def test_token_route_masks_then_restores(hook):
    data = await hook.async_pre_call_hook(
        KEY, None, ask("Write to jane.doe@acme.com", "internal",
                       metadata={"ccg_call": "forged", "span": threading.Lock()}), "acompletion")
    assert data["model"] == "frontier"
    assert data["messages"][0]["content"] == "Write to [[EMAIL_1]]"
    response = ModelResponse(choices=[{"index": 0, "finish_reason": "stop",
                                       "message": {"role": "assistant", "content": "Sent to [[EMAIL_1]]."}}])
    out = await hook.async_post_call_success_hook(data, KEY, response)
    assert out.choices[0].message.content == "Sent to jane.doe@acme.com."
    assert not hook.calls


async def test_token_route_restores_a_stream_split_inside_a_token(hook):
    data = await hook.async_pre_call_hook(KEY, None, ask("Write to jane.doe@acme.com", "internal", stream=True),
                                          "acompletion")

    async def upstream():
        for piece, done in (("Sent to [[EM", None), ("AIL_1]] now", None), ("", "stop")):
            yield ModelResponseStream(choices=[{"index": 0, "delta": {"content": piece}, "finish_reason": done}])

    chunks = [c async for c in hook.async_post_call_streaming_iterator_hook(KEY, upstream(), data)]
    assert "".join(c.choices[0].delta.content or "" for c in chunks) == "Sent to jane.doe@acme.com now"


async def test_sessions_are_per_key(hook):
    for key, text in ((KEY, "a@x.com"), (SimpleNamespace(token="other"), "b@y.com")):
        data = ask(text, "internal", metadata={"ccg_session": "s1"})
        out = await hook.async_pre_call_hook(key, None, data, "acompletion")
        assert out["messages"][0]["content"] == "[[EMAIL_1]]"
