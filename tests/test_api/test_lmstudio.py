import pytest
import httpx
from openharness.api.lmstudio import list_loaded_models, detect_loaded_model, LMStudioUnavailableError

def test_list_loaded_models_success():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": [{"id": "model1"}, {"id": "model2"}]}))) as client:
        models = list_loaded_models(base_url="http://localhost:1234/v1", client=client)
        assert models == ["model1", "model2"]

def test_list_loaded_models_unavailable():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
        with pytest.raises(LMStudioUnavailableError):
            list_loaded_models(base_url="http://localhost:1234/v1", client=client)

def test_detect_loaded_model_success():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": [{"id": "model1"}]}))) as client:
        model = detect_loaded_model(base_url="http://localhost:1234/v1", client=client)
        assert model == "model1"

def test_detect_loaded_model_empty():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": []}))) as client:
        with pytest.raises(LMStudioUnavailableError, match="No model loaded"):
            detect_loaded_model(base_url="http://localhost:1234/v1", client=client)
