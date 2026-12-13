# -*- coding: utf-8 -*-
"""
@File    : src/logagent/prompts/__init__.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 版本化提示词加载器
"""

from __future__ import annotations

from importlib import resources

PROMPT_VERSION = "v20261210"


def load_prompt(name: str) -> str:
    """加载随包发布的版本化提示词文件。"""
    path = resources.files("logagent.prompts").joinpath(PROMPT_VERSION, f"{name}.md")
    return path.read_text(encoding="utf-8")


__all__ = ["PROMPT_VERSION", "load_prompt"]
