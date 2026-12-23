# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/chunker.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : Runbook Markdown 切块：按标题分节并按行长/字符上限二次切分
"""

from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath

from logagent.knowledge.models import RunbookChunk

_HEADING_RE = re.compile(r"^(#{1,2})\s+(.+?)\s*$")
MAX_CHUNK_CHARS = 1200
MAX_CHUNK_LINES = 40


def chunk_markdown(
    path: str,
    tenant_id: str,
    text: str,
    *,
    max_chars: int = MAX_CHUNK_CHARS,
    max_lines: int = MAX_CHUNK_LINES,
) -> list[RunbookChunk]:
    """按一/二级标题分节，再按行数或字符上限切块并生成稳定内容 ID。"""
    if not text or not text.strip():
        return []
    raw_lines = text.splitlines()
    title = PurePosixPath(path).stem
    sections: list[tuple[str | None, list[tuple[int, str]]]] = []
    current_heading: str | None = None
    current_lines: list[tuple[int, str]] = []
    for line_number, line in enumerate(raw_lines, start=1):
        match = _HEADING_RE.match(line)
        if match is not None:
            if current_lines:
                sections.append((current_heading, current_lines))
                current_lines = []
            heading = match.group(2).strip()
            if match.group(1) == "#" and title == PurePosixPath(path).stem:
                title = heading or title
            current_heading = heading or current_heading
            current_lines.append((line_number, line))
            continue
        current_lines.append((line_number, line))
    if current_lines:
        sections.append((current_heading, current_lines))

    chunks: list[RunbookChunk] = []
    for heading, lines in sections:
        section_heading = heading or title
        buffer: list[tuple[int, str]] = []
        char_count = 0

        def flush(current_heading: str) -> None:
            """把当前缓冲区（去掉首尾空行）落为一个 chunk 并清空。"""
            nonlocal buffer, char_count
            while buffer and not buffer[0][1].strip():
                buffer.pop(0)
            while buffer and not buffer[-1][1].strip():
                buffer.pop()
            if not buffer:
                buffer = []
                char_count = 0
                return
            content = "\n".join(item[1] for item in buffer).strip("\n")
            start_line = buffer[0][0]
            end_line = buffer[-1][0]
            buffer = []
            char_count = 0
            if not content.strip():
                return
            digest = hashlib.sha1(
                f"{path}:{start_line}".encode()
            ).hexdigest()[:12]
            chunks.append(
                RunbookChunk(
                    id=digest,
                    tenant_id=tenant_id,
                    path=path,
                    title=title,
                    heading=current_heading,
                    start_line=start_line,
                    end_line=end_line,
                    content=content,
                )
            )

        for line_number, line in lines:
            projected = char_count + len(line) + (1 if buffer else 0)
            if buffer and (
                len(buffer) >= max_lines or projected > max_chars
            ):
                flush(section_heading)
            if not buffer:
                char_count = 0
            char_count += len(line) + (1 if buffer else 0)
            buffer.append((line_number, line))
        flush(section_heading)
    return chunks


__all__ = ["MAX_CHUNK_CHARS", "MAX_CHUNK_LINES", "chunk_markdown"]
