# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_code_symbols.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 语言检测与 tree-sitter 符号提取测试（四语言 + 解析失败降级）
"""

from __future__ import annotations

from logagent.repos.indexer.languages import detect_language, grammar_for
from logagent.repos.indexer.symbols import extract_symbols

PY_SRC = '''"""module doc"""
import os

class PaymentService:
    """Handles payments."""

    def charge(self, amount: int) -> bool:
        return amount > 0

    def refund(self, amount: int) -> bool:
        return amount >= 0


def helper(value: int) -> int:
    return value + 1
'''

JAVA_SRC = """package com.acme.pay;

public class CouponService {
    public void apply(Coupon coupon) {
        discount(coupon);
    }

    private int discount(Coupon coupon) {
        return coupon.value;
    }
}
"""

GO_SRC = """package payments

type Service struct{}

func NewService() *Service { return &Service{} }

func (s *Service) Charge(amount int) error { return nil }
"""

TS_SRC = """export interface ChargeArgs { amount: number; }

export class PaymentClient {
  charge(args: ChargeArgs): Promise<void> {
    return Promise.resolve();
  }
}

export function buildClient(): PaymentClient {
  return new PaymentClient();
}
"""


def test_detect_language():
    assert detect_language("src/A.java") == "java"
    assert detect_language("src/a.py") == "python"
    assert detect_language("cmd/main.go") == "go"
    assert detect_language("web/a.tsx") == "typescript"
    assert detect_language("web/a.ts") == "typescript"
    assert detect_language("web/a.js") == "javascript"
    assert detect_language("README.md") is None
    assert grammar_for("typescript", "web/a.tsx") == "tsx"
    assert grammar_for("typescript", "web/a.ts") == "typescript"
    assert grammar_for("cobol", "a.cbl") is None


def test_python_symbols():
    symbols = {
        s.symbol: s
        for s in extract_symbols("src/pay/service.py", PY_SRC, "python")
    }
    assert symbols["src.pay.service.PaymentService"].kind == "class"
    charge = symbols["src.pay.service.PaymentService.charge"]
    assert charge.kind == "method"
    assert charge.start_line == 7 and charge.end_line == 8
    assert "def charge" in charge.signature and "amount" in charge.signature
    assert symbols["src.pay.service.PaymentService"].doc == "Handles payments."
    assert symbols["src.pay.service.helper"].kind == "function"


def test_python_decorators_and_nested_function_scope():
    source = """class A:
    @staticmethod
    def top():
        def inner():
            return 1
        return inner
"""
    symbols = {
        s.symbol: s for s in extract_symbols("m.py", source, "python")
    }
    assert symbols["m.A"].start_line == 1
    assert symbols["m.A.top"].start_line == 2
    assert symbols["m.A.top.inner"].kind == "function"


def test_java_go_ts_symbols_and_parse_failure_degrades():
    java = {
        s.symbol: s
        for s in extract_symbols(
            "src/CouponService.java", JAVA_SRC, "java"
        )
    }
    assert java["com.acme.pay.CouponService"].kind == "class"
    method = java["com.acme.pay.CouponService.apply"]
    assert method.kind == "method" and method.language == "java"
    assert method.start_line >= 3 and method.end_line >= method.start_line
    assert "public void apply" in method.signature

    go = {
        s.symbol: s
        for s in extract_symbols("payments/service.go", GO_SRC, "go")
    }
    assert go["payments.Service"].kind == "struct"
    assert go["payments.NewService"].kind == "function"
    assert go["payments.Service.Charge"].kind == "method"
    assert "func (s *Service) Charge" in go["payments.Service.Charge"].signature

    ts = {
        s.symbol: s
        for s in extract_symbols("web/client.ts", TS_SRC, "typescript")
    }
    assert ts["web.client.ChargeArgs"].kind == "interface"
    assert ts["web.client.PaymentClient"].kind == "class"
    assert ts["web.client.PaymentClient.charge"].kind == "method"
    assert ts["web.client.buildClient"].kind == "function"

    assert extract_symbols("a.py", "x", "cobol") == []
    for lang, broken_source in [
        ("python", "def broken(:\n    ???"),
        ("java", "class {"),
        ("go", "func ("),
    ]:
        assert isinstance(
            extract_symbols("broken.file", broken_source, lang), list
        )


def test_ts_arrow_component_and_js_doc_comments():
    source = """// Builds the client
export const buildClient = () => {
  return 1;
};

/**
 * Sends a charge
 */
export function charge() {
  return 2;
}
"""
    symbols = {
        s.symbol: s for s in extract_symbols("web/app.tsx", source, "typescript")
    }
    assert symbols["web.app.buildClient"].kind == "function"
    assert symbols["web.app.charge"].kind == "function"
    assert symbols["web.app.charge"].doc == "Sends a charge"


def test_java_method_doc_comment_from_preceding_comment():
    source = """package com.acme;

class A {
    // Applies the coupon
    void apply() {}
}
"""
    symbols = {
        s.symbol: s for s in extract_symbols("src/A.java", source, "java")
    }
    assert symbols["com.acme.A.apply"].doc == "Applies the coupon"
