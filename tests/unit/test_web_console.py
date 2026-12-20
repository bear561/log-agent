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
        assert 'src="./app.js"' in text
        assert "http://" not in text and "https://" not in text
        assert "<script>" not in text
        assert "style=" not in text

        js = client.get("/console/app.js")
        assert js.status_code == 200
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
            "X-Tenant-Id",
            "Authorization",
            "sessionStorage",
        ):
            assert route in script, route

        css = client.get("/console/styles.css")
        assert css.status_code == 200
        assert "text/css" in css.headers["content-type"]
        assert "prefers-color-scheme" in css.text
        assert "--accent" in css.text
        assert "url(" not in css.text

        redirect = client.get("/console", follow_redirects=False)
        assert redirect.status_code in (200, 307, 308)
        if redirect.status_code in (307, 308):
            assert redirect.headers["location"].endswith("/console/")
