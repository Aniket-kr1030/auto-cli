from openharness.config.settings import (
    Settings,
    auth_source_env_var_candidates,
    default_auth_source_for_provider,
    default_provider_profiles,
)


def test_deepseek_profile_present_and_configured():
    profiles = default_provider_profiles()
    assert "deepseek" in profiles
    profile = profiles["deepseek"]
    assert profile.provider == "deepseek"
    assert profile.api_format == "openai"
    assert profile.base_url == "https://api.deepseek.com/v1"
    assert profile.default_model == "deepseek-v4-flash"
    assert "deepseek-v4-flash" in profile.allowed_models


def test_deepseek_default_auth_source():
    assert default_auth_source_for_provider("deepseek") == "deepseek_api_key"
    assert auth_source_env_var_candidates("deepseek_api_key") == (
        "OPENHARNESS_DEEPSEEK_API_KEY",
        "DEEPSEEK_API_KEY",
    )


def test_deepseek_auth_resolves_from_env(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek")
    settings = Settings(active_profile="deepseek")
    resolved = settings.resolve_auth()
    assert resolved.value == "sk-test-deepseek"
    assert resolved.source == "env:DEEPSEEK_API_KEY"
