import importlib

import pytest


@pytest.mark.unit
@pytest.mark.parametrize(
    ("legacy_name", "implementation_name"),
    [
        ("utils.internal_http_client", "utils.http.internal_client"),
        ("utils.external_http_client", "utils.http.external_client"),
        ("utils.aiohttp_proxy_utils", "utils.http.aiohttp_proxy"),
        ("utils.url_utils", "utils.http.url"),
        ("utils.ssl_env_diagnostics", "utils.http.ssl_diagnostics"),
    ],
)
def test_legacy_http_module_is_implementation_module(legacy_name, implementation_name):
    legacy = importlib.import_module(legacy_name)
    implementation = importlib.import_module(implementation_name)

    assert legacy is implementation


@pytest.mark.unit
def test_legacy_internal_client_private_seam_is_shared(monkeypatch):
    legacy = importlib.import_module("utils.internal_http_client")
    implementation = importlib.import_module("utils.http.internal_client")
    sentinel = object()

    monkeypatch.setattr(legacy, "_fallback_client", sentinel)

    assert implementation._fallback_client is sentinel


@pytest.mark.unit
def test_legacy_external_client_singleton_seam_is_shared(monkeypatch):
    legacy = importlib.import_module("utils.external_http_client")
    implementation = importlib.import_module("utils.http.external_client")
    sentinel = object()

    monkeypatch.setattr(legacy, "_client", sentinel)

    assert implementation._client is sentinel


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_provider_accepts_host_http_client_and_delivers_response(provider):
    """Exercise real SDK request/response types without opening a network connection."""
    import httpx2

    from utils.http.pool_utils import build_split_http_timeout

    calls = []

    def models(request):
        calls.append(request.url.host)
        assert request.url.path.endswith("/models")
        if provider == "google":
            return httpx2.Response(200, json={"models": [{"name": "models/example"}]})
        return httpx2.Response(200, json={"data": [{"id": "example"}], "has_more": False})

    url = "https://mock.invalid"
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(models),
        timeout=build_split_http_timeout(12),
        trust_env=False,
    ) as transport:
        if provider == "google":
            from google import genai
            from google.genai import types

            options = types.HttpOptions(base_url=url, httpx_async_client=transport)
            with genai.Client(api_key="synthetic", http_options=options) as client:
                async with client.aio as api:
                    page = await api.models.list()
                    assert page[0].name == "models/example"
        else:
            if provider == "openai":
                from openai import AsyncOpenAI as Client
            else:
                from anthropic import AsyncAnthropic as Client

            async with Client(
                api_key="synthetic", base_url=url, http_client=transport, max_retries=0
            ) as api:
                page = await api.models.list()
                assert page.data[0].id == "example"
    assert calls == ["mock.invalid"]


@pytest.mark.unit
def test_model_downloads_use_host_http_types():
    import httpx2
    from huggingface_hub import get_session

    assert isinstance(get_session(), httpx2.Client)
