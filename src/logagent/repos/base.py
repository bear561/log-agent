# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/base.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 仓库连接器契约：异常、路径校验、token 脱敏与 RepoConnector 抽象
"""

from __future__ import annotations

import base64
import urllib.parse
from abc import ABC, abstractmethod
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from logagent.models.code import (
    BlameLine,
    CommitInfo,
    FileDiff,
    FileEntry,
    GrepMatch,
    HostedMeta,
    RepoCapabilities,
    RepoRef,
)


class RepoError(RuntimeError):
    """仓库访问相关错误的基类。"""


class InvalidRepoPath(RepoError):
    """仓库内路径非法（路径穿越、绝对路径等）。"""


class CommitNotFound(RepoError):
    """指定 commit 在仓库中不存在。"""


class FileNotFoundInRepo(RepoError):
    """指定 commit 中不存在该文件。"""


class GitCommandError(RepoError):
    """git 子进程返回非零退出码。"""

    def __init__(self, returncode: int, message: str) -> None:
        self.returncode = returncode
        super().__init__(message)


def scrub_token_variants(token: str) -> list[str]:
    """返回 token 原文、Basic 头中的 base64 形式与 URL 编码形式，用于错误脱敏。"""
    if not token:
        return []
    basic = base64.b64encode(f"oauth2:{token}".encode()).decode()
    variants = [
        token,
        basic,
        urllib.parse.quote(token, safe=""),
        urllib.parse.quote_plus(token),
    ]
    return list(dict.fromkeys(variant for variant in variants if variant))


def scrub_secrets(text: str, secrets: Iterable[str]) -> str:
    """把文本中的敏感值全部替换为 ``***``（长串优先，避免部分替换残留）。"""
    unique = sorted({secret for secret in secrets if secret}, key=len, reverse=True)
    for secret in unique:
        text = text.replace(secret, "***")
    return text


def validate_repo_path(path: str) -> str:
    """校验仓库内相对路径并返回规范化后的 POSIX 形式。"""
    if not path or not isinstance(path, str):
        raise InvalidRepoPath("路径不能为空")
    if "\x00" in path:
        raise InvalidRepoPath("路径不能包含 NUL")
    if "\\" in path:
        raise InvalidRepoPath("路径不能包含反斜杠")
    if ":" in path:
        raise InvalidRepoPath("路径不能包含冒号")
    if path.startswith("/"):
        raise InvalidRepoPath("路径不能是绝对路径")
    if path.endswith("/"):
        raise InvalidRepoPath("路径不能以 / 结尾")

    normalized = path[2:] if path.startswith("./") else path
    if not normalized:
        raise InvalidRepoPath("路径不能为空")
    parts = normalized.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise InvalidRepoPath(f"路径包含非法片段: {part!r}")
        if part.startswith("-"):
            raise InvalidRepoPath("路径片段不能以 - 开头")
    return "/".join(parts)


class RepoConnector(ABC):
    """所有代码托管连接器需实现的只读契约。"""

    provider: str = "generic"

    def capabilities(self) -> RepoCapabilities:
        """声明连接器能力（如是否支持托管平台 PR 元数据）。"""
        return RepoCapabilities()

    @abstractmethod
    def ensure_commit(self, repo: RepoRef, commit: str) -> Path:
        """确保 commit 可访问并返回本地缓存路径。"""
        raise NotImplementedError

    @abstractmethod
    def resolve_commit(self, repo: RepoRef, commit: str) -> str:
        """把短 SHA 或引用解析为完整 commit SHA。"""
        raise NotImplementedError

    @abstractmethod
    def read_file(
        self,
        repo: RepoRef,
        commit: str,
        path: str,
        start: int | None = None,
        end: int | None = None,
    ) -> str:
        """读取 commit 下指定文件（可限定起止行）的文本内容。"""
        raise NotImplementedError

    @abstractmethod
    def list_tree(self, repo: RepoRef, commit: str) -> list[FileEntry]:
        """列出 commit 下的文件树。"""
        raise NotImplementedError

    @abstractmethod
    def log(
        self,
        repo: RepoRef,
        commit: str,
        since: datetime | None = None,
        until: datetime | None = None,
        paths: list[str] | None = None,
    ) -> list[CommitInfo]:
        """查询提交历史，可按时间窗与路径过滤。"""
        raise NotImplementedError

    @abstractmethod
    def diff(self, repo: RepoRef, old: str, new: str) -> list[FileDiff]:
        """比较两个 commit 的变更文件列表。"""
        raise NotImplementedError

    @abstractmethod
    def blame(
        self,
        repo: RepoRef,
        commit: str,
        path: str,
        lines: tuple[int, int] | None = None,
    ) -> list[BlameLine]:
        """按行范围查询文件逐行提交/作者信息。"""
        raise NotImplementedError

    @abstractmethod
    def grep(
        self,
        repo: RepoRef,
        commit: str,
        pattern: str,
        path_prefix: str | None = None,
        limit: int = 50,
    ) -> list[GrepMatch]:
        """在 commit 内容中按模式检索匹配行。"""
        raise NotImplementedError

    def hosted_meta(self, repo: RepoRef, commit: str) -> HostedMeta | None:
        """查询 commit 关联的 PR/MR 等托管平台元数据；不支持时返回 None。"""
        return None


__all__ = [
    "CommitNotFound",
    "FileNotFoundInRepo",
    "GitCommandError",
    "InvalidRepoPath",
    "RepoConnector",
    "RepoError",
    "scrub_secrets",
    "scrub_token_variants",
    "validate_repo_path",
]
