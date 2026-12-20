# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_p7b_languages.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7b Rust/C# 语言测试：语言检测、符号提取与堆栈解析
"""

from __future__ import annotations

from logagent.repos.indexer.languages import detect_language, grammar_for
from logagent.repos.indexer.symbols import extract_symbols
from logagent.repos.stacktrace import parse_stacktrace

RUST_SRC = '''/// Service handles payments.
pub struct PaymentService {
    retries: u32,
}

pub trait Handler {
    fn handle(&self);
}

pub enum State {
    Ready,
    Failed,
}

impl PaymentService {
    /// Charge a card.
    pub fn charge(&self, amount: i64) -> bool {
        amount > 0
    }
}

pub fn helper(x: i32) -> i32 {
    x + 1
}
'''

CSHARP_SRC = '''namespace Acme.Pay;

/// <summary>Coupon service</summary>
public class CouponService
{
    public CouponService() {}

    // Apply coupon
    public void Apply(string coupon)
    {
        throw new System.Exception("expired");
    }
}

public interface IHandler
{
    void Handle();
}

public struct Point { public int X; }
'''

RUST_STACK = """thread 'main' panicked at src/main.rs:12:5:
index out of bounds
stack backtrace:
   0: rust_begin_unwind
             at /rustc/abc/library/std/src/panicking.rs:1:1
   1: pay::service::PaymentService::charge
             at ./src/pay/service.rs:42:9
   2: pay::helper
             at src/pay/service.rs:55:5
"""

RUST_PANIC_ONLY = """thread 'main' panicked at src/main.rs:12:5:
index out of bounds
"""

CSHARP_STACK = """System.InvalidOperationException: coupon expired
   at Acme.Pay.CouponService.Apply(Coupon coupon) in /app/src/CouponService.cs:line 42
   at Acme.Pay.Program.Main(String[] args) in Program.cs:line 10
   at Acme.Pay.Worker.Run()
"""


def test_language_detection_and_grammar_for_rust_and_csharp():
    assert detect_language("src/pay/service.rs") == "rust"
    assert detect_language("src/CouponService.cs") == "csharp"
    assert grammar_for("rust", "a.rs") == "rust"
    assert grammar_for("csharp", "a.cs") == "csharp"


def test_rust_symbols():
    symbols = {
        item.symbol: item
        for item in extract_symbols(
            "src/pay/service.rs", RUST_SRC, "rust"
        )
    }
    service = symbols["src.pay.service.PaymentService"]
    assert service.kind == "struct"
    assert service.doc == "Service handles payments."
    charge = symbols["src.pay.service.PaymentService.charge"]
    assert charge.kind == "method"
    assert charge.language == "rust"
    assert "fn charge" in charge.signature
    assert charge.doc == "Charge a card."
    assert symbols["src.pay.service.Handler"].kind == "interface"
    assert symbols["src.pay.service.Handler.handle"].kind == "method"
    assert symbols["src.pay.service.State"].kind == "class"
    assert symbols["src.pay.service.helper"].kind == "function"


def test_csharp_symbols():
    symbols = {
        item.symbol: item
        for item in extract_symbols(
            "src/CouponService.cs", CSHARP_SRC, "csharp"
        )
    }
    service = symbols["Acme.Pay.CouponService"]
    assert service.kind == "class"
    assert service.language == "csharp"
    assert service.doc and "Coupon service" in service.doc
    constructor = symbols["Acme.Pay.CouponService.CouponService"]
    assert constructor.kind == "constructor"
    apply = symbols["Acme.Pay.CouponService.Apply"]
    assert apply.kind == "method"
    assert apply.doc == "Apply coupon"
    assert "void Apply" in apply.signature
    assert symbols["Acme.Pay.IHandler"].kind == "interface"
    assert symbols["Acme.Pay.IHandler.Handle"].kind == "method"
    assert symbols["Acme.Pay.Point"].kind == "struct"


def test_new_languages_degrade_on_broken_source():
    for language, path, source in (
        ("rust", "broken.rs", "fn ("),
        ("csharp", "Broken.cs", "class {"),
    ):
        result = extract_symbols(path, source, language)
        assert isinstance(result, list)


def test_rust_stacktrace_frames_and_panic_fallback():
    frames = parse_stacktrace(RUST_STACK)
    assert [frame.language for frame in frames] == ["rust"] * 3
    assert frames[0].symbol_hint == "rust_begin_unwind"
    assert frames[0].path_hint == "/rustc/abc/library/std/src/panicking.rs"
    assert frames[1].symbol_hint == "pay::service::PaymentService::charge"
    assert frames[1].path_hint == "./src/pay/service.rs"
    assert frames[1].line == 42 and frames[1].column == 9
    assert "\n" in frames[1].raw

    fallback = parse_stacktrace(RUST_PANIC_ONLY)
    assert len(fallback) == 1
    assert fallback[0].language == "rust"
    assert fallback[0].path_hint == "src/main.rs"
    assert fallback[0].line == 12 and fallback[0].column == 5
    assert fallback[0].symbol_hint is None


def test_csharp_stacktrace_frames():
    frames = parse_stacktrace(CSHARP_STACK)
    assert len(frames) == 3
    assert all(frame.language == "csharp" for frame in frames)
    first = frames[0]
    assert first.symbol_hint == "Acme.Pay.CouponService.Apply"
    assert first.path_hint == "/app/src/CouponService.cs"
    assert first.line == 42 and first.column is None
    assert frames[1].symbol_hint == "Acme.Pay.Program.Main"
    assert frames[1].line == 10
    assert frames[2].symbol_hint == "Acme.Pay.Worker.Run"
    assert frames[2].path_hint is None and frames[2].line is None
