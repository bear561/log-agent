# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/rust.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : Rust panic/backtrace 解析：编号帧 + at file.rs:line:col，或 panicked at 位置
"""

from __future__ import annotations

import re

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser

_RUST_FRAME = re.compile(r"^\s*\d+:\s+(?P<symbol>[A-Za-z_][\w:<>, ]*)$")
_RUST_LOCATION = re.compile(
    r"^\s*at\s+(?P<path>[^\s:]+\.rs):(?P<line>\d+)(?::(?P<col>\d+))?"
)
_RUST_PANIC = re.compile(
    r"panicked\s+at\s+(?P<path>[^\s:]+\.rs):(?P<line>\d+)(?::(?P<col>\d+))?"
)


class RustParser(StacktraceParser):
    language = "rust"

    def parse(self, text: str) -> list[StackFrame]:
        """解析 Rust backtrace 中的 `N: symbol` + `at path:line` 结构。"""
        lines = text.splitlines()
        frames: list[StackFrame] = []
        index = 0
        while index < len(lines):
            match = _RUST_FRAME.match(lines[index])
            if match is None:
                index += 1
                continue
            next_index = index + 1
            while next_index < len(lines) and not lines[next_index].strip():
                next_index += 1
            if next_index >= len(lines):
                break
            location = _RUST_LOCATION.match(lines[next_index])
            if location is None:
                index += 1
                continue
            symbol = match.group("symbol").strip() or None
            raw = (
                f"{lines[index].strip()}\n{lines[next_index].strip()}"
            )
            frames.append(
                StackFrame(
                    language="rust",
                    path_hint=location.group("path"),
                    symbol_hint=symbol,
                    line=int(location.group("line")),
                    column=(
                        int(location.group("col"))
                        if location.group("col")
                        else None
                    ),
                    raw=raw,
                )
            )
            index = next_index + 1
        if frames:
            return frames
        for line in lines:
            panic = _RUST_PANIC.search(line)
            if panic is None:
                continue
            frames.append(
                StackFrame(
                    language="rust",
                    path_hint=panic.group("path"),
                    symbol_hint=None,
                    line=int(panic.group("line")),
                    column=(
                        int(panic.group("col"))
                        if panic.group("col")
                        else None
                    ),
                    raw=line.strip(),
                )
            )
        return frames


__all__ = ["RustParser"]
