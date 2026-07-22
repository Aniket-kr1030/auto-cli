"""Assemble routing telemetry for a live session.

This is the seam between the routing primitives (probes, trajectory log) and the
runtime that builds a `QueryEngine`. It is intentionally opt-in and read-only
with respect to provider selection: when enabled it *logs* how turns on the
active subscription backend fare against observed quota, but it does not yet
switch providers. Live per-turn switching additionally needs an Antigravity
serving client (an open item from Phase 1) and is deferred until that exists.

Opt in with ``OPENHARNESS_ROUTING_TRAJECTORY_LOG=1``. Off by default, so existing
sessions make no extra network calls and behave exactly as before.
"""

from __future__ import annotations

import asyncio
import os

from openharness.routing.quota import AnthropicQuotaProbe, AntigravityQuotaProbe
from openharness.routing.trajectory import RoutingTrajectoryRecorder
from openharness.routing.types import RemainingQuota

_ENABLE_ENV_VAR = "OPENHARNESS_ROUTING_TRAJECTORY_LOG"
_SUBSCRIPTION_PROVIDERS = {"anthropic_claude", "google_antigravity"}


def routing_telemetry_enabled() -> bool:
    """Return True when trajectory logging is opted in via the environment."""
    return os.environ.get(_ENABLE_ENV_VAR, "").strip().lower() in {"1", "true", "yes", "on"}


async def build_trajectory_recorder(settings) -> RoutingTrajectoryRecorder | None:
    """Return a recorder for the active subscription provider, or ``None``.

    ``None`` (the common case) when telemetry is not opted in, or the active
    provider is not a CLI-subscription backend. Awaitable because the Antigravity
    quota probe does blocking network I/O — it is run in a worker thread so a
    slow endpoint can't stall the event loop that session startup runs on. All
    probing is best-effort: a failed probe yields a stale reading and never
    blocks or breaks session start.
    """
    if not routing_telemetry_enabled():
        return None
    try:
        _, profile = settings.resolve_profile()
        provider = profile.provider.strip()
    except Exception:  # noqa: BLE001 - never break session start over telemetry
        return None
    if provider not in _SUBSCRIPTION_PROVIDERS:
        return None

    quotas = await asyncio.to_thread(_snapshot_quotas, settings)
    return RoutingTrajectoryRecorder(chosen_provider=provider, quotas=quotas)


def _snapshot_quotas(settings) -> tuple[RemainingQuota, ...]:
    """Take a best-effort quota reading of both subscription backends.

    Runs off the event loop (see caller). Defensive by construction: any
    unexpected failure yields a partial or empty snapshot rather than
    propagating, so telemetry can never break session start.
    """
    quotas: list[RemainingQuota] = []
    try:
        quotas.append(AnthropicQuotaProbe().probe())
        token = _resolve_antigravity_token(settings)
        quotas.append(AntigravityQuotaProbe().probe(token))
    except Exception:  # noqa: BLE001 - belt-and-suspenders; probes already never raise
        pass
    return tuple(quotas)


def _resolve_antigravity_token(settings) -> str:
    """Resolve the Antigravity access token, or empty string if unavailable."""
    try:
        antigravity_settings = settings.model_copy(
            update={"active_profile": "antigravity-subscription"}
        )
        return antigravity_settings.resolve_auth().value
    except Exception:  # noqa: BLE001 - unbound/expired Antigravity is fine; probe goes stale
        return ""
