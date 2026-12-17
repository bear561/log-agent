# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/__init__.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码索引包入口：语言检测、符号提取与切块
"""

from logagent.repos.indexer.chunker import (
    ChunkResult,
    SourceChunk,
    chunk_source,
)
from logagent.repos.indexer.languages import detect_language, grammar_for
from logagent.repos.indexer.symbols import SymbolInfo, extract_symbols

__all__ = [
    "ChunkResult",
    "SourceChunk",
    "SymbolInfo",
    "chunk_source",
    "detect_language",
    "extract_symbols",
    "grammar_for",
]
