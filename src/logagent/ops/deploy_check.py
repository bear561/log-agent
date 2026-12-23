# -*- coding: utf-8 -*-
"""
@File    : src/logagent/ops/deploy_check.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : 发布后校验：检查 healthz/readyz/metrics 与可选版本一致性
"""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import BaseModel, Field


class CheckItem(BaseModel):
    name: str
    ok: bool
    detail: str = ""


class DeployCheckReport(BaseModel):
    base_url: str
    passed: bool = False
    checks: list[CheckItem] = Field(default_factory=list)

    @property
    def failed(self) -> list[str]:
        return [item.name for item in self.checks if not item.ok]


def _json_body(response: httpx.Response) -> dict[str, Any]:
    """尝试解析响应 JSON，失败或非对象时返回空字典。"""
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _get(
    client: httpx.Client, url: str
) -> tuple[httpx.Response | None, str | None]:
    """执行 GET；网络/URL 异常时返回 (None, 异常类型名)。"""
    try:
        return client.get(url), None
    except (httpx.HTTPError, ValueError) as exc:
        return None, type(exc).__name__


def run_deploy_check(
    base_url: str,
    *,
    expect_version: str | None = None,
    timeout: float = 5.0,
    client: httpx.Client | None = None,
) -> DeployCheckReport:
    """依次检查 /healthz、/readyz、/metrics 与可选版本接口，汇总是否全部通过。"""
    base = base_url.rstrip("/")
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout)
    checks: list[CheckItem] = []
    try:
        for path, key, expected in (
            ("/healthz", "status", "ok"),
            ("/readyz", "status", "ready"),
        ):
            response, error = _get(http, f"{base}{path}")
            if response is None:
                checks.append(
                    CheckItem(name=path, ok=False, detail=error or "request failed")
                )
                continue
            body = _json_body(response)
            ok = response.status_code == 200 and body.get(key) == expected
            checks.append(
                CheckItem(
                    name=path,
                    ok=ok,
                    detail=f"status={response.status_code} body={body}",
                )
            )

        response, error = _get(http, f"{base}/metrics")
        if response is None:
            checks.append(
                CheckItem(name="/metrics", ok=False, detail=error or "request failed")
            )
        else:
            ok = (
                response.status_code == 200
                and "logagent_http_requests_total" in response.text
            )
            checks.append(
                CheckItem(
                    name="/metrics",
                    ok=ok,
                    detail=f"status={response.status_code}",
                )
            )

        if expect_version is not None:
            response, error = _get(http, f"{base}/")
            if response is None:
                checks.append(
                    CheckItem(
                        name="version", ok=False, detail=error or "request failed"
                    )
                )
            else:
                body = _json_body(response)
                actual = body.get("version")
                ok = response.status_code == 200 and actual == expect_version
                checks.append(
                    CheckItem(
                        name="version",
                        ok=ok,
                        detail=f"expected={expect_version} actual={actual}",
                    )
                )
    finally:
        if owns_client:
            http.close()
    return DeployCheckReport(
        base_url=base,
        passed=all(item.ok for item in checks),
        checks=checks,
    )


__all__ = ["CheckItem", "DeployCheckReport", "run_deploy_check"]
