# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/runbooks.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : Runbook 存储与检索：按租户读取 Markdown 目录，向量/词项打分并脱敏摘录
"""

from __future__ import annotations

import re
from pathlib import Path

from logagent.config import Settings
from logagent.knowledge.chunker import chunk_markdown
from logagent.knowledge.models import RunbookChunk, RunbookHit
from logagent.knowledge.scoring import score_texts
from logagent.llm.redact import redact
from logagent.repos.indexer.embedder import (
    EmbeddingProvider,
    build_embedding_provider,
)

_TENANT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RunbookStore:
    def __init__(
        self,
        settings: Settings,
        *,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self._root = Path(settings.runbook_dir)
        self._embedder = (
            embedder
            if embedder is not None
            else build_embedding_provider(settings)
        )

    def _tenant_dir(self, tenant_id: str) -> Path | None:
        if not isinstance(tenant_id, str) or not _TENANT_RE.match(tenant_id):
            return None
        try:
            root = self._root.resolve()
            target = (self._root / tenant_id).resolve()
            target.relative_to(root)
        except (OSError, ValueError):
            return None
        if not target.is_dir():
            return None
        return target

    def load_chunks(self, tenant_id: str) -> list[RunbookChunk]:
        directory = self._tenant_dir(tenant_id)
        if directory is None:
            return []
        chunks: list[RunbookChunk] = []
        for path in sorted(directory.glob("*.md")):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            chunks.extend(
                chunk_markdown(path.name, tenant_id, text)
            )
        return chunks

    def search(
        self,
        tenant_id: str,
        query: str,
        *,
        service: str | None = None,
        limit: int = 5,
    ) -> list[RunbookHit]:
        stripped = query.strip() if isinstance(query, str) else ""
        if not stripped:
            return []
        chunks = self.load_chunks(tenant_id)
        if not chunks:
            return []
        query_text = f"{stripped} {service}".strip() if service else stripped
        scores = score_texts(
            query_text,
            [chunk.content for chunk in chunks],
            self._embedder,
        )
        scored = [
            (chunk, score)
            for chunk, score in zip(chunks, scores, strict=True)
            if score > 0.0
        ]
        scored.sort(
            key=lambda item: (
                -item[1],
                item[0].path,
                item[0].start_line,
            )
        )
        resolved_limit = max(1, min(int(limit), 10))
        return [
            RunbookHit(
                id=chunk.id,
                path=chunk.path,
                title=chunk.title,
                heading=chunk.heading,
                start_line=chunk.start_line,
                end_line=chunk.end_line,
                score=float(score),
                excerpt=redact(chunk.content)[:1500],
            )
            for chunk, score in scored[:resolved_limit]
        ]


__all__ = ["RunbookStore"]
