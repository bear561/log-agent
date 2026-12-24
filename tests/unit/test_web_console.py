# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_web_console.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7a Web 控制台测试：静态资源、CSP、无内联/外链与关键 API 调用
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from logagent.api.app import create_app


def test_console_assets_csp_and_api_usage():
    app = create_app()
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert root.json()["console"] == "/console/"

        html = client.get("/console/")
        assert html.status_code == 200
        text = html.text
        assert "logagent 控制台" in text
        assert "Content-Security-Policy" in text
        assert "script-src 'self'" in text
        assert 'src="./app.js' in text
        assert html.headers.get("cache-control") == "no-cache"
        assert "http://" not in text and "https://" not in text
        assert "<script>" not in text
        assert "style=" not in text
        for marker in (
            'id="tab-runbooks"',
            'data-view="runbooks"',
            'id="view-runbooks"',
            'id="runbook-list"',
            'id="runbook-form"',
            'id="runbook-name"',
            'id="runbook-content"',
            'id="runbook-save"',
            'id="runbook-delete"',
            'id="tab-admin"',
            'id="view-admin"',
            'id="admin-pane-sources"',
            'id="admin-pane-services"',
            'id="admin-pane-repos"',
            'id="source-form"',
            'id="source-list"',
            'id="source-test"',
            'id="service-form"',
            'id="service-list"',
            'id="service-repos"',
            'id="service-deploys"',
            'id="service-log-sources"',
            'id="chat-services"',
            'id="chat-services-hint"',
            'id="repo-list"',
            'id="runbook-dirty"',
            'id="source-dirty"',
            'id="service-dirty"',
            'class="view-head"',
            "测试连接不会保存配置",
            "有未保存修改",
        ):
            assert marker in text, marker

        js = client.get("/console/app.js")
        assert js.status_code == 200
        assert js.headers.get("cache-control") == "no-cache"
        assert "javascript" in js.headers["content-type"]
        script = js.text
        assert "innerHTML" not in script
        assert "textContent" in script
        assert "eval(" not in script
        assert "http://" not in script and "https://" not in script
        for route in (
            "/v1/incidents",
            "/v1/incidents/${encodeURIComponent(incidentId)}/feedback",
            "/v1/incidents/${encodeURIComponent(incidentId)}/analyze",
            "/v1/incidents/${encodeURIComponent(incidentId)}/review",
            "/v1/chat",
            "/v1/catalog/services",
            "/v1/knowledge/runbooks",
            "/v1/knowledge/runbooks/${encodeURIComponent(name)}",
            "/v1/admin/sources",
            "/v1/admin/sources/test",
            "/v1/admin/services",
            "/v1/admin/repos",
            "/v1/repos/${encodeURIComponent(repoId)}/index",
            "X-Tenant-Id",
            "Authorization",
            "sessionStorage",
        ):
            assert route in script, route
        for marker in (
            "RUNBOOK_NAME_RE",
            "loadRunbooks",
            "renderRunbookList",
            "selectRunbook",
            "saveRunbook",
            "deleteRunbook",
            'method: "PUT"',
            'method: "DELETE"',
            "TextEncoder",
            "loadAdminSources",
            "saveAdminSource",
            "testAdminSource",
            "loadAdminServices",
            "saveAdminService",
            "loadAdminRepos",
            "triggerRepoIndex",
            "loadChatServices",
            "renderChatServices",
            "selectedChatServices",
            "switchAdminPane",
            "setDirty",
            'addEventListener(key.slice(2).toLowerCase()',
            "该运行未保存证据详情（旧记录）",
            "run.evidence",
        ):
            assert marker in script, marker

        css = client.get("/console/styles.css")
        assert css.status_code == 200
        assert "text/css" in css.headers["content-type"]
        assert "prefers-color-scheme" in css.text
        assert "--accent" in css.text
        assert "url(" not in css.text
        for style in (".subtab", ".subform-row", ".repo-card", ".service-chip"):
            assert style in css.text, style

        redirect = client.get("/console", follow_redirects=False)
        assert redirect.status_code in (200, 307, 308)
        if redirect.status_code in (307, 308):
            assert redirect.headers["location"].endswith("/console/")
