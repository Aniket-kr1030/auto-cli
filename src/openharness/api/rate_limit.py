"""Capture of Anthropic rate-limit response headers.

Anthropic reports *remaining* headroom only on live response headers, and the
shape differs by auth type:

* **Subscription / OAuth** (Claude Code, Pro/Max — the case this feature routes
  on) returns ``anthropic-ratelimit-unified-*`` headers describing rolling
  usage windows: a 5-hour and a 7-day window, each with a ``utilization`` in
  ``[0, 1]``. These are the signal for subscription quota; the per-minute
  request/token headers are absent here.
* **API key** (pay-as-you-go) returns the documented
  ``anthropic-ratelimit-{requests,input-tokens,output-tokens}-*`` per-minute
  limiters instead.

Both are captured. The Rate Limits API is not usable for either: it returns
configured ceilings (no remaining figure) and needs an Admin API key that
subscription users cannot create — so response headers are the only source.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

STATUS_ALLOWED = "allowed"


@dataclass(frozen=True)
class RateLimitSnapshot:
    """Most recent rate-limit headers seen from an Anthropic response."""

    provider: str
    # Subscription/OAuth unified windows (utilization in [0, 1]).
    unified_5h_utilization: float | None = None
    unified_7d_utilization: float | None = None
    unified_status: str | None = None
    # API-key per-minute limiters.
    requests_limit: int | None = None
    requests_remaining: int | None = None
    input_tokens_limit: int | None = None
    input_tokens_remaining: int | None = None
    output_tokens_limit: int | None = None
    output_tokens_remaining: int | None = None
    sampled_at: float = 0.0

    @property
    def fraction_remaining(self) -> float | None:
        """Return the tightest remaining fraction across whatever was reported.

        Subscription unified windows take priority when present, since the
        per-minute limiters do not appear on the OAuth path. Returns ``None``
        when neither family carried usable data.
        """
        utilizations = [
            util
            for util in (self.unified_5h_utilization, self.unified_7d_utilization)
            if util is not None
        ]
        if utilizations:
            # The most-utilized window is the binding constraint. A rejected
            # status means no headroom regardless of the reported number.
            remaining = 1.0 - max(utilizations)
            if self.unified_status is not None and self.unified_status != STATUS_ALLOWED:
                remaining = 0.0
            return max(0.0, min(1.0, remaining))

        fractions = [
            remaining / limit
            for limit, remaining in (
                (self.requests_limit, self.requests_remaining),
                (self.input_tokens_limit, self.input_tokens_remaining),
                (self.output_tokens_limit, self.output_tokens_remaining),
            )
            if limit is not None and remaining is not None and limit > 0
        ]
        if not fractions:
            return None
        return max(0.0, min(1.0, min(fractions)))


_LATEST: dict[str, RateLimitSnapshot] = {}


def _header_getter(headers: object):
    """Return a safe ``get`` callable for a headers mapping, or ``None``."""
    getter = getattr(headers, "get", None)
    return getter if callable(getter) else None


def record_rate_limit_headers(provider: str, headers: object) -> RateLimitSnapshot | None:
    """Record Anthropic rate-limit headers from a response.

    Accepts any mapping-like headers object. Returns the stored snapshot, or
    ``None`` when the response carried no usable rate-limit headers. Never
    raises — header capture must not be able to break a live request.
    """
    get = _header_getter(headers)
    if get is None:
        return None

    def _num(name: str, cast):
        try:
            raw = get(name)
        except Exception:
            return None
        if raw is None:
            return None
        try:
            return cast(str(raw).strip())
        except (TypeError, ValueError):
            return None

    def _status(name: str) -> str | None:
        try:
            raw = get(name)
        except Exception:
            return None
        return str(raw).strip() if raw is not None else None

    snapshot = RateLimitSnapshot(
        provider=provider,
        unified_5h_utilization=_num("anthropic-ratelimit-unified-5h-utilization", float),
        unified_7d_utilization=_num("anthropic-ratelimit-unified-7d-utilization", float),
        unified_status=_status("anthropic-ratelimit-unified-status"),
        requests_limit=_num("anthropic-ratelimit-requests-limit", int),
        requests_remaining=_num("anthropic-ratelimit-requests-remaining", int),
        input_tokens_limit=_num("anthropic-ratelimit-input-tokens-limit", int),
        input_tokens_remaining=_num("anthropic-ratelimit-input-tokens-remaining", int),
        output_tokens_limit=_num("anthropic-ratelimit-output-tokens-limit", int),
        output_tokens_remaining=_num("anthropic-ratelimit-output-tokens-remaining", int),
        sampled_at=time.time(),
    )
    if snapshot.fraction_remaining is None:
        return None
    _LATEST[provider] = snapshot
    return snapshot


def latest_rate_limit(provider: str) -> RateLimitSnapshot | None:
    """Return the most recent recorded snapshot for *provider*, if any."""
    return _LATEST.get(provider)


def clear_rate_limits() -> None:
    """Drop all recorded snapshots (test helper)."""
    _LATEST.clear()
