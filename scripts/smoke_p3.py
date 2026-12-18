# -*- coding: utf-8 -*-
"""
@File    : scripts/smoke_p3.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : P3a 端到端冒烟：真实 Postgres FTS/生成列、recall@10 基线与 8 个代码工具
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
from logagent.repos.indexer.search import build_code_search  # noqa: E402
from logagent.repos.services import CodeServices  # noqa: E402
from logagent.sources.registry import SourceRegistry  # noqa: E402
from logagent.storage.db import session_scope  # noqa: E402
from logagent.storage.models import (  # noqa: E402
    CodeChunk,
    CodeSymbol,
    Repo,
    RepoCommit,
    Service,
)
from logagent.tools.base import ToolContext, ToolRegistry  # noqa: E402
from logagent.tools.code_tools import build_code_tools  # noqa: E402

TENANT = "smoke-p3"


def _check_postgres() -> None:
    settings = get_settings()
    backend = make_url(settings.database_url).get_backend_name()
    if backend != "postgresql":
        print(
            f"smoke_p3 需要 Docker Postgres，当前 database_url dialect={backend}"
        )
        sys.exit(1)
    try:
        with session_scope() as session:
            column = session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'code_chunks' "
                    "AND column_name = 'content_tsv'"
                )
            ).scalar_one_or_none()
            index_name = session.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE tablename = 'code_chunks' "
                    "AND indexname = 'ix_code_chunks_content_tsv'"
                )
            ).scalar_one_or_none()
    except Exception as exc:
        print(f"无法连接 Postgres 或查询迁移状态: {exc}")
        print("请确认 docker compose up -d 且已运行 uv run alembic upgrade head")
        sys.exit(1)
    if not column or not index_name:
        print("缺少 content_tsv 生成列或 GIN 索引")
        print("请先运行 uv run alembic upgrade head")
        sys.exit(1)


def _cleanup_tenant() -> None:
    with session_scope() as session:
        for model in (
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
                "prod": {
                    "commit": repo.commit_sha[:8],
                    "by": "smoke",
                }
            },
            "owners": (
                ["@payment-team"]
                if repo.service == "payment-api"
                else ["@platform-team"]
            ),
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
            print(
                f"indexed {repo.name}: status={row.status} "
                f"symbols={row.symbol_count} chunks={row.chunk_count}"
            )
            assert row.status == "ready", row.error


def _run_recall() -> float:
    with session_scope() as session:
        search = build_code_search(session)
        print("search backend:", search.backend)
        assert search.backend == "postgres"
        hits = 0
        total = len(CORPUS_QUERIES)
        for query, expected_suffix in CORPUS_QUERIES:
            result = search.search(TENANT, query, limit=10)
            paths = [hit.path for hit in result.hits]
            matched = any(
                path.endswith(expected_suffix) for path in paths
            )
            if matched:
                hits += 1
            else:
                print(
                    f"MISS query={query!r} expected={expected_suffix} "
                    f"got={paths} degraded={result.degraded} "
                    f"reason={result.reason}"
                )
        recall = hits / total if total else 0.0
        print(f"recall@10 = {hits}/{total} = {recall:.3f}")
        ts_count = session.execute(
            text(
                "SELECT count(*) FROM code_chunks "
                "WHERE tenant_id = :tenant AND content_tsv IS NOT NULL"
            ),
            {"tenant": TENANT},
        ).scalar_one()
        print("content_tsv rows:", ts_count)
        assert ts_count > 0
        assert recall >= 0.7, f"recall@10 {recall:.3f} < 0.7"
        return recall


async def _exercise_tools(
    settings: Settings, repos: list[CorpusRepo]
) -> None:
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
    by_service = {repo.service: repo for repo in repos}

    stacktraces: list[tuple[str, str, str]] = [
        (
            "payment-api",
            "java",
            "java.lang.IllegalStateException: coupon expired\n"
            "\tat com.acme.pay.CouponService.apply(CouponService.java:6)\n",
        ),
        (
            "payment-api",
            "python",
            "Traceback (most recent call last):\n"
            '  File "src/main/python/pay/charge.py", line 4, in charge\n'
            '    raise TimeoutError("bank gateway timeout")\n'
            "TimeoutError: bank gateway timeout\n",
        ),
        (
            "order-api",
            "go",
            "panic: runtime error: invalid memory address\n"
            "\n"
            "goroutine 1 [running]:\n"
            "order.Charge(0x0)\n"
            "\t/app/cmd/order/charge.go:7 +0x1d\n",
        ),
        (
            "order-api",
            "node",
            "TypeError: Cannot read properties of undefined "
            "(reading 'amount')\n"
            "    at checkout (web/checkout.ts:8:11)\n",
        ),
    ]
    for service, language, stacktrace in stacktraces:
        result = await registry.execute(
            "resolve_stacktrace",
            {"stacktrace": stacktrace, "service": service},
            ctx,
        )
        print(
            f"resolve_stacktrace[{language}]: ok={result.ok} "
            f"degraded={result.degraded} evidence={len(result.evidence)} "
            f"reason={result.reason}"
        )
        assert result.ok and not result.degraded, (
            f"{language} stacktrace degraded: {result.reason} "
            f"{result.content[:300]}"
        )
        assert result.evidence, f"{language} stacktrace no evidence"
        locator = result.evidence[0].locator
        repo = by_service[service]
        assert "@" in locator and repo.commit_sha[:8] in locator, locator
        assert "<untrusted_code_data>" in result.content

    payment = by_service["payment-api"]
    calls: list[tuple[str, dict[str, Any]]] = [
        ("code_search", {"query": "bank gateway timeout"}),
        (
            "symbol_lookup",
            {
                "fqname": (
                    "src.main.python.pay.charge."
                    "PaymentService.charge"
                ),
                "repo": payment.name,
            },
        ),
        (
            "read_code",
            {
                "repo": payment.name,
                "commit": payment.commit_sha,
                "path": "src/main/python/pay/charge.py",
                "start": 1,
                "end": 20,
            },
        ),
        ("recent_changes", {"repo": payment.name, "since": "7d"}),
        (
            "blame",
            {
                "repo": payment.name,
                "commit": payment.commit_sha,
                "path": "src/main/python/pay/charge.py",
                "start_line": 1,
                "end_line": 10,
            },
        ),
        (
            "owners",
            {
                "repo": payment.name,
                "path": "src/main/python/pay/charge.py",
            },
        ),
        (
            "related_tests",
            {
                "symbol": "PaymentService.charge",
                "repo": payment.name,
            },
        ),
    ]
    for name, arguments in calls:
        result = await registry.execute(name, arguments, ctx)
        print(
            f"{name}: ok={result.ok} degraded={result.degraded} "
            f"evidence={len(result.evidence)} reason={result.reason}"
        )
        assert result.ok, f"{name} failed: {result.content[:300]}"
        assert result.evidence, (
            f"{name} returned no evidence: {result.content[:300]}"
        )


def main() -> None:
    _check_postgres()
    base_settings = get_settings()
    _cleanup_tenant()
    with tempfile.TemporaryDirectory(prefix="logagent-smoke-p3-") as raw_tmp:
        temp_dir = Path(raw_tmp)
        settings = base_settings.model_copy(
            update={"repo_cache_dir": str(temp_dir / "repo_cache")}
        )
        repos = build_corpus(temp_dir / "repos")
        catalog_root = temp_dir / "catalog"
        _index_corpus(settings, catalog_root, repos)
        _run_recall()
        asyncio.run(_exercise_tools(settings, repos))
    print("P3a smoke OK")


if __name__ == "__main__":
    main()
