# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_audit.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 审计写入测试：租户、动作、资源与详情
"""

from logagent.observability.audit import record_audit


def test_record_audit_writes_tenant_scoped_entry(session_factory):
    with session_factory() as session:
        entry = record_audit(
            session,
            tenant_id="t1",
            actor="webhook",
            action="incident.created",
            resource_type="incident",
            resource_id="i1",
            detail={"fingerprint": "f"},
            ip="127.0.0.1",
        )
        session.commit()
        assert entry.id
        assert entry.tenant_id == "t1"
        assert entry.action == "incident.created"
        assert entry.detail == {"fingerprint": "f"}