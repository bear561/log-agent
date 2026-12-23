# -*- coding: utf-8 -*-
"""
@File    : src/logagent/eval/corpus.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 评测专用合成语料：3 个本地 git 仓库覆盖 Java/Python/Go/Node 与 24 条检索查询
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path


@dataclass
class CorpusRepo:
    name: str
    provider: str
    project: str
    language: str | None
    path_prefix: str
    repo_dir: Path
    commit_sha: str
    service: str = ""

    @property
    def url(self) -> str:
        """本地仓库的 file:// URL，供目录同步与连接器使用。"""
        return self.repo_dir.as_uri()


CORPUS_QUERIES: list[tuple[str, str]] = [
    ("IllegalStateException coupon expired", "CouponService.java"),
    ("coupon expired", "CouponService.java"),
    ("CouponService apply", "CouponService.java"),
    ("settlement overflow", "SettlementService.java"),
    ("SettlementService", "SettlementService.java"),
    ("bank gateway timeout", "charge.py"),
    ("TimeoutError charge", "charge.py"),
    ("refund window closed", "refund.py"),
    ("ValueError refund", "refund.py"),
    ("context deadline exceeded", "charge.go"),
    ("deadline exceeded Charge", "charge.go"),
    ("carrier rejected shipment", "ship.go"),
    (
        "Cannot read properties of undefined amount",
        "checkout.ts",
    ),
    ("checkout amount undefined", "checkout.ts"),
    ("cart item missing price", "cart.ts"),
    ("missing price", "cart.ts"),
    ("retry budget exhausted", "RetryPolicy.java"),
    ("RetryPolicy", "RetryPolicy.java"),
    ("rate limiter queue saturated", "retry.py"),
    ("saturated queue", "retry.py"),
    ("circuit breaker open", "circuit.go"),
    ("breaker open circuit", "circuit.go"),
    ("cannot schedule backoff timer", "backoff.ts"),
    ("backoff timer", "backoff.ts"),
]

_PAYMENT_API_FILES: dict[str, str] = {
    "src/main/java/com/acme/pay/CouponService.java": (
        "package com.acme.pay;\n"
        "\n"
        "public class CouponService {\n"
        "    public void apply(String coupon) {\n"
        "        if (\"EXPIRED\".equals(coupon)) {\n"
        "            throw new IllegalStateException(\"coupon expired\");\n"
        "        }\n"
        "    }\n"
        "}\n"
    ),
    "src/main/java/com/acme/pay/SettlementService.java": (
        "package com.acme.pay;\n"
        "\n"
        "public class SettlementService {\n"
        "    public long settle(long amount) {\n"
        "        if (amount < 0) {\n"
        "            throw new ArithmeticException(\"settlement overflow\");\n"
        "        }\n"
        "        return amount;\n"
        "    }\n"
        "}\n"
    ),
    "src/main/python/pay/charge.py": (
        "class PaymentService:\n"
        "    def charge(self, card):\n"
        "        if card is None:\n"
        "            raise TimeoutError(\"bank gateway timeout\")\n"
        "        return True\n"
    ),
    "src/main/python/pay/refund.py": (
        "class PaymentService:\n"
        "    def refund(self, amount):\n"
        "        if amount <= 0:\n"
        "            raise ValueError(\"refund window closed\")\n"
        "        return amount\n"
    ),
    "src/test/python/test_charge.py": (
        "from pay.charge import PaymentService\n"
        "\n"
        "def test_charge_timeout():\n"
        "    service = PaymentService()\n"
        "    assert service.charge(\"card\") is True\n"
    ),
    "CODEOWNERS": "src/main/python/* @payment-platform\n",
    "README.md": "payment services corpus\n",
}

_ORDER_API_FILES: dict[str, str] = {
    "cmd/order/charge.go": (
        "package order\n"
        "\n"
        "import \"errors\"\n"
        "\n"
        "func Charge(amount int) error {\n"
        "\tif amount <= 0 {\n"
        "\t\treturn errors.New(\"context deadline exceeded\")\n"
        "\t}\n"
        "\treturn nil\n"
        "}\n"
    ),
    "cmd/order/ship.go": (
        "package order\n"
        "\n"
        "import \"errors\"\n"
        "\n"
        "func Ship(id string) error {\n"
        "\tif id == \"\" {\n"
        "\t\treturn errors.New(\"carrier rejected shipment\")\n"
        "\t}\n"
        "\treturn nil\n"
        "}\n"
    ),
    "web/checkout.ts": (
        "export interface Cart {\n"
        "  items: Array<{ amount?: number }>;\n"
        "}\n"
        "\n"
        "export function checkout(cart: Cart): number {\n"
        "  const amount = cart.items[0].amount;\n"
        "  if (amount === undefined) {\n"
        "    throw new Error(\"Cannot read properties of undefined "
        "(reading 'amount')\");\n"
        "  }\n"
        "  return amount;\n"
        "}\n"
    ),
    "web/cart.ts": (
        "export interface Cart {\n"
        "  price?: number;\n"
        "}\n"
        "\n"
        "export function cartTotal(cart: Cart): number {\n"
        "  if (!cart.price) {\n"
        "    throw new Error(\"cart item missing price\");\n"
        "  }\n"
        "  return cart.price;\n"
        "}\n"
    ),
    "README.md": "order services corpus\n",
}

_SHARED_LIB_FILES: dict[str, str] = {
    "java/com/acme/common/RetryPolicy.java": (
        "package com.acme.common;\n"
        "\n"
        "public class RetryPolicy {\n"
        "    public void check(int budget) {\n"
        "        if (budget <= 0) {\n"
        "            throw new IllegalStateException(\"retry budget exhausted\");\n"
        "        }\n"
        "    }\n"
        "}\n"
    ),
    "lib/retry.py": (
        "def consume(queue, limiter):\n"
        "    if queue > limiter:\n"
        "        raise RuntimeError(\"rate limiter queue saturated\")\n"
        "    return True\n"
    ),
    "go/circuit.go": (
        "package circuit\n"
        "\n"
        "import \"errors\"\n"
        "\n"
        "func Open(state string) error {\n"
        "\tif state == \"broken\" {\n"
        "\t\treturn errors.New(\"circuit breaker open\")\n"
        "\t}\n"
        "\treturn nil\n"
        "}\n"
    ),
    "js/backoff.ts": (
        "export function nextDelay(attempt: number): number {\n"
        "  if (attempt < 0) {\n"
        "    throw new Error(\"cannot schedule backoff timer\");\n"
        "  }\n"
        "  return attempt * 100;\n"
        "}\n"
    ),
    "README.md": "shared library corpus\n",
}

_REPO_SPECS: list[dict[str, object]] = [
    {
        "name": "acme/payment-api",
        "project": "acme/payment-api",
        "service": "payment-api",
        "language": "java",
        "files": _PAYMENT_API_FILES,
    },
    {
        "name": "acme/order-api",
        "project": "acme/order-api",
        "service": "order-api",
        "language": "go",
        "files": _ORDER_API_FILES,
    },
    {
        "name": "acme/shared-lib",
        "project": "acme/shared-lib",
        "service": "shared-lib",
        "language": "python",
        "files": _SHARED_LIB_FILES,
    },
]


def _git_env() -> dict[str, str]:
    """返回禁用 git 交互提示的子进程环境。"""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def _git(
    repo_dir: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """在指定目录执行 git 命令，失败时抛出带 stderr 摘要的 RuntimeError。"""
    result = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        env=env or _git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed: {result.stderr.strip()[:300]}"
        )
    return result


def _build_repo(repo_dir: Path, files: dict[str, str]) -> str:
    """初始化本地 git 仓库，写入语料文件并提交两次固定时间戳的 commit。"""
    repo_dir.mkdir(parents=True)
    _git(repo_dir, "init", "-q", "-b", "main")
    _git(repo_dir, "config", "user.email", "smoke@example.com")
    _git(repo_dir, "config", "user.name", "Smoke")
    _git(repo_dir, "config", "commit.gpgsign", "false")
    now = datetime.now(UTC)
    for path, content in files.items():
        target = repo_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(repo_dir, "add", "-A")
    stamp0 = (now - timedelta(hours=3)).isoformat()
    _git(
        repo_dir,
        "commit",
        "-q",
        "-m",
        "corpus first commit",
        env={
            **_git_env(),
            "GIT_AUTHOR_DATE": stamp0,
            "GIT_COMMITTER_DATE": stamp0,
        },
    )
    readme = repo_dir / "README.md"
    readme.write_text(
        readme.read_text(encoding="utf-8") + "second commit\n",
        encoding="utf-8",
    )
    _git(repo_dir, "add", "-A")
    stamp1 = (now - timedelta(hours=1)).isoformat()
    _git(
        repo_dir,
        "commit",
        "-q",
        "-m",
        "corpus second commit",
        env={
            **_git_env(),
            "GIT_AUTHOR_DATE": stamp1,
            "GIT_COMMITTER_DATE": stamp1,
        },
    )
    return _git(repo_dir, "rev-parse", "HEAD").stdout.strip()


def build_corpus(base_dir: Path) -> list[CorpusRepo]:
    """在临时目录生成全部评测仓库并返回对应元信息列表。"""
    base_dir.mkdir(parents=True, exist_ok=True)
    repos: list[CorpusRepo] = []
    for index, spec in enumerate(_REPO_SPECS):
        repo_dir = base_dir / f"repo-{index}"
        files = spec["files"]
        assert isinstance(files, dict)
        commit_sha = _build_repo(repo_dir, files)
        repos.append(
            CorpusRepo(
                name=str(spec["name"]),
                provider="generic",
                project=str(spec["project"]),
                language=(
                    str(spec["language"])
                    if spec["language"] is not None
                    else None
                ),
                path_prefix="",
                repo_dir=repo_dir,
                commit_sha=commit_sha,
                service=str(spec["service"]),
            )
        )
    return repos


__all__ = ["CORPUS_QUERIES", "CorpusRepo", "build_corpus"]
