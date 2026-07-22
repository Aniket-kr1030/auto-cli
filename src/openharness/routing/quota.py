"""Remaining-quota probes for the CLI-subscription backends.

The two backends expose remaining headroom very differently:

* **Antigravity** answers ``POST /v1internal:retrieveUserQuota`` on
  ``cloudcode-pa.googleapis.com`` with per-model buckets that already carry a
  ``remainingFraction``. This endpoint is undocumented and lives under an
  explicitly ``v1internal`` namespace, so it is treated as best-effort: any
  change in its shape degrades to a stale reading rather than an exception.
* **Anthropic** has no queryable remaining-quota endpoint. Its Rate Limits API
  returns configured ceilings (not remaining capacity) and requires an Admin API
  key that subscription users do not have, so the only usable signal is the
  ``anthropic-ratelimit-*`` response headers captured in
  :mod:`openharness.api.rate_limit` during normal requests.

Probes never raise. A failed probe returns ``stale=True`` so routing falls back
to its documented heuristic.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from openharness.routing.types import RemainingQuota

ANTIGRAVITY_QUOTA_HOST = "cloudcode-pa.googleapis.com"
ANTIGRAVITY_QUOTA_PATH = "/v1internal:retrieveUserQuota"
DEFAULT_TIMEOUT_SECONDS = 10.0


class AntigravityQuotaProbe:
    """Read remaining Antigravity credit headroom from the Cloud Code backend."""

    provider = "google_antigravity"

    def __init__(
        self,
        *,
        host: str = ANTIGRAVITY_QUOTA_HOST,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        model_id: str | None = None,
    ) -> None:
        self._host = host
        self._timeout = timeout
        self._model_id = model_id

    def probe(self, access_token: str) -> RemainingQuota:
        """Return remaining quota, or a stale reading if the backend can't be read."""
        if not access_token:
            return self._stale("no access token available")
        try:
            payload = self._fetch(access_token)
        except urllib.error.HTTPError as exc:
            return self._stale(f"HTTP {exc.code} from {self._host}")
        except Exception as exc:  # noqa: BLE001 - undocumented API; degrade, never raise
            return self._stale(f"{type(exc).__name__}: {exc}")
        return self._interpret(payload)

    def _fetch(self, access_token: str) -> dict:
        request = urllib.request.Request(
            f"https://{self._host}{ANTIGRAVITY_QUOTA_PATH}",
            data=b"{}",
            method="POST",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def _interpret(self, payload: dict) -> RemainingQuota:
        buckets = payload.get("buckets")
        if not isinstance(buckets, list) or not buckets:
            return self._stale("response contained no quota buckets")

        fractions: list[float] = []
        matched_model = False
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            if self._model_id is not None:
                if bucket.get("modelId") != self._model_id:
                    continue
                matched_model = True
            # proto3 JSON omits zero-valued fields, so an absent remainingFraction
            # means *exhausted*, not full. Defaulting this to 1.0 would route work
            # to a backend with no quota left.
            raw = bucket.get("remainingFraction", 0.0)
            try:
                fractions.append(max(0.0, min(1.0, float(raw))))
            except (TypeError, ValueError):
                continue

        if self._model_id is not None and not matched_model:
            return self._stale(f"no quota bucket for model {self._model_id!r}")
        if not fractions:
            return self._stale("no readable remainingFraction in any bucket")

        # The tightest bucket is the binding constraint.
        return RemainingQuota(
            provider=self.provider,
            fraction_remaining=min(fractions),
            sampled_at=time.time(),
            stale=False,
            detail=f"{len(fractions)} bucket(s) from {self._host}",
        )

    def _stale(self, detail: str) -> RemainingQuota:
        return RemainingQuota(
            provider=self.provider,
            fraction_remaining=0.0,
            sampled_at=time.time(),
            stale=True,
            detail=detail,
        )


class AnthropicQuotaProbe:
    """Read remaining Anthropic headroom from captured rate-limit headers.

    Anthropic publishes no endpoint returning *remaining* quota, so this reads
    the headers recorded from live responses. Before the first request of a
    session there is nothing to read, and the probe reports a stale reading.
    """

    provider = "anthropic_claude"

    def __init__(self, *, max_age_seconds: float = 120.0) -> None:
        self._max_age_seconds = max_age_seconds

    def probe(self) -> RemainingQuota:
        """Return remaining quota from the last captured response headers."""
        from openharness.api.rate_limit import latest_rate_limit

        snapshot = latest_rate_limit("anthropic")
        if snapshot is None:
            return self._stale("no rate-limit headers captured yet this session")

        fraction = snapshot.fraction_remaining
        if fraction is None:
            return self._stale("captured headers carried no usable limiter pair")

        age = time.time() - snapshot.sampled_at
        if age > self._max_age_seconds:
            return RemainingQuota(
                provider=self.provider,
                fraction_remaining=fraction,
                sampled_at=snapshot.sampled_at,
                stale=True,
                detail=f"headers are {age:.0f}s old (max {self._max_age_seconds:.0f}s)",
            )

        return RemainingQuota(
            provider=self.provider,
            fraction_remaining=fraction,
            sampled_at=snapshot.sampled_at,
            stale=False,
            detail="from anthropic-ratelimit-unified/per-minute response headers",
        )

    def _stale(self, detail: str) -> RemainingQuota:
        return RemainingQuota(
            provider=self.provider,
            fraction_remaining=0.0,
            sampled_at=time.time(),
            stale=True,
            detail=detail,
        )
