# -*- coding: utf-8 -*-
"""
@File    : src/logagent/catalog/__init__.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 服务目录包入口：模型、加载、同步与部署解析
"""

from logagent.catalog.deploy_resolver import (
    ServiceNotFound,
    catalog_source_router,
    get_service_entry,
    resolve_deploy,
    set_deploy,
)
from logagent.catalog.loader import CatalogLoadError, load_catalog_dir
from logagent.catalog.models import DeployEntry, RepoEntry, ServiceEntry
from logagent.catalog.sync import CatalogSyncService, SyncReport

__all__ = [
    "CatalogLoadError",
    "CatalogSyncService",
    "DeployEntry",
    "RepoEntry",
    "ServiceEntry",
    "ServiceNotFound",
    "SyncReport",
    "catalog_source_router",
    "get_service_entry",
    "load_catalog_dir",
    "resolve_deploy",
    "set_deploy",
]
