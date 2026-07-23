"""LM Studio API discovery and helper functions."""

import os
import httpx

def default_lmstudio_base_url() -> str:
    """Return the default base URL for the LM Studio local server."""
    url = os.environ.get("LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    return url.rstrip("/")

class LMStudioUnavailableError(Exception):
    """Raised when LM Studio local server is unavailable."""

def list_loaded_models(base_url: str = None, *, timeout: float = 5.0, client: httpx.Client = None) -> list[str]:
    """List loaded models from LM Studio."""
    base = base_url or default_lmstudio_base_url()
    url = f"{base}/models"
    
    close_client = False
    if client is None:
        client = httpx.Client(timeout=timeout)
        close_client = True
        
    try:
        response = client.get(url)
        response.raise_for_status()
        payload = response.json()
        return [model["id"] for model in payload.get("data", [])]
    except (httpx.HTTPError, ValueError, KeyError) as e:
        raise LMStudioUnavailableError(f"LM Studio unavailable at {url}: {e}") from e
    finally:
        if close_client:
            client.close()

def detect_loaded_model(base_url: str = None, *, timeout: float = 5.0, client: httpx.Client = None) -> str:
    """Detect the first loaded model in LM Studio."""
    models = list_loaded_models(base_url=base_url, timeout=timeout, client=client)
    if not models:
        raise LMStudioUnavailableError("No model loaded — load one in LM Studio.")
    return models[0]
