# -*- coding: utf-8 -*-
"""
@File    : src/logagent/scanners/rules.py
@Time    : 2026-12-24
@Author  : Xiong Jie
@Desc    : 扫描规则加载：默认规则与 YAML 规则文件校验
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from logagent.scanners.models import ScanRule

_MAX_RULES = 100


class ScanRuleError(ValueError):
    """扫描规则文件缺失、格式非法或规则校验失败。"""


def default_scan_rules() -> list[ScanRule]:
    """返回未配置规则文件时使用的默认异常级别规则。"""
    return [
        ScanRule(
            name="error_logs",
            levels=["error", "fatal", "critical"],
            threshold=1,
            severity="warning",
        )
    ]


def _extract_rule_items(data: Any) -> list[Any]:
    """从 YAML 载荷中取出规则列表，支持顶层列表或 rules 字段。"""
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("rules"), list):
        items = data["rules"]
    else:
        raise ScanRuleError("规则文件必须是列表，或包含 rules 列表的对象")
    if not items:
        raise ScanRuleError("规则列表不能为空")
    if len(items) > _MAX_RULES:
        raise ScanRuleError(f"规则数量超过上限 {_MAX_RULES}")
    return items


def load_scan_rules(path: str | Path | None = None) -> list[ScanRule]:
    """加载指定路径的 YAML 规则；路径为空时返回默认规则。"""
    if not path:
        return default_scan_rules()
    rule_path = Path(path).expanduser()
    if not rule_path.is_file():
        raise ScanRuleError(f"规则文件不存在: {rule_path}")
    try:
        raw = rule_path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError) as exc:
        raise ScanRuleError(
            f"规则文件读取/解析失败: {type(exc).__name__}"
        ) from None

    rules: list[ScanRule] = []
    seen: set[str] = set()
    for index, item in enumerate(_extract_rule_items(data)):
        if not isinstance(item, dict):
            raise ScanRuleError(f"第 {index + 1} 条规则必须是对象")
        try:
            rule = ScanRule.model_validate(item)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first.get("loc", ()))
            reason = first.get("msg", "invalid")
            raise ScanRuleError(
                f"第 {index + 1} 条规则非法（{where}: {reason}）"
            ) from None
        if rule.name in seen:
            raise ScanRuleError(f"规则名重复: {rule.name}")
        seen.add(rule.name)
        rules.append(rule)
    return rules


__all__ = ["ScanRuleError", "default_scan_rules", "load_scan_rules"]
