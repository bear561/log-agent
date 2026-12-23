# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/go.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : Go panic 堆栈解析：符号行 + 下一行 file.go:line
"""

from __future__ import annotations

import re

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser

_GO_LOCATION = re.compile(r"^\s*(?P<path>[^\s:]+\.go):(?P<line>\d+)")


class GoParser(StacktraceParser):
    language = "go"

    def parse(self, text: str) -> list[StackFrame]:
        """解析 Go panic 堆栈（函数(路径:行号) 两行结构）。"""
        lines = text.splitlines()
        frames: list[StackFrame] = []
        index = 0
        while index < len(lines):
            raw_line = lines[index]
            stripped = raw_line.strip()
            if (
                "(" not in stripped
                or stripped.startswith("goroutine ")
                or (stripped.startswith("created by") and "goroutine" in stripped)
            ):
                index += 1
                continue
            next_index = index + 1
            while next_index < len(lines) and not lines[next_index].strip():
                next_index += 1
            if next_index >= len(lines):
                break
            location = _GO_LOCATION.match(lines[next_index])
            if location is None:
                index += 1
                continue
            paren_index = stripped.rfind("(")
            if paren_index <= 0:
                index += 1
                continue
            symbol = stripped[:paren_index].strip()
            raw = f"{stripped}\n{lines[next_index].strip()}"
            frames.append(
                StackFrame(
                    language="go",
                    path_hint=location.group("path"),
                    symbol_hint=symbol or None,
                    line=int(location.group("line")),
                    column=None,
                    raw=raw,
                )
            )
            index = next_index + 1
        return frames


__all__ = ["GoParser"]
