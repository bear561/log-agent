# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_generic_git.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 通用 Git 连接器测试：bare 缓存、读取/日志/差异/blame/grep 与 token 脱敏
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from logagent.config import Settings
from logagent.models.code import RepoRef
from logagent.repos.base import (
    CommitNotFound,
    GitCommandError,
    InvalidRepoPath,
    RepoError,
    scrub_secrets,
    validate_repo_path,
)
from logagent.repos.generic_git import GenericGitConnector


def _settings(tmp_path: Path, **over) -> Settings:
    settings = Settings(
        _env_file=None,
        repo_cache_dir=str(tmp_path / "cache"),
        git_timeout_seconds=20,
    )
    return settings.model_copy(update=over)


def _ref(
    repo_dir: Path,
    tmp_path: Path,
    name: str = "acme/demo",
    provider: str = "generic",
    cred: str | None = None,
) -> RepoRef:
    return RepoRef(
        id="repo-1",
        tenant_id="t1",
        name=name,
        provider=provider,  # type: ignore[arg-type]
        url=repo_dir.as_uri(),
        credential_env=cred,
    )


@pytest.mark.parametrize(
    "bad",
    [
        "../etc/passwd",
        "/etc/passwd",
        "a\\b",
        "a\x00b",
        "C:/x.py",
        "--upload-pack=x",
        "",
        "src//app.py",
        "src/./app.py",
        "src/app.py/",
        "src/",
    ],
)
def test_validate_repo_path_rejects(bad):
    with pytest.raises(InvalidRepoPath):
        validate_repo_path(bad)


def test_validate_repo_path_accepts_and_normalizes():
    assert validate_repo_path("src/app.py") == "src/app.py"
    assert validate_repo_path("./src/app.py") == "src/app.py"


def test_scrub_secrets_replaces_all_variants():
    text = scrub_secrets(
        "a secret-token b c2VjcmV0LXRva2Vu c", ["secret-token", "c2VjcmV0LXRva2Vu"]
    )
    assert "secret-token" not in text and "c2VjcmV0LXRva2Vu" not in text


def test_core_read_operations(tmp_path, git_repo_factory):
    repo_dir, shas = git_repo_factory(
        [
            {
                "src/app.py": "def alpha():\n    return 1\n\ndef beta():\n    return 2\n",
                "README.md": "hello\nalpha\n",
            },
            {
                "src/app.py": "def alpha():\n    return 10\n\ndef beta():\n    return 2\n",
                "src/new.py": "def gamma():\n    return alpha()\n",
            },
        ]
    )
    ref = _ref(repo_dir, tmp_path)
    connector = GenericGitConnector(_settings(tmp_path))
    assert connector.capabilities().hosted_meta is False
    assert connector.capabilities().grep is True

    cache = connector.ensure_commit(ref, shas[1])
    assert cache.exists() and cache.is_dir()
    assert connector.resolve_commit(ref, shas[1][:8]) == shas[1]

    tree = connector.list_tree(ref, shas[1])
    assert [e.path for e in tree] == ["README.md", "src/app.py", "src/new.py"]
    assert next(e for e in tree if e.path == "src/app.py").size > 0

    full = connector.read_file(ref, shas[1], "src/app.py")
    assert "return 10" in full and "return 1\n" not in full
    assert connector.read_file(ref, shas[1], "src/app.py", start=1, end=2) == (
        "def alpha():\n    return 10"
    )
    with pytest.raises(InvalidRepoPath):
        connector.read_file(ref, shas[1], "../secret")
    with pytest.raises(RepoError):
        connector.read_file(ref, shas[1], "missing.py")

    history = connector.log(ref, shas[1])
    assert [c.sha for c in history] == [shas[1], shas[0]]
    assert history[0].parents == [shas[0]] and history[1].parents == []

    diffs = {d.path: d for d in connector.diff(ref, shas[0], shas[1])}
    assert diffs["src/new.py"].change_type == "added"
    assert diffs["src/new.py"].additions >= 1
    assert diffs["src/app.py"].change_type == "modified"
    assert diffs["src/app.py"].additions >= 1
    assert diffs["src/app.py"].deletions >= 1

    blame = connector.blame(ref, shas[1], "src/app.py", lines=(1, 2))
    assert [b.line for b in blame] == [1, 2]
    assert all(b.author == "Dev" for b in blame)
    assert blame[0].sha == shas[0] and blame[1].sha == shas[1]
    assert "return 10" in blame[1].content

    matches = connector.grep(ref, shas[1], "alpha")
    assert {m.path for m in matches} == {"README.md", "src/app.py", "src/new.py"}
    limited = connector.grep(ref, shas[1], "alpha", limit=1)
    assert len(limited) == 1


def test_diff_detects_rename_and_delete(tmp_path, git_repo_factory):
    repo_dir, shas = git_repo_factory(
        [
            {"a.txt": "line1\nline2\nline3\n", "gone.txt": "bye\n"},
            {"b.txt": "line1\nline2\nline3\nline4\n", "a.txt": None, "gone.txt": None},
        ]
    )
    connector = GenericGitConnector(_settings(tmp_path))
    ref = _ref(repo_dir, tmp_path)
    diffs = {d.path: d for d in connector.diff(ref, shas[0], shas[1])}
    assert diffs["gone.txt"].change_type == "deleted"
    assert diffs["gone.txt"].deletions >= 1
    renamed = [d for d in diffs.values() if d.change_type == "renamed"]
    assert renamed and renamed[0].old_path == "a.txt" and renamed[0].path == "b.txt"


def test_log_since_until_and_paths_filter(tmp_path, git_repo_factory):
    repo_dir, shas = git_repo_factory(
        [
            {"a.txt": "1\n"},
            {"b.txt": "2\n"},
            {"a.txt": "3\n"},
        ]
    )
    connector = GenericGitConnector(_settings(tmp_path))
    ref = _ref(repo_dir, tmp_path)
    only_a = connector.log(ref, shas[2], paths=["a.txt"])
    assert [c.sha for c in only_a] == [shas[2], shas[0]]
    upper = only_a[0].authored_at
    until_filtered = connector.log(ref, shas[2], until=upper)
    assert all(c.authored_at <= upper for c in until_filtered)
    with pytest.raises(InvalidRepoPath):
        connector.log(ref, shas[2], paths=["../x"])


def test_fetch_new_commit_after_cache_exists(tmp_path, git_repo_factory):
    repo_dir, shas = git_repo_factory(
        [
            {"a.txt": "one\n"},
            {"a.txt": "two\n"},
            {"a.txt": "three\n"},
        ]
    )
    ref = _ref(repo_dir, tmp_path)
    connector = GenericGitConnector(_settings(tmp_path))
    connector.ensure_commit(ref, shas[0])
    assert connector.ensure_commit(ref, shas[2]).exists()
    assert connector.resolve_commit(ref, shas[2][:10]) == shas[2]
    with pytest.raises(CommitNotFound):
        connector.resolve_commit(ref, "0" * 40)


def test_token_never_leaks_into_errors_or_argv(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_TOKEN", "super-secret-token-123456")
    ref = RepoRef(
        id="repo-9",
        tenant_id="t1",
        name="p/r",
        provider="generic",
        url="http://127.0.0.1:1/never.git",
        credential_env="REPO_TOKEN",
    )
    calls = []

    def fake_runner(cmd, **kwargs):
        calls.append((cmd, kwargs.get("env", {})))
        return subprocess.CompletedProcess(
            cmd, 128, "", "fatal: auth failed super-secret-token-123456"
        )

    connector = GenericGitConnector(_settings(tmp_path), runner=fake_runner)
    with pytest.raises(GitCommandError) as exc:
        connector.ensure_commit(ref, "a" * 40)
    assert "super-secret-token-123456" not in str(exc.value)
    assert calls
    cmd, env = calls[0]
    assert "super-secret-token-123456" not in " ".join(str(part) for part in cmd)
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")
    assert "super-secret-token-123456" not in env["GIT_CONFIG_VALUE_0"]

    monkeypatch.delenv("REPO_TOKEN")
    with pytest.raises(RepoError) as missing:
        connector.ensure_commit(ref, "a" * 40)
    assert "REPO_TOKEN" in str(missing.value)
    assert "super-secret-token-123456" not in str(missing.value)


def test_timeout_becomes_git_command_error(tmp_path, git_repo_factory):
    repo_dir, shas = git_repo_factory([{"a.txt": "one\n"}])
    ref = _ref(repo_dir, tmp_path)

    def timeout_runner(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout=1)

    connector = GenericGitConnector(
        _settings(tmp_path), runner=timeout_runner
    )
    with pytest.raises(GitCommandError) as exc:
        connector.ensure_commit(ref, shas[0])
    assert "timed out" in str(exc.value)
    assert exc.value.returncode == -1


def test_cache_path_rejects_unsafe_components(tmp_path):
    connector = GenericGitConnector(_settings(tmp_path))
    bad = RepoRef(
        id="../escape",
        tenant_id="t1",
        name="p/r",
        provider="generic",
        url="https://example.com/r.git",
    )
    with pytest.raises(RepoError):
        connector.ensure_commit(bad, "a" * 40)
    with pytest.raises(ValueError):
        connector.resolve_commit(
            RepoRef(
                id="repo-1",
                tenant_id="t1",
                name="p/r",
                provider="generic",
                url="https://example.com/r.git",
            ),
            "--upload-pack=x",
        )
