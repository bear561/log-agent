# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_excerpt.py
@Time    : 2026-12-25
@Author  : Xiong Jie
@Desc    : 证据摘录测试：堆栈感知摘要保留应用帧与 Caused by
"""

from __future__ import annotations

from logagent.graph.nodes.common import render_evidence_catalog
from logagent.models.incident import Evidence, EvidenceKind
from logagent.utils.excerpt import summarize_stack_trace, truncate_middle


def _redis_stack() -> str:
    framework = "\n".join(
        f"\tat org.springframework.data.redis.Frame{index}.call(Frame.java:{index})"
        for index in range(20)
    )
    return (
        "2026-12-24T10:47:16Z [error] my-local-app "
        "RedisSystemException: Error in execution\n"
        "\norg.springframework.data.redis.RedisSystemException: Error in execution\n"
        "\tat org.springframework.data.redis.connection.lettuce."
        "LettuceExceptionConverter.convert(LettuceExceptionConverter.java:52)\n"
        f"{framework}\n"
        "\tat com.zhiwei.service.impl.VoucherOrderServiceImpl."
        "seckillVoucher(VoucherOrderServiceImpl.java:285)\n"
        "\tat com.zhiwei.agent.controller.AgentOrderController."
        "confirm(AgentOrderController.java:49)\n"
        "\tat org.springframework.web.servlet.DispatcherServlet."
        "doDispatch(DispatcherServlet.java:1089)\n"
        "Caused by: io.lettuce.core.RedisCommandExecutionException: "
        "ERR user_script:19: attempt to compare nil with number\n"
        "\tat io.lettuce.core.internal.ExceptionFactory."
        "createExecutionException(ExceptionFactory.java:151)\n"
    )


def test_summarize_redis_stack_keeps_business_frames_and_cause() -> None:
    summary = summarize_stack_trace(_redis_stack(), 1200)

    assert len(summary) <= 1200
    assert "VoucherOrderServiceImpl.seckillVoucher" in summary
    assert "AgentOrderController.confirm" in summary
    assert "Caused by: io.lettuce.core.RedisCommandExecutionException" in summary
    assert "ERR user_script:19: attempt to compare nil with number" in summary
    assert "已省略" in summary


def test_summarize_number_format_stack_keeps_interceptor_frame() -> None:
    lines = [
        "2026-12-24T10:47:16Z [error] my-local-app state conversion failed",
        'java.lang.NumberFormatException: For input string: "abc"',
        "\tat java.base/java.lang.NumberFormatException.forInputString"
        "(NumberFormatException.java:65)",
    ]
    lines.extend(
        f"\tat org.springframework.web.servlet.Frame{index}.doFilter"
        f"(Frame{index}.java:{index})"
        for index in range(20)
    )
    lines.extend(
        [
            "\tat cn.hutool.core.bean.BeanUtil.fillBeanWithMap(BeanUtil.java:100)",
            "\tat com.zhiwei.interceptor.RefreshTokenIntercepor.preHandle"
            "(RefreshTokenIntercepor.java:38)",
        ]
    )
    summary = summarize_stack_trace("\n".join(lines), 900)

    assert len(summary) <= 900
    assert "NumberFormatException" in summary
    assert "RefreshTokenIntercepor.preHandle" in summary


def test_truncate_middle_keeps_head_and_tail() -> None:
    text = "HEAD-" + ("x" * 1000) + "-TAIL"
    result = truncate_middle(text, 120)

    assert len(result) <= 120
    assert result.startswith("HEAD-")
    assert result.endswith("-TAIL")
    assert "中间省略" in result


def test_render_evidence_catalog_keeps_app_frames_for_log() -> None:
    evidence = [
        Evidence(
            id="ev-0001",
            kind=EvidenceKind.LOG,
            source="backend",
            locator="backend:backend:1493",
            excerpt=summarize_stack_trace(_redis_stack(), 2000),
        )
    ]
    rendered = render_evidence_catalog(evidence)

    assert "VoucherOrderServiceImpl.seckillVoucher" in rendered
    assert "AgentOrderController.confirm" in rendered
    assert "ERR user_script:19" in rendered
