# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_ratelimit.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 令牌桶测试：突发、补充与租户隔离
"""

from logagent.incidents.ratelimit import TenantRateLimiter, TokenBucket


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value


def test_token_bucket_burst_then_refill():
    clock = Clock()
    bucket = TokenBucket(capacity=2, refill_per_second=1.0, clock=clock)
    assert bucket.allow() is True
    assert bucket.allow() is True
    assert bucket.allow() is False
    clock.value = 1.0
    assert bucket.allow() is True


def test_tenant_limiter_isolates_tenants():
    clock = Clock()
    limiter = TenantRateLimiter(capacity=1, refill_per_second=0.1, clock=clock)
    assert limiter.allow("t1") is True
    assert limiter.allow("t1") is False
    assert limiter.allow("t2") is True