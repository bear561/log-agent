# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/gitlab.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : GitLab 连接器：通用 Git 能力 + commit 关联 MR 元数据增强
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


class GitLabConnector(GenericGitConnector):
    """GitLab 托管变体：fetch/read 等复用通用 Git，只增强 MR 元数据。"""

    provider = "gitlab"
    api_base = "https://gitlab.com/api/v4"

    def capabilities(self) -> RepoCapabilities:
        """GitLab 连接器额外支持 commit 关联 MR 元数据。"""
        return RepoCapabilities(hosted_meta=True)

    def hosted_meta(self, repo: RepoRef, commit: str) -> HostedMeta | None:
        """调用 GitLab API 查询 commit 关联的 MR 列表；失败时返回 None 降级。"""
        try:
            token = self._resolve_token(repo)
        except RepoError:
            return None
        headers: dict[str, str] = {"Accept": "application/json"}
        if token:
            headers["PRIVATE-TOKEN"] = token
        project = quote(repo.name.strip("/"), safe="")
        commit_part = quote(commit, safe="")
        url = (
            f"{self.api_base}/projects/{project}/repository/commits/"
            f"{commit_part}/merge_requests"
        )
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
                author_info = item.get("author")
                author = (
                    author_info.get("username")
                    if isinstance(author_info, dict)
                    else None
                )
                pull_requests.append(
                    PullRequestRef(
                        number=int(item["iid"]),
                        title=str(item["title"]),
                        url=str(item["web_url"]),
                        author=author,
                        merged_at=item.get("merged_at"),
                    )
                )
            return HostedMeta(
                provider="gitlab",
                commit=commit,
                pull_requests=pull_requests,
            )
        except Exception:
            return None


__all__ = ["GitLabConnector"]
