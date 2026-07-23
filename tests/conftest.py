"""Shared test fixtures."""

from __future__ import annotations

import os

import pytest
import pytest_asyncio

from openharness.tasks.manager import shutdown_task_manager

# Provider/model/auth env vars that silently override resolved `Settings` (see
# `config/settings.py`'s `_apply_env_overrides` and the auth-source env lookups).
# A developer whose shell exports any of these — common for anyone pointing a
# CLI at a proxy or gateway — would otherwise get different test results than
# CI, because a test that never sets them still inherits them. Deliberately
# excludes location vars like OPENHARNESS_CONFIG_DIR/OPENHARNESS_DATA_DIR:
# clearing those would push tests that rely on them onto the developer's real
# config and data directories.
_OVERRIDE_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENHARNESS_ANTHROPIC_API_KEY",
    "OPENHARNESS_API_FORMAT",
    "OPENHARNESS_AUTO_COMPACT_THRESHOLD_TOKENS",
    "OPENHARNESS_BASE_URL",
    "OPENHARNESS_CONTEXT_WINDOW_TOKENS",
    "OPENHARNESS_MAX_TOKENS",
    "OPENHARNESS_MAX_TURNS",
    "OPENHARNESS_MODEL",
    "OPENHARNESS_OPENAI_API_KEY",
    "OPENHARNESS_PROFILE",
    "OPENHARNESS_PROVIDER",
    "OPENHARNESS_TIMEOUT",
    "DASHSCOPE_API_KEY",
    "GEMINI_API_KEY",
    "MINIMAX_API_KEY",
    "MODELSCOPE_API_KEY",
    "MOONSHOT_API_KEY",
    "NVIDIA_API_KEY",
)


@pytest.fixture(autouse=True)
def _isolate_provider_env():
    """Keep tests hermetic against provider env vars set in the developer's shell.

    Runs before each test body, so a test that wants one of these set can still
    `monkeypatch.setenv` it normally.

    Deliberately does *not* request pytest's `monkeypatch` fixture. Doing so
    would pull `monkeypatch` into the graph as a dependency of an autouse
    fixture, setting it up earlier and therefore tearing it down *later* —
    after the async task-manager fixture below. That fixture runs an event
    loop on teardown, which would then observe a test's still-patched
    `time.monotonic` stub instead of the restored builtin.
    """
    saved = {name: os.environ.pop(name, None) for name in _OVERRIDE_ENV_VARS}
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@pytest_asyncio.fixture(autouse=True)
async def _reset_background_task_manager():
    yield
    await shutdown_task_manager()
