"""Choose which CLI-subscription backend a turn should use.

The decision is deterministic by default — among backends with fresh quota
readings, the one with the most remaining headroom wins. When a routing skill
(the bundled ``cli-routing`` seed, or a SkillOpt-evolved ``best_skill.md`` that
overrides it) is loaded *and* a decider callable is supplied, the skill's
guidance drives the choice instead; anything the skill returns is validated
against the real candidates and falls back to the heuristic if invalid.

Keeping the model-in-the-loop path optional avoids making every turn depend on
an extra model call, and guarantees routing still works before any skill exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

from openharness.routing.types import RemainingQuota

# A decider turns a rendered decision prompt into a provider name. Injected so
# the skill-driven path can call a cheap model without decision.py depending on
# any client.
Decider = Callable[[str], str]

ROUTING_SKILL_NAME = "cli-routing"


@dataclass(frozen=True)
class RoutingDecision:
    """The chosen backend plus why it was chosen (for trajectory metadata)."""

    provider: str
    reason: str
    used_skill: bool


def choose_provider(
    quotas: Sequence[RemainingQuota],
    *,
    skill_content: str | None = None,
    decider: Decider | None = None,
    task_context: str | None = None,
) -> RoutingDecision:
    """Return the backend to use for the next turn.

    ``quotas`` are the candidate backends' readings. ``skill_content`` is the
    routing skill's markdown, if loaded; ``decider`` runs the skill-driven
    prompt, if available. Both must be present, and every candidate reading must
    be fresh, for the skill path to run — otherwise the deterministic heuristic
    governs.
    """
    candidates = list(quotas)
    if not candidates:
        raise ValueError("choose_provider requires at least one candidate quota")

    valid_providers = {q.provider for q in candidates}
    all_fresh = all(not q.stale for q in candidates)

    if skill_content and decider is not None and all_fresh:
        prompt = render_decision_prompt(skill_content, candidates, task_context)
        try:
            raw = decider(prompt)
        except Exception:  # noqa: BLE001 - a failing decider must not break routing
            raw = ""
        picked = (raw or "").strip()
        if picked in valid_providers:
            return RoutingDecision(
                provider=picked,
                reason="selected by cli-routing skill",
                used_skill=True,
            )
        # Skill returned nothing usable; fall through to the heuristic.

    return _heuristic_decision(candidates)


def _heuristic_decision(candidates: list[RemainingQuota]) -> RoutingDecision:
    """Pick the freshest-highest-headroom backend deterministically.

    Ties and equal fractions resolve to the earlier candidate, so the result is
    stable for a given candidate order.
    """
    fresh = [q for q in candidates if not q.stale]
    if not fresh:
        # Nothing trustworthy to compare — keep the first candidate rather than
        # inventing a preference from stale numbers.
        first = candidates[0]
        return RoutingDecision(
            provider=first.provider,
            reason="all quota readings stale; kept first candidate",
            used_skill=False,
        )

    # max() keeps the first element on ties, so a stable order in gives a stable
    # choice out.
    best = max(fresh, key=lambda q: q.fraction_remaining)
    return RoutingDecision(
        provider=best.provider,
        reason=f"most remaining headroom ({best.fraction_remaining:.2f})",
        used_skill=False,
    )


def render_decision_prompt(
    skill_content: str,
    quotas: Sequence[RemainingQuota],
    task_context: str | None,
) -> str:
    """Render the skill plus current quota readings into a decision prompt."""
    lines = [
        skill_content.strip(),
        "",
        "## Current backend quota",
    ]
    for quota in quotas:
        lines.append(
            f"- {quota.provider}: {quota.fraction_remaining:.2f} remaining"
            + (" (stale)" if quota.stale else "")
        )
    if task_context:
        lines.extend(["", "## Task", task_context.strip()])
    lines.extend(
        [
            "",
            "Reply with exactly one backend name from the list above and nothing else.",
        ]
    )
    return "\n".join(lines)
