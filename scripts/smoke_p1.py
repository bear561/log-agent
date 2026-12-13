# -*- coding: utf-8 -*-
"""
@File    : scripts/smoke_p1.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : P1 端到端冒烟脚本：真实 Postgres + Redis，配合脚本化 LLM（依赖 Docker，不属于测试套件）
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

from logagent.config import get_settings
from logagent.llm.base import LLMResponse, ToolCall, Usage
from logagent.storage.db import session_scope
from logagent.storage.models import AgentRun
from logagent.utils.aio import use_selector_event_loop
from logagent.worker.events import event_key

NOW = datetime.now(UTC).replace(microsecond=0)


def _script() -> list[LLMResponse]:
    return [
        LLMResponse(
            text=json.dumps(
                {
                    "objective": "排查支付超时",
                    "start": (NOW - timedelta(hours=2)).isoformat(),
                    "end": NOW.isoformat(),
                    "services": ["payment-api"],
                    "keywords": ["timeout"],
                }
            ),
            usage=Usage(tokens_in=100, tokens_out=50),
        ),
        LLMResponse(
            tool_calls=[
                ToolCall(
                    id="c1",
                    name="log_search",
                    arguments={
                        "services": ["payment-api"],
                        "levels": ["error"],
                        "keywords": ["timeout"],
                        "start": "2h",
                        "end": "now",
                        "limit": 10,
                    },
                )
            ],
            usage=Usage(tokens_in=200, tokens_out=60),
        ),
        LLMResponse(text="取证完成", usage=Usage(tokens_in=150, tokens_out=40)),
        LLMResponse(
            text=json.dumps(
                {
                    "answer": "payment-api 调用 bank-gateway 超时 [ev-0001]。",
                    "evidence_ids": ["ev-0001"],
                    "confidence": "medium",
                    "follow_ups": ["检查 bank-gateway"],
                    "missing_evidence": ["code", "change"],
                },
                ensure_ascii=False,
            ),
            usage=Usage(tokens_in=300, tokens_out=120),
        ),
    ]


async def main() -> None:
    settings = get_settings()

    # 用脚本化 router 替代真实 LLM；其余均为真实基础设施。
    import logagent.worker.main as worker

    script = _script()

    class FakeRouter:
        async def complete(self, tier, messages, *, tools=None, max_tokens=16000, json_mode=False):
            return script.pop(0)

        async def aclose(self):
            return None

    worker.ModelRouter = lambda s: FakeRouter()  # type: ignore[assignment]

    # 固定日志事件，确保 ev-0001 一定存在。
    from logagent.models.log import LogEvent
    from logagent.sources.fake import FakeSource
    from logagent.sources.registry import SourceRegistry

    events = [
        LogEvent(
            id=f"e{i}",
            ts=NOW - timedelta(minutes=10 * i),
            service="payment-api",
            level="error",
            message="payment failed: timeout calling bank-gateway",
        )
        for i in range(3)
    ]
    worker.build_registry = lambda s: SourceRegistry(  # type: ignore[assignment]
        [FakeSource(events=events)]
    )

    with session_scope() as session:
        run = AgentRun(
            tenant_id="smoke",
            kind="chat",
            status="queued",
            input={"question": "payment-api 为什么超时？", "service": "payment-api"},
        )
        session.add(run)
        session.commit()
        run_id = run.id
    print("created run:", run_id)

    await worker.run_chat({"job_try": 1, "max_tries": 3}, run_id)

    with session_scope() as session:
        run = session.get(AgentRun, run_id)
        print("status:", run.status)
        print("answer:", (run.output or {}).get("answer"))
        print("tokens:", run.tokens_in, run.tokens_out)
        assert run.status == "succeeded"
        assert run.output["evidence_ids"] == ["ev-0001"]

    import redis.asyncio as aioredis

    redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    entries = await redis.xrange(event_key(run_id))
    types = [json.loads(fields["data"])["type"] for _, fields in entries]
    print("event types:", types)
    assert "answer" in types and "done" in types
    await redis.delete(event_key(run_id))
    await redis.aclose()
    print("P1 end-to-end smoke OK")


if __name__ == "__main__":
    use_selector_event_loop()  # 必须在 asyncio.run 创建事件循环之前
    asyncio.run(main())
