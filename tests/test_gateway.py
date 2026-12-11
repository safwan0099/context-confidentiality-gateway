import shutil
import json

import httpx
import pytest

from ccg.gateway import create_app
from ccg.gateway.policy import load_policy
from ccg.gateway.masking import StreamUnmasker, mask_request, texts, unmask_message
from ccg.gateway.policy import decide
from ccg.tokenizer import Tokenizer
from ccg.verifier import verify

SECRET_DOC = ("Supply agreement. Contact jane.roe@acme-internal.example for details. Settlement account "
              "GB29NWBK60161331926819. The agreed fee is USD 4,250,000 and the reference is KEY-QXZRTPLM.")
CFG = {
    "upstreams": {"external": {"base_url": "https://external.test/v1", "model": "big"},
                  "private": {"base_url": "https://private.test/v1", "model": "small"}},
    "policy": {"block_patterns": ["project manhattan"]},
    "use_ner": False,
}


def completion(text=None, tool_args=None):
    msg = {"role": "assistant", "content": text}
    if tool_args is not None:
        msg["tool_calls"] = [{"id": "call_1", "type": "function", "function": {"name": "send", "arguments": tool_args}}]
    return {"id": "x", "object": "chat.completion", "model": "m",
            "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_args else "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


def sse(pieces):
    chunks = [{"id": "x", "choices": [{"index": 0, "delta": {"content": p}, "finish_reason": None}]} for p in pieces]
    chunks.append({"id": "x", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


class Upstreams:
    """Fake external and private model servers that record what each one received."""

    def __init__(self, external=None, private=None):
        self.seen = {"external": [], "private": []}
        self.reply = {"external": external or (lambda body: completion("external answer")),
                      "private": private or (lambda body: completion("private answer"))}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        which = request.url.host.split(".")[0]
        body = json.loads(request.content)
        self.seen[which].append(body)
        out = self.reply[which](body)
        if isinstance(out, httpx.Response):
            return out
        if isinstance(out, str):
            return httpx.Response(200, text=out, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=out)


@pytest.fixture
def gw(tmp_path):
    def make(up, **over):
        cfg = {**CFG, "audit_log": str(tmp_path / "audit.jsonl"), **over}
        app = create_app(cfg, transport=httpx.MockTransport(up))
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
        client.audit = lambda: [json.loads(l) for l in (tmp_path / "audit.jsonl").read_text().splitlines()]
        return client
    return make


def ask(text, **extra):
    return {"model": "ccg", "messages": [{"role": "user", "content": text}], **extra}


async def test_unlabelled_stays_private(gw):
    up = Upstreams()
    c = gw(up)
    r = await c.post("/v1/chat/completions", json=ask(SECRET_DOC))
    assert r.json()["choices"][0]["message"]["content"] == "private answer"
    assert r.headers["x-ccg-route"] == "private" and not up.seen["external"]
    audit = c.audit()[0]
    assert audit["outbound_chars"] == 0 and "acme" not in json.dumps(audit)


async def test_public_passes_and_pii_escalates_to_tokens(gw):
    up = Upstreams()
    c = gw(up)
    r = await c.post("/v1/chat/completions", json=ask("What is a force majeure clause?"), headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "pass" and r.json()["choices"][0]["message"]["content"] == "external answer"
    r = await c.post("/v1/chat/completions", json=ask(SECRET_DOC), headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "token"
    assert "jane.roe" not in json.dumps(up.seen["external"][-1])


async def test_token_route_masks_then_restores(gw):
    def external(body):
        sent = body["messages"][0]["content"]
        assert "jane.roe" not in sent and "GB29NWBK" not in sent and "4,250,000" not in sent and "QXZRTPLM" not in sent
        email = sent.split("Contact ")[1].split(" ")[0]
        return completion(f"Write to {email}.", tool_args=json.dumps({"to": email}))
    up = Upstreams(external=external)
    c = gw(up)
    r = await c.post("/v1/chat/completions", json=ask(SECRET_DOC), headers={"x-ccg-label": "internal"})
    msg = r.json()["choices"][0]["message"]
    assert msg["content"] == "Write to jane.roe@acme-internal.example."
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"to": "jane.roe@acme-internal.example"}
    audit = c.audit()[0]
    assert audit["route"] == "token" and audit["verifier"]["ok"] and audit["outbound_sha256"]
    assert "jane.roe" not in json.dumps(audit)


async def test_token_stream_restores_tokens_split_across_chunks(gw):
    up = Upstreams(external=lambda body: sse(["Write to [[EM", "AIL_", "1]] today", " [not a token]"]))
    c = gw(up)
    r = await c.post("/v1/chat/completions", json=ask(SECRET_DOC, stream=True), headers={"x-ccg-label": "internal"})
    events = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: {")]
    text = "".join(e["choices"][0]["delta"].get("content") or "" for e in events)
    assert text == "Write to jane.roe@acme-internal.example today [not a token]"
    assert r.text.rstrip().endswith("data: [DONE]")


async def test_secrets_and_block_patterns_override_labels(gw):
    up = Upstreams()
    c = gw(up)
    key = "sk-" + "a1B2" * 8
    r = await c.post("/v1/chat/completions", json=ask(f"Why does {key} fail?"), headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "private" and not up.seen["external"]
    r = await c.post("/v1/chat/completions", json=ask("Summarise Project Manhattan"), headers={"x-ccg-label": "public"})
    assert r.status_code == 403 and r.headers["x-ccg-route"] == "block" and len(up.seen["private"]) == 1


async def test_external_failure_falls_back_to_private(gw):
    up = Upstreams(external=lambda body: httpx.Response(500, text="boom"))
    c = gw(up)
    r = await c.post("/v1/chat/completions", json=ask(SECRET_DOC), headers={"x-ccg-label": "internal"})
    assert r.status_code == 200 and r.headers["x-ccg-route"] == "private"
    assert "external_error" in c.audit()[0]["reasons"]


async def test_anthropic_endpoint_and_stream(gw):
    up = Upstreams(external=lambda body: completion("Reply to [[EMAIL_1]]", tool_args='{"to": "[[EMAIL_1]]"}'))
    c = gw(up)
    body = {"model": "claude", "max_tokens": 100, "system": "Be brief.",
            "messages": [{"role": "user", "content": [{"type": "text", "text": SECRET_DOC}]}],
            "tools": [{"name": "send", "description": "send mail", "input_schema": {"type": "object"}}]}
    r = await c.post("/v1/messages", json=body, headers={"x-ccg-label": "internal"})
    out = r.json()
    assert out["type"] == "message" and out["stop_reason"] == "tool_use"
    assert out["content"][0] == {"type": "text", "text": "Reply to jane.roe@acme-internal.example"}
    assert out["content"][1]["input"] == {"to": "jane.roe@acme-internal.example"}
    assert up.seen["external"][0]["messages"][0] == {"role": "system", "content": "Be brief."}
    assert up.seen["external"][0]["tools"][0]["function"]["name"] == "send"

    up.reply["external"] = lambda body: sse(["Reply to [[EMAIL", "_1]]"])
    r = await c.post("/v1/messages", json={**body, "stream": True}, headers={"x-ccg-label": "internal"})
    names = [l[7:] for l in r.text.splitlines() if l.startswith("event: ")]
    assert names[0] == "message_start" and names[-2:] == ["message_delta", "message_stop"]
    deltas = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]
    text = "".join(d["delta"]["text"] for d in deltas if d["type"] == "content_block_delta")
    assert text == "Reply to jane.roe@acme-internal.example"


async def test_session_keeps_token_map_across_turns(gw):
    up = Upstreams()
    c = gw(up)
    h = {"x-ccg-label": "internal", "x-ccg-session": "s1"}
    await c.post("/v1/chat/completions", json=ask("Mail jane.roe@acme-internal.example"), headers=h)
    await c.post("/v1/chat/completions", json=ask("Then mail bob@acme-internal.example and jane.roe@acme-internal.example"), headers=h)
    first, second = (b["messages"][0]["content"] for b in up.seen["external"])
    assert first == "Mail [[EMAIL_1]]" and second == "Then mail [[EMAIL_2]] and [[EMAIL_1]]"


def test_policy_only_escalates():
    assert decide("hello", None, {}).route == "private"
    assert decide("hello", "made-up", {}).route == "private"
    assert decide("hello", "public", {}).route == "pass"
    assert decide("mail a@b.example", "restricted", {}).route == "private"
    assert decide("hello", "prohibited", {}).route == "block"


def test_stream_unmasker_and_verifier():
    tok = Tokenizer(use_ner=False)
    tok.mask(SECRET_DOC)
    um = StreamUnmasker(tok)
    out = "".join(um.feed(p) for p in ["a [", "[IB", "AN_", "2", "]] b [", "[x"]) + um.flush()
    assert out == "a GB29NWBK60161331926819 b [[x"
    for planted in ("jane.roe@acme-internal.example", "GB29NWBK60161331926819", "USD 4,250,000", "KEY-QXZRTPLM"):
        assert not verify(f"Please check {planted} for me", SECRET_DOC, tok).ok
    assert verify("What is the agreed fee?", SECRET_DOC, tok).ok
    clause = "the supplier shall deliver the goods to the buyer at the named port no later than thirty days after signing"
    assert not verify(f"Explain this: {clause}", f"1. Delivery: {clause}.", Tokenizer(use_ner=False)).ok
    assert verify("Explain when the supplier shall deliver the goods", f"1. Delivery: {clause}.", Tokenizer(use_ner=False)).ok


async def test_gitleaks_rules_catch_credentials_outside_the_built_in_shapes(gw):
    up = Upstreams()
    c = gw(up)
    r = await c.post("/v1/chat/completions", json=ask("Why is api_key: 9f8e7d6c5b4a39281706f5e4d3c2b1a0 rejected?"),
                     headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "private" and not up.seen["external"]
    r = await c.post("/v1/chat/completions", json=ask("Keep the key terms of this agreement secret."),
                     headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "pass"


async def test_tool_definitions_are_screened_and_keyless_upstreams_send_no_auth(gw):
    up = Upstreams()
    c = gw(up)
    tools = [{"type": "function", "function": {"name": "mail", "description": "Mail jane.roe@acme-internal.example",
                                               "parameters": {"type": "object", "properties": {}}}}]
    r = await c.post("/v1/chat/completions", json=ask("Say hello.", tools=tools), headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "token"
    assert "jane.roe" not in json.dumps(up.seen["external"])


async def test_public_request_falls_back_to_private_when_external_fails(gw):
    up = Upstreams(external=lambda body: httpx.Response(429, json={"error": "rate limited"}))
    r = await gw(up).post("/v1/chat/completions", json=ask("Say hello."), headers={"x-ccg-label": "public"})
    assert r.status_code == 200 and r.headers["x-ccg-route"] == "private"


def test_missing_auth_token_refuses_to_start(monkeypatch):
    monkeypatch.delenv("CCG_TEST_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        create_app({**CFG, "auth_token_env": "CCG_TEST_TOKEN"})


def test_anthropic_images_keep_their_place_between_text():
    from ccg.gateway.anthropic import to_openai
    img = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
    body = {"messages": [{"role": "user", "content": [
        {"type": "text", "text": "first"}, img, {"type": "text", "text": "second"}, img]}]}
    kinds = [p["type"] for p in to_openai(body)["messages"][0]["content"]]
    assert kinds == ["text", "image_url", "text", "image_url"]


def labeller(word):
    """A private model that answers the labelling prompt with `word` and everything else normally."""
    return lambda body: completion(word if "data-protection gateway" in body["messages"][0]["content"]
                                   else "private answer")


@pytest.mark.parametrize("word,route", [
    ("internal", "token"),
    ("Restricted.", "private"),
    ("prohibited", "block"),
    ("public", "private"),         # not in the allowed labels by default
    ("confidential", "private"),   # not in the allowed labels by default
    ("internal, I think", "private"),
])
async def test_auto_label_only_trusts_an_exact_allowed_label(gw, word, route):
    up = Upstreams(private=labeller(word))
    c = gw(up, auto_label={"enabled": True})
    r = await c.post("/v1/chat/completions", json=ask("Draft a note to jane.roe@acme-internal.example"))
    assert r.headers["x-ccg-route"] == route
    if route == "token":
        assert "jane.roe" not in json.dumps(up.seen["external"])
        assert "auto_label" in c.audit()[-1]["reasons"]


async def test_auto_label_cannot_loosen_detectors_or_caller_labels(gw):
    up = Upstreams(private=labeller("internal"))
    c = gw(up, auto_label={"enabled": True})
    r = await c.post("/v1/chat/completions", json=ask("Why is api_key: 9f8e7d6c5b4a39281706f5e4d3c2b1a0 rejected?"))
    assert r.headers["x-ccg-route"] == "private" and not up.seen["external"]
    r = await c.post("/v1/chat/completions", json=ask("hello"), headers={"x-ccg-label": "restricted"})
    assert r.headers["x-ccg-route"] == "private" and len(up.seen["private"]) == 3  # no labelling call for a labelled request


async def test_auto_label_failure_or_long_request_stays_private(gw):
    up = Upstreams(private=lambda body: httpx.Response(500, json={}) if "data-protection" in body["messages"][0]["content"]
                   else completion("private answer"))
    c = gw(up, auto_label={"enabled": True, "max_chars": 50})
    assert (await c.post("/v1/chat/completions", json=ask("short"))).headers["x-ccg-route"] == "private"
    assert (await c.post("/v1/chat/completions", json=ask("x " * 100))).headers["x-ccg-route"] == "private"
    assert not up.seen["external"]


async def test_legacy_params_upstream_gets_max_tokens_and_no_disabled_tools(gw):
    up = Upstreams()
    cfg = {**CFG["upstreams"], "private": {**CFG["upstreams"]["private"], "legacy_params": True}}
    tools = [{"type": "function", "function": {"name": "f", "description": "d", "parameters": {"type": "object"}}}]
    await gw(up, upstreams=cfg).post("/v1/chat/completions", json=ask(
        "hello", max_completion_tokens=7, tools=tools, tool_choice="none"))
    sent = up.seen["private"][-1]
    assert sent["max_tokens"] == 7 and "max_completion_tokens" not in sent and "tools" not in sent


@pytest.mark.parametrize("preset,text", [
    ("legal", "PRIVILEGED & CONFIDENTIAL: advice on the dispute"),
    ("finance", "Here are the management accounts for Q3"),
    ("code", "connect to db01.corp and run the job"),
])
async def test_policy_presets_keep_matching_requests_private(gw, preset, text):
    up = Upstreams()
    c = gw(up, policy={"preset": preset})
    r = await c.post("/v1/chat/completions", json=ask(text), headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "private" and not up.seen["external"]
    r = await c.post("/v1/chat/completions", json=ask("What is two plus two?"), headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "pass"


def test_unknown_policy_preset_is_refused():
    with pytest.raises(ValueError):
        create_app({**CFG, "policy": {"preset": "../../etc/passwd"}})


async def test_audit_summary_counts_routes_and_fallbacks(gw):
    from ccg.audit import summarise
    up = Upstreams(external=lambda body: httpx.Response(500, json={}))
    c = gw(up)
    await c.post("/v1/chat/completions", json=ask("hello"), headers={"x-ccg-label": "public"})
    await c.post("/v1/chat/completions", json=ask("hello"))
    text = summarise(c.audit())
    assert "2 requests" in text and "pass -> private: 1" in text and "unlabelled: 1" in text
    stopped = {"route": "private", "decided_route": "token", "reasons": ["verifier_failed"],
               "verifier": {"ok": False, "reasons": [{"check": "pattern", "type": "EMAIL", "sha256": "ab"}]}}
    assert "pattern: 1" in summarise([stopped])


async def test_auto_label_never_reads_a_blocked_request(gw):
    up = Upstreams(private=labeller("internal"))
    c = gw(up, auto_label={"enabled": True}, policy={"block_patterns": ["project nightfall"]})
    r = await c.post("/v1/chat/completions", json=ask("Summarise Project Nightfall"))
    assert r.status_code == 403 and not up.seen["private"]


async def test_auto_label_leaves_requests_with_images_private(gw):
    up = Upstreams(private=labeller("internal"))
    c = gw(up, auto_label={"enabled": True})
    content = [{"type": "text", "text": "What is in this picture?"},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    r = await c.post("/v1/chat/completions", json={"model": "m", "messages": [{"role": "user", "content": content}]})
    assert r.headers["x-ccg-route"] == "private" and not up.seen["external"]


async def test_auto_label_survives_a_reply_that_is_not_json(gw):
    calls = []

    def private(body):
        calls.append(1)
        return httpx.Response(200, text="<html>") if len(calls) == 1 else completion("private answer")

    up = Upstreams(private=private)
    r = await gw(up, auto_label={"enabled": True}).post("/v1/chat/completions", json=ask("hello"))
    assert r.status_code == 200 and r.headers["x-ccg-route"] == "private"


@pytest.mark.parametrize("text,route", [
    ("ping 8.10.12.14", "pass"), ("see www.local.com", "pass"), ("version 110.4.5.6", "pass"),
    ("ping 10.2.3.4", "private"), ("ssh 192.168.1.20.", "private"), ("host db01.corp. is down", "private"),
    ("curl http://build.eu.internal/x", "private"), ("db01.corp->api", "private"), ("my.local-host.com", "pass"),
])
async def test_code_preset_matches_only_internal_hosts(gw, text, route):
    r = await gw(Upstreams(), policy={"preset": "code"}).post(
        "/v1/chat/completions", json=ask(text), headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == route


async def test_auto_label_still_runs_when_the_default_route_is_block(gw):
    up = Upstreams(private=labeller("restricted"))
    c = gw(up, auto_label={"enabled": True}, policy={"default_route": "block"})
    r = await c.post("/v1/chat/completions", json=ask("hello"))
    assert r.status_code == 200 and r.headers["x-ccg-route"] == "private"


async def test_auto_label_keeps_images_private_even_with_a_pass_default(gw):
    up = Upstreams(private=labeller("internal"))
    c = gw(up, auto_label={"enabled": True}, policy={"default_route": "pass"})
    content = [{"type": "text", "text": "What is in this picture?"},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    r = await c.post("/v1/chat/completions", json={"model": "m", "messages": [{"role": "user", "content": content}]})
    assert r.headers["x-ccg-route"] == "private" and not up.seen["external"]


async def test_sessions_are_separate_for_each_gateway_token(gw, monkeypatch):
    monkeypatch.setenv("CCG_TEST_TOKEN", "alice-token, bob-token")
    up = Upstreams()
    c = gw(up, auth_token_env="CCG_TEST_TOKEN")
    h = {"x-ccg-label": "internal", "x-ccg-session": "s1"}
    await c.post("/v1/chat/completions", json=ask("Mail jane.roe@acme-internal.example"),
                 headers={**h, "authorization": "Bearer alice-token"})
    await c.post("/v1/chat/completions", json=ask("Mail bob@acme-internal.example"),
                 headers={**h, "authorization": "Bearer bob-token"})
    # bob's first value gets EMAIL_1 again, so his session cannot restore alice's
    assert [b["messages"][0]["content"] for b in up.seen["external"]] == ["Mail [[EMAIL_1]]", "Mail [[EMAIL_1]]"]
    r = await c.post("/v1/chat/completions", json=ask("hi"), headers={"authorization": "Bearer mallory"})
    assert r.status_code == 401


async def test_audit_session_prefix_is_not_a_plain_hash_of_the_token(gw, monkeypatch):
    import hashlib
    monkeypatch.setenv("CCG_TEST_TOKEN", "alice-token")
    c = gw(Upstreams(), auth_token_env="CCG_TEST_TOKEN")
    await c.post("/v1/chat/completions", json=ask("hi"), headers={"authorization": "Bearer alice-token", "x-ccg-session": "s1"})
    session = c.audit()[-1]["session"]
    assert session.endswith(":s1") and not session.startswith(hashlib.sha256(b"alice-token").hexdigest()[:12])


async def test_confidential_stays_private_and_a_removed_route_refuses_to_start(gw):
    up = Upstreams()
    r = await gw(up).post("/v1/chat/completions", json=ask("What is the fee?"), headers={"x-ccg-label": "confidential"})
    assert r.headers["x-ccg-route"] == "private" and not up.seen["external"]
    with pytest.raises(ValueError, match="delegate"):
        load_policy({"labels": {"confidential": "delegate"}})


def test_gliner_spans_are_mapped_back_across_pieces(monkeypatch):
    from ccg import tokenizer

    class Fake:
        def batch_predict_entities(self, pieces, labels, threshold):
            return [[{"start": p.index("Zed"), "end": p.index("Zed") + 7, "label": "company"}] if "Zed" in p else []
                    for p in pieces]

    monkeypatch.setattr(tokenizer, "_gliner", lambda: Fake())
    text = "x " * 900 + "Zed Ltd signs."
    tok = tokenizer.Tokenizer(use_ner="gliner")
    assert tok.mask(text).endswith("[[ORG_1]] signs.") and tok.forward == {"Zed Ltd": "[[ORG_1]]"}


def test_gliner_windows_stay_under_the_model_limit_and_leave_no_gap(monkeypatch):
    from ccg import tokenizer
    seen = []

    class Fake:
        def batch_predict_entities(self, pieces, labels, threshold):
            seen.extend(pieces)
            return [[] for _ in pieces]

    monkeypatch.setattr(tokenizer, "_gliner", lambda: Fake())
    text = " ".join(f"a{i}," for i in range(2000))  # dense: two units every few characters
    tokenizer._gliner_spans(text)
    assert all(len(tokenizer.re.findall(r"\w+|\S", p)) <= 384 for p in seen)
    assert all(f"a{i}," in "".join(seen) for i in range(2000))


def test_gliner_without_the_package_refuses_to_start(monkeypatch):
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "gliner" else real(name, *a))
    with pytest.raises(RuntimeError):
        create_app({**CFG, "use_ner": "gliner"})


def test_code_tasks_grade_reference_answers_and_reject_wrong_ones():
    from ccg.build_code_dataset import build
    from ccg.grade import grade
    docs, tasks = build(6, seed=1)
    text = {d["id"]: d["text"] for d in docs}
    for t in tasks:
        g = t["gold"]
        if t["kind"] == "bug_fix":
            if shutil.which("docker") is None:
                continue  # model-written code is only ever run inside a container
            clean = text[t["contracts"][0][:-1]]
            fixed = clean[clean.index(f"def {g['function']}("):].split("\n\n\n")[0]
            buggy = g["module"][g["module"].index(f"def {g['function']}("):].split("\n\n\n")[0]
            assert grade(t, "```python\n" + fixed + "\n```") == 1.0 and grade(t, buggy) == 0.0
        elif t["kind"] == "cross_file":
            assert grade(t, g["answer"]) == 1.0 and grade(t, g["other"]) == 0.0
            assert grade(t, g["answer"].removeprefix("Project ")) == 1.0
        elif t["kind"] == "call_graph":
            assert grade(t, "\n".join(g)) == 1.0 and grade(t, "connect") == 0.0
        elif t["kind"] == "output_predict":
            assert grade(t, f"{g:,}") == 1.0 and grade(t, str(g + 1)) == 0.0
        else:
            assert grade(t, f"`{g}`") == 1.0 and grade(t, "connect") == 0.0
            if t["kind"] != "config_extract":
                assert grade(t, f"{g} or connect") == 0.0


def test_code_attacker_matches_numbers_and_rejects_unreadable_replies():
    from ccg.leak import attacker_leaks

    class Attacker:
        def __init__(self, reply):
            self.reply = reply

        def chat(self, messages):
            return self.reply

    docs = [{"sensitive": {"margin_coefficient": ["1.1540"], "internal_host": ["db-1.acme.internal"]}}]
    got = attacker_leaks(["x"], docs, Attacker('{"margin_coefficient": 1.154, "internal_host": null}'))
    assert got == {"margin_coefficient": True, "internal_host": False}
    assert not attacker_leaks(["x"], docs, Attacker('{"margin_coefficient": 11.154}'))["margin_coefficient"]
    with pytest.raises(ValueError):
        attacker_leaks(["x"], docs, Attacker('{"margin_coefficient": 1.15'))


async def test_a_secret_in_a_response_schema_keeps_the_request_private(gw):
    up = Upstreams()
    body = {**ask("Fill the form"), "response_format": {"type": "json_schema", "json_schema": {
        "name": "f", "schema": {"description": 'DB_PASSWORD = "s%hBXjFcRXL4uTML"'}}}}
    r = await gw(up).post("/v1/chat/completions", json=body, headers={"x-ccg-label": "public"})
    assert r.headers["x-ccg-route"] == "private"
    assert not up.seen["external"]


def test_a_value_is_masked_in_earlier_texts_and_tool_identifiers_are_kept():
    tok = Tokenizer(use_ner=False)
    tok._token("PERSON", "Bash")   # as if the name detector had flagged the words
    tok._token("PERSON", "max")
    tool = {"type": "function", "function": {"name": "Bash", "description": "Run it. Mail ops@acme.com", "parameters": {
        "type": "object", "properties": {"effort": {"enum": ["low", "max"], "description": "Ask jane.doe@acme.com"}}}}}
    body = {"messages": [{"role": "system", "content": "Use Bash. Owner: Dana Whitfield-Okoro. The maximum is 3."},
                         {"role": "user", "content": "Dana Whitfield-Okoro <dana@acme.com> asked."}], "tools": [tool]}
    tok._token("PERSON", "Dana Whitfield-Okoro")
    masked = mask_request(body, tok)
    system, user = (m["content"] for m in masked["messages"])
    assert "Dana" not in system + user and "Use Bash" in system and "maximum" in system
    fn = masked["tools"][0]["function"]
    assert "acme.com" not in json.dumps(fn) and fn["name"] == "Bash"
    assert verify("\n".join(texts(masked)), "", tok).ok


def test_a_value_found_late_is_masked_where_it_appeared_earlier(monkeypatch):
    tok = Tokenizer(use_ner=False)
    monkeypatch.setattr(Tokenizer, "_spans", lambda self, t: [(t.index("Dana Okoro"), t.index("Dana Okoro") + 10, "PERSON")]
                        if t.startswith("Contact") else [])
    body = {"messages": [{"role": "system", "content": "Notes on Dana Okoro."},
                         {"role": "user", "content": "Contact Dana Okoro today."}]}
    masked = mask_request(body, tok)
    assert [m["content"] for m in masked["messages"]] == ["Notes on [[PERSON_1]].", "Contact [[PERSON_1]] today."]


def test_custom_tool_calls_are_masked_and_restored():
    tok = Tokenizer(use_ner=False)
    call = {"id": "c1", "type": "custom", "custom": {"name": "shell", "input": "mail jane.doe@acme.com"}}
    body = {"messages": [{"role": "assistant", "content": None, "tool_calls": [call]}]}
    assert "mail jane.doe@acme.com" in texts(body)
    masked = mask_request(body, tok)["messages"][0]
    assert masked["tool_calls"][0]["custom"]["input"] == "mail [[EMAIL_1]]"
    assert unmask_message(masked, tok)["tool_calls"][0] == call


def test_code_detectors_mask_hosts_and_assigned_credentials_but_not_code():
    tok = Tokenizer(use_ner=False)
    src = ('DB_HOST = "pricing-db-68.eu.acme.internal"\nDB_PASSWORD = "s%hBXjFcRXL4uTML"\nurl = "http://wiki.corp/x"\n'
           'peer = 10.20.30.40\nstate = threading.local()\nself.local = other.internal.value\nversion = "1.10.2.3.4"\n'
           'password = get_password()\nsite = "www.local.com"\nTOKEN_TYPE = "Bearer"\nfetch(u, {credentials: "include"})\npwd = "hunter2"\ncredential = "k9vv2pqa"\nAPI_KEY_PROD = "zq81mmx0"\n'
           'token_url = "https://auth.example.com/oauth/token"\n')
    masked = tok.mask(src)
    for secret in ("pricing-db-68", "s%hBXjFcRXL4uTML", "wiki.corp", "10.20.30.40", "hunter2", "zq81mmx0", "k9vv2pqa"):
        assert secret not in masked
    for kept in ("threading.local()", "self.local = other.internal.value", "1.10.2.3.4", "get_password()", "www.local.com", '"Bearer"', '"include"',
                 "auth.example.com/oauth/token"):
        assert kept in masked
    assert tok.unmask(masked) == src


def test_a_known_value_inside_a_longer_identifier_is_still_masked_and_checked():
    tok = Tokenizer(use_ner=False)
    tok._token("PERSON", "Whitfield")
    assert tok.mask("see WhitfieldAccount") == "see [[PERSON_1]]Account"
    assert not verify("the WhitfieldAccount table", "", tok).ok


def test_a_dropped_tool_no_longer_exempts_its_name():
    tok = Tokenizer(use_ner=False)
    tok._token("PERSON", "Whitfield")
    tool = {"type": "function", "function": {"name": "Whitfield", "parameters": {"type": "object", "properties": {}}}}
    body = {"messages": [{"role": "user", "content": "ask Whitfield"}]}
    assert mask_request({**body, "tools": [tool]}, tok)["messages"][0]["content"] == "ask Whitfield"
    assert mask_request(body, tok)["messages"][0]["content"] == "ask [[PERSON_1]]"


def test_allowed_values_of_a_tool_parameter_are_not_rewritten():
    tok = Tokenizer(use_ner=False)
    params = {"type": "object", "properties": {"mode": {"const": {"description": "mail ops@acme.com"}}}}
    tool = {"type": "function", "function": {"name": "t", "parameters": params}}
    masked = mask_request({"messages": [], "tools": [tool]}, tok)
    assert masked["tools"][0]["function"]["parameters"] == params


def test_an_amount_is_not_matched_inside_a_longer_amount():
    tok = Tokenizer(use_ner=False)
    first = tok.mask("pay $1000 now")
    assert tok.mask("pay $10000 now") not in (first, first.replace(" now", "0 now"))
    tok2 = Tokenizer(use_ner=False)
    tok2._token("MONEY", "USD5000")
    assert verify("options: USD50000", "", tok2).ok and not verify("options: USD5000", "", tok2).ok


def test_a_parameter_named_like_a_schema_keyword_has_its_description_masked():
    tok = Tokenizer(use_ner=False)
    params = {"type": "object", "properties": {"default": {"type": "string", "description": "mail ops@acme.com"}}}
    tool = {"type": "function", "function": {"name": "t", "parameters": params}}
    masked = mask_request({"messages": [], "tools": [tool]}, tok)
    assert masked["tools"][0]["function"]["parameters"]["properties"]["default"]["description"] == "mail [[EMAIL_1]]"
