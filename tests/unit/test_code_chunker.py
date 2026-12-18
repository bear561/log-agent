# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_code_chunker.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码切块测试：符号切块、上下文头、fallback 窗口与上限截断
"""

from __future__ import annotations

from logagent.repos.indexer.chunker import (
    MAX_CHUNK_LINES,
    MAX_CHUNKS_PER_FILE,
    chunk_source,
)


def test_symbol_chunks_include_import_context_and_respect_80_lines():
    lines = ["import os", "from typing import Any", ""]
    lines += ["def long_fn():"] + [f"    x{i} = {i}" for i in range(150)] + [""]
    lines += ["def short():", "    return 1", ""]
    result = chunk_source("app.py", "\n".join(lines), "python")
    assert result.truncated is False
    long_chunks = [
        c for c in result.chunks if c.symbol and c.symbol.endswith("long_fn")
    ]
    assert len(long_chunks) >= 3
    for chunk in result.chunks:
        assert len(chunk.content.splitlines()) <= MAX_CHUNK_LINES
        assert chunk.chunk_kind == "symbol"
    assert long_chunks[0].content.splitlines()[0] == "import os"
    starts = [c.start_line for c in long_chunks]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)
    assert long_chunks[1].start_line > long_chunks[0].start_line
    assert long_chunks[1].start_line <= long_chunks[0].end_line
    short = [
        c for c in result.chunks if c.symbol and c.symbol.endswith("short")
    ][0]
    assert "def short" in short.content and "return 1" in short.content


def test_unsupported_language_uses_overlapping_fallback_windows():
    source = "\n".join(f"line {i}" for i in range(1, 126))
    result = chunk_source("notes.txt", source, None)
    assert len(result.chunks) >= 2
    first, second = result.chunks[0], result.chunks[1]
    assert first.chunk_kind == "fallback" and first.symbol is None
    assert first.start_line == 1 and first.end_line == 60
    assert second.start_line == 51  # 60 行窗口、10 行重叠
    assert first.content.splitlines()[-10:] == second.content.splitlines()[:10]
    assert all(len(c.content.splitlines()) <= 60 for c in result.chunks)
    assert first.language == "text"


def test_parse_failure_falls_back_and_empty_file_returns_nothing():
    broken = "def bad(:\n    x = (" + "\n" * 5
    result = chunk_source("bad.py", broken, "python")
    assert result.chunks and all(
        c.chunk_kind == "fallback" for c in result.chunks
    )
    assert chunk_source("empty.py", "", "python").chunks == []
    assert chunk_source("blank.txt", "\n\n  \n", None).chunks == []


def test_chunk_count_is_capped_and_marked_truncated():
    source = "\n".join(
        f"def f{i}():\n    return {i}\n"
        for i in range(MAX_CHUNKS_PER_FILE + 30)
    )
    result = chunk_source("many.py", source, "python")
    assert len(result.chunks) == MAX_CHUNKS_PER_FILE
    assert result.truncated is True


def test_java_symbol_chunks_include_package_header():
    source = (
        "package com.acme;\n"
        "import java.util.List;\n"
        "public class A {\n"
        "    public void run() {\n"
        "        System.out.println(1);\n"
        "    }\n"
        "}\n"
    )
    result = chunk_source("src/A.java", source, "java")
    run_chunks = [
        c for c in result.chunks if c.symbol and c.symbol.endswith(".run")
    ]
    assert run_chunks
    assert run_chunks[0].content.splitlines()[0] == "package com.acme;"
