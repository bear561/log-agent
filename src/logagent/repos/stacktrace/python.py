# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/python.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : Python traceback 解析：File "...", line N, in func
"""

from __future__ import annotations

import re

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser

_PYTHON_FRAME = re.compile(
    r'File "(?P<path>[^"]+)",\s+line\s+(?P<line>\d+),\s+in\s+(?P<func>\S+)'
)


class PythonParser(StacktraceParser):
    language = "python"

    def parse(self, text: str) -> list[StackFrame]:
        """匹配 Python traceback 中的 File 行并提取路径、行号与函数名。"""
        frames: list[StackFrame] = []
        for match in _PYTHON_FRAME.finditer(text):
            frames.append(
                StackFrame(
                    language="python",
                    path_hint=match.group("path"),
                    symbol_hint=match.group("func"),
                    line=int(match.group("line")),
                    column=None,
                    raw=match.group(0).strip(),
                )
            )
        return frames


__all__ = ["PythonParser"]
