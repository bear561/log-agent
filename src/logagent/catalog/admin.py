# -*- coding: utf-8 -*-
"""
@File    : src/logagent/catalog/admin.py
@Time    : 2026-12-23
@Author  : Xiong Jie
@Desc    : 服务目录管理端文件操作：租户安全目录、YAML 原子写入/删除与回滚
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import yaml

from logagent.catalog.models import SERVICE_NAME_PATTERN, ServiceEntry

_TENANT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_YAML_SUFFIXES = {".yaml", ".yml"}


class CatalogAdminError(ValueError):
    """服务目录管理端路径/校验错误。"""


def validate_tenant_id(tenant_id: str) -> str:
    """校验租户 ID 仅含安全字符且不是 . / ..。"""
    if (
        not isinstance(tenant_id, str)
        or not _TENANT_RE.match(tenant_id)
        or tenant_id in (".", "..")
    ):
        raise CatalogAdminError("invalid tenant")
    return tenant_id


def validate_service_name(name: str) -> str:
    """校验服务名称符合目录模型约定的格式。"""
    if not isinstance(name, str) or not SERVICE_NAME_PATTERN.match(name):
        raise CatalogAdminError("invalid service name")
    return name


def _tenant_dir(
    catalog_dir: str | Path, tenant_id: str, *, create: bool
) -> Path | None:
    """解析租户目录路径，创建可选、拒绝符号链接与目录逃逸；不存在返回 None。"""
    validate_tenant_id(tenant_id)
    root = Path(catalog_dir)
    if create:
        root.mkdir(parents=True, exist_ok=True)
    resolved_root = root.resolve()
    candidate = root / tenant_id
    if candidate.is_symlink():
        raise CatalogAdminError("tenant catalog dir must not be a symlink")
    if create:
        candidate.mkdir(parents=True, exist_ok=True)
    if not candidate.is_dir():
        return None
    resolved = candidate.resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise CatalogAdminError("tenant catalog dir escapes root") from exc
    return resolved


def find_service_file(
    catalog_dir: str | Path, tenant_id: str, service: str
) -> Path | None:
    """在租户目录的 YAML 文件中按 service 字段查找对应文件。"""
    validate_service_name(service)
    directory = _tenant_dir(catalog_dir, tenant_id, create=False)
    if directory is None:
        return None
    for path in sorted(directory.iterdir()):
        if (
            not path.is_file()
            or path.is_symlink()
            or path.suffix.lower() not in _YAML_SUFFIXES
        ):
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if isinstance(data, dict) and data.get("service") == service:
            return path
    return None


def _atomic_write_text(path: Path, text: str) -> None:
    """以临时文件 + fsync + rename 方式原子写入文本文件。"""
    temp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".service-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        temp_path = None
    except OSError as exc:
        raise CatalogAdminError(
            "failed to write catalog file"
        ) from exc
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def write_service_yaml(
    catalog_dir: str | Path, tenant_id: str, entry: ServiceEntry
) -> tuple[Path, str | None]:
    """写入服务 YAML（保持已有文件名），返回 (路径, 旧内容)。"""
    directory = _tenant_dir(catalog_dir, tenant_id, create=True)
    if directory is None:
        raise CatalogAdminError("cannot create tenant catalog dir")
    existing = find_service_file(catalog_dir, tenant_id, entry.service)
    target = existing or (directory / f"{entry.service}.yaml")
    if target.is_symlink() or target.parent.resolve() != directory:
        raise CatalogAdminError("catalog path is not allowed")
    previous: str | None = None
    if target.is_file():
        try:
            previous = target.read_text(encoding="utf-8")
        except OSError:
            previous = None
    payload = entry.model_dump(mode="json", exclude_none=True)
    text = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    _atomic_write_text(target, text)
    return target, previous


def delete_service_yaml(
    catalog_dir: str | Path, tenant_id: str, service: str
) -> tuple[Path, str]:
    """删除服务 YAML，返回 (路径, 旧内容) 供同步失败时恢复。"""
    target = find_service_file(catalog_dir, tenant_id, service)
    if target is None:
        raise FileNotFoundError(service)
    try:
        previous = target.read_text(encoding="utf-8")
        target.unlink()
    except OSError as exc:
        raise CatalogAdminError("failed to delete catalog file") from exc
    return target, previous


def restore_service_yaml(path: Path, previous: str | None) -> None:
    """同步失败时恢复写入/删除前的 YAML 文件状态。"""
    try:
        if previous is None:
            if path.exists():
                path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(path, previous)
    except (OSError, CatalogAdminError):
        pass


__all__ = [
    "CatalogAdminError",
    "delete_service_yaml",
    "find_service_file",
    "restore_service_yaml",
    "validate_service_name",
    "validate_tenant_id",
    "write_service_yaml",
]
