# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/node.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : Node/JavaScript 堆栈解析：at fn (file:line:col)
"""

from __future__ import annotations

import re

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser

_NODE_FRAME = re.compile(
    r"^\s*at\s+(?:(?P<fn>[^(]+?)\s+\()?"
    r"(?P<path>[^():]+):(?P<line>\d+):(?P<col>\d+)\)?\s*$"
)


class NodeParser(StacktraceParser):
    language = "node"

    def parse(self, text: str) -> list[StackFrame]:
        """解析 Node.js 堆栈行（at func (/path/file.js:line:col)）。"""
        frames: list[StackFrame] = []
        for line in text.splitlines():
            match = _NODE_FRAME.match(line)
            if match is None:
                continue
            function = match.group("fn")
            frames.append(
                StackFrame(
                    language="node",
                    path_hint=match.group("path").strip(),
                    symbol_hint=function.strip() if function else None,
                    line=int(match.group("line")),
                    column=int(match.group("col")),
                    raw=line.strip(),
                )
            )
        return frames


__all__ = ["NodeParser"]
