# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/generic_git.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 通用 Git 连接器：subprocess 调 git CLI、bare 缓存、只读查询与 token 脱敏
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from logagent.config import Settings
from logagent.models.code import (
    BlameLine,
    CommitInfo,
    FileDiff,
    FileEntry,
    GrepMatch,
    RepoCapabilities,
    RepoRef,
)
from logagent.repos.base import (
    CommitNotFound,
    FileNotFoundInRepo,
    GitCommandError,
    RepoConnector,
    RepoError,
    scrub_secrets,
    scrub_token_variants,
    validate_repo_path,
)
from logagent.utils.time import ensure_utc

_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_MAX_TREE_ENTRIES = 50_000
_MAX_LOG_ENTRIES = 100
_MAX_DIFF_ENTRIES = 200
_GREP_LIMIT_MAX = 200

_cache_locks: dict[str, threading.Lock] = {}
_cache_locks_guard = threading.Lock()


class GenericGitConnector(RepoConnector):
    """基于本机 git CLI 的只读连接器；bare 缓存按租户/仓库隔离。"""

    provider = "generic"

    def __init__(
        self,
        settings: Settings,
        *,
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        self._settings = settings
        self._runner: Callable[..., subprocess.CompletedProcess[str]] = (
            runner or subprocess.run
        )

    def capabilities(self) -> RepoCapabilities:
        """通用 git 连接器不提供托管平台 PR/项目元数据。"""
        return RepoCapabilities(hosted_meta=False)

    # ---- 路径、锁与进程执行 ----

    def _cache_path(self, repo: RepoRef) -> Path:
        """计算 bare 缓存路径，并校验租户/仓库 ID 防止路径穿越。"""
        base = Path(self._settings.repo_cache_dir).resolve()
        for value, label in ((repo.tenant_id, "tenant_id"), (repo.id, "repo id")):
            if not value or "/" in value or "\\" in value or ".." in value:
                raise RepoError(f"非法 {label}: {value!r}")
        cache = (base / repo.tenant_id / f"{repo.id}.git").resolve()
        if not cache.is_relative_to(base):
            raise RepoError("仓库缓存路径越界")
        return cache

    def _lock_for(self, cache: Path) -> threading.Lock:
        """为每个 bare 缓存路径懒创建进程内互斥锁，串行化 clone/fetch。"""
        key = str(cache)
        with _cache_locks_guard:
            lock = _cache_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                _cache_locks[key] = lock
            return lock

    def _resolve_token(self, repo: RepoRef | None) -> str | None:
        """从环境变量读取仓库访问 token；声明了凭据变量但缺失时抛错。"""
        if repo is None or not repo.credential_env:
            return None
        token = os.environ.get(repo.credential_env)
        if not token:
            raise RepoError(
                f"credential env {repo.credential_env} is not set"
            )
        return token

    def _env_for(self, token: str | None) -> dict[str, str]:
        """构造 git 子进程环境：禁用交互提示并通过配置头注入 Bearer/Basic 凭据。"""
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["LC_ALL"] = "C"
        if token:
            basic = base64.b64encode(f"oauth2:{token}".encode()).decode()
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
            env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {basic}"
        return env

    def _git(
        self,
        args: list[str],
        *,
        repo: RepoRef | None = None,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """执行 git 命令；非零退出抛 GitCommandError，错误信息会先脱敏 token。"""
        token = self._resolve_token(repo)
        secrets = scrub_token_variants(token) if token else []
        cmd = ["git", "--no-optional-locks", *args]
        try:
            proc = self._runner(
                cmd,
                cwd=str(cwd) if cwd is not None else None,
                env=self._env_for(token),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._settings.git_timeout_seconds,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitCommandError(-1, "git command timed out") from exc
        except OSError as exc:
            message = scrub_secrets(f"git 执行失败: {exc}", secrets)
            raise RepoError(message) from exc
        if proc.returncode != 0:
            stderr = scrub_secrets((proc.stderr or "").strip(), secrets)
            message = f"git {args[0]} failed ({proc.returncode}): {stderr[:500]}"
            raise GitCommandError(proc.returncode, message)
        return proc

    @staticmethod
    def _validate_commit(commit: str) -> str:
        """校验 commit 引用格式（4~40 位十六进制）并转小写。"""
        if not _COMMIT_RE.match(commit):
            raise ValueError(f"非法 commit 引用: {commit!r}")
        return commit.lower()

    def _ensure_from_cache(
        self, cache: Path, repo: RepoRef, commit: str
    ) -> None:
        """确保本地 bare 缓存包含目标 commit；缺失时按需 clone、fetch 指定 SHA 或全部 refs。"""
        if not cache.exists():
            cache.parent.mkdir(parents=True, exist_ok=True)
            self._git(
                ["clone", "--bare", "--quiet", repo.url, str(cache)], repo=repo
            )
        if self._cat_file_exists(cache, repo, commit):
            return
        try:
            self._git(
                [
                    "--git-dir",
                    str(cache),
                    "fetch",
                    "--quiet",
                    "--no-tags",
                    "origin",
                    commit,
                ],
                repo=repo,
            )
        except GitCommandError:
            pass
        if self._cat_file_exists(cache, repo, commit):
            return
        try:
            self._git(
                [
                    "--git-dir",
                    str(cache),
                    "fetch",
                    "--quiet",
                    "origin",
                    "+refs/heads/*:refs/remotes/origin/*",
                    "+refs/tags/*:refs/tags/*",
                ],
                repo=repo,
            )
        except GitCommandError:
            pass
        if not self._cat_file_exists(cache, repo, commit):
            raise CommitNotFound(commit)

    def _cat_file_exists(self, cache: Path, repo: RepoRef, commit: str) -> bool:
        """用 git cat-file -e 判断 commit 对象是否已存在于缓存。"""
        try:
            self._git(
                [
                    "--git-dir",
                    str(cache),
                    "cat-file",
                    "-e",
                    f"{commit}^{{commit}}",
                ],
                repo=repo,
            )
            return True
        except GitCommandError:
            return False

    def ensure_commit(self, repo: RepoRef, commit: str) -> Path:
        """保证目标 commit 已在本地缓存中，并返回缓存目录路径。"""
        normalized = self._validate_commit(commit)
        cache = self._cache_path(repo)
        lock = self._lock_for(cache)
        with lock:
            self._ensure_from_cache(cache, repo, normalized)
        return cache

    def _resolved(self, repo: RepoRef, commit: str) -> tuple[Path, str]:
        """解析 commit 为完整 40 位 SHA，返回 (缓存路径, 完整 SHA)。"""
        normalized = self._validate_commit(commit)
        cache = self.ensure_commit(repo, normalized)
        proc = self._git(
            [
                "--git-dir",
                str(cache),
                "rev-parse",
                "--verify",
                f"{normalized}^{{commit}}",
            ],
            repo=repo,
        )
        sha = proc.stdout.strip().lower()
        if not _SHA_RE.match(sha):
            raise CommitNotFound(commit)
        return cache, sha

    def resolve_commit(self, repo: RepoRef, commit: str) -> str:
        """把短 SHA/引用解析为完整 40 位 commit SHA。"""
        return self._resolved(repo, commit)[1]

    # ---- 读取操作 ----

    def read_file(
        self,
        repo: RepoRef,
        commit: str,
        path: str,
        start: int | None = None,
        end: int | None = None,
    ) -> str:
        """读取指定 commit 下文件内容（可限定行范围），拒绝二进制文件。"""
        safe_path = validate_repo_path(path)
        start_line = 1 if start is None else start
        if start_line < 1:
            raise ValueError("start 必须 >= 1")
        if end is not None and end < start_line:
            raise ValueError("end 必须 >= start")
        cache, full_sha = self._resolved(repo, commit)
        try:
            proc = self._git(
                [
                    "--git-dir",
                    str(cache),
                    "show",
                    f"{full_sha}:{safe_path}",
                ],
                repo=repo,
            )
        except GitCommandError as exc:
            text = str(exc).lower()
            if (
                "does not exist" in text
                or "exists on disk" in text
                or "not in" in text
                or "unknown revision" in text
            ):
                raise FileNotFoundInRepo(safe_path) from exc
            raise
        content = proc.stdout
        if "\x00" in content:
            raise RepoError("binary file")
        lines = content.splitlines()
        end_line = len(lines) if end is None else end
        if end_line < start_line:
            raise ValueError("end 必须 >= start")
        return "\n".join(lines[start_line - 1 : end_line])

    def list_tree(self, repo: RepoRef, commit: str) -> list[FileEntry]:
        """列出 commit 下所有 blob 文件路径与大小（上限 5 万条，按路径排序）。"""
        cache, full_sha = self._resolved(repo, commit)
        proc = self._git(
            [
                "--git-dir",
                str(cache),
                "ls-tree",
                "-r",
                "-l",
                "-z",
                full_sha,
            ],
            repo=repo,
        )
        entries: list[FileEntry] = []
        for record in proc.stdout.split("\x00"):
            if not record:
                continue
            meta, separator, path = record.partition("\t")
            if not separator:
                continue
            parts = meta.split()
            if len(parts) < 4 or parts[1] != "blob":
                continue
            size_text = parts[3]
            size = None if size_text == "-" else int(size_text)
            entries.append(FileEntry(path=path, size=size))
            if len(entries) >= _MAX_TREE_ENTRIES:
                break
        entries.sort(key=lambda entry: entry.path)
        return entries

    def log(
        self,
        repo: RepoRef,
        commit: str,
        since: datetime | None = None,
        until: datetime | None = None,
        paths: list[str] | None = None,
    ) -> list[CommitInfo]:
        """查询 commit 时间窗/路径范围内的提交记录（最多 100 条）。"""
        cache, full_sha = self._resolved(repo, commit)
        args = [
            "--git-dir",
            str(cache),
            "log",
            full_sha,
            "-n",
            str(_MAX_LOG_ENTRIES),
            "--format=%H%x1f%an%x1f%aI%x1f%s%x1f%P%x1e",
        ]
        if since is not None:
            args.append(f"--since={ensure_utc(since).isoformat()}")
        if until is not None:
            args.append(f"--until={ensure_utc(until).isoformat()}")
        if paths:
            safe_paths = [validate_repo_path(path) for path in paths]
            args.append("--")
            args.extend(safe_paths)
        proc = self._git(args, repo=repo)
        commits: list[CommitInfo] = []
        for record in proc.stdout.split("\x1e"):
            record = record.strip("\r\n")
            if not record:
                continue
            parts = record.split("\x1f")
            if len(parts) != 5:
                continue
            sha, author, authored, subject, parents_text = parts
            try:
                authored_at = ensure_utc(datetime.fromisoformat(authored))
            except ValueError:
                continue
            commits.append(
                CommitInfo(
                    sha=sha,
                    author=author,
                    authored_at=authored_at,
                    message=subject,
                    parents=parents_text.split(),
                )
            )
        return commits

    def diff(self, repo: RepoRef, old: str, new: str) -> list[FileDiff]:
        """对比两个 commit 的文件变更类型与增删行数（不返回 patch，最多 200 条）。"""
        cache, old_sha = self._resolved(repo, old)
        _, new_sha = self._resolved(repo, new)
        name_proc = self._git(
            [
                "--git-dir",
                str(cache),
                "diff",
                "--name-status",
                "-z",
                "--find-renames",
                old_sha,
                new_sha,
            ],
            repo=repo,
        )
        tokens = name_proc.stdout.split("\x00")
        ChangeType = Literal["added", "modified", "deleted", "renamed"]
        status_entries: dict[str, tuple[ChangeType, str | None]] = {}
        index = 0
        while index < len(tokens):
            status = tokens[index]
            index += 1
            if not status:
                continue
            code = status[0].upper()
            if code in ("R", "C"):
                if index + 1 >= len(tokens):
                    break
                renamed_from, new_path = tokens[index], tokens[index + 1]
                index += 2
                if code == "R":
                    status_entries[new_path] = ("renamed", renamed_from)
                else:
                    status_entries[new_path] = ("added", None)
            else:
                if index >= len(tokens):
                    break
                path = tokens[index]
                index += 1
                change: ChangeType
                if code == "A":
                    change = "added"
                elif code == "D":
                    change = "deleted"
                else:
                    change = "modified"
                status_entries[path] = (change, None)

        num_proc = self._git(
            [
                "--git-dir",
                str(cache),
                "diff",
                "--numstat",
                "-z",
                "--find-renames",
                old_sha,
                new_sha,
            ],
            repo=repo,
        )
        stats: dict[str, tuple[int, int]] = {}
        tokens = num_proc.stdout.split("\x00")
        index = 0
        while index < len(tokens):
            token = tokens[index]
            index += 1
            if not token:
                continue
            parts = token.split("\t")
            if len(parts) != 3:
                continue
            added_text, deleted_text, path = parts
            if path == "":
                if index + 1 >= len(tokens):
                    break
                index += 1  # old path
                path = tokens[index]
                index += 1
            additions = int(added_text) if added_text.isdigit() else 0
            deletions = int(deleted_text) if deleted_text.isdigit() else 0
            stats[path] = (additions, deletions)

        diffs: list[FileDiff] = []
        all_paths = sorted(set(status_entries) | set(stats))
        for path in all_paths:
            change_type, old_path = status_entries.get(path, ("modified", None))
            additions, deletions = stats.get(path, (0, 0))
            diffs.append(
                FileDiff(
                    path=path,
                    old_path=old_path,
                    change_type=change_type,
                    additions=additions,
                    deletions=deletions,
                    patch=None,
                )
            )
        return diffs[:_MAX_DIFF_ENTRIES]

    def blame(
        self,
        repo: RepoRef,
        commit: str,
        path: str,
        lines: tuple[int, int] | None = None,
    ) -> list[BlameLine]:
        """按行范围解析 git blame --line-porcelain 输出为结构化 blame 行。"""
        safe_path = validate_repo_path(path)
        if lines is not None:
            start, end = lines
            if start < 1 or end < start:
                raise ValueError("非法行范围")
        cache, full_sha = self._resolved(repo, commit)
        args = [
            "--git-dir",
            str(cache),
            "blame",
            "--line-porcelain",
        ]
        if lines is not None:
            args.extend(["-L", f"{lines[0]},{lines[1]}"])
        args.extend([full_sha, "--", safe_path])
        proc = self._git(args, repo=repo)

        results: list[BlameLine] = []
        current_sha: str | None = None
        current_line = 0
        current_author = ""
        current_epoch = 0
        current_summary = ""
        for raw_line in proc.stdout.splitlines():
            if raw_line.startswith("\t"):
                if current_sha is not None:
                    results.append(
                        BlameLine(
                            line=current_line,
                            sha=current_sha,
                            author=current_author,
                            authored_at=datetime.fromtimestamp(
                                current_epoch, UTC
                            ),
                            summary=current_summary,
                            content=raw_line[1:],
                        )
                    )
                continue
            parts = raw_line.split()
            if (
                len(parts) in (3, 4)
                and _SHA_RE.match(parts[0])
                and parts[1].isdigit()
                and parts[2].isdigit()
            ):
                current_sha = parts[0]
                current_line = int(parts[2])
                current_author = ""
                current_epoch = 0
                current_summary = ""
                continue
            if raw_line.startswith("author "):
                current_author = raw_line[len("author ") :]
            elif raw_line.startswith("author-time "):
                try:
                    current_epoch = int(raw_line[len("author-time ") :].strip())
                except ValueError:
                    current_epoch = 0
            elif raw_line.startswith("summary "):
                current_summary = raw_line[len("summary ") :]
        results.sort(key=lambda item: item.line)
        return results

    def grep(
        self,
        repo: RepoRef,
        commit: str,
        pattern: str,
        path_prefix: str | None = None,
        limit: int = 50,
    ) -> list[GrepMatch]:
        """在指定 commit 中用固定字符串全词检索，返回排序截断后的匹配行。"""
        if not pattern or "\x00" in pattern:
            raise ValueError("非法检索模式")
        cache, full_sha = self._resolved(repo, commit)
        args = [
            "--git-dir",
            str(cache),
            "grep",
            "-n",
            "-I",
            "-F",
            "-w",
            "-m",
            "5",
            "-e",
            pattern,
            full_sha,
        ]
        if path_prefix:
            safe_prefix = validate_repo_path(path_prefix)
            args.extend(["--", safe_prefix])
        try:
            proc = self._git(args, repo=repo)
        except GitCommandError as exc:
            if exc.returncode == 1:
                return []
            raise

        clamped = max(1, min(int(limit), _GREP_LIMIT_MAX))
        matches: list[GrepMatch] = []
        for line in proc.stdout.splitlines():
            parts = line.split(":", 3)
            if len(parts) != 4:
                continue
            _, path, line_text, text = parts
            if not line_text.isdigit():
                continue
            matches.append(
                GrepMatch(path=path, line=int(line_text), text=text)
            )
        matches.sort(key=lambda match: (match.path, match.line))
        return matches[:clamped]


__all__ = ["GenericGitConnector"]
