# Code Review — F_0.2.0 Phase 6: Antigravity serving client

Consolidated review across 2 rounds for `api/google_antigravity_client.py`, the runtime wiring, and
tests. Independent reviewer (fresh Claude sub-agent). Converged **APPROVED** on round 2.

## Findings and dispositions

| # | Severity | Finding | Disposition |
|---|----------|---------|-------------|
| 1 | Major | `functionResponse.name` was set to the internal `toolu_` correlation id instead of the tool's function name (Gemini requires it match the earlier `functionCall.name`). The single-tool-call live test masked it; parallel/multiple tool calls in one turn would misbehave. | **Fixed.** `_convert_messages` threads a `{tool_use_id: name}` map (populated when a `ToolUseBlock` is seen, which precedes its `ToolResultBlock`), and `functionResponse.name` uses it. |
| 2 | Minor | The functionResponse test asserted `response.content` but not `name`, letting #1 slip through. | **Fixed.** Assertion added, plus a new `test_parallel_tool_results_get_their_own_names` (two tools in one turn → each gets its matching name) — a genuine regression guard that fails against the pre-fix code. |
| 3 | Minor | Empty-blocks substitution `blocks=[TextBlock(text="")]` diverged from the sibling clients (which leave `content=[]`). | **Fixed.** Removed; terminal event emits `content=[]`, matching siblings. |

## Verified clean (round 1)

- Wiring order: `google_antigravity` branch precedes the `api_format=="openai"` branch in
  `_resolve_api_client_from_settings` (the profile carries `api_format="openai"` but speaks Code
  Assist).
- Error boundary: every exit from `stream_message` yields events or raises an `OpenHarnessApiError`
  subclass (auth / ratelimit / request) — no unclassified exception leaks to the engine.
- `thoughtSignature` capture/replay keyed by `ToolUseBlock.id` (correct — ids are unique per call).
- Usage math (`input=promptTokenCount`, `output=candidatesTokenCount+thoughtsTokenCount`),
  `finishReason`→`stop_reason`, envelope shape, project resolution + caching — all sound.
- No token/secret logged; bearer only in the `Authorization` header.
- `httpx.AsyncClient.close()` is unused across all three clients (pre-existing pattern, not a
  regression).

## Live verification

Beyond the 17 `httpx.MockTransport` tests: `oh -p` serves text via Antigravity, and a multi-turn
agentic task (write a file, read it back, confirm contents) completes end-to-end through `oh`'s own
agent loop on the Antigravity backend — the whole point of the phase.

## Deferred (noted, not defects)

- SSE streaming (`:streamGenerateContent?alt=sse`).
- Persisting `thoughtSignature`s across session resume (currently session-scoped).
- Live per-turn provider *switching* (now unblocked — both backends can serve).

## Testing gate

lint clean; 1242 passed, 6 skipped, 0 failures. Phase 6 added 17 tests.

PROMOTION_READY
