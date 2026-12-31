"""The Responses API only exists on native OpenAI; a custom base_url on the
openai provider must fall back to Chat Completions (#1024)."""

from __future__ import annotations

import pytest

from tradingagents.llm_clients.openai_client import (
    OpenAIClient,
    _is_native_openai_base_url,
)


@pytest.fixture(autouse=True)
def clean_endpoint(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)


@pytest.mark.unit
class TestNativeBaseUrl:
    def test_unset_is_native(self):
        assert _is_native_openai_base_url(None) is True
        assert _is_native_openai_base_url("") is True

    @pytest.mark.parametrize("region", ["", "us.", "eu.", "au.", "ca.", "jp.", "in.", "sg.", "kr.", "gb.", "ae."])
    def test_openai_hosts_are_native(self, region):
        base = f"https://{region}api.openai.com/v1"
        assert _is_native_openai_base_url(base)
        assert _is_native_openai_base_url(base + "/")

    @pytest.mark.parametrize("url", [
        "api.openai.com/v1", "http://eu.api.openai.com/v1", "https://foo.openai.com/v1",
        "https://xx.api.openai.com/v1", "https://user@eu.api.openai.com/v1",
        "https://eu.api.openai.com:443/v1", "https://eu.api.openai.com",
        "https://eu.api.openai.com/v1//", "https://eu.api.openai.com/other/../v1",
        "https://eu.api.openai.com/v1?", "https://eu.api.openai.com/v1#",
        "https://eu.api.openai.com/v1\n", "https://[invalid",
    ])
    def test_only_exact_bases_are_native(self, url):
        assert not _is_native_openai_base_url(url)

    def test_custom_endpoints_are_not_native(self):
        assert _is_native_openai_base_url("http://localhost:1234/v1") is False
        assert _is_native_openai_base_url("https://my-gateway.example.com/v1") is False
        assert _is_native_openai_base_url("https://api.openai.com.evil.com/v1") is False


@pytest.mark.unit
class TestResponsesApiSelection:
    @pytest.mark.parametrize("model", ["gpt-6.3-astra", "gpt-5.5"])
    def test_base_precedence(self, monkeypatch, model):
        regional = "https://eu.api.openai.com/v1"
        gateway = "https://proxy.openai.com/v1"

        def client(url=None):
            return OpenAIClient(model, base_url=url, provider="openai").get_llm()

        assert client().use_responses_api is True
        monkeypatch.setenv("OPENAI_BASE_URL", regional)
        assert client().use_responses_api is True
        monkeypatch.setenv("OPENAI_API_BASE", gateway)
        assert client().use_responses_api is False
        explicit = client(regional)
        assert explicit.use_responses_api is True
        assert str(explicit.root_client.base_url) == regional + "/"
        assert client("http://localhost:1234/v1").use_responses_api is False
