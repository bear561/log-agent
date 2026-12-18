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
from typing import Any, Protocol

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

MAX_SEARCH_LIMIT = 10
_CANDIDATE_LIMIT = 200
_MAX_TOKENS = 10
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
ScopeEntry = tuple[str, str, str]  # (repo_id, full_commit, env)


def _env_priority(env: str) -> tuple[int, str]:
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
    symbol_key = symbol or f"fallback:{start_line}"
    if collapse_commits:
        return (repo_id, path, symbol_key)
    return (repo_id, commit, path, symbol_key)


def _deploy_scope(
    db: Session, tenant_id: str
) -> tuple[list[ScopeEntry], bool]:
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
    return {
        (repo_id, commit): _env_priority(env)
        for repo_id, commit, env in scope
    }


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
    ) -> tuple[str, int]:
        stripped = query.strip() if isinstance(query, str) else ""
        if not stripped:
            raise ValueError("query 不能为空")
        if commit and not repo_id:
            raise ValueError("commit 需要配合 repo_id")
        clamped = max(1, min(int(limit), MAX_SEARCH_LIMIT))
        return stripped, clamped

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
        raise NotImplementedError


class SqliteCodeSearch(_BaseCodeSearch):
    backend = "sqlite"

    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def _tokens(query: str) -> list[str]:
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
        return (
            token.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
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
        stripped, clamped = self._validate(query, repo_id, commit, limit)
        scope, collapse_commits, degraded = _resolve_scope(
            self.db, tenant_id, repo_id, commit
        )
        if degraded is not None:
            return degraded
        scoped_commits = [sha for _, sha, _ in scope]
        tokens = self._tokens(stripped)
        if not tokens:
            return CodeSearchResult(hits=[], scoped_commits=scoped_commits)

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

        priorities = _scope_priority(scope)
        scored: list[tuple[tuple, float, CodeChunk]] = []
        for row in rows:
            lower_content = (row.content or "").lower()
            score = sum(
                lower_content.count(token) for token in tokens
            ) / (1 + len(row.content) / 1000.0)
            priority = priorities.get(
                (row.repo_id, row.commit), (1, "")
            )
            scored.append((priority, score, row))
        scored.sort(
            key=lambda item: (
                item[0],
                -item[1],
                item[2].path,
                item[2].start_line,
            )
        )
        seen: set[tuple[str, ...]] = set()
        hits: list[ChunkHit] = []
        for _priority, score, row in scored:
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
            hits.append(_to_hit(row, score))
            if len(hits) >= clamped:
                break
        return CodeSearchResult(
            hits=hits,
            degraded=False,
            reason=None,
            scoped_commits=scoped_commits,
        )


class PostgresCodeSearch(_BaseCodeSearch):
    backend = "postgres"

    def __init__(self, db: Session) -> None:
        self.db = db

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
        stripped, clamped = self._validate(query, repo_id, commit, limit)
        scope, collapse_commits, degraded = _resolve_scope(
            self.db, tenant_id, repo_id, commit
        )
        if degraded is not None:
            return degraded
        scoped_commits = [sha for _, sha, _ in scope]

        q_param: Any = bindparam("q", stripped)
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
            .limit(min(clamped * 5, 100))
        )
        if language:
            statement = statement.where(CodeChunk.language == language)
        rows = self.db.execute(statement).all()

        priorities = _scope_priority(scope)
        ranked: list[tuple[tuple, float, CodeChunk]] = []
        for row, rank in rows:
            score = float(rank)
            priority = priorities.get(
                (row.repo_id, row.commit), (1, "")
            )
            ranked.append((priority, score, row))
        ranked.sort(
            key=lambda item: (
                item[0],
                -item[1],
                item[2].path,
                item[2].start_line,
            )
        )
        seen: set[tuple[str, ...]] = set()
        hits: list[ChunkHit] = []
        for _priority, score, row in ranked:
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
            hits.append(_to_hit(row, score))
            if len(hits) >= clamped:
                break
        return CodeSearchResult(
            hits=hits,
            degraded=False,
            reason=None,
            scoped_commits=scoped_commits,
        )


def _to_hit(row: CodeChunk, score: float) -> ChunkHit:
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


def build_code_search(db: Session) -> CodeSearch:
    if db.get_bind().dialect.name == "postgresql":
        return PostgresCodeSearch(db)
    return SqliteCodeSearch(db)


__all__ = [
    "CodeSearch",
    "MAX_SEARCH_LIMIT",
    "PostgresCodeSearch",
    "SqliteCodeSearch",
    "build_code_search",
    "resolve_deploy_scope",
]
