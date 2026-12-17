# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_stacktrace.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 堆栈解析器测试：四语言格式解析、帧数限制与坏解析器容错
"""

from __future__ import annotations

from logagent.repos.stacktrace import parse_stacktrace
from logagent.repos.stacktrace.java import JavaParser
from logagent.repos.stacktrace.registry import StacktraceRegistry

JAVA = """java.lang.IllegalStateException: boom
\tat com.acme.pay.CouponService.apply(CouponService.java:142)
\tat com.acme.pay.PaymentController.handle(PaymentController.java:88)
"""

PYTHON = '''Traceback (most recent call last):
  File "src/app/service.py", line 42, in charge
    raise ValueError("bad")
ValueError: bad
'''

GO = """panic: runtime error: invalid memory address

goroutine 1 [running]:
main.(*Server).Handle(0xc000010000, {0x0, 0x0})
\t/app/cmd/main.go:77 +0x1d
main.handler()
\t/app/cmd/main.go:31 +0xaa
"""

NODE = """TypeError: Cannot read properties of undefined
    at charge (src/payment.ts:55:13)
    at Object.<anonymous> (/app/server.js:12:21)
"""


def test_four_languages_parse_to_frames():
    java = parse_stacktrace(JAVA)
    assert [
        (f.language, f.symbol_hint, f.path_hint, f.line) for f in java
    ] == [
        ("java", "com.acme.pay.CouponService.apply", "CouponService.java", 142),
        (
            "java",
            "com.acme.pay.PaymentController.handle",
            "PaymentController.java",
            88,
        ),
    ]
    py = parse_stacktrace(PYTHON)
    assert len(py) == 1 and py[0].language == "python"
    assert py[0].path_hint == "src/app/service.py" and py[0].line == 42
    assert py[0].symbol_hint == "charge"
    go = parse_stacktrace(GO)
    assert [f.language for f in go] == ["go", "go"]
    assert go[0].path_hint == "/app/cmd/main.go" and go[0].line == 77
    assert go[0].symbol_hint is not None and "Handle" in go[0].symbol_hint
    assert go[1].symbol_hint == "main.handler"
    assert "\n" in go[0].raw
    node = parse_stacktrace(NODE)
    assert [
        (f.language, f.symbol_hint, f.path_hint, f.line, f.column)
        for f in node
    ] == [
        ("node", "charge", "src/payment.ts", 55, 13),
        ("node", "Object.<anonymous>", "/app/server.js", 12, 21),
    ]


def test_native_frames_and_node_without_function():
    java = parse_stacktrace(
        "java.lang.Error: x\n\tat com.acme.A.b(Native Method)\n"
        "\tat com.acme.A.c(Unknown Source)\n"
    )
    assert len(java) == 2
    assert java[0].line is None and java[0].path_hint == "Native Method"
    node = parse_stacktrace("Error: x\n    at /app/index.js:10:5\n")
    assert node[0].symbol_hint is None and node[0].path_hint == "/app/index.js"


def test_unparseable_and_limits():
    assert parse_stacktrace("just some text\nno frames here") == []
    assert parse_stacktrace("") == []
    many = "\n".join(f"\tat a.B.c(F{i}.java:{i})" for i in range(30))
    assert len(parse_stacktrace(many)) == 20
    assert len(parse_stacktrace(many, max_frames=3)) == 3
    assert parse_stacktrace(many, max_frames=0) == []


def test_registry_prefers_most_frames_and_survives_bad_parser():
    class Boom(JavaParser):
        language = "boom"

        def parse(self, text):
            raise RuntimeError("bad")

    registry = StacktraceRegistry([Boom(), JavaParser()])
    assert len(registry.parse(JAVA)) == 2


def test_registry_rejects_duplicate_language_and_truncates_raw():
    registry = StacktraceRegistry([JavaParser()])
    try:
        registry.register(JavaParser())
    except ValueError:
        pass
    else:
        raise AssertionError("重复注册应抛 ValueError")
    long_line = "\tat com.acme.A.b(" + "x" * 600 + ".java:1)"
    frames = registry.parse(long_line)
    assert frames and len(frames[0].raw) <= 500
