# -*- coding: utf-8 -*-
"""
@File    : tests/conftest.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : pytest 全局配置：测试环境变量与 SQLite 会话夹具
"""

import os
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from logagent.storage.models import Base

os.environ.setdefault("LOGAGENT_ENVIRONMENT", "test")
os.environ.setdefault("LOGAGENT_OTEL_ENABLED", "false")


@pytest.fixture
def sqlite_engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False, autoflush=False)


@pytest.fixture
def session_scope_factory(session_factory):
    @contextmanager
    def scope():
        session = session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return scope