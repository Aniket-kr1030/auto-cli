from __future__ import annotations

import pytest

from openharness.routing.decision import ROUTING_SKILL_NAME, choose_provider
from openharness.routing.types import RemainingQuota


def _quota(provider: str, fraction: float, *, stale: bool = False) -> RemainingQuota:
    return RemainingQuota(
        provider=provider,
        fraction_remaining=fraction,
        sampled_at=0.0,
        stale=stale,
    )


def test_heuristic_picks_most_headroom():
    decision = choose_provider(
        [_quota("anthropic_claude", 0.3), _quota("google_antigravity", 0.9)]
    )

    assert decision.provider == "google_antigravity"
    assert decision.used_skill is False


def test_heuristic_ignores_stale_readings():
    # The stale backend has a higher number but can't be trusted.
    decision = choose_provider(
        [
            _quota("google_antigravity", 0.95, stale=True),
            _quota("anthropic_claude", 0.4),
        ]
    )

    assert decision.provider == "anthropic_claude"


def test_heuristic_keeps_first_candidate_when_all_stale():
    decision = choose_provider(
        [
            _quota("anthropic_claude", 0.4, stale=True),
            _quota("google_antigravity", 0.9, stale=True),
        ]
    )

    assert decision.provider == "anthropic_claude"
    assert "stale" in decision.reason


def test_heuristic_tie_is_stable_to_first_candidate():
    decision = choose_provider(
        [_quota("anthropic_claude", 0.5), _quota("google_antigravity", 0.5)]
    )

    assert decision.provider == "anthropic_claude"


def test_empty_candidates_raises():
    with pytest.raises(ValueError):
        choose_provider([])


def test_skill_path_selects_when_decider_returns_valid_provider():
    calls: list[str] = []

    def decider(prompt: str) -> str:
        calls.append(prompt)
        return "google_antigravity"

    decision = choose_provider(
        [_quota("anthropic_claude", 0.9), _quota("google_antigravity", 0.2)],
        skill_content="# cli-routing\nPrefer antigravity for this test.",
        decider=decider,
    )

    # Skill overrode the heuristic (which would have picked anthropic on headroom).
    assert decision.provider == "google_antigravity"
    assert decision.used_skill is True
    assert calls, "decider should have been invoked"
    assert "0.90 remaining" in calls[0]


def test_skill_path_falls_back_when_decider_returns_garbage():
    decision = choose_provider(
        [_quota("anthropic_claude", 0.9), _quota("google_antigravity", 0.2)],
        skill_content="# cli-routing",
        decider=lambda _prompt: "not-a-backend",
    )

    assert decision.provider == "anthropic_claude"
    assert decision.used_skill is False


def test_skill_path_falls_back_when_decider_raises():
    def decider(_prompt: str) -> str:
        raise RuntimeError("model unavailable")

    decision = choose_provider(
        [_quota("anthropic_claude", 0.9), _quota("google_antigravity", 0.2)],
        skill_content="# cli-routing",
        decider=decider,
    )

    assert decision.provider == "anthropic_claude"
    assert decision.used_skill is False


def test_skill_path_skipped_when_any_quota_stale():
    # A stale reading means the skill can't be handed trustworthy numbers, so the
    # deterministic path governs even though a skill and decider are present.
    called = False

    def decider(_prompt: str) -> str:
        nonlocal called
        called = True
        return "google_antigravity"

    decision = choose_provider(
        [
            _quota("anthropic_claude", 0.4),
            _quota("google_antigravity", 0.9, stale=True),
        ],
        skill_content="# cli-routing",
        decider=decider,
    )

    assert called is False
    assert decision.provider == "anthropic_claude"


def test_bundled_seed_skill_is_registered():
    # Regression guard for the flat-file loader gotcha: the seed skill must land
    # in the SkillRegistry, or decision.py silently loses its skill-driven path.
    from openharness.skills.bundled import get_bundled_skills

    names = {skill.name for skill in get_bundled_skills()}
    assert ROUTING_SKILL_NAME in names
