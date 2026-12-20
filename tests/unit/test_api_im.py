# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_api_im.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7a IM 机器人测试：入站验签/归一化/入队、Slack 握手与出站回复
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from logagent.api.app import create_app
from logagent.api.routes import im as im_module
from logagent.config import Settings, get_settings
from logagent.im.bot import (
    IMMessageError,
    build_im_reply,
    normalize_im_payload,
    reply_to_im_if_requested,
    send_im_reply,
)
from logagent.security.signing import compute_signature
from logagent.storage.db import get_db
from logagent.storage.models import AgentRun, AuditLog, Base


@pytest.fixture
def im_client(monkeypatch):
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
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_model", "test-model")
    monkeypatch.setattr(settings, "im_bot_secret", None)
    monkeypatch.setattr(settings, "im_reply_webhook_url", None)
    monkeypatch.setattr(settings, "environment", "test")

    jobs: list[tuple] = []

    async def fake_enqueue(function, *args, job_id=None):
        jobs.append((function, args, job_id))

    monkeypatch.setattr(im_module, "enqueue_job", fake_enqueue)
    with TestClient(app) as client:
        client.session_factory = factory
        client.jobs = jobs
        yield client


def _signed(body: bytes, secret: str) -> dict[str, str]:
    ts = str(int(datetime.now(UTC).timestamp()))
    return {
        "Content-Type": "application/json",
        "X-Logagent-Timestamp": ts,
        "X-Logagent-Signature": compute_signature(secret, ts, body),
    }


def _generic_body(**over) -> dict:
    payload = {
        "text": "payment-api 为什么超时？",
        "conversation_id": "room-1",
        "user": "alice",
        "service": "payment-api",
        "since": "1h",
    }
    payload.update(over)
    return payload


def test_generic_message_signed_creates_run_and_enqueues(im_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "im_bot_secret", "im-secret")
    body = json.dumps(_generic_body()).encode("utf-8")
    response = im_client.post(
        "/v1/im/generic",
        content=body,
        headers={**_signed(body, "im-secret"), "X-Tenant-Id": "acme"},
    )
    assert response.status_code == 202, response.text
    payload = response.json()
    run_id = payload["run_id"]
    assert payload["status"] == "queued"
    assert payload["reply"] == "queued"
    jobs = im_client.jobs
    assert jobs[-1][0] == "run_chat"
    assert jobs[-1][1] == (run_id,)
    assert jobs[-1][2] == f"chat:{run_id}"

    with im_client.session_factory() as session:
        run = session.get(AgentRun, run_id)
        assert run is not None
        assert run.tenant_id == "acme"
        assert run.kind == "im"
        assert run.input["question"] == "payment-api 为什么超时？"
        assert run.input["service"] == "payment-api"
        assert run.input["since"] == "1h"
        assert run.input["im_reply"] == {
            "provider": "generic",
            "conversation_id": "room-1",
            "user": "alice",
        }
        audit = (
            session.query(AuditLog)
            .filter_by(action="im.message_received")
            .one()
        )
        assert audit.detail["run_id"] == run_id
        assert audit.detail["conversation_id"] == "room-1"
        assert audit.actor == "alice"


def test_signature_bad_missing_and_prod_without_secret(im_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "im_bot_secret", "im-secret")
    body = json.dumps(_generic_body()).encode("utf-8")
    bad = im_client.post(
        "/v1/im/generic",
        content=body,
        headers={
            "X-Logagent-Timestamp": str(int(datetime.now(UTC).timestamp())),
            "X-Logagent-Signature": "sha256=bad",
        },
    )
    assert bad.status_code == 401
    missing = im_client.post("/v1/im/generic", content=body)
    assert missing.status_code == 401

    monkeypatch.setattr(settings, "im_bot_secret", None)
    monkeypatch.setattr(settings, "environment", "prod")
    prod = im_client.post("/v1/im/generic", content=body)
    assert prod.status_code == 503
    assert "secret" in prod.json()["detail"]


def test_dev_without_secret_audits_signature_skip(im_client):
    body = json.dumps(_generic_body()).encode("utf-8")
    response = im_client.post("/v1/im/generic", content=body)
    assert response.status_code == 202
    with im_client.session_factory() as session:
        actions = {row.action for row in session.query(AuditLog)}
        assert {"im.signature_skipped", "im.message_received"} <= actions


def test_llm_not_configured_returns_503(im_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_api_key", None)
    monkeypatch.setattr(settings, "llm_model", None)
    response = im_client.post(
        "/v1/im/generic", json=_generic_body()
    )
    assert response.status_code == 503
    assert "LLM 未配置" in response.json()["detail"]


def test_validation_oversized_unknown_provider_and_enqueue_failure(
    im_client, monkeypatch
):
    settings = get_settings()
    assert im_client.post("/v1/im/teams", json={}).status_code == 404
    assert (
        im_client.post(
            "/v1/im/generic", content=b"not json", headers={"Content-Type": "application/json"}
        ).status_code
        == 400
    )
    assert im_client.post("/v1/im/generic", json=[1, 2]).status_code == 400
    assert (
        im_client.post("/v1/im/generic", json=_generic_body(text="")).status_code
        == 400
    )
    assert (
        im_client.post(
            "/v1/im/generic", json=_generic_body(conversation_id="")
        ).status_code
        == 400
    )

    monkeypatch.setattr(settings, "webhook_max_body_bytes", 10)
    assert (
        im_client.post("/v1/im/generic", json=_generic_body()).status_code
        == 413
    )
    monkeypatch.setattr(settings, "webhook_max_body_bytes", 1_048_576)

    async def failing_enqueue(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr(im_module, "enqueue_job", failing_enqueue)
    failed = im_client.post("/v1/im/generic", json=_generic_body())
    assert failed.status_code == 503
    with im_client.session_factory() as session:
        run = session.query(AgentRun).one()
        assert run.status == "failed"
        assert "投递队列失败" in run.error


def test_slack_challenge_bot_ignore_and_mention_strip(im_client):
    handshake = im_client.post(
        "/v1/im/slack",
        json={"type": "url_verification", "challenge": "abc-123"},
    )
    assert handshake.status_code == 200
    assert handshake.json() == {"challenge": "abc-123"}

    bot = im_client.post(
        "/v1/im/slack",
        json={
            "event": {
                "type": "message",
                "bot_id": "B1",
                "text": "bot reply",
                "channel": "C1",
            }
        },
    )
    assert bot.status_code == 200
    assert bot.json() == {"ignored": True}
    with im_client.session_factory() as session:
        assert session.query(AgentRun).count() == 0

    sent = im_client.post(
        "/v1/im/slack",
        json={
            "event": {
                "type": "message",
                "text": "<@U123> 查一下 payment timeout",
                "channel": "C1",
                "user": "U9",
            }
        },
    )
    assert sent.status_code == 202
    with im_client.session_factory() as session:
        run = session.query(AgentRun).one()
        assert run.input["question"] == "查一下 payment timeout"
        assert run.input["im_reply"]["provider"] == "slack"
        assert run.input["im_reply"]["conversation_id"] == "C1"


def test_normalize_and_build_reply_redacts_and_handles_failure():
    with pytest.raises(IMMessageError):
        normalize_im_payload("generic", {"text": "x"})
    with pytest.raises(IMMessageError):
        normalize_im_payload("generic", {"conversation_id": "c"})
    with pytest.raises(IMMessageError):
        normalize_im_payload("unknown", {})

    reply = build_im_reply(
        provider="generic",
        conversation_id="room-1",
        run_id="run-1",
        output={
            "answer": "根因联系 a@b.com " + "x" * 5000,
            "evidence_ids": ["ev-0001", "ev-0002"],
            "confidence": "high",
        },
    )
    assert reply.status == "succeeded"
    assert "a@b.com" not in reply.text
    assert "[REDACTED:email]" in reply.text
    assert "ev-0001, ev-0002" in reply.text
    assert "置信度: high" in reply.text
    assert len(reply.text) <= 3500
    assert reply.evidence_ids == ["ev-0001", "ev-0002"]
    assert reply.confidence == "high"

    failed = build_im_reply(
        provider="slack",
        conversation_id="C1",
        run_id="run-2",
        output=None,
        error="internal secret stack",
        status="failed",
    )
    assert failed.status == "failed"
    assert "run-2" in failed.text
    assert "internal secret" not in failed.text
    assert failed.evidence_ids == []


def test_send_im_reply_webhooks_and_failure_handling():
    settings = Settings(
        _env_file=None,
        im_reply_webhook_url="http://im.local/hook",
        im_reply_timeout_seconds=5,
    )
    generic = build_im_reply(
        provider="generic",
        conversation_id="room-1",
        run_id="run-1",
        output={"answer": "结论", "evidence_ids": ["ev-0001"], "confidence": "medium"},
    )
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://im.local/hook").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        assert asyncio.run(send_im_reply(settings, generic)) is True
    assert route.call_count == 1
    body = json.loads(route.calls[0].request.content)
    assert body["provider"] == "generic"
    assert body["conversation_id"] == "room-1"
    assert "结论" in body["text"]

    slack = build_im_reply(
        provider="slack",
        conversation_id="C1",
        run_id="run-2",
        output={"answer": "slack 结论"},
    )
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://im.local/hook").mock(
            return_value=httpx.Response(200)
        )
        assert asyncio.run(send_im_reply(settings, slack)) is True
    body = json.loads(route.calls[0].request.content)
    assert set(body) == {"channel", "text"}
    assert body["channel"] == "C1"

    with respx.mock:
        respx.post("http://im.local/hook").mock(
            return_value=httpx.Response(500)
        )
        assert asyncio.run(send_im_reply(settings, generic)) is False
    with respx.mock:
        respx.post("http://im.local/hook").mock(
            side_effect=httpx.ConnectError("down")
        )
        assert asyncio.run(send_im_reply(settings, generic)) is False
    assert (
        asyncio.run(
            send_im_reply(Settings(_env_file=None), generic)
        )
        is False
    )


def test_reply_to_im_if_requested():
    settings = Settings(
        _env_file=None, im_reply_webhook_url="http://im.local/hook"
    )
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post("http://im.local/hook").mock(
            return_value=httpx.Response(200)
        )
        assert (
            asyncio.run(
                reply_to_im_if_requested(
                    settings,
                    {"question": "q"},
                    "run-x",
                    output={"answer": "a"},
                    error=None,
                    status="succeeded",
                )
            )
            is False
        )
        assert route.call_count == 0

        assert (
            asyncio.run(
                reply_to_im_if_requested(
                    settings,
                    {
                        "im_reply": {
                            "provider": "generic",
                            "conversation_id": "room-9",
                        }
                    },
                    "run-y",
                    output={"answer": "a"},
                    error=None,
                    status="succeeded",
                )
            )
            is True
        )
        assert route.call_count == 1
        body = json.loads(route.calls[0].request.content)
        assert body["run_id"] == "run-y"
        assert body["conversation_id"] == "room-9"
