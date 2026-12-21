# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/languages.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码语言检测与 tree-sitter grammar 映射
"""

from __future__ import annotations

from pathlib import PurePosixPath

LANGUAGE_BY_EXT: dict[str, str] = {
    ".java": "java",
    ".py": "python",
    ".go": "go",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".rs": "rust",
    ".cs": "csharp",
    ".php": "php",
    ".rb": "ruby",
}

GRAMMAR_BY_LANGUAGE: dict[str, str] = {
    "java": "java",
    "python": "python",
    "go": "go",
    "typescript": "typescript",
    "javascript": "javascript",
    "rust": "rust",
    "csharp": "csharp",
    "php": "php",
    "ruby": "ruby",
}


def detect_language(path: str) -> str | None:
    """按扩展名检测语言；未支持的文件返回 None。"""
    suffix = PurePosixPath(path.replace("\\", "/")).suffix.lower()
    return LANGUAGE_BY_EXT.get(suffix)


def grammar_for(language: str, path: str) -> str | None:
    """返回 tree-sitter grammar 名；.tsx 文件使用 tsx grammar。"""
    if language not in GRAMMAR_BY_LANGUAGE:
        return None
    if language == "typescript" and path.lower().endswith(".tsx"):
        return "tsx"
    return GRAMMAR_BY_LANGUAGE[language]


__all__ = [
    "GRAMMAR_BY_LANGUAGE",
    "LANGUAGE_BY_EXT",
    "detect_language",
    "grammar_for",
]
