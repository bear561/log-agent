# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_worker_events.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Redis 事件接收器发布与完成 TTL 测试
"""

import json

import fakeredis.aioredis

from logagent.worker.events import RedisEventSink, event_key


async def test_sink_publishes_and_sets_ttl_on_done():
    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    sink = RedisEventSink(fake, "r1", ttl_seconds=60)
    await sink.publish({"type": "progress", "node": "plan"})
    assert await fake.ttl(event_key("r1")) == -1  # 终止事件之前不设置 TTL
    await sink.publish({"type": "done", "status": "succeeded"})

    entries = await fake.xrange(event_key("r1"))
    assert len(entries) == 2
    assert json.loads(entries[0][1]["data"])["type"] == "progress"
    ttl = await fake.ttl(event_key("r1"))
    assert 0 < ttl <= 60
