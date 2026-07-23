from __future__ import annotations

import json

import httpx
import pytest

from openharness.api.client import (
    ApiMessageCompleteEvent,
    ApiMessageRequest,
    ApiTextDeltaEvent,
)
from openharness.api.errors import (
    AuthenticationFailure,
    RateLimitFailure,
    RequestFailure,
)
from openharness.api.google_antigravity_client import (
    GoogleAntigravityApiClient,
    normalize_antigravity_model,
)
from openharness.engine.messages import (
    ConversationMessage,
    ToolResultBlock,
    ToolUseBlock,
)


def _client_with(handler) -> GoogleAntigravityApiClient:
    client = GoogleAntigravityApiClient("ya29.test-token", project_id="proj-123")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


def _gen_response(parts: list[dict], *, finish="STOP", usage=None) -> httpx.Response:
    body = {
        "response": {
            "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}],
            "usageMetadata": usage or {"promptTokenCount": 7, "candidatesTokenCount": 3, "thoughtsTokenCount": 5},
        }
    }
    return httpx.Response(200, json=body)


async def _collect(client, request):
    return [event async for event in client.stream_message(request)]


# --- model normalization ---------------------------------------------------


@pytest.mark.parametrize(
    "model,expected",
    [
        ("gemini-3-flash", "gemini-3-flash"),
        ("gemini-2.5-flash", "gemini-2.5-flash"),
        ("gemini-2.5-pro", "gemini-3-flash"),         # flash-only: pro -> flash
        ("gemini-3.1-pro-high", "gemini-3-flash"),    # agy alias -> default flash
        ("gemini-3.6-flash-high", "gemini-3-flash"),  # strips -high, unknown -> default
        ("claude-sonnet-4-6", "gemini-3-flash"),      # leaked Claude alias
        ("", "gemini-3-flash"),
    ],
)
def test_normalize_model(model, expected):
    assert normalize_antigravity_model(model) == expected


# --- request envelope ------------------------------------------------------


async def test_builds_envelope_and_parses_text():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return _gen_response([{"text": "hello world"}])

    client = _client_with(handler)
    req = ApiMessageRequest(
        model="gemini-3.1-pro-high",
        messages=[ConversationMessage.from_user_text("hi")],
        system_prompt="Be terse.",
        max_tokens=256,
    )
    events = await _collect(client, req)

    # request shape
    assert captured["url"].endswith(":generateContent")
    body = captured["body"]
    assert body["project"] == "proj-123"
    assert body["model"] == "gemini-3-flash"  # normalized (flash-only)
    assert body["request"]["contents"] == [{"role": "user", "parts": [{"text": "hi"}]}]
    assert body["request"]["systemInstruction"] == {"parts": [{"text": "Be terse."}]}
    assert body["request"]["generationConfig"]["maxOutputTokens"] == 256

    # response shape
    assert any(isinstance(e, ApiTextDeltaEvent) and e.text == "hello world" for e in events)
    complete = events[-1]
    assert isinstance(complete, ApiMessageCompleteEvent)
    assert complete.message.text == "hello world"
    assert complete.stop_reason == "end_turn"
    # usage: input = prompt, output = candidates + thoughts
    assert complete.usage.input_tokens == 7
    assert complete.usage.output_tokens == 8


async def test_converts_tools_and_tool_results():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return _gen_response([{"text": "ok"}])

    client = _client_with(handler)
    req = ApiMessageRequest(
        model="gemini-2.5-flash",
        messages=[
            ConversationMessage.from_user_text("run it"),
            ConversationMessage(role="assistant", content=[ToolUseBlock(id="toolu_1", name="bash", input={"cmd": "ls"})]),
            ConversationMessage(role="user", content=[ToolResultBlock(tool_use_id="toolu_1", content="file.txt")]),
        ],
        tools=[{"name": "bash", "description": "run shell", "input_schema": {"type": "object"}}],
    )
    await _collect(client, req)
    body = captured["body"]

    assert body["request"]["tools"] == [
        {"functionDeclarations": [{"name": "bash", "description": "run shell", "parameters": {"type": "object"}}]}
    ]
    # assistant tool_use -> functionCall (model role); tool_result -> functionResponse (user role)
    roles = [c["role"] for c in body["request"]["contents"]]
    assert roles == ["user", "model", "user"]
    assert body["request"]["contents"][1]["parts"][0]["functionCall"]["name"] == "bash"
    func_response = body["request"]["contents"][2]["parts"][0]["functionResponse"]
    # name must be the tool's name (recovered from the tool_use), not the toolu_ id.
    assert func_response["name"] == "bash"
    assert func_response["response"]["content"] == "file.txt"


async def test_parallel_tool_results_get_their_own_names():
    # Two different tools called in one turn -> each functionResponse must carry
    # the matching tool name, not a shared/wrong correlation id.
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return _gen_response([{"text": "ok"}])

    client = _client_with(handler)
    req = ApiMessageRequest(
        model="gemini-2.5-flash",
        messages=[
            ConversationMessage.from_user_text("do both"),
            ConversationMessage(
                role="assistant",
                content=[
                    ToolUseBlock(id="toolu_a", name="bash", input={"cmd": "ls"}),
                    ToolUseBlock(id="toolu_b", name="read_file", input={"path": "x"}),
                ],
            ),
            ConversationMessage(
                role="user",
                content=[
                    ToolResultBlock(tool_use_id="toolu_a", content="out-a"),
                    ToolResultBlock(tool_use_id="toolu_b", content="out-b"),
                ],
            ),
        ],
    )
    await _collect(client, req)
    responses = [p["functionResponse"] for p in captured["body"]["request"]["contents"][2]["parts"]]
    assert [(r["name"], r["response"]["content"]) for r in responses] == [
        ("bash", "out-a"),
        ("read_file", "out-b"),
    ]


async def test_parses_function_call_into_tool_use():
    def handler(request: httpx.Request) -> httpx.Response:
        return _gen_response(
            [{"functionCall": {"name": "write_file", "args": {"path": "x"}}, "thoughtSignature": "SIG123"}],
            finish="STOP",
        )

    client = _client_with(handler)
    events = await _collect(
        client,
        ApiMessageRequest(model="gemini-2.5-flash", messages=[ConversationMessage.from_user_text("go")]),
    )
    complete = events[-1]
    assert isinstance(complete, ApiMessageCompleteEvent)
    tool_uses = complete.message.tool_uses
    assert len(tool_uses) == 1
    assert tool_uses[0].name == "write_file"
    assert complete.stop_reason == "tool_use"


async def test_thought_signature_is_echoed_on_replay():
    # First response carries a functionCall + thoughtSignature; the follow-up
    # request that replays that assistant turn must echo the signature back.
    requests: list[dict] = []
    call = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        call["n"] += 1
        if call["n"] == 1:
            return _gen_response(
                [{"functionCall": {"name": "bash", "args": {}}, "thoughtSignature": "THOUGHT-SIG"}]
            )
        return _gen_response([{"text": "done"}])

    client = _client_with(handler)
    # Turn 1: model asks for a tool
    events1 = await _collect(
        client, ApiMessageRequest(model="gemini-2.5-flash", messages=[ConversationMessage.from_user_text("go")])
    )
    tool_block = events1[-1].message.tool_uses[0]

    # Turn 2: replay assistant tool_use + a tool result
    await _collect(
        client,
        ApiMessageRequest(
            model="gemini-2.5-flash",
            messages=[
                ConversationMessage.from_user_text("go"),
                ConversationMessage(role="assistant", content=[tool_block]),
                ConversationMessage(role="user", content=[ToolResultBlock(tool_use_id=tool_block.id, content="ok")]),
            ],
        ),
    )
    # The replayed functionCall part carries the signature from turn 1.
    replayed = requests[1]["request"]["contents"][1]["parts"][0]
    assert replayed["functionCall"]["name"] == "bash"
    assert replayed["thoughtSignature"] == "THOUGHT-SIG"


# --- project resolution ----------------------------------------------------


async def test_resolves_project_via_load_code_assist():
    seen = {"load": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith(":loadCodeAssist"):
            seen["load"] += 1
            return httpx.Response(200, json={"cloudaicompanionProject": "resolved-proj"})
        body = json.loads(request.content)
        seen["project"] = body["project"]
        return _gen_response([{"text": "hi"}])

    client = GoogleAntigravityApiClient("tok")  # no project_id -> must resolve
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    req = ApiMessageRequest(model="gemini-2.5-flash", messages=[ConversationMessage.from_user_text("hi")])
    await _collect(client, req)
    await _collect(client, req)  # second call must reuse the cached project

    assert seen["project"] == "resolved-proj"
    assert seen["load"] == 1  # loadCodeAssist called once, then cached


async def test_missing_project_raises_request_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})  # no cloudaicompanionProject

    client = GoogleAntigravityApiClient("tok")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(RequestFailure, match="onboarding"):
        await _collect(
            client, ApiMessageRequest(model="gemini-2.5-flash", messages=[ConversationMessage.from_user_text("hi")])
        )


# --- error translation -----------------------------------------------------


@pytest.mark.parametrize(
    "status,exc,match",
    [
        (403, AuthenticationFailure, "auth rejected"),
        (401, AuthenticationFailure, "auth rejected"),
        (400, RequestFailure, "request failed"),
    ],
)
async def test_error_translation(status, exc, match):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "nope"}})

    client = _client_with(handler)
    with pytest.raises(exc, match=match):
        await _collect(
            client, ApiMessageRequest(model="gemini-2.5-flash", messages=[ConversationMessage.from_user_text("hi")])
        )


async def test_rate_limit_retries_then_raises():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, json={"error": {"message": "slow down"}})

    client = _client_with(handler)
    import openharness.api.google_antigravity_client as mod

    # don't actually sleep through the backoff
    async def _no_sleep(_):
        return None

    orig = mod.asyncio.sleep
    mod.asyncio.sleep = _no_sleep
    try:
        with pytest.raises(RateLimitFailure):
            await _collect(
                client,
                ApiMessageRequest(model="gemini-2.5-flash", messages=[ConversationMessage.from_user_text("hi")]),
            )
    finally:
        mod.asyncio.sleep = orig

    assert calls["n"] == 4  # initial + 3 retries
