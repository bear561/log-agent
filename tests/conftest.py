# -*- coding: utf-8 -*-
"""
@File    : tests/conftest.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : pytest 全局配置：设置测试环境变量
"""

import os

os.environ.setdefault("LOGAGENT_ENVIRONMENT", "test")
os.environ.setdefault("LOGAGENT_OTEL_ENABLED", "false")
