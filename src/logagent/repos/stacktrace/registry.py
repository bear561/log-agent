# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/registry.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 堆栈解析器注册表：逐个尝试并选择帧数最多的结果，限制帧数上限
"""

from __future__ import annotations

from collections.abc import Sequence

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser
from logagent.repos.stacktrace.csharp import CSharpParser
from logagent.repos.stacktrace.go import GoParser
from logagent.repos.stacktrace.java import JavaParser
from logagent.repos.stacktrace.node import NodeParser
from logagent.repos.stacktrace.php import PhpParser
from logagent.repos.stacktrace.python import PythonParser
from logagent.repos.stacktrace.ruby import RubyParser
from logagent.repos.stacktrace.rust import RustParser

_RAW_MAX_CHARS = 500


class StacktraceRegistry:
    """按注册顺序尝试所有解析器；无法识别时返回空列表。"""

    def __init__(
        self, parsers: Sequence[StacktraceParser] | None = None
    ) -> None:
        self._parsers: list[StacktraceParser] = []
        for parser in parsers or ():
            self.register(parser)

    def register(self, parser: StacktraceParser) -> None:
        if any(
            existing.language == parser.language
            for existing in self._parsers
        ):
            raise ValueError(
                f"堆栈解析器 '{parser.language}' 已注册"
            )
        self._parsers.append(parser)

    def parse(self, text: str, *, max_frames: int = 20) -> list[StackFrame]:
        if max_frames < 1 or not text or not text.strip():
            return []
        best: list[StackFrame] = []
        for parser in self._parsers:
            try:
                frames = parser.parse(text)
            except Exception:
                frames = []
            if len(frames) > len(best):
                best = frames
        return [
            frame.model_copy(update={"raw": frame.raw[:_RAW_MAX_CHARS]})
            for frame in best[:max_frames]
        ]


def default_registry() -> StacktraceRegistry:
    return StacktraceRegistry(
        [
            JavaParser(),
            PythonParser(),
            GoParser(),
            RustParser(),
            CSharpParser(),
            PhpParser(),
            RubyParser(),
            NodeParser(),
        ]
    )


def parse_stacktrace(text: str, *, max_frames: int = 20) -> list[StackFrame]:
    return default_registry().parse(text, max_frames=max_frames)


__all__ = [
    "StacktraceRegistry",
    "default_registry",
    "parse_stacktrace",
]
