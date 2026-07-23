from openharness.config.settings import Settings

def test_lmstudio_auth_resolution():
    settings = Settings(active_profile="lmstudio")
    resolved = settings.resolve_auth()
    assert resolved.value == "lm-studio"
    assert resolved.source == "local:lmstudio"
    _, profile = settings.resolve_profile()
    assert profile.context_window_tokens == 8192

