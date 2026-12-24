# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/pipeline.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码索引管线：按 commit 拉取/提取/切块入库、超时与部署豁免保留策略
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime

import structlog
from pydantic import ValidationError
from sqlalchemy.orm import Session

from logagent.catalog.models import ServiceEntry
from logagent.config import Settings
from logagent.llm.redact import redact
from logagent.models.code import IndexStatus, RepoRef
from logagent.observability.metrics import (
    CODE_EMBEDDING_DURATION,
    CODE_EMBEDDING_JOBS,
    CODE_INDEX_DURATION,
    CODE_INDEX_JOBS,
    CODE_INDEX_LAST_READY_TIMESTAMP,
)
from logagent.repos.base import (
    RepoConnector,
    RepoError,
    scrub_secrets,
    scrub_token_variants,
    validate_repo_path,
)
from logagent.repos.indexer.chunker import chunk_source
from logagent.repos.indexer.embedder import (
    EmbeddingError,
    EmbeddingProvider,
    build_embedding_provider,
)
from logagent.repos.indexer.languages import detect_language
from logagent.repos.indexer.symbols import (
    MAX_SYMBOLS_PER_FILE,
    extract_symbols,
)
from logagent.repos.registry import (
    RepoConnectorRegistry,
    build_connector_registry,
)
from logagent.storage.models import (
    CodeChunk,
    CodeEmbedding,
    CodeSymbol,
    Repo,
    RepoCommit,
    Service,
)
from logagent.utils.time import ensure_utc, utcnow

logger = structlog.get_logger(__name__)

MAX_FILE_BYTES = 1_000_000
MAX_TREE_FILES = 50_000
_ERROR_MAX_CHARS = 2000


class RepoNotFound(LookupError):
    """租户内不存在该仓库。"""


class IndexTimeout(RuntimeError):
    """索引耗时超过 code_index_timeout_seconds。"""


class EmbeddingTimeout(RuntimeError):
    """embedding 阶段耗时超过索引截止时间（仅放弃 embedding，不失败索引）。"""


def index_job_id(repo_id: str, commit: str) -> str:
    """生成索引任务幂等 ID（同仓库同 commit 只保留一个任务）。"""
    return f"index:{repo_id}:{commit}"


def _repo_ref(repo: Repo) -> RepoRef:
    """把仓库 ORM 行转换为连接器/索引器使用的 RepoRef。"""
    return RepoRef(
        id=repo.id,
        tenant_id=repo.tenant_id,
        name=repo.name,
        provider=repo.provider,  # type: ignore[arg-type]
        url=repo.url,
        credential_env=repo.credential_env,
        path_prefix=repo.path_prefix,
        default_language=repo.default_language,
    )


def _utc(value: datetime | None) -> datetime:
    """统一时间时区；None 视为最小时间，保证排序键可比较。"""
    if value is None:
        return datetime.min.replace(tzinfo=UTC)
    return ensure_utc(value)


def _secret_variants(credential_env: str | None) -> list[str]:
    """取凭据环境变量值并生成多种编码形式，用于错误信息脱敏。"""
    if not credential_env:
        return []
    token = os.environ.get(credential_env)
    return scrub_token_variants(token) if token else []


def prune_old_commits(
    db: Session, *, tenant_id: str, repo_id: str, keep: int
) -> list[str]:
    """按 indexed_at 保留最近 keep 个 ready commit，豁免任何部署引用的 commit。"""
    repo = (
        db.query(Repo)
        .filter(Repo.id == repo_id, Repo.tenant_id == tenant_id)
        .first()
    )
    if repo is None:
        return []

    exempt_prefixes: set[str] = set()
    services = (
        db.query(Service)
        .filter(
            Service.tenant_id == tenant_id, Service.is_active.is_(True)
        )
        .all()
    )
    for service in services:
        try:
            entry = ServiceEntry.model_validate(service.entry)
        except ValidationError:
            continue
        matches_repo = any(
            repo_entry.provider == repo.provider
            and repo_entry.project == repo.name
            for repo_entry in entry.repos
        )
        if not matches_repo:
            continue
        for deploy in entry.deploys.values():
            prefix = deploy.commit.lower()
            if len(prefix) >= 7:
                exempt_prefixes.add(prefix)

    def is_exempt(commit: str) -> bool:
        lower = commit.lower()
        return any(lower.startswith(prefix) for prefix in exempt_prefixes)

    ready_rows = (
        db.query(RepoCommit)
        .filter(
            RepoCommit.tenant_id == tenant_id,
            RepoCommit.repo_id == repo_id,
            RepoCommit.status == IndexStatus.READY.value,
        )
        .all()
    )
    ready_rows.sort(
        key=lambda row: (
            row.indexed_at is not None,
            _utc(row.indexed_at),
            row.commit,
        ),
        reverse=True,
    )
    keep_count = max(0, keep)
    kept_commits = {row.commit for row in ready_rows[:keep_count]}
    to_delete = [
        row
        for row in ready_rows
        if row.commit not in kept_commits and not is_exempt(row.commit)
    ]
    pruned: list[str] = []
    for row in to_delete:
        db.query(CodeEmbedding).filter(
            CodeEmbedding.tenant_id == tenant_id,
            CodeEmbedding.repo_id == repo_id,
            CodeEmbedding.commit == row.commit,
        ).delete(synchronize_session=False)
        db.query(CodeSymbol).filter(
            CodeSymbol.tenant_id == tenant_id,
            CodeSymbol.repo_id == repo_id,
            CodeSymbol.commit == row.commit,
        ).delete(synchronize_session=False)
        db.query(CodeChunk).filter(
            CodeChunk.tenant_id == tenant_id,
            CodeChunk.repo_id == repo_id,
            CodeChunk.commit == row.commit,
        ).delete(synchronize_session=False)
        db.delete(row)
        pruned.append(row.commit)
    return pruned


class RepoIndexer:
    """把一个仓库的指定 commit 索引为符号与切块行。"""

    def __init__(
        self,
        settings: Settings,
        connectors: RepoConnectorRegistry | None = None,
        *,
        embedder: EmbeddingProvider | None = None,
        clock: Callable[[], datetime] = utcnow,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._connectors = connectors or build_connector_registry(settings)
        self._embedder = (
            embedder
            if embedder is not None
            else build_embedding_provider(settings)
        )
        self._clock = clock
        self._monotonic = monotonic

    # ---- 行查找与失败记录 ----

    def _find_or_create_row(
        self,
        db: Session,
        *,
        tenant_id: str,
        repo_id: str,
        full_sha: str,
    ) -> RepoCommit:
        """按完整 SHA 或已有短 SHA 前缀找到索引记录，否则新建 pending 记录。"""
        rows = (
            db.query(RepoCommit)
            .filter(
                RepoCommit.tenant_id == tenant_id,
                RepoCommit.repo_id == repo_id,
            )
            .all()
        )
        for row in rows:
            if row.commit == full_sha:
                return row
        prefix_matches = [
            row
            for row in rows
            if full_sha.startswith(row.commit.lower())
            and row.commit.lower() != full_sha
        ]
        if prefix_matches:
            prefix_matches.sort(key=lambda row: len(row.commit), reverse=True)
            matched = prefix_matches[0]
            matched.commit = full_sha
            return matched
        row = RepoCommit(
            tenant_id=tenant_id,
            repo_id=repo_id,
            commit=full_sha,
            status=IndexStatus.PENDING.value,
        )
        db.add(row)
        return row

    def _record_failure(
        self,
        db: Session,
        *,
        tenant_id: str,
        repo_id: str,
        full_sha: str | None,
        requested_commit: str,
        exc: Exception,
        secret_variants: list[str],
    ) -> None:
        """回滚后把仓库 commit 标记为 failed，错误信息脱敏截断并清零统计。"""
        db.rollback()
        target_commit = full_sha or requested_commit
        rows = (
            db.query(RepoCommit)
            .filter(
                RepoCommit.tenant_id == tenant_id,
                RepoCommit.repo_id == repo_id,
            )
            .all()
        )
        row: RepoCommit | None = None
        if full_sha:
            row = next((item for item in rows if item.commit == full_sha), None)
        if row is None:
            row = next(
                (
                    item
                    for item in rows
                    if item.commit.lower() == target_commit.lower()
                    or full_sha is not None
                    and full_sha.startswith(item.commit.lower())
                ),
                None,
            )
        if row is None:
            row = RepoCommit(
                tenant_id=tenant_id,
                repo_id=repo_id,
                commit=target_commit.lower(),
            )
            db.add(row)
        message = f"{type(exc).__name__}: {exc}"
        row.status = IndexStatus.FAILED.value
        row.error = redact(scrub_secrets(message, secret_variants))[
            :_ERROR_MAX_CHARS
        ]
        row.symbol_count = 0
        row.chunk_count = 0
        row.embedded_count = 0
        row.indexed_at = None
        db.commit()

    # ---- 采集与写入 ----

    def _embed_chunks(
        self, chunk_rows: list[CodeChunk], *, deadline: float
    ) -> list[list[float]]:
        """分批为代码块生成（脱敏后的）向量，并校验数量/维度/有限值。"""
        if self._embedder is None or not chunk_rows:
            return []
        started = self._monotonic()
        batch_size = max(1, self._settings.embedding_batch_size)
        max_chars = max(1, self._settings.embedding_max_chars)
        vectors: list[list[float]] = []
        try:
            for start in range(0, len(chunk_rows), batch_size):
                if self._monotonic() > deadline:
                    raise EmbeddingTimeout("embedding timeout")
                batch = chunk_rows[start : start + batch_size]
                texts = [
                    redact(row.content)[:max_chars] for row in batch
                ]
                batch_vectors = self._embedder.embed(texts)
                if len(batch_vectors) != len(batch):
                    raise EmbeddingError("embedding count mismatch")
                for vector in batch_vectors:
                    if len(vector) != self._embedder.dimensions:
                        raise EmbeddingError(
                            "embedding dimension mismatch"
                        )
                    values = [float(item) for item in vector]
                    if not all(math.isfinite(item) for item in values):
                        raise EmbeddingError(
                            "embedding contains non-finite value"
                        )
                    vectors.append(values)
        finally:
            CODE_EMBEDDING_DURATION.observe(self._monotonic() - started)
        return vectors

    def _collect(
        self,
        connector: RepoConnector,
        repo_ref: RepoRef,
        full_sha: str,
        *,
        tenant_id: str,
        repo_id: str,
        deadline: float,
        secret_variants: list[str],
    ) -> tuple[list[CodeSymbol], list[CodeChunk], int]:
        """遍历 commit 文件（按 path_prefix 过滤）提取符号与切块，返回统计。"""
        entries = connector.list_tree(repo_ref, full_sha)[:MAX_TREE_FILES]
        symbol_rows: list[CodeSymbol] = []
        chunk_rows: list[CodeChunk] = []
        truncated_files = 0
        prefix = (repo_ref.path_prefix or "").replace("\\", "/").strip("/")

        for entry in entries:
            if self._monotonic() > deadline:
                raise IndexTimeout("index timeout")
            try:
                path = validate_repo_path(entry.path)
            except RepoError:
                continue
            if prefix and path != prefix and not path.startswith(f"{prefix}/"):
                continue
            if entry.size is not None and entry.size > MAX_FILE_BYTES:
                continue
            language = detect_language(path)
            try:
                content = connector.read_file(repo_ref, full_sha, path)
            except (RepoError, UnicodeError) as exc:
                logger.warning(
                    "code.index.file_skipped",
                    repo_id=repo_id,
                    path=path,
                    error=scrub_secrets(str(exc), secret_variants)[:200],
                )
                continue
            if "\x00" in content:
                continue

            symbols = (
                extract_symbols(path, content, language)
                if language is not None
                else []
            )
            chunk_result = chunk_source(path, content, language)
            if chunk_result.truncated or len(symbols) >= MAX_SYMBOLS_PER_FILE:
                truncated_files += 1

            for symbol in symbols:
                doc = redact(symbol.doc)[:500] if symbol.doc else None
                symbol_rows.append(
                    CodeSymbol(
                        tenant_id=tenant_id,
                        repo_id=repo_id,
                        commit=full_sha,
                        path=path,
                        symbol=symbol.symbol,
                        kind=symbol.kind,
                        language=symbol.language,
                        start_line=symbol.start_line,
                        end_line=symbol.end_line,
                        signature=redact(symbol.signature)[:300],
                        doc=doc,
                    )
                )
            for chunk in chunk_result.chunks:
                chunk_rows.append(
                    CodeChunk(
                        tenant_id=tenant_id,
                        repo_id=repo_id,
                        commit=full_sha,
                        path=chunk.path,
                        symbol=chunk.symbol,
                        language=chunk.language,
                        start_line=chunk.start_line,
                        end_line=chunk.end_line,
                        chunk_kind=chunk.chunk_kind,
                        content=redact(chunk.content),
                    )
                )
        return symbol_rows, chunk_rows, truncated_files

    def index(
        self,
        db: Session,
        *,
        tenant_id: str,
        repo_id: str,
        commit: str,
    ) -> RepoCommit:
        """索引一个 commit：解析 SHA、采集切块、可选向量化、替换旧数据并清理历史。"""
        repo = (
            db.query(Repo)
            .filter(Repo.id == repo_id, Repo.tenant_id == tenant_id)
            .first()
        )
        if repo is None:
            raise RepoNotFound(f"仓库不存在: {repo_id}")

        repo_ref = _repo_ref(repo)
        connector = self._connectors.for_repo(repo_ref)
        requested_commit = commit.lower()
        secret_variants = _secret_variants(repo.credential_env)
        started = self._monotonic()
        deadline = started + self._settings.code_index_timeout_seconds
        full_sha: str | None = None
        row: RepoCommit | None = None
        try:
            full_sha = connector.resolve_commit(repo_ref, requested_commit)
            row = self._find_or_create_row(
                db,
                tenant_id=tenant_id,
                repo_id=repo_id,
                full_sha=full_sha,
            )
            row.status = IndexStatus.INDEXING.value
            row.error = None
            db.commit()

            symbol_rows, chunk_rows, truncated_files = self._collect(
                connector,
                repo_ref,
                full_sha,
                tenant_id=tenant_id,
                repo_id=repo_id,
                deadline=deadline,
                secret_variants=secret_variants,
            )

            embedding_vectors: list[list[float]] | None = None
            if self._embedder is not None and chunk_rows:
                try:
                    embedding_vectors = self._embed_chunks(
                        chunk_rows, deadline=deadline
                    )
                except Exception as exc:
                    secret_values = (
                        [self._settings.embedding_api_key]
                        if self._settings.embedding_api_key
                        else []
                    )
                    logger.warning(
                        "code.embedding_failed",
                        repo_id=repo_id,
                        commit=full_sha,
                        error_type=type(exc).__name__,
                        error=redact(
                            scrub_secrets(str(exc), secret_values)
                        )[:200],
                    )
                    CODE_EMBEDDING_JOBS.labels("failed").inc()
                else:
                    CODE_EMBEDDING_JOBS.labels("embedded").inc()

            db.query(CodeEmbedding).filter(
                CodeEmbedding.tenant_id == tenant_id,
                CodeEmbedding.repo_id == repo_id,
                CodeEmbedding.commit == full_sha,
            ).delete(synchronize_session=False)
            db.query(CodeSymbol).filter(
                CodeSymbol.tenant_id == tenant_id,
                CodeSymbol.repo_id == repo_id,
                CodeSymbol.commit == full_sha,
            ).delete(synchronize_session=False)
            db.query(CodeChunk).filter(
                CodeChunk.tenant_id == tenant_id,
                CodeChunk.repo_id == repo_id,
                CodeChunk.commit == full_sha,
            ).delete(synchronize_session=False)
            db.add_all(symbol_rows)
            db.add_all(chunk_rows)
            db.flush()
            embedding_rows: list[CodeEmbedding] = []
            if embedding_vectors is not None and self._embedder is not None:
                embedding_rows = [
                    CodeEmbedding(
                        tenant_id=tenant_id,
                        repo_id=repo_id,
                        commit=full_sha,
                        chunk_id=chunk.id,
                        model=self._embedder.model,
                        dimensions=self._embedder.dimensions,
                        embedding=vector,
                    )
                    for chunk, vector in zip(
                        chunk_rows, embedding_vectors, strict=True
                    )
                ]
                db.add_all(embedding_rows)
            row.symbol_count = len(symbol_rows)
            row.chunk_count = len(chunk_rows)
            row.embedded_count = len(embedding_rows)
            row.truncated_files = truncated_files
            row.status = IndexStatus.READY.value
            row.error = None
            row.indexed_at = ensure_utc(self._clock())
            db.commit()

            prune_old_commits(
                db,
                tenant_id=tenant_id,
                repo_id=repo_id,
                keep=self._settings.code_index_keep_commits,
            )
            db.commit()
            if row.indexed_at is not None:
                CODE_INDEX_LAST_READY_TIMESTAMP.labels(repo_id).set(
                    row.indexed_at.timestamp()
                )
            CODE_INDEX_JOBS.labels("ready").inc()
            CODE_INDEX_DURATION.observe(self._monotonic() - started)
            return row
        except Exception as exc:
            self._record_failure(
                db,
                tenant_id=tenant_id,
                repo_id=repo_id,
                full_sha=full_sha,
                requested_commit=requested_commit,
                exc=exc,
                secret_variants=secret_variants,
            )
            CODE_INDEX_JOBS.labels("failed").inc()
            raise


__all__ = [
    "EmbeddingTimeout",
    "IndexTimeout",
    "MAX_FILE_BYTES",
    "MAX_TREE_FILES",
    "RepoIndexer",
    "RepoNotFound",
    "index_job_id",
    "prune_old_commits",
]
