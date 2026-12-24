# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_chat.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Chat API 测试：sqlite 数据库替换、桩队列与 fakeredis 事件流
"""

import json

import fakeredis.aioredis
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from logagent.api.app import create_app
from logagent.api.routes import chat as chat_module
from logagent.config import get_settings
from logagent.storage.db import get_db
from logagent.storage.models import AgentRun, Base
from logagent.worker.events import event_key


@pytest.fixture
def client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    app = create_app()

    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_key", None)
    monkeypatch.setattr(settings, "llm_model", None)

    with TestClient(app) as test_client:
        test_client.session_factory = factory
        yield test_client


def _configure_llm(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "test-model")


def test_chat_requires_llm_configuration(client):
    response = client.post("/v1/chat", json={"question": "为什么超时？"})
    assert response.status_code == 503
    assert "LLM 未配置" in response.json()["detail"]


def test_chat_enqueue(client, monkeypatch):
    _configure_llm(monkeypatch)
    enqueued: list[str] = []

    async def fake_enqueue(run_id: str) -> None:
        enqueued.append(run_id)

    monkeypatch.setattr(chat_module, "enqueue_run", fake_enqueue)
    response = client.post(
        "/v1/chat",
        json={"question": "payment-api 为什么超时？", "service": "payment-api"},
        headers={"X-Tenant-Id": "acme"},
    )
    assert response.status_code == 202
    body = response.json()
    assert enqueued == [body["run_id"]]
    assert body["events"] == f"/v1/chat/{body['run_id']}/events"

    with client.session_factory() as session:
        run = session.get(AgentRun, body["run_id"])
        assert run.tenant_id == "acme"
        assert run.status == "queued"
        assert run.input["question"] == "payment-api 为什么超时？"


def test_chat_queue_unavailable(client, monkeypatch):
    _configure_llm(monkeypatch)

    async def broken_enqueue(run_id: str) -> None:
        raise ConnectionError("redis down")

    monkeypatch.setattr(chat_module, "enqueue_run", broken_enqueue)
    response = client.post("/v1/chat", json={"question": "q"})
    assert response.status_code == 503
    assert "队列不可用" in response.json()["detail"]


def test_chat_accepts_multiple_services(client, monkeypatch):
    _configure_llm(monkeypatch)
    enqueued: list[str] = []

    async def fake_enqueue(run_id: str) -> None:
        enqueued.append(run_id)

    monkeypatch.setattr(chat_module, "enqueue_run", fake_enqueue)
    response = client.post(
        "/v1/chat",
        json={
            "question": "看看前后端",
            "service": "frontend",
            "services": ["frontend", "my-local-app", "frontend"],
        },
        headers={"X-Tenant-Id": "acme"},
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    assert enqueued == [run_id]
    with client.session_factory() as session:
        run = session.get(AgentRun, run_id)
        assert run.input["service"] == "frontend"
        assert run.input["services"] == ["frontend", "my-local-app"]

    invalid = client.post(
        "/v1/chat",
        json={"question": "q", "services": ["Bad Service"]},
        headers={"X-Tenant-Id": "acme"},
    )
    assert invalid.status_code == 422


def test_get_result_includes_evidence_details(client):
    evidence = [
        {
            "id": "ev-0001",
            "kind": "log",
            "source": "my-local-app",
            "locator": "my-local-app:my-local-app:12",
            "excerpt": "2026-12-23T10:38:31+08:00 ERROR WebExceptionAdvice",
            "query": None,
            "score": None,
        }
    ]
    with client.session_factory() as session:
        run = AgentRun(
            tenant_id="acme",
            kind="chat",
            status="succeeded",
            input={"question": "q"},
            output={"answer": "结论 [ev-0001]", "evidence_ids": ["ev-0001"]},
            evidence=evidence,
        )
        session.add(run)
        session.commit()
        run_id = run.id

    response = client.get(f"/v1/chat/{run_id}", headers={"X-Tenant-Id": "acme"})
    assert response.status_code == 200
    body = response.json()
    assert body["evidence"] == evidence
    assert body["answer"]["evidence_ids"] == ["ev-0001"]


def test_get_result_tenant_isolation(client):
    with client.session_factory() as session:
        run = AgentRun(
            tenant_id="acme",
            kind="chat",
            status="succeeded",
            input={"question": "q"},
            output={"answer": "结论", "evidence_ids": ["ev-0001"]},
        )
        session.add(run)
        session.commit()
        run_id = run.id

    ok = client.get(f"/v1/chat/{run_id}", headers={"X-Tenant-Id": "acme"})
    assert ok.status_code == 200
    assert ok.json()["answer"]["answer"] == "结论"
    assert ok.json()["evidence"] == []

    other = client.get(f"/v1/chat/{run_id}", headers={"X-Tenant-Id": "other"})
    assert other.status_code == 404
    missing = client.get("/v1/chat/does-not-exist", headers={"X-Tenant-Id": "acme"})
    assert missing.status_code == 404


def test_sse_replays_events(client, monkeypatch):
    with client.session_factory() as session:
        run = AgentRun(tenant_id="default", kind="chat", status="running", input={})
        session.add(run)
        session.commit()
        run_id = run.id

    # 用共享同一 fake server 的同步客户端写入，确保 TestClient 运行
    # SSE 生成器前没有绑定事件循环。
    server = fakeredis.FakeServer()
    fake = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    seeder = fakeredis.FakeRedis(server=server, decode_responses=True)
    key = event_key(run_id)
    seeder.xadd(key, {"data": json.dumps({"type": "progress", "node": "plan"})})
    seeder.xadd(
        key, {"data": json.dumps({"type": "answer", "answer": {"answer": "结论"}})}
    )
    seeder.xadd(key, {"data": json.dumps({"type": "done", "status": "succeeded"})})
    monkeypatch.setattr(
        chat_module.aioredis, "from_url", lambda *args, **kwargs: fake
    )

    with client.stream("GET", f"/v1/chat/{run_id}/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        text = "".join(response.iter_text())

    assert "event: progress" in text
    assert "event: answer" in text
    assert "event: done" in text
    assert '"status": "succeeded"' in text or '"status":"succeeded"' in text
