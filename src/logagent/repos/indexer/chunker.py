# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/chunker.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码切块：符号级切块（含 import/package 上下文）与固定窗口 fallback
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from logagent.repos.indexer.symbols import (
    MAX_SYMBOLS_PER_FILE,
    SymbolInfo,
    extract_symbols,
)

MAX_CHUNK_LINES = 80
MAX_CONTEXT_LINES = 20
FALLBACK_WINDOW_LINES = 60
FALLBACK_OVERLAP_LINES = 10
MAX_CHUNKS_PER_FILE = 200

_HEADER_RE = re.compile(r"^\s*(?:import|from|package|using)\b")


class SourceChunk(BaseModel):
    path: str
    symbol: str | None = None
    language: str
    start_line: int
    end_line: int
    chunk_kind: Literal["symbol", "fallback"]
    content: str


class ChunkResult(BaseModel):
    chunks: list[SourceChunk] = Field(default_factory=list)
    truncated: bool = False


def _bracket_delta(line: str) -> int:
    """计算一行中圆/花/方括号的净开合数，用于判断多行语句是否结束。"""
    return (
        line.count("(")
        + line.count("{")
        + line.count("[")
        - line.count(")")
        - line.count("}")
        - line.count("]")
    )


def _extract_context_lines(
    lines: list[str], first_symbol_start_line: int
) -> list[str]:
    """从首个符号之前抽取 import/from/package/using 头及其续行（≤20 行）。"""
    limit = max(0, min(first_symbol_start_line - 1, len(lines)))
    context: list[str] = []
    index = 0
    while index < limit and len(context) < MAX_CONTEXT_LINES:
        line = lines[index]
        if not _HEADER_RE.match(line):
            index += 1
            continue
        statement = [line]
        depth = _bracket_delta(line)
        index += 1
        while index < limit and (
            depth > 0 or statement[-1].rstrip().endswith((".", "\\"))
        ):
            next_line = lines[index]
            statement.append(next_line)
            depth += _bracket_delta(next_line)
            index += 1
        for item in statement:
            if len(context) >= MAX_CONTEXT_LINES:
                break
            context.append(item)
    return context


def _fallback_chunks(
    path: str, lines: list[str], language: str | None
) -> list[SourceChunk]:
    """按固定窗口 + 重叠行切块，跳过全空窗口。"""
    chunks: list[SourceChunk] = []
    effective_language = language or "text"
    step = FALLBACK_WINDOW_LINES - FALLBACK_OVERLAP_LINES
    position = 0
    while position < len(lines):
        end_index = min(position + FALLBACK_WINDOW_LINES, len(lines))
        slice_lines = lines[position:end_index]
        if any(line.strip() for line in slice_lines):
            chunks.append(
                SourceChunk(
                    path=path,
                    symbol=None,
                    language=effective_language,
                    start_line=position + 1,
                    end_line=end_index,
                    chunk_kind="fallback",
                    content="\n".join(slice_lines),
                )
            )
        if end_index >= len(lines):
            break
        position += step
    return chunks


def _symbol_chunks(
    path: str,
    lines: list[str],
    language: str,
    symbols: list[SymbolInfo],
) -> list[SourceChunk]:
    """按符号生成切块，前置 import/package 上下文并对超长符号滑动切分。"""
    context_lines = _extract_context_lines(lines, symbols[0].start_line)
    window = max(20, MAX_CHUNK_LINES - len(context_lines))
    overlap = min(10, window // 4)
    chunks: list[SourceChunk] = []
    for symbol in symbols:
        start_line = max(1, symbol.start_line)
        end_line = min(symbol.end_line, len(lines))
        if start_line > len(lines) or end_line < start_line:
            continue
        position = start_line
        while position <= end_line:
            window_end = min(position + window - 1, end_line)
            body_lines = lines[position - 1 : window_end]
            content_lines = [*context_lines, *body_lines]
            chunks.append(
                SourceChunk(
                    path=path,
                    symbol=symbol.symbol,
                    language=language,
                    start_line=position,
                    end_line=window_end,
                    chunk_kind="symbol",
                    content="\n".join(content_lines),
                )
            )
            if window_end >= end_line:
                break
            next_position = window_end - overlap + 1
            if next_position <= position:
                break
            position = next_position
    return chunks


def chunk_source(
    path: str, source: str, language: str | None
) -> ChunkResult:
    """按符号切块；未支持语言或解析失败时降级为固定窗口切块。"""
    lines = source.splitlines()
    if not lines or not any(line.strip() for line in lines):
        return ChunkResult()

    if language is not None:
        symbols = extract_symbols(path, source, language)
        if symbols:
            truncated = len(symbols) >= MAX_SYMBOLS_PER_FILE
            chunks = _symbol_chunks(path, lines, language, symbols)
            if len(chunks) > MAX_CHUNKS_PER_FILE:
                chunks = chunks[:MAX_CHUNKS_PER_FILE]
                truncated = True
            return ChunkResult(chunks=chunks, truncated=truncated)

    chunks = _fallback_chunks(path, lines, language)
    truncated = len(chunks) > MAX_CHUNKS_PER_FILE
    if truncated:
        chunks = chunks[:MAX_CHUNKS_PER_FILE]
    return ChunkResult(chunks=chunks, truncated=truncated)


__all__ = [
    "ChunkResult",
    "FALLBACK_OVERLAP_LINES",
    "FALLBACK_WINDOW_LINES",
    "MAX_CHUNK_LINES",
    "MAX_CHUNKS_PER_FILE",
    "MAX_CONTEXT_LINES",
    "MAX_SYMBOLS_PER_FILE",
    "SourceChunk",
    "chunk_source",
]
