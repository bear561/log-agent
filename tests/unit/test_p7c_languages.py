# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_p7c_languages.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : P7c PHP/Ruby 语言测试：语言检测、符号提取与堆栈解析
"""

from __future__ import annotations

from logagent.repos.indexer.languages import detect_language, grammar_for
from logagent.repos.indexer.symbols import extract_symbols
from logagent.repos.stacktrace import parse_stacktrace
from logagent.tools.code_tools import _language_compatible

PHP_SRC = """<?php
namespace App\\Pay;

/** Payment service */
class PaymentService extends Base
{
    /** Charge a card */
    public function charge(string $id): bool
    {
        return true;
    }
}

interface Gateway
{
    public function pay();
}

trait Retryable
{
    public function retry() {}
}

enum Status
{
    case Ready;
}

function helper($x) {}
"""

PHP_BRACED = """<?php
namespace Acme\\Billing {
    class Invoice {
        // total
        public function total() { return 0; }
    }
}
namespace Other;
class Plain {}
"""

PHP_GLOBAL = """<?php
class Standalone {
    public function run() {}
}
function global_fn() {}
"""

RUBY_SRC = """# Billing module
module Billing
  # Payment service
  class PaymentService < Base
    # Charge card
    def charge(id)
      true
    end

    def self.build
    end
  end
end

# helper doc
def helper(x)
end
"""

PHP_STACK = """PHP Fatal error:  Uncaught RuntimeException: boom in /app/src/Payment.php:42
Stack trace:
#0 /app/src/Gateway.php(88): App\\Pay\\Gateway->charge('id')
#1 /app/src/Payment.php(42): App\\Pay\\Payment::handle()
#2 {main}
"""

PHP_FATAL_ONLY = (
    "PHP Fatal error: Call to undefined function x() "
    "in /app/index.php on line 10"
)

RUBY_STACK = """app/services/payment.rb:42:in `charge'
/path/gateway.rb:88:in `block (2 levels) in call'
\tfrom app/controllers/pay_controller.rb:12:in `create'
"""


def test_language_detection_and_grammar_for_php_and_ruby():
    assert detect_language("app/PaymentService.php") == "php"
    assert detect_language("app/services/payment.rb") == "ruby"
    assert grammar_for("php", "a.php") == "php"
    assert grammar_for("ruby", "a.rb") == "ruby"
    assert _language_compatible("php", "php")
    assert _language_compatible("ruby", "ruby")
    assert not _language_compatible("php", "python")


def test_php_symbols():
    symbols = {
        item.symbol: item
        for item in extract_symbols(
            "src/PaymentService.php", PHP_SRC, "php"
        )
    }
    service = symbols["App.Pay.PaymentService"]
    assert service.kind == "class"
    assert service.language == "php"
    assert service.doc == "Payment service"
    assert service.start_line == 5 and service.end_line == 12
    charge = symbols["App.Pay.PaymentService.charge"]
    assert charge.kind == "method"
    assert charge.doc == "Charge a card"
    assert "function charge" in charge.signature
    assert symbols["App.Pay.Gateway"].kind == "interface"
    assert symbols["App.Pay.Gateway.pay"].kind == "method"
    assert symbols["App.Pay.Retryable"].kind == "interface"
    assert symbols["App.Pay.Retryable.retry"].kind == "method"
    assert symbols["App.Pay.Status"].kind == "class"
    assert symbols["App.Pay.helper"].kind == "function"


def test_php_namespace_blocks_and_path_fallback():
    braced = {
        item.symbol: item
        for item in extract_symbols("src/invoice.php", PHP_BRACED, "php")
    }
    assert braced["Acme.Billing.Invoice"].kind == "class"
    assert braced["Acme.Billing.Invoice.total"].kind == "method"
    assert braced["Acme.Billing.Invoice.total"].doc == "total"
    assert braced["Other.Plain"].kind == "class"
    assert "Acme.Billing.Invoice.total" in braced

    global_symbols = {
        item.symbol: item
        for item in extract_symbols(
            "src/pay/Standalone.php", PHP_GLOBAL, "php"
        )
    }
    assert global_symbols["src.pay.Standalone.Standalone"].kind == "class"
    assert global_symbols["src.pay.Standalone.Standalone.run"].kind == "method"
    assert global_symbols["src.pay.Standalone.global_fn"].kind == "function"


def test_ruby_symbols():
    symbols = {
        item.symbol: item
        for item in extract_symbols(
            "app/services/payment.rb", RUBY_SRC, "ruby"
        )
    }
    module_symbol = symbols["app.services.payment.Billing"]
    assert module_symbol.kind == "interface"
    assert module_symbol.doc == "Billing module"
    service = symbols["app.services.payment.Billing.PaymentService"]
    assert service.kind == "class"
    assert service.doc == "Payment service"
    assert "class PaymentService" in service.signature
    charge = symbols["app.services.payment.Billing.PaymentService.charge"]
    assert charge.kind == "method"
    assert charge.language == "ruby"
    assert charge.doc == "Charge card"
    assert charge.start_line == 6 and charge.end_line == 8
    assert "def charge" in charge.signature
    build = symbols["app.services.payment.Billing.PaymentService.build"]
    assert build.kind == "method"
    assert "def self.build" in build.signature
    helper = symbols["app.services.payment.helper"]
    assert helper.kind == "function"
    assert helper.doc == "helper doc"


def test_php_and_ruby_degrade_on_broken_source():
    for language, path, source in (
        ("php", "broken.php", "<?php class {"),
        ("ruby", "broken.rb", "class ("),
    ):
        result = extract_symbols(path, source, language)
        assert isinstance(result, list)


def test_php_stacktrace_frames_and_fatal_fallback():
    frames = parse_stacktrace(PHP_STACK)
    assert [frame.language for frame in frames] == ["php", "php"]
    assert frames[0].path_hint == "/app/src/Gateway.php"
    assert frames[0].symbol_hint == "App.Pay.Gateway.charge"
    assert frames[0].line == 88 and frames[0].column is None
    assert frames[1].symbol_hint == "App.Pay.Payment.handle"
    assert frames[1].line == 42
    assert frames[0].raw.startswith("#0 ")

    fallback = parse_stacktrace(PHP_FATAL_ONLY)
    assert len(fallback) == 1
    assert fallback[0].language == "php"
    assert fallback[0].path_hint == "/app/index.php"
    assert fallback[0].line == 10
    assert fallback[0].symbol_hint is None


def test_ruby_stacktrace_frames():
    frames = parse_stacktrace(RUBY_STACK)
    assert [frame.language for frame in frames] == ["ruby"] * 3
    assert frames[0].path_hint == "app/services/payment.rb"
    assert frames[0].symbol_hint == "charge"
    assert frames[0].line == 42
    assert frames[1].path_hint == "/path/gateway.rb"
    assert frames[1].symbol_hint == "call"
    assert frames[2].symbol_hint == "create"
    assert frames[2].path_hint == "app/controllers/pay_controller.rb"
    assert frames[2].line == 12
