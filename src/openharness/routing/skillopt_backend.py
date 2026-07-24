"""Auto-select a backend for SkillOpt skill evolution, in a fixed fallback order.

The user's intent: try backends in order and fall through to the next whenever
one *errors* (auth failure, rate limit, outage, unreachable server):

  1. **Antigravity** (Cloud Code Assist, via the subscription OAuth token)
  2. **DeepSeek**   (OpenAI-compatible cloud, if ``DEEPSEEK_API_KEY`` is set)
  3. **LM Studio**  (local, free, if a model is loaded)

Claude is intentionally never used. Selection is *probe-based*: each candidate
is health-checked with a real minimal model call, and the first that responds
without error is chosen for the full (slow) evolution run. The chosen backend
carries the env its skillopt subprocess needs (token/base-url/key/model).
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field

import httpx

_ANTIGRAVITY_MODEL_DEFAULT = "gemini-3-flash"
_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
_DEEPSEEK_DEFAULT_MODEL = "deepseek-chat"
_PROBE_PROMPT = "Reply with: ok"
_PROBE_TIMEOUT = 20.0


@dataclass(frozen=True)
class EvolutionBackend:
    """A resolved SkillOpt evolution backend and the env its subprocess needs."""

    name: str
    model: str
    label: str
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class BackendSelection:
    """Result of the fallback chain: the chosen backend (if any) + why others were skipped."""

    backend: EvolutionBackend | None
    notes: list[str] = field(default_factory=list)


# --- probes: each returns (EvolutionBackend | None, note) ---------------------


def _resolve_antigravity_token() -> str:
    try:
        from openharness.config.settings import load_settings

        settings = load_settings().model_copy(update={"active_profile": "antigravity-subscription"})
        return settings.resolve_auth().value
    except Exception:  # noqa: BLE001 - unbound/expired antigravity -> treated as unavailable
        return ""


def _antigravity_probe(token: str, model: str) -> tuple[bool, str]:
    """Real minimal loadCodeAssist + generateContent call. True if it responds."""
    from openharness.api.google_antigravity_client import (
        CODE_ASSIST_ENDPOINT,
        _CODE_ASSIST_HEADERS,
        _LOAD_METADATA,
        normalize_antigravity_model,
    )

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "x-activity-request-id": str(uuid.uuid4()),
        **_CODE_ASSIST_HEADERS,
    }
    try:
        with httpx.Client(timeout=_PROBE_TIMEOUT) as client:
            resp = client.post(
                f"{CODE_ASSIST_ENDPOINT}:loadCodeAssist", headers=headers, json=_LOAD_METADATA
            )
            resp.raise_for_status()
            raw = resp.json().get("cloudaicompanionProject")
            project = raw.get("id") if isinstance(raw, dict) else raw
            if not project:
                return False, "no Cloud Code Assist project"
            envelope = {
                "project": str(project),
                "model": normalize_antigravity_model(model),
                "user_prompt_id": str(uuid.uuid4()),
                "request": {
                    "contents": [{"role": "user", "parts": [{"text": _PROBE_PROMPT}]}],
                    "generationConfig": {"maxOutputTokens": 8},
                },
            }
            resp2 = client.post(
                f"{CODE_ASSIST_ENDPOINT}:generateContent", headers=headers, json=envelope
            )
            resp2.raise_for_status()
            return True, ""
    except Exception as exc:  # noqa: BLE001 - any error means fall through
        return False, str(exc)[:200]


def _openai_probe(base_url: str, api_key: str, model: str) -> tuple[bool, str]:
    """Real minimal /chat/completions call to any OpenAI-compatible endpoint."""
    url = base_url.rstrip("/") + "/chat/completions"
    try:
        with httpx.Client(timeout=_PROBE_TIMEOUT) as client:
            resp = client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": _PROBE_PROMPT}],
                    "max_tokens": 8,
                },
            )
            resp.raise_for_status()
            return True, ""
    except Exception as exc:  # noqa: BLE001 - any error means fall through
        return False, str(exc)[:200]


def _try_antigravity() -> tuple[EvolutionBackend | None, str]:
    token = _resolve_antigravity_token()
    if not token:
        return None, "Antigravity: no auth (run `agy` / bind the subscription)"
    model = os.environ.get("SKILLOPT_ANTIGRAVITY_MODEL", "").strip() or _ANTIGRAVITY_MODEL_DEFAULT
    ok, err = _antigravity_probe(token, model)
    if not ok:
        return None, f"Antigravity: {err}"
    return (
        EvolutionBackend(
            name="antigravity",
            model=model,
            label=f"Antigravity ({model})",
            env={"SKILLOPT_ANTIGRAVITY_TOKEN": token, "SKILLOPT_ANTIGRAVITY_MODEL": model},
        ),
        "",
    )


def _try_deepseek() -> tuple[EvolutionBackend | None, str]:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip() or os.environ.get(
        "OPENHARNESS_DEEPSEEK_API_KEY", ""
    ).strip()
    if not key:
        return None, "DeepSeek: DEEPSEEK_API_KEY not set"
    model = os.environ.get("SKILLOPT_DEEPSEEK_MODEL", "").strip() or _DEEPSEEK_DEFAULT_MODEL
    ok, err = _openai_probe(_DEEPSEEK_BASE_URL, key, model)
    if not ok:
        return None, f"DeepSeek: {err}"
    return (
        EvolutionBackend(
            name="openai",
            model=model,
            label=f"DeepSeek ({model})",
            env={
                "SKILLOPT_OPENAI_BASE_URL": _DEEPSEEK_BASE_URL,
                "SKILLOPT_OPENAI_API_KEY": key,
                "SKILLOPT_OPENAI_MODEL": model,
            },
        ),
        "",
    )


def _try_lmstudio() -> tuple[EvolutionBackend | None, str]:
    try:
        from openharness.api.lmstudio import default_lmstudio_base_url, detect_loaded_model

        base_url = default_lmstudio_base_url()
        model = detect_loaded_model(base_url)
    except Exception as exc:  # noqa: BLE001 - server down / no model -> skip
        return None, f"LM Studio: {str(exc)[:200]}"
    ok, err = _openai_probe(base_url, "lm-studio", model)
    if not ok:
        return None, f"LM Studio: {err}"
    return (
        EvolutionBackend(
            name="openai",
            model=model,
            label=f"LM Studio ({model})",
            env={
                "SKILLOPT_OPENAI_BASE_URL": base_url,
                "SKILLOPT_OPENAI_API_KEY": "lm-studio",
                "SKILLOPT_OPENAI_MODEL": model,
            },
        ),
        "",
    )


def resolve_auto_backend() -> BackendSelection:
    """Probe backends in order and return the first healthy one (never Claude).

    Fixed order: Antigravity -> DeepSeek -> LM Studio. Each candidate is
    health-checked with a real minimal model call; the first that responds
    without error wins. ``notes`` records why earlier candidates were skipped,
    for surfacing to the user. The chain is built here (not module-level) so the
    individual probes resolve dynamically.
    """
    notes: list[str] = []
    for probe in (_try_antigravity, _try_deepseek, _try_lmstudio):
        backend, note = probe()
        if backend is not None:
            return BackendSelection(backend=backend, notes=notes)
        notes.append(note)
    return BackendSelection(backend=None, notes=notes)
