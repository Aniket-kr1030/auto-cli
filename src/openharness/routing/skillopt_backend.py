"""Auto-select a free/local backend for SkillOpt skill evolution.

The user's intent: evolution should run on a **local or self-hosted** model —
never the Claude subscription. This resolves, in order of preference:

  1. **LM Studio** — local, free, if a model is loaded (the default).
  2. **DeepSeek** — OpenAI-compatible cloud, if a key is configured.

Both are reached through SkillOpt's ``openai`` backend (an OpenAI-compatible
Chat Completions client), which reads its endpoint/key/model from the
``SKILLOPT_OPENAI_*`` environment variables this module fills in.

Antigravity is intentionally *not* offered here: Cloud Code Assist is not an
OpenAI-compatible endpoint, so it needs its own SkillOpt backend adapter (a
separate piece of work) before it can drive evolution.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# skillopt's --backend name for the OpenAI-compatible client we added.
_OPENAI_BACKEND = "openai"
_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
# DeepSeek's OpenAI-compatible model id (deepseek-v4-flash is a ModelScope alias;
# the native OpenAI API serves `deepseek-chat`). Overridable via env.
_DEEPSEEK_DEFAULT_MODEL = "deepseek-chat"


@dataclass(frozen=True)
class EvolutionBackend:
    """A resolved SkillOpt evolution backend and the env its subprocess needs."""

    name: str
    model: str
    label: str
    env: dict[str, str] = field(default_factory=dict)


def _try_lmstudio() -> EvolutionBackend | None:
    """LM Studio if its server is up with a model loaded."""
    try:
        from openharness.api.lmstudio import default_lmstudio_base_url, detect_loaded_model

        base_url = default_lmstudio_base_url()
        model = detect_loaded_model(base_url)
    except Exception:  # noqa: BLE001 - server down / no model / import issue -> skip
        return None
    return EvolutionBackend(
        name=_OPENAI_BACKEND,
        model=model,
        label=f"LM Studio ({model})",
        env={
            "SKILLOPT_OPENAI_BASE_URL": base_url,
            "SKILLOPT_OPENAI_API_KEY": "lm-studio",  # local server ignores it
            "SKILLOPT_OPENAI_MODEL": model,
        },
    )


def _try_deepseek() -> EvolutionBackend | None:
    """DeepSeek if a key is configured in the environment."""
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip() or os.environ.get(
        "OPENHARNESS_DEEPSEEK_API_KEY", ""
    ).strip()
    if not key:
        return None
    model = os.environ.get("SKILLOPT_DEEPSEEK_MODEL", "").strip() or _DEEPSEEK_DEFAULT_MODEL
    return EvolutionBackend(
        name=_OPENAI_BACKEND,
        model=model,
        label=f"DeepSeek ({model})",
        env={
            "SKILLOPT_OPENAI_BASE_URL": _DEEPSEEK_BASE_URL,
            "SKILLOPT_OPENAI_API_KEY": key,
            "SKILLOPT_OPENAI_MODEL": model,
        },
    )


def resolve_auto_backend() -> EvolutionBackend | None:
    """Return the preferred available free/local backend, or ``None``.

    LM Studio first (local, free), then DeepSeek. Never Claude. ``None`` means
    nothing is available — the caller should tell the user to load a model in LM
    Studio or set ``DEEPSEEK_API_KEY``.
    """
    for probe in (_try_lmstudio, _try_deepseek):
        backend = probe()
        if backend is not None:
            return backend
    return None
