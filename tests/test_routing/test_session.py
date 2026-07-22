from __future__ import annotations

import pytest

from openharness.config.settings import Settings
from openharness.routing.session import (
    build_trajectory_recorder,
    routing_telemetry_enabled,
)


@pytest.fixture(autouse=True)
def _clear_gate(monkeypatch):
    monkeypatch.delenv("OPENHARNESS_ROUTING_TRAJECTORY_LOG", raising=False)
    yield


async def test_disabled_by_default(monkeypatch):
    assert routing_telemetry_enabled() is False
    assert await build_trajectory_recorder(Settings(active_profile="claude-subscription")) is None


def test_gate_accepts_truthy_values(monkeypatch):
    for value in ("1", "true", "YES", "on"):
        monkeypatch.setenv("OPENHARNESS_ROUTING_TRAJECTORY_LOG", value)
        assert routing_telemetry_enabled() is True


async def test_returns_none_for_non_subscription_provider(monkeypatch):
    monkeypatch.setenv("OPENHARNESS_ROUTING_TRAJECTORY_LOG", "1")
    # An API-key profile is not a CLI-subscription backend; nothing to route.
    assert await build_trajectory_recorder(Settings(active_profile="claude-api")) is None


async def test_builds_recorder_for_active_subscription(monkeypatch):
    monkeypatch.setenv("OPENHARNESS_ROUTING_TRAJECTORY_LOG", "1")
    # Keep session start offline: stub both probes so no network call happens.
    monkeypatch.setattr(
        "openharness.routing.session.AnthropicQuotaProbe.probe",
        lambda self: _stub_quota("anthropic_claude"),
    )
    monkeypatch.setattr(
        "openharness.routing.session.AntigravityQuotaProbe.probe",
        lambda self, token: _stub_quota("google_antigravity"),
    )

    recorder = await build_trajectory_recorder(Settings(active_profile="claude-subscription"))

    assert recorder is not None
    assert recorder._chosen_provider == "anthropic_claude"
    assert {q.provider for q in recorder._quotas} == {
        "anthropic_claude",
        "google_antigravity",
    }


def _stub_quota(provider: str):
    from openharness.routing.types import RemainingQuota

    return RemainingQuota(provider=provider, fraction_remaining=1.0, sampled_at=0.0)
