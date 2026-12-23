# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/runbooks.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : Runbook 存储与检索：按租户读取 Markdown 目录，支持管理写入与向量/词项打分
"""

from __future__ import annotations

import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from logagent.config import Settings
from logagent.knowledge.chunker import chunk_markdown
from logagent.knowledge.models import (
    RunbookChunk,
    RunbookDocument,
    RunbookHit,
)
from logagent.knowledge.scoring import score_texts
from logagent.llm.redact import redact
from logagent.repos.indexer.embedder import (
    EmbeddingProvider,
    build_embedding_provider,
)

_TENANT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.md$")


class RunbookTooLargeError(ValueError):
    """Runbook 内容超过配置的字节上限。"""


def validate_runbook_name(name: str) -> str:
    """校验 runbook 文件名：仅允许安全的 Markdown 文件名。"""
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError("invalid runbook name")
    return name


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
        """校验租户 ID 并返回其 runbook 目录；目录不存在或非法时返回 None。"""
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

    def _tenant_dir_for_write(self, tenant_id: str) -> Path:
        """校验租户 ID 并创建/返回租户目录，拒绝符号链接与路径逃逸。"""
        if not isinstance(tenant_id, str) or not _TENANT_RE.match(tenant_id):
            raise ValueError("invalid tenant")
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            root = self._root.resolve()
            candidate = self._root / tenant_id
            if candidate.is_symlink():
                raise ValueError("invalid tenant directory")
            target = candidate.resolve()
            target.relative_to(root)
        except (OSError, ValueError) as exc:
            raise ValueError("invalid tenant directory") from exc
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _document_path(self, directory: Path, name: str) -> Path:
        """校验文件名并返回租户目录内的目标路径，拒绝符号链接与目录逃逸。"""
        validate_runbook_name(name)
        target = directory / name
        if target.is_symlink():
            raise ValueError("runbook symlink not allowed")
        try:
            target.resolve().relative_to(directory.resolve())
        except (OSError, ValueError) as exc:
            raise ValueError("runbook path escapes tenant dir") from exc
        if target.is_dir():
            raise ValueError("runbook path is a directory")
        return target

    @staticmethod
    def _document(
        path: Path, *, content: str = ""
    ) -> RunbookDocument:
        """用文件元信息构造 RunbookDocument。"""
        stat = path.stat()
        return RunbookDocument(
            name=path.name,
            content=content,
            size_bytes=stat.st_size,
            modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
        )

    def list_documents(self, tenant_id: str) -> list[RunbookDocument]:
        """列出租户目录下合法的 .md 文件（不含正文）。"""
        directory = self._tenant_dir(tenant_id)
        if directory is None:
            return []
        documents: list[RunbookDocument] = []
        for path in sorted(directory.glob("*.md")):
            if not _NAME_RE.match(path.name):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            try:
                documents.append(self._document(path))
            except OSError:
                continue
        return documents

    def read_document(
        self, tenant_id: str, name: str
    ) -> RunbookDocument:
        """读取租户的单个 Runbook，不存在或非法路径时抛 FileNotFoundError/ValueError。"""
        directory = self._tenant_dir(tenant_id)
        if directory is None:
            raise FileNotFoundError(name)
        path = self._document_path(directory, name)
        if not path.is_file():
            raise FileNotFoundError(name)
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            raise FileNotFoundError(name) from None
        return self._document(path, content=content)

    def write_document(
        self,
        tenant_id: str,
        name: str,
        content: str,
        *,
        max_bytes: int | None = None,
    ) -> tuple[RunbookDocument, bool]:
        """原子写入 Runbook（临时文件 + fsync + rename），返回 (文档, 是否新建)。"""
        if not isinstance(content, str):
            raise ValueError("invalid runbook content")
        encoded = content.encode("utf-8")
        if max_bytes is not None and len(encoded) > max_bytes:
            raise RunbookTooLargeError("runbook content too large")
        directory = self._tenant_dir_for_write(tenant_id)
        path = self._document_path(directory, name)
        created = not path.exists()
        temp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=directory,
                prefix=".runbook-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = handle.name
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
            temp_path = None
        except OSError as exc:
            raise OSError("failed to write runbook") from exc
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
        return self._document(path, content=content), created

    def delete_document(self, tenant_id: str, name: str) -> None:
        """删除租户的 Runbook，文件不存在时抛 FileNotFoundError。"""
        directory = self._tenant_dir(tenant_id)
        if directory is None:
            raise FileNotFoundError(name)
        path = self._document_path(directory, name)
        if not path.is_file():
            raise FileNotFoundError(name)
        try:
            path.unlink()
        except OSError:
            raise FileNotFoundError(name) from None

    def load_chunks(self, tenant_id: str) -> list[RunbookChunk]:
        """读取并切分租户下全部 Runbook 为检索块。"""
        directory = self._tenant_dir(tenant_id)
        if directory is None:
            return []
        chunks: list[RunbookChunk] = []
        for path in sorted(directory.glob("*.md")):
            if path.is_symlink() or not path.is_file():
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
        """按 query（附加服务名）给全部块打分，返回前 limit 条脱敏命中。"""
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


__all__ = [
    "RunbookStore",
    "RunbookTooLargeError",
    "validate_runbook_name",
]
