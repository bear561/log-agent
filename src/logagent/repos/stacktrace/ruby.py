# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/stacktrace/ruby.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : Ruby 堆栈解析：path/file.rb:line:in `method'（支持 from 与 block 前缀）
"""

from __future__ import annotations

import re

from logagent.models.code import StackFrame
from logagent.repos.stacktrace.base import StacktraceParser

_RUBY_FRAME = re.compile(
    r"^\s*(?:from\s+)?(?P<path>[^\s:]+\.rb):(?P<line>\d+):in\s+"
    r"[`'](?P<symbol>[^']+)'"
)
_BLOCK_PREFIX = re.compile(r"^block(?:\s*\([^)]*\))?\s+in\s+")


def _clean_ruby_symbol(raw: str) -> str | None:
    """去掉 Ruby 栈帧中的 block 前缀并把 ::、# 统一为点号。"""
    symbol = _BLOCK_PREFIX.sub("", raw.strip())
    symbol = symbol.replace("::", ".").replace("#", ".").strip()
    return symbol or None


class RubyParser(StacktraceParser):
    language = "ruby"

    def parse(self, text: str) -> list[StackFrame]:
        """解析 Ruby 堆栈行（path:line:in `method'）。"""
        frames: list[StackFrame] = []
        for line in text.splitlines():
            match = _RUBY_FRAME.match(line)
            if match is None:
                continue
            frames.append(
                StackFrame(
                    language="ruby",
                    path_hint=match.group("path"),
                    symbol_hint=_clean_ruby_symbol(match.group("symbol")),
                    line=int(match.group("line")),
                    column=None,
                    raw=line.strip(),
                )
            )
        return frames


__all__ = ["RubyParser"]
