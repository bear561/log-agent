# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/php.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : PHP 堆栈解析：#N /path/file.php(line): Class->method(args) 与 fatal 行回退
"""

from __future__ import annotations

import re

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser

_PHP_FRAME = re.compile(
    r"^\s*#(?P<index>\d+)\s+(?P<path>[^\s()]+\.php)\((?P<line>\d+)\):"
    r"\s*(?P<symbol>.+?)\s*$"
)
_PHP_FATAL = re.compile(
    r"\bin\s+(?P<path>[^\s]+\.php)(?::(?P<line1>\d+)| on line (?P<line2>\d+))"
)


def _clean_php_symbol(raw: str) -> str | None:
    """去掉 PHP 栈帧符号中的参数列表与箭头/双冒号，统一为点分形式。"""
    symbol = raw.strip()
    if "(" in symbol:
        symbol = symbol.split("(", 1)[0]
    symbol = (
        symbol.replace("->", ".")
        .replace("::", ".")
        .replace("\\", ".")
        .strip()
    )
    return symbol or None


class PhpParser(StacktraceParser):
    language = "php"

    def parse(self, text: str) -> list[StackFrame]:
        """解析 PHP 堆栈行（#N path(line): Class->method()）。"""
        frames: list[StackFrame] = []
        for line in text.splitlines():
            match = _PHP_FRAME.match(line)
            if match is None:
                continue
            frames.append(
                StackFrame(
                    language="php",
                    path_hint=match.group("path"),
                    symbol_hint=_clean_php_symbol(match.group("symbol")),
                    line=int(match.group("line")),
                    column=None,
                    raw=line.strip(),
                )
            )
        if frames:
            return frames
        for line in text.splitlines():
            fatal = _PHP_FATAL.search(line)
            if fatal is None:
                continue
            raw_line = fatal.group("line1") or fatal.group("line2")
            if raw_line is None:
                continue
            frames.append(
                StackFrame(
                    language="php",
                    path_hint=fatal.group("path"),
                    symbol_hint=None,
                    line=int(raw_line),
                    column=None,
                    raw=line.strip(),
                )
            )
        return frames


__all__ = ["PhpParser"]
