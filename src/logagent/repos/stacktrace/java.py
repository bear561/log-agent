# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/java.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : Java 堆栈解析：at pkg.Class.method(File.java:123)
"""

from __future__ import annotations

import re

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser

_JAVA_FRAME = re.compile(
    r"^\s*at\s+([\w.$]+)\.([\w$<>]+)\(([^:()]+)(?::(\d+))?\)"
)


class JavaParser(StacktraceParser):
    language = "java"

    def parse(self, text: str) -> list[StackFrame]:
        """解析 Java 堆栈行（package.Class.method(File.java:line)）。"""
        frames: list[StackFrame] = []
        for line in text.splitlines():
            if "Caused by:" in line:
                continue
            match = _JAVA_FRAME.match(line)
            if match is None:
                continue
            package_class, method, path_hint, line_no = match.groups()
            frames.append(
                StackFrame(
                    language="java",
                    path_hint=path_hint.strip(),
                    symbol_hint=f"{package_class}.{method}",
                    line=int(line_no) if line_no else None,
                    column=None,
                    raw=line.strip(),
                )
            )
        return frames


__all__ = ["JavaParser"]
