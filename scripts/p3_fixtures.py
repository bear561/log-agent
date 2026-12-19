# -*- coding: utf-8 -*-
"""
@File    : scripts/p3_fixtures.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : P3 冒烟语料兼容入口：实际实现位于 logagent.eval.corpus
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from logagent.eval.corpus import (  # noqa: E402
    CORPUS_QUERIES,
    CorpusRepo,
    build_corpus,
)

__all__ = ["CORPUS_QUERIES", "CorpusRepo", "build_corpus"]
