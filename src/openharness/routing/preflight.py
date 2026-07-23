"""Preflight checks for the external tools usage-aware routing depends on.

The harness installer pulls only the Python package and its declared Python
dependencies. The routed CLI subscriptions (``claude``, ``agy``) and the skill
-evolution engine (``skillopt-sleep``) are *external* prerequisites reached at
runtime via the OS keyring and ``PATH`` — they are intentionally not Python
dependencies, and routing degrades gracefully when they are absent.

This module reports what is present so the user knows what to install, without
ever failing: it is a diagnostic, never a gate. Wired to ``oh routing doctor``
and printed by the installer.
"""

from __future__ import annotations

import platform
import shutil
from collections.abc import Callable
from dataclasses import dataclass

from openharness.routing.skillopt_trigger import find_skillopt_engine

Which = Callable[[str], str | None]
EngineFinder = Callable[[], object | None]


@dataclass(frozen=True)
class PreflightItem:
    """One external prerequisite and whether it was found."""

    name: str
    label: str
    present: bool
    detail: str
    purpose: str
    remediation: str
    # A backend is what routing chooses *between*; at least one must be present
    # for routing to do anything. Non-backend tools are optional extras.
    is_backend: bool = False


def _claude_remediation() -> str:
    return "npm install -g @anthropic-ai/claude-code   then run `claude` and sign in to your subscription"


def _agy_remediation() -> str:
    if platform.system() == "Darwin":
        return "brew install --cask antigravity-cli   then run `agy` and sign in (Google account)"
    return "install the Antigravity CLI (`agy`) from https://antigravity.google , then run `agy` and sign in"


def _skillopt_remediation() -> str:
    return "pip install skillopt   (or: set SKILLOPT_SLEEP_REPO to a microsoft/SkillOpt checkout)"


def check_prerequisites(
    *,
    which: Which = shutil.which,
    skillopt_finder: EngineFinder = find_skillopt_engine,
) -> list[PreflightItem]:
    """Return the status of every external tool routing can use.

    ``which`` and ``skillopt_finder`` are injectable so this is testable without
    touching the real environment.
    """
    items: list[PreflightItem] = []

    claude = which("claude")
    items.append(
        PreflightItem(
            name="claude",
            label="Claude CLI subscription",
            present=bool(claude),
            detail=claude or "(not found on PATH)",
            purpose="routed backend",
            remediation=_claude_remediation(),
            is_backend=True,
        )
    )

    agy = which("agy")
    items.append(
        PreflightItem(
            name="agy",
            label="Antigravity CLI subscription",
            present=bool(agy),
            detail=agy or "(not found on PATH)",
            purpose="routed backend",
            remediation=_agy_remediation(),
            is_backend=True,
        )
    )

    engine = skillopt_finder()
    items.append(
        PreflightItem(
            name="skillopt-sleep",
            label="SkillOpt-Sleep engine",
            present=engine is not None,
            detail="found" if engine is not None else "(not found)",
            purpose="`oh routing evolve` (skill evolution)",
            remediation=_skillopt_remediation(),
        )
    )

    npx = which("npx")
    items.append(
        PreflightItem(
            name="npx",
            label="Node / npx",
            present=bool(npx),
            detail=npx or "(not found on PATH)",
            purpose="`npx spokes check` (contributor architecture lint)",
            remediation="install Node.js from https://nodejs.org (only needed to run the spokes linter)",
        )
    )

    return items


def backends_present(items: list[PreflightItem]) -> int:
    """How many routed backends are available."""
    return sum(1 for it in items if it.is_backend and it.present)


def format_preflight_report(items: list[PreflightItem]) -> str:
    """Render a human-readable status report with remediation for what's missing."""
    lines = ["Usage-aware routing — prerequisite check", ""]
    for it in items:
        mark = "✓" if it.present else "✗"
        lines.append(f"  {mark} {it.label:<28} {it.detail}")
        lines.append(f"      purpose: {it.purpose}")
        if not it.present:
            lines.append(f"      install: {it.remediation}")
    lines.append("")

    n_backends = backends_present(items)
    if n_backends >= 2:
        lines.append("Routing ready: both backends available — it can route by remaining quota.")
    elif n_backends == 1:
        present = next(it.label for it in items if it.is_backend and it.present)
        lines.append(
            f"Partial: only {present} is set up. Routing runs but has nothing to switch to — "
            "install the other backend to get quota-aware routing."
        )
    else:
        lines.append(
            "No routed backend found. Install and sign in to at least one of `claude` / `agy` "
            "before routing can do anything."
        )
    return "\n".join(lines)
