# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/base.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 堆栈解析器契约：按语言从文本提取栈帧提示
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from logagent.models.code import StackFrame


class StacktraceParser(ABC):
    """单个语言的堆栈解析器。解析结果是提示，不是证据。"""

    language: str

    @abstractmethod
    def parse(self, text: str) -> list[StackFrame]:
        """从堆栈文本中提取栈帧提示；无法识别时返回空列表。"""
        raise NotImplementedError


__all__ = ["StacktraceParser"]
