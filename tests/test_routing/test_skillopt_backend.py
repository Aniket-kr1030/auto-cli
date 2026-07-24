from __future__ import annotations

import openharness.api.lmstudio as lmstudio
from openharness.api.lmstudio import LMStudioUnavailableError
from openharness.routing.skillopt_backend import resolve_auto_backend


def _no_lmstudio(monkeypatch):
    def _raise(*a, **k):
        raise LMStudioUnavailableError("no server")

    monkeypatch.setattr(lmstudio, "detect_loaded_model", _raise)


def test_prefers_lmstudio_when_loaded(monkeypatch):
    monkeypatch.setattr(lmstudio, "default_lmstudio_base_url", lambda: "http://localhost:1234/v1")
    monkeypatch.setattr(lmstudio, "detect_loaded_model", lambda *a, **k: "my-local-model")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-should-be-ignored")

    backend = resolve_auto_backend()
    assert backend is not None
    assert backend.name == "openai"
    assert backend.model == "my-local-model"
    assert "LM Studio" in backend.label
    assert backend.env["SKILLOPT_OPENAI_BASE_URL"] == "http://localhost:1234/v1"
    assert backend.env["SKILLOPT_OPENAI_MODEL"] == "my-local-model"


def test_falls_back_to_deepseek(monkeypatch):
    _no_lmstudio(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek-key")
    monkeypatch.delenv("SKILLOPT_DEEPSEEK_MODEL", raising=False)

    backend = resolve_auto_backend()
    assert backend is not None
    assert backend.name == "openai"
    assert "DeepSeek" in backend.label
    assert backend.env["SKILLOPT_OPENAI_BASE_URL"] == "https://api.deepseek.com/v1"
    assert backend.env["SKILLOPT_OPENAI_API_KEY"] == "sk-deepseek-key"
    assert backend.model == "deepseek-chat"


def test_deepseek_model_override(monkeypatch):
    _no_lmstudio(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek-key")
    monkeypatch.setenv("SKILLOPT_DEEPSEEK_MODEL", "deepseek-reasoner")

    backend = resolve_auto_backend()
    assert backend is not None
    assert backend.model == "deepseek-reasoner"


def test_none_when_nothing_available(monkeypatch):
    _no_lmstudio(monkeypatch)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENHARNESS_DEEPSEEK_API_KEY", raising=False)

    assert resolve_auto_backend() is None
