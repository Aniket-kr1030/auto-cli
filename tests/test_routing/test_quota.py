from __future__ import annotations

import json
import time
import urllib.error

import pytest

from openharness.api.rate_limit import (
    clear_rate_limits,
    latest_rate_limit,
    record_rate_limit_headers,
)
from openharness.routing.quota import AnthropicQuotaProbe, AntigravityQuotaProbe


@pytest.fixture(autouse=True)
def _clear_rate_limit_store():
    clear_rate_limits()
    yield
    clear_rate_limits()


def _quota_response(buckets: list[dict]) -> bytes:
    return json.dumps({"buckets": buckets}).encode("utf-8")


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args) -> bool:
        return False


def _patch_urlopen(monkeypatch, body: bytes | Exception):
    def _urlopen(request, timeout=None):
        if isinstance(body, Exception):
            raise body
        return _FakeResponse(body)

    monkeypatch.setattr("openharness.routing.quota.urllib.request.urlopen", _urlopen)


# --- Antigravity -----------------------------------------------------------


def test_antigravity_probe_reads_remaining_fraction(monkeypatch):
    _patch_urlopen(
        monkeypatch,
        _quota_response(
            [
                {"modelId": "gemini-2.5-pro", "remainingFraction": 0.8},
                {"modelId": "gemini-2.5-flash", "remainingFraction": 0.5},
            ]
        ),
    )

    quota = AntigravityQuotaProbe().probe("ya29.token")

    assert quota.stale is False
    assert quota.provider == "google_antigravity"
    # The tightest bucket is the binding constraint.
    assert quota.fraction_remaining == 0.5


def test_antigravity_probe_treats_missing_fraction_as_exhausted(monkeypatch):
    # proto3 JSON omits zero-valued fields, so a bucket with no remainingFraction
    # is exhausted. Reading it as "full" would route work to a dead backend.
    _patch_urlopen(
        monkeypatch,
        _quota_response(
            [
                {"modelId": "gemini-2.5-pro", "remainingFraction": 0.9},
                {"modelId": "gemini-2.5-flash"},
            ]
        ),
    )

    quota = AntigravityQuotaProbe().probe("ya29.token")

    assert quota.stale is False
    assert quota.fraction_remaining == 0.0


def test_antigravity_probe_can_select_a_single_model_bucket(monkeypatch):
    _patch_urlopen(
        monkeypatch,
        _quota_response(
            [
                {"modelId": "gemini-2.5-pro", "remainingFraction": 0.9},
                {"modelId": "gemini-2.5-flash", "remainingFraction": 0.1},
            ]
        ),
    )

    quota = AntigravityQuotaProbe(model_id="gemini-2.5-pro").probe("ya29.token")

    assert quota.stale is False
    assert quota.fraction_remaining == 0.9


def test_antigravity_probe_is_stale_for_unknown_model(monkeypatch):
    _patch_urlopen(
        monkeypatch,
        _quota_response([{"modelId": "gemini-2.5-pro", "remainingFraction": 0.9}]),
    )

    quota = AntigravityQuotaProbe(model_id="not-a-model").probe("ya29.token")

    assert quota.stale is True
    assert "not-a-model" in quota.detail


def test_antigravity_probe_is_stale_on_http_error(monkeypatch):
    _patch_urlopen(
        monkeypatch,
        urllib.error.HTTPError("url", 403, "Forbidden", {}, None),
    )

    quota = AntigravityQuotaProbe().probe("ya29.token")

    assert quota.stale is True
    assert "403" in quota.detail


def test_antigravity_probe_is_stale_on_unexpected_response_shape(monkeypatch):
    # The endpoint is undocumented and may change shape without notice; that must
    # degrade routing, not raise.
    _patch_urlopen(monkeypatch, json.dumps({"somethingElse": []}).encode("utf-8"))

    quota = AntigravityQuotaProbe().probe("ya29.token")

    assert quota.stale is True


def test_antigravity_probe_is_stale_without_token():
    quota = AntigravityQuotaProbe().probe("")

    assert quota.stale is True


# --- Anthropic -------------------------------------------------------------


def test_record_unified_subscription_headers():
    # The subscription/OAuth path reports rolling-window utilization, not
    # per-minute limiters. 5h at 41% used is the binding window here.
    snapshot = record_rate_limit_headers(
        "anthropic",
        {
            "anthropic-ratelimit-unified-5h-utilization": "0.41",
            "anthropic-ratelimit-unified-7d-utilization": "0.1",
            "anthropic-ratelimit-unified-status": "allowed",
        },
    )

    assert snapshot is not None
    # remaining = 1 - max(0.41, 0.1) = 0.59
    assert snapshot.fraction_remaining == pytest.approx(0.59)


def test_unified_rejected_status_means_no_headroom():
    snapshot = record_rate_limit_headers(
        "anthropic",
        {
            "anthropic-ratelimit-unified-5h-utilization": "0.2",
            "anthropic-ratelimit-unified-status": "rejected",
        },
    )

    assert snapshot is not None
    assert snapshot.fraction_remaining == 0.0


def test_unified_windows_take_priority_over_per_minute():
    # If both families are somehow present, the subscription windows win, since
    # they are what the OAuth path actually reports.
    snapshot = record_rate_limit_headers(
        "anthropic",
        {
            "anthropic-ratelimit-unified-5h-utilization": "0.3",
            "anthropic-ratelimit-requests-limit": "1000",
            "anthropic-ratelimit-requests-remaining": "10",
        },
    )

    assert snapshot is not None
    assert snapshot.fraction_remaining == pytest.approx(0.7)


def test_record_rate_limit_headers_computes_tightest_fraction():
    snapshot = record_rate_limit_headers(
        "anthropic",
        {
            "anthropic-ratelimit-requests-limit": "1000",
            "anthropic-ratelimit-requests-remaining": "900",
            "anthropic-ratelimit-input-tokens-limit": "2000000",
            "anthropic-ratelimit-input-tokens-remaining": "500000",
        },
    )

    assert snapshot is not None
    # 500000/2000000 = 0.25 is tighter than 900/1000 = 0.9
    assert snapshot.fraction_remaining == 0.25
    assert latest_rate_limit("anthropic") is snapshot


def test_record_rate_limit_headers_ignores_response_without_limits():
    assert record_rate_limit_headers("anthropic", {"content-type": "application/json"}) is None
    assert latest_rate_limit("anthropic") is None


def test_record_rate_limit_headers_survives_bad_values():
    snapshot = record_rate_limit_headers(
        "anthropic",
        {
            "anthropic-ratelimit-requests-limit": "not-a-number",
            "anthropic-ratelimit-input-tokens-limit": "1000",
            "anthropic-ratelimit-input-tokens-remaining": "250",
        },
    )

    assert snapshot is not None
    assert snapshot.fraction_remaining == 0.25


def test_anthropic_probe_is_stale_before_any_request():
    quota = AnthropicQuotaProbe().probe()

    assert quota.stale is True
    assert "no rate-limit headers captured" in quota.detail


def test_anthropic_probe_reads_captured_headers():
    record_rate_limit_headers(
        "anthropic",
        {
            "anthropic-ratelimit-requests-limit": "1000",
            "anthropic-ratelimit-requests-remaining": "400",
        },
    )

    quota = AnthropicQuotaProbe().probe()

    assert quota.stale is False
    assert quota.provider == "anthropic_claude"
    assert quota.fraction_remaining == 0.4


def test_anthropic_probe_marks_old_headers_stale(monkeypatch):
    record_rate_limit_headers(
        "anthropic",
        {
            "anthropic-ratelimit-requests-limit": "1000",
            "anthropic-ratelimit-requests-remaining": "400",
        },
    )
    # Jump the clock past the freshness window rather than sleeping. Bind the real
    # clock first so the replacement doesn't call itself.
    future = time.time() + 3600
    monkeypatch.setattr("openharness.routing.quota.time.time", lambda: future)

    quota = AnthropicQuotaProbe(max_age_seconds=60).probe()

    assert quota.stale is True
    # The value is still surfaced so a caller can decide to use it anyway.
    assert quota.fraction_remaining == 0.4
