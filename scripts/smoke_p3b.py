# -*- coding: utf-8 -*-
"""
@File    : scripts/smoke_p3b.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P3b 端到端冒烟：pgvector 列、向量索引、RRF 混合检索与代码工具验收
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import text
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parent))

from p3_fixtures import (  # noqa: E402
    CORPUS_QUERIES,
    CorpusRepo,
    build_corpus,
)

from logagent.catalog.sync import CatalogSyncService  # noqa: E402
from logagent.config import Settings, get_settings  # noqa: E402
from logagent.repos.indexer.pipeline import RepoIndexer  # noqa: E402
from logagent.repos.indexer.search import (  # noqa: E402
    PostgresCodeSearch,
    build_code_search,
)
from logagent.repos.services import CodeServices  # noqa: E402
from logagent.sources.registry import SourceRegistry  # noqa: E402
from logagent.storage.db import session_scope  # noqa: E402
from logagent.storage.models import (  # noqa: E402
    CodeChunk,
    CodeEmbedding,
    CodeSymbol,
    Repo,
    RepoCommit,
    Service,
)
from logagent.tools.base import ToolContext, ToolRegistry  # noqa: E402
from logagent.tools.code_tools import build_code_tools  # noqa: E402

TENANT = "smoke-p3b"
EMBED_DIM = 256


def _check_postgres() -> None:
    settings = get_settings()
    backend = make_url(settings.database_url).get_backend_name()
    if backend != "postgresql":
        print(
            f"smoke_p3b 需要 Docker Postgres，当前 database_url dialect={backend}"
        )
        sys.exit(1)
    try:
        with session_scope() as session:
            extension = session.execute(
                text(
                    "SELECT extname FROM pg_extension WHERE extname = 'vector'"
                )
            ).scalar_one_or_none()
            embedding_type = session.execute(
                text(
                    "SELECT udt_name FROM information_schema.columns "
                    "WHERE table_name = 'code_embeddings' "
                    "AND column_name = 'embedding'"
                )
            ).scalar_one_or_none()
            embedded_count_column = session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'repo_commits' "
                    "AND column_name = 'embedded_count'"
                )
            ).scalar_one_or_none()
    except Exception as exc:
        print(f"无法连接 Postgres 或查询迁移状态: {exc}")
        print("请确认 docker compose up -d 且已运行 uv run alembic upgrade head")
        sys.exit(1)
    if extension is None or embedding_type != "vector":
        print("缺少 pgvector 扩展或 code_embeddings.embedding vector 列")
        print("请升级镜像到 pgvector/pgvector:pg16 并运行 alembic upgrade head")
        sys.exit(1)
    if embedded_count_column is None:
        print("缺少 repo_commits.embedded_count 列，请运行 alembic upgrade head")
        sys.exit(1)


def _cleanup_tenant() -> None:
    with session_scope() as session:
        for model in (
            CodeEmbedding,
            CodeChunk,
            CodeSymbol,
            RepoCommit,
            Repo,
            Service,
        ):
            session.query(model).filter(
                model.tenant_id == TENANT
            ).delete(synchronize_session=False)


def _write_catalog(catalog_root: Path, repos: list[CorpusRepo]) -> None:
    tenant_dir = catalog_root / TENANT
    tenant_dir.mkdir(parents=True, exist_ok=True)
    for repo in repos:
        payload = {
            "service": repo.service,
            "team": "platform",
            "repos": [
                {
                    "provider": repo.provider,
                    "project": repo.project,
                    "path_prefix": repo.path_prefix,
                    "language": repo.language,
                    "url": repo.url,
                }
            ],
            "log_sources": ["fake"],
            "deploys": {
                "prod": {"commit": repo.commit_sha[:8], "by": "smoke"}
            },
            "owners": ["@platform-team"],
        }
        (tenant_dir / f"{repo.service}.yaml").write_text(
            yaml.safe_dump(payload), encoding="utf-8"
        )


def _index_corpus(
    settings: Settings, catalog_root: Path, repos: list[CorpusRepo]
) -> None:
    _write_catalog(catalog_root, repos)
    with session_scope() as session:
        report = CatalogSyncService(catalog_root).sync(
            session, tenant_id=TENANT
        )
        print(
            "catalog sync:",
            f"created={report.created} repos={report.repos_upserted}",
        )
    indexer = RepoIndexer(settings)
    for repo in repos:
        with session_scope() as session:
            repo_row = (
                session.query(Repo)
                .filter(
                    Repo.tenant_id == TENANT,
                    Repo.name == repo.name,
                )
                .one()
            )
            row = indexer.index(
                session,
                tenant_id=TENANT,
                repo_id=repo_row.id,
                commit=repo.commit_sha,
            )
            embedding_rows = (
                session.query(CodeEmbedding)
                .filter(
                    CodeEmbedding.tenant_id == TENANT,
                    CodeEmbedding.repo_id == repo_row.id,
                    CodeEmbedding.commit == row.commit,
                )
                .count()
            )
            print(
                f"indexed {repo.name}: status={row.status} "
                f"chunks={row.chunk_count} embedded={row.embedded_count} "
                f"embedding_rows={embedding_rows}"
            )
            assert row.status == "ready", row.error
            assert row.embedded_count == row.chunk_count
            assert embedding_rows == row.chunk_count
            assert row.embedded_count > 0


def _recall(search: Any) -> float:
    hits = 0
    total = len(CORPUS_QUERIES)
    for query, expected_suffix in CORPUS_QUERIES:
        result = search.search(TENANT, query, limit=10)
        paths = [hit.path for hit in result.hits]
        matched = any(path.endswith(expected_suffix) for path in paths)
        if matched:
            hits += 1
        else:
            print(
                f"MISS query={query!r} expected={expected_suffix} "
                f"got={paths} degraded={result.degraded} "
                f"reason={result.reason}"
            )
    recall = hits / total if total else 0.0
    return recall


def _run_recall(settings: Settings) -> None:
    with session_scope() as session:
        fts = PostgresCodeSearch(session)
        fts_recall = _recall(fts)
        print(f"fts recall@10 = {fts_recall:.3f}")
        search = build_code_search(session, settings=settings)
        print("search backend:", search.backend)
        assert search.backend == "hybrid"
        hybrid_recall = _recall(search)
        print(f"hybrid recall@10 = {hybrid_recall:.3f}")
        ts_count = session.execute(
            text(
                "SELECT count(*) FROM code_chunks "
                "WHERE tenant_id = :tenant AND content_tsv IS NOT NULL"
            ),
            {"tenant": TENANT},
        ).scalar_one()
        assert ts_count > 0
        assert hybrid_recall >= 0.7, f"hybrid recall@10 {hybrid_recall:.3f} < 0.7"
        assert hybrid_recall >= fts_recall, (
            f"hybrid recall {hybrid_recall:.3f} < fts baseline {fts_recall:.3f}"
        )


async def _exercise_tool(settings: Settings, repos: list[CorpusRepo]) -> None:
    code_services = CodeServices(
        settings=settings, session_scope=session_scope
    )
    ctx = ToolContext(
        tenant_id=TENANT,
        registry=SourceRegistry(),
        settings=settings,
        code=code_services,
    )
    registry = ToolRegistry(build_code_tools())
    result = await registry.execute(
        "code_search", {"query": "bank gateway timeout"}, ctx
    )
    print(
        f"code_search: ok={result.ok} degraded={result.degraded} "
        f"evidence={len(result.evidence)} reason={result.reason}"
    )
    assert result.ok and not result.degraded, result.content[:300]
    assert result.evidence, "code_search returned no evidence"
    payment = next(repo for repo in repos if repo.service == "payment-api")
    locator = result.evidence[0].locator
    assert locator.startswith(f"{payment.name}@{payment.commit_sha}"), locator
    assert "<untrusted_code_data>" in result.content


def main() -> None:
    _check_postgres()
    base_settings = get_settings()
    _cleanup_tenant()
    with tempfile.TemporaryDirectory(prefix="logagent-smoke-p3b-") as raw_tmp:
        temp_dir = Path(raw_tmp)
        settings = base_settings.model_copy(
            update={
                "repo_cache_dir": str(temp_dir / "repo_cache"),
                "embedding_provider": "hash",
                "embedding_model": "bge-m3",
                "embedding_dimensions": EMBED_DIM,
                "embedding_batch_size": 16,
                "rerank_base_url": None,
            }
        )
        repos = build_corpus(temp_dir / "repos")
        catalog_root = temp_dir / "catalog"
        _index_corpus(settings, catalog_root, repos)
        _run_recall(settings)
        asyncio.run(_exercise_tool(settings, repos))
    print("P3b smoke OK")


if __name__ == "__main__":
    main()
