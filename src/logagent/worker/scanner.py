# -*- coding: utf-8 -*-
"""
@File    : src/logagent/worker/scanner.py
@Time    : 2026-12-24
@Author  : Xiong Jie
@Desc    : Worker 定时日志异常扫描任务：Redis 间隔锁 + 规则扫描 + 任务入队
"""

from __future__ import annotations

from typing import Any

import structlog

from logagent.config import get_settings
from logagent.scanners import ScanRuleError, load_scan_rules, scan_anomalies

logger = structlog.get_logger(__name__)

_SCAN_LOCK_KEY = "logagent:log_scan:lock"


async def _enqueue_from_ctx(
    ctx: dict[str, Any],
    function: str,
    args: tuple[Any, ...],
    job_id: str | None,
) -> None:
    """通过 Worker 持有的 Redis 连接池投递 Arq 任务。"""
    pool = ctx.get("redis")
    if pool is None:
        raise RuntimeError("worker redis pool unavailable")
    if job_id:
        await pool.enqueue_job(function, *args, _job_id=job_id)
    else:
        await pool.enqueue_job(function, *args)


async def scan_anomaly_logs(ctx: dict[str, Any]) -> None:
    """Cron：定时扫描异常日志并触发告警事故、通知与分析报告。"""
    settings = get_settings()
    if not settings.scan_enabled:
        return
    redis = ctx.get("redis")
    if redis is not None:
        acquired = await redis.set(
            _SCAN_LOCK_KEY,
            "1",
            ex=max(1, int(settings.scan_interval_seconds)),
            nx=True,
        )
        if not acquired:
            return
    try:
        rules = load_scan_rules(settings.scan_rules_path)
        report = await scan_anomalies(
            settings,
            rules=rules,
            enqueue=lambda function, args, job_id: _enqueue_from_ctx(
                ctx, function, args, job_id
            ),
        )
    except ScanRuleError as exc:
        logger.warning("scan.rules_invalid", error=str(exc)[:200])
        return
    except Exception as exc:
        logger.warning("scan.failed", error_type=type(exc).__name__)
        return
    logger.info(
        "scan.completed",
        tenants=report.scanned_tenants,
        services=report.scanned_services,
        findings=len(report.findings),
        skipped_active=report.skipped_active,
        errors=len(report.errors),
    )


__all__ = ["scan_anomaly_logs"]
