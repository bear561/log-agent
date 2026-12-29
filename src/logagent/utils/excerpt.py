# -*- coding: utf-8 -*-
"""
@File    : src/logagent/utils/excerpt.py
@Time    : 2026-12-25
@Author  : Xiong Jie
@Desc    : 证据摘录截断工具：通用头尾保留与堆栈感知摘要
"""

from __future__ import annotations

import re

_FRAME_JAVA = re.compile(r"^\s*at\s+(?P<target>[^\s(]+)")
_FRAME_PYTHON = re.compile(r'^\s*File "(?P<file>[^"]+)", line \d+')

_FRAMEWORK_PREFIXES = (
    "java.",
    "javax.",
    "jakarta.",
    "jdk.",
    "sun.",
    "com.sun.",
    "org.springframework.",
    "org.apache.",
    "org.hibernate.",
    "org.mybatis.",
    "org.redisson.",
    "org.aspectj.",
    "org.slf4j.",
    "org.junit.",
    "org.yaml.",
    "com.fasterxml.",
    "com.baomidou.",
    "com.alibaba.",
    "com.zaxxer.",
    "io.netty.",
    "io.lettuce.",
    "reactor.",
    "ch.qos.",
    "cn.hutool.",
)

_CAUSE_PREFIXES = ("Caused by:", "Suppressed:")
_TOP_FRAME_LIMIT = 12
_CAUSE_FRAME_LIMIT = 3
_HEAD_LINE_LIMIT = 2
_LINE_CLIP_CHARS = 420
_MARKER_RESERVE = 80


def truncate_middle(text: str, limit: int, *, head_ratio: float = 0.6) -> str:
    """保留文本头部与尾部，中间用省略标记替换，结果不超过 limit 字符。"""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    marker_template = "\n...[中间省略 {} 字符]...\n"
    reserve = len(marker_template.format(len(text))) + 4
    available = limit - reserve
    if available < 8:
        return text[:limit]
    head = max(1, int(available * head_ratio))
    tail = max(1, available - head)
    omitted = max(0, len(text) - head - tail)
    result = text[:head] + marker_template.format(omitted) + text[-tail:]
    if len(result) > limit:
        excess = len(result) - limit
        head = max(1, head - excess)
        omitted = max(0, len(text) - head - tail)
        result = text[:head] + marker_template.format(omitted) + text[-tail:]
    return result[:limit]


def _frame_target(line: str) -> str | None:
    """返回堆栈帧对应的目标方法/文件路径，非帧行返回 None。"""
    java_match = _FRAME_JAVA.match(line)
    if java_match:
        return java_match.group("target")
    python_match = _FRAME_PYTHON.match(line)
    if python_match:
        return python_match.group("file")
    return None


def _is_framework_target(target: str) -> bool:
    """判断堆栈目标是否属于常见框架/第三方库前缀。"""
    if "site-packages" in target or "/lib/python" in target:
        return True
    return target.startswith(_FRAMEWORK_PREFIXES)


def _is_app_frame(line: str) -> bool:
    """判断堆栈帧是否像应用代码帧（非框架/第三方库）。"""
    target = _frame_target(line)
    return target is not None and not _is_framework_target(target)


def _is_stack_like(lines: list[str]) -> bool:
    """粗判文本是否包含常见 Java/Python 堆栈行。"""
    for line in lines:
        stripped = line.strip()
        if _frame_target(line) is not None:
            return True
        if stripped.startswith(_CAUSE_PREFIXES):
            return True
        if stripped.startswith("Traceback (most recent call last)"):
            return True
    return False


def _clip_line(line: str, max_chars: int = _LINE_CLIP_CHARS) -> str:
    """裁剪单行长度，避免一条超长日志头占满摘要预算。"""
    if len(line) <= max_chars:
        return line
    return line[: max_chars - 3] + "..."


def _build_stack_summary(lines: list[str], limit: int) -> str:
    """按优先级挑选堆栈行：异常头、Caused by、应用帧、顶部帧。"""
    nonempty = [
        (index, line)
        for index, line in enumerate(lines)
        if line.strip()
    ]
    if not nonempty:
        return ""
    line_map = dict(nonempty)
    positions = [index for index, _ in nonempty]
    budget = max(0, limit - _MARKER_RESERVE)
    selected: dict[int, str] = {}
    used = 0

    def take(index: int) -> bool:
        """在预算内加入一行（已加入则返回 True）。"""
        nonlocal used
        if index in selected:
            return True
        clipped = _clip_line(line_map[index])
        cost = len(clipped) + (1 if selected else 0)
        if used + cost > budget:
            return False
        selected[index] = clipped
        used += cost
        return True

    # 1) 异常首行/日志头等前置说明行
    heads = 0
    for index in positions:
        if _frame_target(line_map[index]) is not None:
            break
        if line_map[index].strip().startswith(_CAUSE_PREFIXES):
            break
        if take(index):
            heads += 1
        if heads >= _HEAD_LINE_LIMIT:
            break

    # 2) Caused by / Suppressed 及紧随其后的关键帧
    for pos, index in enumerate(positions):
        if not line_map[index].strip().startswith(_CAUSE_PREFIXES):
            continue
        take(index)
        taken = 0
        for next_index in positions[pos + 1 :]:
            if _frame_target(line_map[next_index]) is None:
                break
            if take(next_index):
                taken += 1
            if taken >= _CAUSE_FRAME_LIMIT:
                break

    # 3) 所有应用代码帧（Controller/Service 等归因关键）
    for index in positions:
        if _is_app_frame(line_map[index]):
            take(index)

    # 4) 主异常顶部帧
    top_taken = 0
    for index in positions:
        if _frame_target(line_map[index]) is None:
            continue
        take(index)
        top_taken += 1
        if top_taken >= _TOP_FRAME_LIMIT:
            break

    # 5) 预算仍有余量时按原始顺序补充其余行
    for index in positions:
        take(index)

    omitted = len(positions) - len(selected)
    out_lines = [selected[index] for index in sorted(selected)]
    if omitted > 0:
        out_lines.append(f"...[已省略 {omitted} 行，完整堆栈可重新检索该日志]...")
    result = "\n".join(out_lines)
    if len(result) > limit:
        result = truncate_middle(result, limit)
    return result


def summarize_stack_trace(text: str, limit: int) -> str:
    """生成堆栈感知的摘要：无堆栈特征时退化为通用头尾截断。"""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    if not _is_stack_like(lines):
        return truncate_middle(text, limit)
    return _build_stack_summary(lines, limit)


__all__ = ["summarize_stack_trace", "truncate_middle"]
