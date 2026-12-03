import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))


def test_no_5173_references_in_app_ui_and_server():
    app_ui_text = (ROOT / "app_ui.py").read_text(encoding="utf-8")
    assert "5173" not in app_ui_text, "app_ui.py must not reference port 5173"
    assert "/static/js/autopub_mixin.js" in app_ui_text

    ctrl_text = (ROOT / "server" / "src" / "social-account" / "social-account.controller.ts").read_text(encoding="utf-8")
    assert "5173" not in ctrl_text
    assert "http://localhost:5000" in ctrl_text


def test_autopub_unified_subtabs_and_routes():
    import app_ui

    client = app_ui.app.test_client()
    r_js = client.get("/static/js/autopub_mixin.js")
    assert r_js.status_code == 200
    assert b"AutopubMixin" in r_js.data
    r_js.close()

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    for subtab in ("overview", "create", "accounts", "content", "media", "calendar", "queue", "history", "settings"):
        assert f"autopub.subtab === '{subtab}'" in html

    # /accounts OAuth landing route redirects cleanly to port 5000 tab
    r_acc = client.get("/accounts?status=success&platform=facebook", follow_redirects=False)
    assert r_acc.status_code == 302
    loc = r_acc.headers.get("Location", "")
    assert "tab=autopub" in loc
    assert "subtab=accounts" in loc
    assert "status=success" in loc
    assert "platform=facebook" in loc


def test_autopub_proxy_attaches_demo_user_id_header(monkeypatch):
    import autopub_proxy
    import app_ui

    captured = {}

    class FakeResp:
        status_code = 200
        content = b'{"ok":true}'
        headers = {"Content-Type": "application/json"}

    def fake_request(**kwargs):
        captured.update(kwargs)
        return FakeResp()

    monkeypatch.setattr(autopub_proxy.requests, "request", fake_request)

    client = app_ui.app.test_client()
    r = client.get("/api/autopub/proxy/social-accounts/facebook/connect")
    assert r.status_code == 200
    assert captured["url"].endswith("/social-accounts/facebook/connect")
    assert captured["headers"].get("x-user-id") == autopub_proxy.DEFAULT_USER_ID
