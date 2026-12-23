# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/embedder.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 代码 embedding 客户端：OpenAI 兼容端点、确定性 hash 降级与构建入口
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

import httpx
import structlog

from logagent.config import Settings
from logagent.llm.redact import redact

logger = structlog.get_logger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class EmbeddingError(RuntimeError):
    """embedding 请求或响应校验失败（消息不含密钥）。"""


class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _endpoint(base_url: str, suffix: str) -> str:
    """拼出端点 URL；若 base_url 已以目标后缀结尾则不重复拼接。"""
    base = base_url.rstrip("/")
    if base.endswith(suffix):
        return base
    return base + suffix


def _validate_vectors(
    vectors: object, *, expected_count: int, dimensions: int
) -> list[list[float]]:
    """校验向量数量、维度及数值有限性，异常时抛 EmbeddingError。"""
    if not isinstance(vectors, list) or len(vectors) != expected_count:
        raise EmbeddingError("embedding response count mismatch")
    cleaned: list[list[float]] = []
    for raw in vectors:
        if not isinstance(raw, (list, tuple)) or len(raw) != dimensions:
            raise EmbeddingError("embedding response dimension mismatch")
        values: list[float] = []
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise EmbeddingError("embedding response contains non-numeric value")
            value = float(item)
            if not math.isfinite(value):
                raise EmbeddingError("embedding response contains non-finite value")
            values.append(value)
        cleaned.append(values)
    return cleaned


class HashEmbeddingProvider:
    """确定性词袋特征哈希嵌入；仅用于测试、冒烟与离线演示，不代表语义质量。"""

    def __init__(self, *, model: str, dimensions: int) -> None:
        if dimensions < 1:
            raise ValueError("embedding_dimensions 必须 >= 1")
        self.model = model
        self.dimensions = dimensions

    def _vector(self, text: str) -> list[float]:
        """把文本按词袋哈希到固定维度并做 L2 归一化。"""
        vector = [0.0] * self.dimensions
        for token in _TOKEN_RE.findall((text or "").lower()):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if (digest[4] & 1) else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm > 0.0:
            vector = [value / norm for value in vector]
        return vector

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]


class HttpEmbeddingProvider:
    """OpenAI 兼容 ``POST {base}/embeddings`` 客户端（TEI / vLLM / OpenAI）。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        model: str = "bge-m3",
        dimensions: int = 1024,
        timeout_seconds: float = 10.0,
        batch_size: int = 32,
        max_chars: int = 4000,
    ) -> None:
        if dimensions < 1:
            raise ValueError("embedding_dimensions 必须 >= 1")
        self.model = model
        self.dimensions = dimensions
        self._url = _endpoint(base_url, "/embeddings")
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._batch_size = max(1, batch_size)
        self._max_chars = max(1, max_chars)

    def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        """向兼容端点发送一批文本，按 index 排序并校验返回向量。"""
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {"model": self.model, "input": batch}
        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(self._url, json=payload, headers=headers)
            if response.status_code >= 400:
                raise EmbeddingError(
                    f"embedding request failed: HTTP {response.status_code}"
                )
            body = response.json()
        except EmbeddingError:
            raise
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise EmbeddingError(
                f"embedding request failed: {type(exc).__name__}"
            ) from None
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise EmbeddingError("embedding response malformed")
        items: list[tuple[int, object]] = []
        for position, item in enumerate(data):
            if not isinstance(item, dict) or "embedding" not in item:
                raise EmbeddingError("embedding response malformed")
            raw_index = item.get("index", position)
            if isinstance(raw_index, bool) or not isinstance(raw_index, int):
                raise EmbeddingError("embedding response malformed")
            items.append((raw_index, item["embedding"]))
        items.sort(key=lambda pair: pair[0])
        vectors = [embedding for _, embedding in items]
        return _validate_vectors(
            vectors,
            expected_count=len(batch),
            dimensions=self.dimensions,
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        """脱敏截断后分批请求 embedding 并合并结果。"""
        if not texts:
            return []
        cleaned = [redact(text or "")[: self._max_chars] for text in texts]
        vectors: list[list[float]] = []
        for start in range(0, len(cleaned), self._batch_size):
            batch = cleaned[start : start + self._batch_size]
            vectors.extend(self._embed_batch(batch))
        return vectors


def build_embedding_provider(settings: Settings) -> EmbeddingProvider | None:
    """按配置构建 embedding provider；none 或缺少 base_url 时返回 None。"""
    if settings.embedding_provider == "none":
        return None
    if settings.embedding_provider == "hash":
        return HashEmbeddingProvider(
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )
    if not settings.embedding_base_url:
        logger.warning(
            "code.embedding.disabled_missing_base_url",
            provider=settings.embedding_provider,
        )
        return None
    return HttpEmbeddingProvider(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        timeout_seconds=settings.embedding_timeout_seconds,
        batch_size=settings.embedding_batch_size,
        max_chars=settings.embedding_max_chars,
    )


__all__ = [
    "EmbeddingError",
    "EmbeddingProvider",
    "HashEmbeddingProvider",
    "HttpEmbeddingProvider",
    "build_embedding_provider",
]
