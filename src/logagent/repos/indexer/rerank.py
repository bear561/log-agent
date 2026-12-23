# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/rerank.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 代码检索重排客户端：TEI / Cohere 风格 rerank 端点与构建入口
"""

from __future__ import annotations

import math
from typing import Protocol

import httpx

from logagent.config import Settings
from logagent.llm.redact import redact


class RerankError(RuntimeError):
    """rerank 请求或响应校验失败（消息不含密钥）。"""


class Reranker(Protocol):
    def rerank(self, query: str, documents: list[str]) -> list[float]: ...


def _endpoint(base_url: str, suffix: str) -> str:
    """拼出端点 URL；若 base_url 已以目标后缀结尾则不重复拼接。"""
    base = base_url.rstrip("/")
    if base.endswith(suffix):
        return base
    return base + suffix


class HttpReranker:
    """POST ``{base}/rerank``，兼容 TEI 列表与 Cohere results 两种响应。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 10.0,
        max_chars: int = 2000,
    ) -> None:
        self._url = _endpoint(base_url, "/rerank")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds
        self._max_chars = max(1, max_chars)

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        """调用 rerank 端点并返回与 documents 同序的相关性分数。"""
        if not documents:
            return []
        payload: dict[str, object] = {
            "query": redact(query)[: self._max_chars],
            "texts": [
                redact(document or "")[: self._max_chars]
                for document in documents
            ],
            "truncate": True,
        }
        if self._model:
            payload["model"] = self._model
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(self._url, json=payload, headers=headers)
            if response.status_code >= 400:
                raise RerankError(
                    f"rerank request failed: HTTP {response.status_code}"
                )
            body = response.json()
        except RerankError:
            raise
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise RerankError(
                f"rerank request failed: {type(exc).__name__}"
            ) from None
        if isinstance(body, list):
            items = body
        elif isinstance(body, dict) and isinstance(body.get("results"), list):
            items = body["results"]
        else:
            raise RerankError("rerank response malformed")
        scores: list[float | None] = [None] * len(documents)
        for position, item in enumerate(items):
            if not isinstance(item, dict):
                raise RerankError("rerank response malformed")
            raw_index = item.get("index", position)
            raw_score = item.get("score", item.get("relevance_score"))
            if (
                isinstance(raw_index, bool)
                or not isinstance(raw_index, int)
                or raw_index < 0
                or raw_index >= len(documents)
                or isinstance(raw_score, bool)
                or not isinstance(raw_score, (int, float))
            ):
                raise RerankError("rerank response malformed")
            score = float(raw_score)
            if not math.isfinite(score) or scores[raw_index] is not None:
                raise RerankError("rerank response malformed")
            scores[raw_index] = score
        if any(score is None for score in scores):
            raise RerankError("rerank response malformed")
        return [score for score in scores if score is not None]


def build_reranker(settings: Settings) -> Reranker | None:
    """按配置构建 HTTP reranker；未配置 base_url 时返回 None。"""
    if not settings.rerank_base_url:
        return None
    return HttpReranker(
        base_url=settings.rerank_base_url,
        api_key=settings.rerank_api_key,
        model=settings.rerank_model,
        timeout_seconds=settings.rerank_timeout_seconds,
    )


__all__ = [
    "HttpReranker",
    "RerankError",
    "Reranker",
    "build_reranker",
]
