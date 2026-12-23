# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/github.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : GitHub 连接器：通用 Git 能力 + commit 关联 PR 元数据增强
"""

from __future__ import annotations

from urllib.parse import quote

import httpx

from logagent.models.code import (
    HostedMeta,
    PullRequestRef,
    RepoCapabilities,
    RepoRef,
)
from logagent.repos.base import RepoError
from logagent.repos.generic_git import GenericGitConnector


class GitHubConnector(GenericGitConnector):
    """GitHub 托管变体：fetch/read 等复用通用 Git，只增强 PR 元数据。"""

    provider = "github"
    api_base = "https://api.github.com"

    def capabilities(self) -> RepoCapabilities:
        """GitHub 连接器额外支持 commit 关联 PR 元数据。"""
        return RepoCapabilities(hosted_meta=True)

    def hosted_meta(self, repo: RepoRef, commit: str) -> HostedMeta | None:
        """调用 GitHub API 查询 commit 关联的 PR 列表；失败时返回 None 降级。"""
        try:
            token = self._resolve_token(repo)
        except RepoError:
            return None
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        project = quote(repo.name.strip("/"), safe="/")
        commit_part = quote(commit, safe="")
        url = f"{self.api_base}/repos/{project}/commits/{commit_part}/pulls"
        try:
            with httpx.Client(timeout=10.0, follow_redirects=True) as client:
                response = client.get(url, headers=headers)
            if response.status_code != 200:
                return None
            data = response.json()
            if not isinstance(data, list):
                return None
            pull_requests: list[PullRequestRef] = []
            for item in data:
                if not isinstance(item, dict):
                    return None
                user = item.get("user")
                author = user.get("login") if isinstance(user, dict) else None
                pull_requests.append(
                    PullRequestRef(
                        number=int(item["number"]),
                        title=str(item["title"]),
                        url=str(item["html_url"]),
                        author=author,
                        merged_at=item.get("merged_at"),
                    )
                )
            return HostedMeta(
                provider="github",
                commit=commit,
                pull_requests=pull_requests,
            )
        except Exception:
            return None


__all__ = ["GitHubConnector"]
