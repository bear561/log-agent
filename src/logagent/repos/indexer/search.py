# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/search.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码全文检索：部署 commit 范围解析、SQLite LIKE 与 Postgres FTS 双实现
"""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import ValidationError
from sqlalchemy import and_, bindparam, func, or_, select, text
from sqlalchemy.orm import Session

from logagent.catalog.models import ServiceEntry
from logagent.models.code import (
    ChunkHit,
    CodeSearchResult,
    IndexStatus,
)
from logagent.observability.metrics import CODE_SEARCH_LATENCY
from logagent.storage.models import (
    CodeChunk,
    Repo,
    RepoCommit,
    Service,
)

if TYPE_CHECKING:
    from logagent.config import Settings
    from logagent.repos.indexer.embedder import EmbeddingProvider
    from logagent.repos.indexer.rerank import Reranker

MAX_SEARCH_LIMIT = 10
_CANDIDATE_LIMIT = 200
_MAX_TOKENS = 10
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
ScopeEntry = tuple[str, str, str]  # (repo_id, full_commit, env)


def _env_priority(env: str) -> tuple[int, str]:
    """环境优先级排序键：prod 优先，其余按字典序。"""
    if env == "prod":
        return (0, "")
    return (1, env)


def _dedupe_key(
    repo_id: str,
    commit: str,
    path: str,
    symbol: str | None,
    start_line: int,
    *,
    collapse_commits: bool,
) -> tuple[str, ...]:
    """构造去重键；collapse_commits 为真时跨 commit 合并同名符号。"""
    symbol_key = symbol or f"fallback:{start_line}"
    if collapse_commits:
        return (repo_id, path, symbol_key)
    return (repo_id, commit, path, symbol_key)


def _deploy_scope(
    db: Session, tenant_id: str
) -> tuple[list[ScopeEntry], bool]:
    """解析服务目录 deployments 对应的已索引 commit 范围，并返回是否存在部署声明。"""
    services = (
        db.query(Service)
        .filter(
            Service.tenant_id == tenant_id, Service.is_active.is_(True)
        )
        .all()
    )
    has_deploy_entries = False
    raw_scope: list[ScopeEntry] = []
    repos = db.query(Repo).filter(Repo.tenant_id == tenant_id).all()
    repos_by_key = {(repo.provider, repo.name): repo for repo in repos}
    ready_cache: dict[str, list[RepoCommit]] = {}

    def ready_rows(repo_id: str) -> list[RepoCommit]:
        """带缓存地查询某仓库 status=ready 的 commit 列表。"""
        cached = ready_cache.get(repo_id)
        if cached is None:
            cached = (
                db.query(RepoCommit)
                .filter(
                    RepoCommit.tenant_id == tenant_id,
                    RepoCommit.repo_id == repo_id,
                    RepoCommit.status == IndexStatus.READY.value,
                )
                .all()
            )
            ready_cache[repo_id] = cached
        return cached

    for service in services:
        try:
            entry = ServiceEntry.model_validate(service.entry)
        except ValidationError:
            continue
        if not entry.deploys:
            continue
        has_deploy_entries = True
        for env in sorted(entry.deploys):
            prefix = entry.deploys[env].commit.lower()
            for repo_entry in entry.repos:
                repo = repos_by_key.get(
                    (repo_entry.provider, repo_entry.project)
                )
                if repo is None:
                    continue
                for commit_row in ready_rows(repo.id):
                    if commit_row.commit.lower().startswith(prefix):
                        raw_scope.append((repo.id, commit_row.commit, env))

    best_env: dict[tuple[str, str], str] = {}
    for repo_id, commit, env in raw_scope:
        key = (repo_id, commit)
        current = best_env.get(key)
        if current is None or _env_priority(env) < _env_priority(current):
            best_env[key] = env
    scope: list[ScopeEntry] = [
        (repo_id, commit, env)
        for (repo_id, commit), env in best_env.items()
    ]
    scope.sort(
        key=lambda item: (_env_priority(item[2]), item[0], item[1])
    )
    return scope, has_deploy_entries


def resolve_deploy_scope(
    db: Session, tenant_id: str
) -> list[tuple[str, str, str]]:
    """返回 [(repo_id, full_commit, env)]，仅包含已 ready 的部署 commit。"""
    return _deploy_scope(db, tenant_id)[0]


def _normalize_explicit_commit(
    db: Session, tenant_id: str, repo_id: str, commit: str
) -> str:
    """把显式传入的完整/缩写 SHA 匹配为数据库里实际存储的 commit。"""
    target = commit.lower()
    rows = (
        db.query(RepoCommit)
        .filter(
            RepoCommit.tenant_id == tenant_id,
            RepoCommit.repo_id == repo_id,
            RepoCommit.status == IndexStatus.READY.value,
        )
        .all()
    )
    exact = next(
        (row.commit for row in rows if row.commit.lower() == target), None
    )
    if exact is not None:
        return exact
    for row in rows:
        stored = row.commit.lower()
        if stored.startswith(target) or target.startswith(stored):
            return row.commit
    return target


def _resolve_scope(
    db: Session,
    tenant_id: str,
    repo_id: str | None,
    commit: str | None,
) -> tuple[list[ScopeEntry], bool, CodeSearchResult | None]:
    """返回 (scope, collapse_commits, degraded_result_or_none)。"""
    if repo_id and commit:
        normalized = _normalize_explicit_commit(
            db, tenant_id, repo_id, commit
        )
        return [(repo_id, normalized, "")], True, None
    if repo_id:
        rows = (
            db.query(RepoCommit)
            .filter(
                RepoCommit.tenant_id == tenant_id,
                RepoCommit.repo_id == repo_id,
                RepoCommit.status == IndexStatus.READY.value,
            )
            .all()
        )
        if not rows:
            return (
                [],
                False,
                CodeSearchResult(
                    hits=[],
                    degraded=True,
                    reason="no_indexed_commits",
                    scoped_commits=[],
                ),
            )
        scope = [(repo_id, row.commit, "") for row in rows]
        return scope, False, None

    scope, has_deploy_entries = _deploy_scope(db, tenant_id)
    if not has_deploy_entries:
        return (
            [],
            True,
            CodeSearchResult(
                hits=[],
                degraded=True,
                reason="no_catalog_deploys",
                scoped_commits=[],
            ),
        )
    if not scope:
        return (
            [],
            True,
            CodeSearchResult(
                hits=[],
                degraded=True,
                reason="no_indexed_deploy_commits",
                scoped_commits=[],
            ),
        )
    return scope, True, None


def _scope_filter(scope: list[ScopeEntry]):
    """把 (repo_id, commit) 范围列表转换为 OR 形式的 SQL 过滤条件。"""
    return or_(
        *[
            and_(
                CodeChunk.repo_id == repo_id,
                CodeChunk.commit == commit,
            )
            for repo_id, commit, _ in scope
        ]
    )


def _scope_priority(scope: list[ScopeEntry]) -> dict[tuple[str, str], tuple[int, str]]:
    """建立 (repo_id, commit) → 环境优先级映射，用于排序时优先部署环境。"""
    return {
        (repo_id, commit): _env_priority(env)
        for repo_id, commit, env in scope
    }


def _validate_search_args(
    query: str,
    repo_id: str | None,
    commit: str | None,
    limit: int,
    *,
    max_limit: int = MAX_SEARCH_LIMIT,
) -> tuple[str, int]:
    """校验搜索参数并把 limit 收敛到允许上限，返回 (去空白查询, limit)。"""
    stripped = query.strip() if isinstance(query, str) else ""
    if not stripped:
        raise ValueError("query 不能为空")
    if commit and not repo_id:
        raise ValueError("commit 需要配合 repo_id")
    ceiling = max(1, min(MAX_SEARCH_LIMIT, max_limit))
    clamped = max(1, min(int(limit), ceiling))
    return stripped, clamped


def _dedupe_ranked(
    rows: list[tuple[CodeChunk, float]],
    *,
    scope: list[ScopeEntry],
    collapse_commits: bool,
    limit: int | None = None,
) -> list[tuple[CodeChunk, float]]:
    """按环境优先级与得分排序，并按去重键保留最优命中（可限制数量）。"""
    priorities = _scope_priority(scope)
    ordered = sorted(
        rows,
        key=lambda item: (
            priorities.get((item[0].repo_id, item[0].commit), (1, "")),
            -item[1],
            item[0].path,
            item[0].start_line,
        ),
    )
    seen: set[tuple[str, ...]] = set()
    result: list[tuple[CodeChunk, float]] = []
    for row, score in ordered:
        key = _dedupe_key(
            row.repo_id,
            row.commit,
            row.path,
            row.symbol,
            row.start_line,
            collapse_commits=collapse_commits,
        )
        if key in seen:
            continue
        seen.add(key)
        result.append((row, score))
        if limit is not None and len(result) >= limit:
            break
    return result


class _BaseCodeSearch:
    backend = "base"
    db: Session

    def search(
        self,
        tenant_id: str,
        query: str,
        *,
        repo_id: str | None = None,
        commit: str | None = None,
        language: str | None = None,
        limit: int = 10,
    ) -> CodeSearchResult:
        """统一搜索入口：解析范围、执行子类排名并记录延迟。"""
        started = time.perf_counter()
        try:
            return self._search(
                tenant_id,
                query,
                repo_id=repo_id,
                commit=commit,
                language=language,
                limit=limit,
            )
        finally:
            CODE_SEARCH_LATENCY.labels(self.backend).observe(
                time.perf_counter() - started
            )

    def _validate(
        self,
        query: str,
        repo_id: str | None,
        commit: str | None,
        limit: int,
        *,
        max_limit: int = MAX_SEARCH_LIMIT,
    ) -> tuple[str, int]:
        """校验查询参数，委托通用参数校验函数。"""
        return _validate_search_args(
            query, repo_id, commit, limit, max_limit=max_limit
        )

    def _ranked_chunks(
        self,
        tenant_id: str,
        query: str,
        scope: list[ScopeEntry],
        language: str | None,
        *,
        top_k: int,
    ) -> list[tuple[CodeChunk, float]]:
        """子类实现：按 FTS 召回并返回 (代码块, 分数) 列表。"""
        raise NotImplementedError

    def _result_from_ranked(
        self,
        rows: list[tuple[CodeChunk, float]],
        *,
        scope: list[ScopeEntry],
        collapse_commits: bool,
        limit: int,
        degraded: bool = False,
        reason: str | None = None,
    ) -> CodeSearchResult:
        """把排序结果去重截断并转换为对外 CodeSearchResult。"""
        deduped = _dedupe_ranked(
            rows,
            scope=scope,
            collapse_commits=collapse_commits,
            limit=limit,
        )
        return CodeSearchResult(
            hits=[_to_hit(row, score) for row, score in deduped],
            degraded=degraded,
            reason=reason,
            scoped_commits=[sha for _, sha, _ in scope],
        )

    def _result_from_scope(
        self,
        tenant_id: str,
        query: str,
        scope: list[ScopeEntry],
        collapse_commits: bool,
        language: str | None,
        limit: int,
        *,
        top_k: int | None = None,
    ) -> CodeSearchResult:
        """在给定范围内检索并返回结果；默认多召回 5 倍候选再截断。"""
        effective_top_k = (
            top_k if top_k is not None else min(limit * 5, 100)
        )
        rows = self._ranked_chunks(
            tenant_id,
            query,
            scope,
            language,
            top_k=effective_top_k,
        )
        return self._result_from_ranked(
            rows,
            scope=scope,
            collapse_commits=collapse_commits,
            limit=limit,
        )

    def _search(
        self,
        tenant_id: str,
        query: str,
        *,
        repo_id: str | None,
        commit: str | None,
        language: str | None,
        limit: int,
    ) -> CodeSearchResult:
        """完整执行一次 FTS 检索：校验参数、解析范围、返回结果或降级结果。"""
        stripped, clamped = self._validate(
            query, repo_id, commit, limit
        )
        scope, collapse_commits, degraded = _resolve_scope(
            self.db, tenant_id, repo_id, commit
        )
        if degraded is not None:
            return degraded
        return self._result_from_scope(
            tenant_id,
            stripped,
            scope,
            collapse_commits,
            language,
            clamped,
        )


class SqliteCodeSearch(_BaseCodeSearch):
    backend = "sqlite"

    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def _tokens(query: str) -> list[str]:
        """把查询拆成去重的小写字母数字词元（最多 10 个）。"""
        tokens: list[str] = []
        seen: set[str] = set()
        for token in _TOKEN_RE.findall(query.lower()):
            if token in seen:
                continue
            seen.add(token)
            tokens.append(token)
            if len(tokens) >= _MAX_TOKENS:
                break
        return tokens

    @staticmethod
    def _escape_like(token: str) -> str:
        """转义 SQL LIKE 通配符，保证词元按字面量匹配。"""
        return (
            token.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )

    def _ranked_chunks(
        self,
        tenant_id: str,
        query: str,
        scope: list[ScopeEntry],
        language: str | None,
        *,
        top_k: int,
    ) -> list[tuple[CodeChunk, float]]:
        """SQLite 回退实现：所有词元 LIKE 过滤 + 归一化词频打分。"""
        tokens = self._tokens(query)
        if not tokens:
            return []
        statement = self.db.query(CodeChunk).filter(
            CodeChunk.tenant_id == tenant_id,
            _scope_filter(scope),
        )
        if language:
            statement = statement.filter(CodeChunk.language == language)
        for token in tokens:
            pattern = f"%{self._escape_like(token)}%"
            statement = statement.filter(
                func.lower(CodeChunk.content).like(pattern, escape="\\")
            )
        rows = statement.limit(_CANDIDATE_LIMIT).all()
        scored: list[tuple[CodeChunk, float]] = []
        for row in rows:
            lower_content = (row.content or "").lower()
            score = sum(
                lower_content.count(token) for token in tokens
            ) / (1 + len(row.content) / 1000.0)
            scored.append((row, score))
        priorities = _scope_priority(scope)
        scored.sort(
            key=lambda item: (
                priorities.get(
                    (item[0].repo_id, item[0].commit), (1, "")
                ),
                -item[1],
                item[0].path,
                item[0].start_line,
            )
        )
        return scored[: max(1, top_k)]


class PostgresCodeSearch(_BaseCodeSearch):
    backend = "postgres"

    def __init__(self, db: Session) -> None:
        self.db = db

    def _ranked_chunks(
        self,
        tenant_id: str,
        query: str,
        scope: list[ScopeEntry],
        language: str | None,
        *,
        top_k: int,
    ) -> list[tuple[CodeChunk, float]]:
        """Postgres 实现：使用 content_tsv 的 plainto_tsquery 匹配与 ts_rank 排序。"""
        q_param: Any = bindparam("q", query)
        match_expr = text(
            "code_chunks.content_tsv @@ plainto_tsquery('simple', :q)"
        ).bindparams(q_param)
        rank_expr = func.ts_rank(
            text("code_chunks.content_tsv"),
            func.plainto_tsquery("simple", q_param),
        ).label("rank")
        statement = (
            select(CodeChunk, rank_expr)
            .where(
                CodeChunk.tenant_id == tenant_id,
                _scope_filter(scope),
                match_expr,
            )
            .order_by(rank_expr.desc())
            .limit(max(1, top_k))
        )
        if language:
            statement = statement.where(CodeChunk.language == language)
        rows = self.db.execute(statement).all()
        return [(row, float(rank)) for row, rank in rows]


def _to_hit(row: CodeChunk, score: float) -> ChunkHit:
    """把代码块 ORM 行与得分转换为对外命中对象。"""
    return ChunkHit(
        id=row.id,
        repo_id=row.repo_id,
        commit=row.commit,
        path=row.path,
        symbol=row.symbol,
        language=row.language,
        start_line=row.start_line,
        end_line=row.end_line,
        chunk_kind=row.chunk_kind,
        content=row.content,
        score=score,
    )


class CodeSearch(Protocol):
    backend: str

    def search(
        self,
        tenant_id: str,
        query: str,
        *,
        repo_id: str | None = None,
        commit: str | None = None,
        language: str | None = None,
        limit: int = 10,
    ) -> CodeSearchResult: ...


def build_code_search(
    db: Session,
    *,
    settings: Settings | None = None,
    embedder: EmbeddingProvider | None = None,
    reranker: Reranker | None = None,
) -> CodeSearch:
    """按数据库方言构建 FTS 检索器；配置了 embedder 时升级为混合检索。"""
    from logagent.config import get_settings

    resolved_settings = settings if settings is not None else get_settings()
    if embedder is None:
        from logagent.repos.indexer.embedder import (
            build_embedding_provider,
        )

        embedder = build_embedding_provider(resolved_settings)
    if db.get_bind().dialect.name == "postgresql":
        fts: _BaseCodeSearch = PostgresCodeSearch(db)
    else:
        fts = SqliteCodeSearch(db)
    if embedder is None:
        return fts
    from logagent.repos.indexer.hybrid import HybridCodeSearch
    from logagent.repos.indexer.rerank import build_reranker
    from logagent.repos.indexer.vector import build_vector_search

    resolved_reranker = (
        reranker if reranker is not None else build_reranker(resolved_settings)
    )
    return HybridCodeSearch(
        db,
        fts=fts,
        vector=build_vector_search(db),
        embedder=embedder,
        reranker=resolved_reranker,
        settings=resolved_settings,
    )


__all__ = [
    "CodeSearch",
    "MAX_SEARCH_LIMIT",
    "PostgresCodeSearch",
    "SqliteCodeSearch",
    "build_code_search",
    "resolve_deploy_scope",
]
