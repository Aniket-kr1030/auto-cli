"""Serving client for the Google Antigravity / Cloud Code Assist backend.

This is the piece that lets OpenHarness's agent loop actually *run* a task on
the Antigravity subscription — the backend the router selects when Claude's
quota is exhausted. It speaks the same `SupportsStreamingMessages` protocol as
the Anthropic and OpenAI clients, translating between OpenHarness's
Anthropic-style `ConversationMessage`s and Cloud Code Assist's Gemini envelope.

Protocol (verified live against `cloudcode-pa.googleapis.com`, and cross-checked
against the MIT-licensed KashifKhn/gemini-proxy and google-gemini/gemini-cli):

  1. `POST /v1internal:loadCodeAssist` -> the managed `cloudaicompanionProject`.
  2. `POST /v1internal:generateContent` with the envelope
     `{project, model, user_prompt_id, request: {contents, systemInstruction?,
     tools?, generationConfig?}}`.
  3. The completion arrives wrapped as `{response: {candidates: [...],
     usageMetadata: {...}}}`.

Auth reuses the Antigravity CLI's own OAuth token (the keyring credential loaded
by `auth/external.py`); no API key is involved. Streaming
(`:streamGenerateContent?alt=sse`) is a follow-on — this client issues a single
non-streaming request and surfaces the full text as one delta plus a terminal
event, which the agent loop consumes identically.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, AsyncIterator

import httpx

from openharness.api.client import (
    ApiMessageCompleteEvent,
    ApiMessageRequest,
    ApiRetryEvent,
    ApiStreamEvent,
    ApiTextDeltaEvent,
)
from openharness.api.errors import (
    AuthenticationFailure,
    OpenHarnessApiError,
    RateLimitFailure,
    RequestFailure,
)
from openharness.api.usage import UsageSnapshot
from openharness.engine.messages import (
    ConversationMessage,
    ImageBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)

log = logging.getLogger(__name__)

CODE_ASSIST_ENDPOINT = "https://cloudcode-pa.googleapis.com/v1internal"
_CODE_ASSIST_HEADERS = {
    "X-Goog-Api-Client": "gl-node/22.17.0",
    "Client-Metadata": "ideType=IDE_UNSPECIFIED,platform=PLATFORM_UNSPECIFIED,pluginType=GEMINI",
    "User-Agent": "OpenHarness (google-antigravity-bridge)",
}
_LOAD_METADATA = {
    "metadata": {
        "ideType": "IDE_UNSPECIFIED",
        "platform": "PLATFORM_UNSPECIFIED",
        "pluginType": "GEMINI",
    }
}
_DEFAULT_MODEL = "gemini-2.5-flash"
_DEFAULT_PRO_MODEL = "gemini-2.5-pro"
_MAX_RETRIES = 3
_BASE_DELAY = 1.0
_MAX_DELAY = 20.0
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
# Reasoning-effort suffixes agy appends to its model aliases; Cloud Code Assist
# wants the bare model id.
_EFFORT_SUFFIXES = ("-high", "-medium", "-low")
# Cloud Code Assist only serves these model ids today (verified live 2026-07-24);
# agy's own aliases (gemini-3.x, *-high/-low) 404, so unknowns are mapped by kind.
_KNOWN_MODELS = frozenset({"gemini-2.5-pro", "gemini-2.5-flash"})


def normalize_antigravity_model(model: str) -> str:
    """Map an agy-style / Claude model alias to a valid Cloud Code Assist model id."""
    name = (model or "").strip()
    for suffix in _EFFORT_SUFFIXES:
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    if name in _KNOWN_MODELS:
        return name
    lowered = name.lower()
    if "flash" in lowered or "haiku" in lowered:
        return _DEFAULT_MODEL
    # Everything else (Claude aliases, gemini-3.x pro variants agy exposes, etc.)
    # maps to the capable default so a stale/unknown id never 404s the request.
    return _DEFAULT_PRO_MODEL


class GoogleAntigravityApiClient:
    """Cloud Code Assist client conforming to `SupportsStreamingMessages`."""

    def __init__(
        self,
        auth_token: str,
        *,
        project_id: str | None = None,
        timeout: float | None = None,
        auth_token_resolver: Any | None = None,
    ) -> None:
        self._auth_token = auth_token
        self._project_id = project_id
        self._auth_token_resolver = auth_token_resolver
        self._client = httpx.AsyncClient(timeout=timeout or 120.0)
        # Gemini thinking models return a `thoughtSignature` alongside each
        # `functionCall`, and require it echoed back when that assistant turn is
        # replayed in history — otherwise the next request 400s. OpenHarness's
        # Anthropic-shaped ToolUseBlock has nowhere to carry it, so we keep a
        # session-scoped map keyed by the tool-use id (which round-trips through
        # the engine's message history).
        self._thought_signatures: dict[str, str] = {}

    async def close(self) -> None:
        await self._client.aclose()

    async def stream_message(self, request: ApiMessageRequest) -> AsyncIterator[ApiStreamEvent]:
        """Run one Cloud Code Assist completion, with retry on transient errors."""
        last_error: Exception | None = None
        for attempt in range(_MAX_RETRIES + 1):
            try:
                async for event in self._generate_once(request):
                    yield event
                return
            except OpenHarnessApiError:
                raise
            except Exception as exc:  # noqa: BLE001 - classified below
                last_error = exc
                if attempt >= _MAX_RETRIES or not self._is_retryable(exc):
                    raise self._translate_error(exc) from exc
                delay = min(_BASE_DELAY * (2 ** attempt), _MAX_DELAY)
                log.warning(
                    "Antigravity request failed (attempt %d/%d), retrying in %.1fs: %s",
                    attempt + 1, _MAX_RETRIES + 1, delay, exc,
                )
                yield ApiRetryEvent(
                    message=str(exc),
                    attempt=attempt + 1,
                    max_attempts=_MAX_RETRIES + 1,
                    delay_seconds=delay,
                )
                await asyncio.sleep(delay)
        if last_error is not None:
            raise self._translate_error(last_error) from last_error

    async def _generate_once(self, request: ApiMessageRequest) -> AsyncIterator[ApiStreamEvent]:
        self._refresh_token()
        project = await self._resolve_project()
        envelope = self._build_envelope(request, project)
        response = await self._client.post(
            f"{CODE_ASSIST_ENDPOINT}:generateContent",
            headers=self._headers(),
            json=envelope,
        )
        response.raise_for_status()
        payload = response.json()
        inner = payload.get("response", payload)

        blocks, text, stop_reason, signatures = _parse_candidate(inner)
        self._thought_signatures.update(signatures)
        if text:
            yield ApiTextDeltaEvent(text=text)

        usage = inner.get("usageMetadata") or {}
        input_tokens = int(usage.get("promptTokenCount", 0) or 0)
        output_tokens = int(usage.get("candidatesTokenCount", 0) or 0) + int(
            usage.get("thoughtsTokenCount", 0) or 0
        )
        yield ApiMessageCompleteEvent(
            message=ConversationMessage(role="assistant", content=blocks),
            usage=UsageSnapshot(input_tokens=input_tokens, output_tokens=output_tokens),
            stop_reason=stop_reason,
        )

    async def _resolve_project(self) -> str:
        if self._project_id:
            return self._project_id
        response = await self._client.post(
            f"{CODE_ASSIST_ENDPOINT}:loadCodeAssist",
            headers=self._headers(),
            json=_LOAD_METADATA,
        )
        response.raise_for_status()
        raw = response.json().get("cloudaicompanionProject")
        project = raw.get("id") if isinstance(raw, dict) else raw
        if not project:
            raise RequestFailure(
                "Antigravity account has no Cloud Code Assist project. Run `agy` "
                "once to complete onboarding, then retry."
            )
        self._project_id = str(project)
        return self._project_id

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._auth_token}",
            "x-activity-request-id": str(uuid.uuid4()),
            **_CODE_ASSIST_HEADERS,
        }

    def _build_envelope(self, request: ApiMessageRequest, project: str) -> dict[str, Any]:
        contents = _convert_messages(request.messages, self._thought_signatures)
        inner: dict[str, Any] = {"contents": contents}
        if request.system_prompt:
            inner["systemInstruction"] = {"parts": [{"text": request.system_prompt}]}
        if request.tools:
            inner["tools"] = [{"functionDeclarations": _convert_tools(request.tools)}]
        gen: dict[str, Any] = {}
        if request.max_tokens:
            gen["maxOutputTokens"] = request.max_tokens
        if gen:
            inner["generationConfig"] = gen
        return {
            "project": project,
            "model": normalize_antigravity_model(request.model),
            "user_prompt_id": str(uuid.uuid4()),
            "request": inner,
        }

    def _refresh_token(self) -> None:
        if self._auth_token_resolver is None:
            return
        try:
            token = self._auth_token_resolver()
        except Exception:  # noqa: BLE001 - keep the existing token on resolver failure
            return
        if token and token != self._auth_token:
            self._auth_token = token

    @staticmethod
    def _is_retryable(exc: Exception) -> bool:
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code in _RETRYABLE_STATUS
        return isinstance(exc, (httpx.TransportError, ConnectionError, TimeoutError, OSError))

    @staticmethod
    def _translate_error(exc: Exception) -> OpenHarnessApiError:
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            detail = _short_error_body(exc.response)
            if status in (401, 403):
                return AuthenticationFailure(
                    f"Antigravity auth rejected ({status}): {detail}. Run `agy` to refresh."
                )
            if status == 429:
                return RateLimitFailure(f"Antigravity rate limited (429): {detail}")
            return RequestFailure(f"Antigravity request failed ({status}): {detail}")
        return RequestFailure(f"Antigravity request failed: {exc}")


def _short_error_body(response: httpx.Response) -> str:
    try:
        data = response.json()
        return str(data.get("error", {}).get("message", ""))[:300] or response.text[:300]
    except Exception:  # noqa: BLE001
        return response.text[:300]


def _parse_candidate(
    inner: dict[str, Any],
) -> tuple[list[Any], str, str | None, dict[str, str]]:
    """Return (content blocks, joined text, stop_reason, {tool_id: thoughtSignature})."""
    candidates = inner.get("candidates") or []
    if not candidates:
        return [], "", "end_turn", {}
    candidate = candidates[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    blocks: list[Any] = []
    texts: list[str] = []
    signatures: dict[str, str] = {}
    saw_tool = False
    for part in parts:
        if "text" in part and part["text"]:
            texts.append(part["text"])
            blocks.append(TextBlock(text=part["text"]))
        elif "functionCall" in part:
            call = part["functionCall"]
            saw_tool = True
            block = ToolUseBlock(name=call.get("name", ""), input=dict(call.get("args") or {}))
            blocks.append(block)
            sig = part.get("thoughtSignature")
            if sig:
                signatures[block.id] = sig
    stop_reason = _map_finish_reason(candidate.get("finishReason"), saw_tool)
    return blocks, "".join(texts), stop_reason, signatures


def _map_finish_reason(reason: str | None, saw_tool: bool) -> str | None:
    if saw_tool:
        return "tool_use"
    return {
        "STOP": "end_turn",
        "MAX_TOKENS": "max_tokens",
        "SAFETY": "stop_sequence",
        "RECITATION": "stop_sequence",
    }.get(reason or "", "end_turn")


def _convert_messages(
    messages: list[ConversationMessage],
    signatures: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Convert OpenHarness messages to Gemini `contents`, merging consecutive turns."""
    signatures = signatures or {}
    # Gemini's `functionResponse.name` must be the tool's *name*, matching the
    # earlier `functionCall.name`. OpenHarness's ToolResultBlock only carries the
    # correlation id, so recover the name from the ToolUseBlock that preceded it.
    name_by_id: dict[str, str] = {}
    contents: list[dict[str, Any]] = []
    for message in messages:
        role = "model" if message.role == "assistant" else "user"
        parts = _message_to_parts(message, signatures, name_by_id)
        if not parts:
            continue
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": parts})
    return contents


def _message_to_parts(
    message: ConversationMessage,
    signatures: dict[str, str],
    name_by_id: dict[str, str],
) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for block in message.content:
        if isinstance(block, TextBlock):
            if block.text.strip():
                parts.append({"text": block.text})
        elif isinstance(block, ToolUseBlock):
            name_by_id[block.id] = block.name
            part: dict[str, Any] = {"functionCall": {"name": block.name, "args": block.input}}
            # Echo the thinking model's thoughtSignature back, or the API rejects
            # the replayed tool call with a 400.
            sig = signatures.get(block.id)
            if sig:
                part["thoughtSignature"] = sig
            parts.append(part)
        elif isinstance(block, ToolResultBlock):
            parts.append(
                {
                    "functionResponse": {
                        "name": name_by_id.get(block.tool_use_id, block.tool_use_id),
                        "response": {"content": block.content},
                    }
                }
            )
        elif isinstance(block, ImageBlock):
            parts.append({"inlineData": {"mimeType": block.media_type, "data": block.data}})
    return parts


def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Anthropic-style tool schemas to Gemini functionDeclarations."""
    declarations: list[dict[str, Any]] = []
    for tool in tools:
        name = tool.get("name")
        if not name:
            continue
        declarations.append(
            {
                "name": name,
                "description": tool.get("description", ""),
                "parameters": tool.get("input_schema") or tool.get("parameters") or {},
            }
        )
    return declarations
