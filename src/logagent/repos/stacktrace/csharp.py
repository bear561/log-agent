# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/csharp.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : C#/.NET 堆栈解析：at Namespace.Type.Method(args) in File.cs:line N
"""

from __future__ import annotations

import re

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser

_CSHARP_FRAME = re.compile(
    r"^\s*at\s+(?P<symbol>[\w.`<>]+)\((?P<args>[^)]*)\)"
    r"(?:\s+in\s+(?P<path>.+?):line\s+(?P<line>\d+))?"
)


class CSharpParser(StacktraceParser):
    language = "csharp"

    def parse(self, text: str) -> list[StackFrame]:
        """解析 C# 堆栈行（at Namespace.Type.Method(...) in path:line）。"""
        frames: list[StackFrame] = []
        for line in text.splitlines():
            match = _CSHARP_FRAME.match(line)
            if match is None:
                continue
            raw_path = match.group("path")
            raw_line = match.group("line")
            frames.append(
                StackFrame(
                    language="csharp",
                    path_hint=raw_path.strip() if raw_path else None,
                    symbol_hint=match.group("symbol").strip() or None,
                    line=int(raw_line) if raw_line else None,
                    column=None,
                    raw=line.strip(),
                )
            )
        return frames


__all__ = ["CSharpParser"]
