# -*- coding: utf-8 -*-
"""
@File    : src/logagent/catalog/loader.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 服务目录 YAML 加载与校验：按租户子目录，全量成功前不返回部分结果
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from logagent.catalog.models import ServiceEntry

_YAML_SUFFIXES = {".yaml", ".yml"}


class CatalogLoadError(ValueError):
    """目录校验失败；携带每个错误的可读描述。"""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def _format_validation_error(exc: ValidationError) -> str:
    """把 Pydantic 校验错误格式化为「字段: 原因」列表字符串。"""
    details: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
        message = str(error.get("msg", "invalid"))
        details.append(f"{loc}: {message}")
    return "; ".join(details)


def load_catalog_dir(catalog_dir: Path, tenant_id: str) -> list[ServiceEntry]:
    """加载 `<catalog_dir>/<tenant_id>/*.yaml|*.yml` 中的全部服务条目。

    租户目录不存在时返回空列表；任意文件/校验/重名错误都会让整批失败，
    不返回部分结果。
    """
    root = Path(catalog_dir)
    tenant_dir = root / tenant_id
    if not tenant_dir.is_dir():
        return []

    files = sorted(
        path
        for path in tenant_dir.iterdir()
        if path.is_file() and path.suffix.lower() in _YAML_SUFFIXES
    )

    entries: list[ServiceEntry] = []
    errors: list[str] = []
    seen: dict[str, str] = {}

    for path in files:
        rel = path.relative_to(root).as_posix()
        try:
            raw_text = path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"{rel}: 读取失败: {exc}")
            continue
        try:
            data = yaml.safe_load(raw_text)
        except yaml.YAMLError as exc:
            message = " ".join(str(exc).split())
            errors.append(f"{rel}: YAML 解析失败: {message}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{rel}: 内容必须是单个服务对象（mapping）")
            continue
        try:
            entry = ServiceEntry.model_validate(data)
        except ValidationError as exc:
            errors.append(f"{rel}: {_format_validation_error(exc)}")
            continue
        repo_url_errors: list[str] = []
        for index, repo_entry in enumerate(entry.repos):
            try:
                repo_entry.resolved_url()
            except ValueError as exc:
                repo_url_errors.append(f"repos.{index}.url: {exc}")
        if repo_url_errors:
            errors.append(f"{rel}: " + "; ".join(repo_url_errors))
            continue
        if entry.service in seen:
            errors.append(
                f"{rel}: 服务 '{entry.service}' 重复（已定义于 {seen[entry.service]}）"
            )
            continue
        seen[entry.service] = rel
        entries.append(entry)

    if errors:
        raise CatalogLoadError(errors)
    return entries


__all__ = ["CatalogLoadError", "load_catalog_dir"]
