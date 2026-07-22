"""Routing data models."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RemainingQuota:
    """Normalized remaining-quota reading for one backend.

    ``fraction_remaining`` is a 0.0–1.0 headroom figure so backends that report
    usage in incompatible units (Antigravity's per-model credit buckets vs.
    Anthropic's per-minute request/token limiters) can be compared at all. The
    normalization is deliberately lossy; the routing skill, not this dataclass,
    decides what to do with the numbers.

    ``stale`` marks a reading that must not be trusted — a failed probe, an
    unsupported backend, or a sample older than the caller's TTL. Probes set it
    instead of raising, so a provider outage degrades routing to its fallback
    heuristic rather than failing the task.
    """

    provider: str
    fraction_remaining: float
    sampled_at: float
    stale: bool = False
    detail: str = ""
