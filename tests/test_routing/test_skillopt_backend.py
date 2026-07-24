from __future__ import annotations

import openharness.routing.skillopt_backend as sb
from openharness.routing.skillopt_backend import resolve_auto_backend


def _patch_probes(monkeypatch, *, antigravity=None, deepseek=None, lmstudio=None):
    """Stub each backend probe. Each value is (EvolutionBackend|None, note)."""
    monkeypatch.setattr(sb, "_try_antigravity", lambda: antigravity or (None, "Antigravity: skip"))
    monkeypatch.setattr(sb, "_try_deepseek", lambda: deepseek or (None, "DeepSeek: skip"))
    monkeypatch.setattr(sb, "_try_lmstudio", lambda: lmstudio or (None, "LM Studio: skip"))


def _backend(name, label):
    return sb.EvolutionBackend(name=name, model="m", label=label, env={"X": "1"})


def test_antigravity_wins_when_healthy(monkeypatch):
    _patch_probes(
        monkeypatch,
        antigravity=(_backend("antigravity", "Antigravity (gemini-3-flash)"), ""),
        deepseek=(_backend("openai", "DeepSeek"), ""),
        lmstudio=(_backend("openai", "LM Studio"), ""),
    )
    sel = resolve_auto_backend()
    assert sel.backend is not None
    assert sel.backend.name == "antigravity"
    assert sel.notes == []  # nothing skipped


def test_falls_to_deepseek_when_antigravity_errors(monkeypatch):
    _patch_probes(
        monkeypatch,
        antigravity=(None, "Antigravity: 429 rate limited"),
        deepseek=(_backend("openai", "DeepSeek (deepseek-chat)"), ""),
        lmstudio=(_backend("openai", "LM Studio"), ""),
    )
    sel = resolve_auto_backend()
    assert sel.backend is not None and "DeepSeek" in sel.backend.label
    assert sel.notes == ["Antigravity: 429 rate limited"]


def test_falls_to_lmstudio_when_antigravity_and_deepseek_error(monkeypatch):
    _patch_probes(
        monkeypatch,
        antigravity=(None, "Antigravity: 503"),
        deepseek=(None, "DeepSeek: 401 unauthorized"),
        lmstudio=(_backend("openai", "LM Studio (dolphin)"), ""),
    )
    sel = resolve_auto_backend()
    assert sel.backend is not None and "LM Studio" in sel.backend.label
    assert sel.notes == ["Antigravity: 503", "DeepSeek: 401 unauthorized"]


def test_none_when_all_error(monkeypatch):
    _patch_probes(
        monkeypatch,
        antigravity=(None, "Antigravity: down"),
        deepseek=(None, "DeepSeek: no key"),
        lmstudio=(None, "LM Studio: no server"),
    )
    sel = resolve_auto_backend()
    assert sel.backend is None
    assert len(sel.notes) == 3


def test_deepseek_probe_returns_backend_shape(monkeypatch):
    # _try_deepseek wiring: key present + probe ok -> openai backend at deepseek url.
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek")
    monkeypatch.delenv("SKILLOPT_DEEPSEEK_MODEL", raising=False)
    monkeypatch.setattr(sb, "_openai_probe", lambda base, key, model: (True, ""))
    backend, note = sb._try_deepseek()
    assert backend is not None
    assert backend.name == "openai"
    assert backend.env["SKILLOPT_OPENAI_BASE_URL"] == "https://api.deepseek.com/v1"
    assert backend.env["SKILLOPT_OPENAI_API_KEY"] == "sk-deepseek"
    assert backend.model == "deepseek-chat"


def test_deepseek_skipped_without_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENHARNESS_DEEPSEEK_API_KEY", raising=False)
    backend, note = sb._try_deepseek()
    assert backend is None
    assert "DEEPSEEK_API_KEY" in note
