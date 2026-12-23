# -*- coding: utf-8 -*-
"""
@File    : src/logagent/llm/untrusted.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 不可信数据包裹：转义内嵌的 untrusted 标签，防止提示注入闭合包裹逃逸
"""

from __future__ import annotations

import re

_TAG_RE = re.compile(r"<\s*/?\s*untrusted_[A-Za-z0-9_]*\s*>", re.IGNORECASE)


def escape_untrusted_tags(text: str) -> str:
    """仅转义 ``<untrusted_*>`` / ``</untrusted_*>`` 的尖括号，保留普通代码符号。"""
    return _TAG_RE.sub(
        lambda match: match.group(0)
        .replace("<", "&lt;")
        .replace(">", "&gt;"),
        text,
    )


def wrap_untrusted(content: str, tag: str) -> str:
    """把内容转义后包进指定 `<tag>...</tag>` 不可信数据块，供提示词安全拼接。"""
    return f"<{tag}>\n{escape_untrusted_tags(content)}\n</{tag}>"


__all__ = ["escape_untrusted_tags", "wrap_untrusted"]
