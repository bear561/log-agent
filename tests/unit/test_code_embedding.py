# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_code_embedding.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P3b 客户端测试：embedding/reranker HTTP 协议、脱敏截断与 hash provider
"""

from __future__ import annotations

import json
import math

import httpx
import pytest
import respx

from logagent.config import Settings
from logagent.repos.indexer.embedder import (
    EmbeddingError,
    HashEmbeddingProvider,
    HttpEmbeddingProvider,
    build_embedding_provider,
)
from logagent.repos.indexer.rerank import (
    HttpReranker,
    RerankError,
    build_reranker,
)


def _settings(**over):
    base = Settings(_env_file=None)
    return base.model_copy(update=over)


def test_hash_embedding_is_deterministic_and_normalized():
    provider = HashEmbeddingProvider(model="hash-demo", dimensions=32)
    first, second = provider.embed(["def charge timeout", "def charge timeout"])
    assert first == second
    assert len(first) == 32
    assert math.isclose(math.sqrt(sum(v * v for v in first)), 1.0, rel_tol=1e-6)
    assert provider.embed([""])[0] == [0.0] * 32
    assert provider.embed([]) == []


def test_http_embedding_payload_headers_order_and_truncation():
    route_url = "http://tei.local/v1/embeddings"
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(route_url).mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 1, "embedding": [0.0, 1.0]},
                        {"index": 0, "embedding": [1.0, 0.0]},
                    ]
                },
            )
        )
        provider = HttpEmbeddingProvider(
            base_url="http://tei.local/v1",
            api_key="secret-embed-key-999",
            model="bge-m3",
            dimensions=2,
            batch_size=2,
            max_chars=40,
        )
        vectors = provider.embed(["contact a@b.com now " + "x" * 80, "second"])
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    request = route.calls[0].request
    assert request.headers["Authorization"] == "Bearer secret-embed-key-999"
    body = json.loads(request.content)
    assert body["model"] == "bge-m3"
    assert body["input"][0].startswith("contact [REDACTED:email]")
    assert "[REDACTED:email]" in body["input"][0]
    assert "a@b.com" not in body["input"][0]
    assert len(body["input"][0]) == 40
    assert body["input"][1] == "second"


def test_http_embedding_batches_and_endpoint_not_duplicated():
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://vllm.local/v1/embeddings").mock(
            side_effect=[
                httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 0.0]}]}),
                httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.0, 1.0]}]}),
            ]
        )
        provider = HttpEmbeddingProvider(
            base_url="http://vllm.local/v1/embeddings",
            model="m",
            dimensions=2,
            batch_size=1,
        )
        assert provider.embed(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert route.call_count == 2
    assert "Authorization" not in route.calls[0].request.headers
    assert provider.embed([]) == []


def test_http_embedding_errors_never_leak_key_and_validate_dimensions():
    with respx.mock:
        respx.post("http://tei.local/embeddings").mock(
            return_value=httpx.Response(500, text="boom secret-embed-key-999")
        )
        provider = HttpEmbeddingProvider(
            base_url="http://tei.local/",
            api_key="secret-embed-key-999",
            dimensions=2,
        )
        with pytest.raises(EmbeddingError) as exc:
            provider.embed(["x"])
        assert "secret-embed-key-999" not in str(exc.value)
        assert "500" in str(exc.value)

    with respx.mock:
        respx.post("http://tei.local/embeddings").mock(
            side_effect=httpx.ConnectTimeout("timeout secret-embed-key-999")
        )
        with pytest.raises(EmbeddingError) as exc:
            provider.embed(["x"])
        assert "secret-embed-key-999" not in str(exc.value)
        assert "ConnectTimeout" in str(exc.value)

    with respx.mock:
        respx.post("http://tei.local/embeddings").mock(
            return_value=httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [1.0, 2.0, 3.0]}]}
            )
        )
        with pytest.raises(EmbeddingError, match="dimension"):
            provider.embed(["x"])

    with respx.mock:
        respx.post("http://tei.local/embeddings").mock(
            return_value=httpx.Response(
                200,
                content=b'{"data": [{"index": 0, "embedding": [1.0, NaN]}]}',
                headers={"Content-Type": "application/json"},
            )
        )
        with pytest.raises(EmbeddingError):
            provider.embed(["x"])


def test_build_embedding_provider_variants():
    assert build_embedding_provider(_settings()) is None
    hashed = build_embedding_provider(
        _settings(embedding_provider="hash", embedding_dimensions=16)
    )
    assert isinstance(hashed, HashEmbeddingProvider)
    assert hashed.dimensions == 16
    assert (
        build_embedding_provider(
            _settings(embedding_provider="openai_compatible", embedding_base_url=None)
        )
        is None
    )
    http = build_embedding_provider(
        _settings(
            embedding_provider="openai_compatible",
            embedding_base_url="http://localhost:8080/v1",
            embedding_api_key="k",
        )
    )
    assert isinstance(http, HttpEmbeddingProvider)
    assert http.model == "bge-m3"


def test_http_reranker_tei_and_cohere_responses():
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://rerank.local/rerank").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {"index": 1, "score": 0.1},
                    {"index": 0, "score": 0.9},
                ],
            )
        )
        reranker = HttpReranker(
            base_url="http://rerank.local",
            api_key="rerank-secret-key",
            model="bge-reranker-v2-m3",
            max_chars=30,
        )
        scores = reranker.rerank("bank timeout", ["first a@b.com " + "x" * 40, "second"])
    assert scores == [0.9, 0.1]
    request = route.calls[0].request
    assert request.headers["Authorization"] == "Bearer rerank-secret-key"
    body = json.loads(request.content)
    assert body["query"] == "bank timeout"
    assert body["truncate"] is True
    assert body["model"] == "bge-reranker-v2-m3"
    assert body["texts"][0].startswith("first [REDACTED:email]")
    assert "a@b.com" not in body["texts"][0]
    assert len(body["texts"][0]) == 30

    with respx.mock:
        respx.post("http://rerank.local/rerank").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": 0.7},
                        {"index": 1, "relevance_score": 0.2},
                    ]
                },
            )
        )
        assert reranker.rerank("q", ["a", "b"]) == [0.7, 0.2]
    assert reranker.rerank("q", []) == []


def test_http_reranker_errors_are_sanitized_and_validated():
    reranker = HttpReranker(
        base_url="http://rerank.local/v1/rerank",
        api_key="rerank-secret-key",
    )
    with respx.mock:
        route = respx.post("http://rerank.local/v1/rerank").mock(
            return_value=httpx.Response(503, text="down rerank-secret-key")
        )
        with pytest.raises(RerankError) as exc:
            reranker.rerank("q", ["doc"])
        assert "rerank-secret-key" not in str(exc.value)
        assert "503" in str(exc.value)
    assert route.called

    with respx.mock:
        respx.post("http://rerank.local/v1/rerank").mock(
            return_value=httpx.Response(200, json=[{"index": 0, "score": 0.5}])
        )
        with pytest.raises(RerankError, match="malformed"):
            reranker.rerank("q", ["a", "b"])

    with respx.mock:
        respx.post("http://rerank.local/v1/rerank").mock(
            side_effect=httpx.ReadTimeout("slow rerank-secret-key")
        )
        with pytest.raises(RerankError) as exc:
            reranker.rerank("q", ["a"])
        assert "rerank-secret-key" not in str(exc.value)
        assert "ReadTimeout" in str(exc.value)


def test_build_reranker_variants():
    assert build_reranker(_settings()) is None
    built = build_reranker(
        _settings(
            rerank_base_url="http://rerank.local",
            rerank_model="bge-reranker-v2-m3",
        )
    )
    assert isinstance(built, HttpReranker)
