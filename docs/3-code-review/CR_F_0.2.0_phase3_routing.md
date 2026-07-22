# Code Review — F_0.2.0 Phase 3: routing decision + trajectory logging

Consolidated review across 2 rounds for the Phase 3 change (commit `810d4dc` plus
the round-1 fixes). Independent reviewer (fresh Claude sub-agent, no session
context). Converged **APPROVED** on round 2.

## Scope reviewed

`routing/decision.py`, `routing/trajectory.py`, `routing/session.py`,
`routing/types.py`, `skills/bundled/content/cli-routing.md`,
`engine/query_engine.py` (submit_message trajectory hook + per-turn usage),
`ui/runtime.py` (recorder wiring), and the accompanying tests.

## Findings and dispositions

| # | Severity | Finding | Disposition |
|---|----------|---------|-------------|
| 1 | Major | `build_trajectory_recorder` ran a blocking `urllib.urlopen(timeout=10)` (Antigravity quota probe) synchronously on the event loop, called from inside `async def build_runtime` — froze the TUI at session start for opted-in users. | **Fixed.** Made `build_trajectory_recorder` async; probe offloaded via `await asyncio.to_thread(_snapshot_quotas, settings)`; call site awaited. Verified no sync callers remain. |
| 2 | Minor | Trajectory-record call was last in `submit_message`'s `finally`, after `_update_session_memory()` (which can raise) — a memory-write failure would silently skip recording the turn, including errored/rate_limited turns. | **Fixed.** Record now emitted first in `finally`. Regression test monkeypatches `_update_session_memory` to raise and asserts the record still fired. Verified the recorder's local state isn't mutated by the memory writes. |
| 3 | Suggestion | `_snapshot_quotas` had no try/except; relied on the probes' never-raise contract. | **Fixed.** Probe calls wrapped; degrades to a partial-or-empty snapshot, handled cleanly downstream by `RoutingTrajectoryRecorder`. |
| 4 | Suggestion | Docstring said "empty snapshot" where the code actually preserves a partial snapshot. | **Fixed.** Docstring corrected to "partial or empty". |

## Verified clean (round 1)

- Per-turn token accounting avoids the `CostTracker.total` double-count across turns.
- Outcome classification reads off the yielded `ErrorEvent` (since `run_query`
  catches API failures into events rather than raising); the `except
  RateLimitFailure` clause is reachable via the compaction path, not dead code.
- `choose_provider` stale/tie/empty edge cases; skill-path validation & fallback.
- `TrajectoryLog` JSONL round-trip and corrupt-line skip.
- Architecture: engine has zero `routing/` import; Protocol-only coupling;
  dependency direction routing → engine/api.
- Security: trajectory records carry token counts and quota fractions, never
  credentials.
- Flat seed skill (`cli-routing.md`) with a loader-gotcha regression test.

## Deferred by design (not defects)

- Live per-turn provider switching — needs an Antigravity *serving* client (open
  `api_format` item from Phase 1); today only telemetry is wired.
- SkillOpt trigger (Phase 4) and spokes integration (Phase 5).

## Testing gate

lint clean; 1202 passed, 6 skipped; 1 pre-existing unrelated failure
(`test_cli_provider_use_activates_codex_profile`, fails on the base branch too).

PROMOTION_READY
