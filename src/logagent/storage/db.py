# -*- coding: utf-8 -*-
"""
@File    : src/logagent/storage/db.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 数据库引擎/会话工厂、会话作用域与连接检查
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from logagent.config import get_settings


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """按配置创建并缓存 SQLAlchemy 引擎（SQLite 关闭线程限制，其他库加连接超时）。"""
    settings = get_settings()
    if settings.database_url.startswith("sqlite"):
        connect_args: dict[str, object] = {"check_same_thread": False}
    else:
        connect_args = {"connect_timeout": 3}
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """按配置创建并缓存会话工厂（禁用提交后过期与自动 flush）。"""
    return sessionmaker(bind=get_engine(), expire_on_commit=False, autoflush=False)


def get_db() -> Iterator[Session]:
    """FastAPI 依赖；事务边界由调用方控制。"""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """供 worker 和脚本使用的事务作用域。"""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def check_database() -> bool:
    """执行 SELECT 1 探测数据库连通性，异常时返回 False。"""
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
