"""Focused checks for local Cloudflare onboarding and member credential UX."""

import sqlite3
from pathlib import Path

import app_ui
import market_intelligence.cloudflare_client as cloudflare_client_module
from market_intelligence.cloudflare_client import CloudflareBridgeClient, read_legacy_admin_token


class _SyncService:
    def __init__(self):
        self.calls = []

    def trigger_async_sync(self, trigger_source):
        self.calls.append(trigger_source)
        return {"started": True}


class _RemotePoller:
    def __init__(self):
        self.reset_calls = 0

    def reset_remote_control_scope_state(self):
        self.reset_calls += 1


class _Client:
    def __init__(self):
        self.worker_url = app_ui.DEFAULT_WORKER_URL
        self.client_id = "device-test"
        self.api_token = "active-member-token"
        self.saved = None
        self.removed = False
        self.member_scopes = None

    def save_device_credentials(self, worker_url, api_token):
        self.saved = (worker_url, api_token)

    def remove_device_credentials(self):
        self.removed = True

    def get_public_config_summary(self):
        return {
            "worker_url": "https://app-video-scheduler.doctortphat.workers.dev",
            "token_configured": not self.removed,
            "managed_credential_configured": not self.removed,
            "credential_store_available": True,
        }

    def create_member_credential(self, member_id, label, scopes):
        self.member_scopes = scopes
        return {"token": "one-time-test-token", "credential": {"member_id": member_id}}

    def list_member_credentials(self):
        return {"credentials": []}

    def revoke_member_credential(self, credential_id):
        return {"credential_id": credential_id, "revoked_at": "now"}


class _Candidate:
    connection = {"authenticated": True, "connected": True, "market_read": True, "health": {"db_ok": True, "drive_ok": True}}
    closed = False

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        type(self).last_instance = self

    def check_connection(self):
        return self.connection

    def close(self):
        self.closed = True


def _runtime(monkeypatch):
    client = _Client()
    sync_service = _SyncService()
    remote_poller = _RemotePoller()
    sync_service.remote_poller = remote_poller
    monkeypatch.setattr(app_ui, "get_market_runtime", lambda: {
        "client": client,
        "sync_service": sync_service,
        "remote_poller": remote_poller,
    })
    return client, sync_service


def test_connect_checks_worker_before_saving_and_starts_market_sync(monkeypatch):
    client, sync = _runtime(monkeypatch)
    _Candidate.connection = {"authenticated": True, "connected": True, "market_read": True, "health": {"db_ok": True, "drive_ok": True}}
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _Candidate)

    response = app_ui.app.test_client().post(
        "/api/market/connect",
        json={"worker_url": "https://app-video-scheduler.doctortphat.workers.dev", "api_token": "member-secret"},
    )

    assert response.status_code == 200
    assert client.saved == ("https://app-video-scheduler.doctortphat.workers.dev", "member-secret")
    assert sync.calls == ["cloudflare_onboarding"]
    assert sync.remote_poller.reset_calls == 1
    assert b"member-secret" not in response.data


def test_connect_rejects_untrusted_worker_url_before_contacting_it(monkeypatch):
    client, _ = _runtime(monkeypatch)
    _Candidate.closed = False
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _Candidate)

    response = app_ui.app.test_client().post(
        "/api/market/connect",
        json={"worker_url": "https://example.invalid", "api_token": "member-secret"},
    )

    assert response.status_code == 400
    assert client.saved is None
    assert _Candidate.closed is False


def test_connect_allows_the_worker_url_from_existing_configuration(monkeypatch):
    client, _ = _runtime(monkeypatch)
    client.worker_url = "https://custom-worker.example.workers.dev"
    _Candidate.connection = {"authenticated": True, "connected": True, "market_read": True, "health": {"db_ok": True, "drive_ok": True}}
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _Candidate)

    response = app_ui.app.test_client().post(
        "/api/market/connect",
        json={"worker_url": client.worker_url, "api_token": "member-secret"},
    )

    assert response.status_code == 200
    assert client.saved == (client.worker_url, "member-secret")


def test_connect_rejects_missing_market_read_without_replacing_existing_credential(monkeypatch):
    client, sync = _runtime(monkeypatch)
    existing_credential = (app_ui.DEFAULT_WORKER_URL, "already-saved-member-token")
    client.saved = existing_credential
    _Candidate.closed = False
    _Candidate.connection = {
        "authenticated": True,
        "connected": False,
        "market_read": False,
        "status": "missing_market_read",
        "error": "Credential không có quyền đọc Market.",
    }
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _Candidate)

    response = app_ui.app.test_client().post(
        "/api/market/connect",
        json={"worker_url": app_ui.DEFAULT_WORKER_URL, "api_token": "remote-only-token"},
    )

    assert response.status_code == 403
    assert response.json["error"] == "Credential không có quyền đọc Market."
    assert client.saved == existing_credential
    assert client.removed is False
    assert sync.calls == []
    assert _Candidate.last_instance.closed is True


def test_connect_does_not_save_a_credential_worker_rejects(monkeypatch):
    client, sync = _runtime(monkeypatch)
    _Candidate.connection = {"authenticated": False, "connected": False, "status": "auth_failed", "error": "Unauthorized"}
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _Candidate)

    response = app_ui.app.test_client().post(
        "/api/market/connect",
        json={"worker_url": "https://app-video-scheduler.doctortphat.workers.dev", "api_token": "invalid-secret"},
    )

    assert response.status_code == 401
    assert client.saved is None
    assert sync.calls == []
    assert b"invalid-secret" not in response.data


def test_onboarding_admin_routes_are_loopback_only_and_member_token_is_one_time(monkeypatch):
    client, _ = _runtime(monkeypatch)
    _AdminClient.calls = []
    monkeypatch.setattr(app_ui, "read_legacy_admin_token", lambda _path: "legacy-admin-test-token")
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _AdminClient)
    test_client = app_ui.app.test_client()

    blocked = test_client.get("/api/market/member-credentials", headers={"Origin": "https://attacker.invalid"})
    assert blocked.status_code == 403

    issued = test_client.post(
        "/api/market/member-credentials",
        json={"member_id": "member@example.com", "scopes": ["market_read"]},
    )
    assert issued.status_code == 200
    assert issued.headers["Cache-Control"] == "no-store"
    assert issued.json["token"] == "one-time-test-token"
    assert _AdminClient.calls[0].member_scopes == ["market_read"]
    assert client.api_token == "active-member-token"

    revoked = test_client.post("/api/market/member-credentials/cred-1/revoke")
    assert revoked.status_code == 200
    assert revoked.json["credential_id"] == "cred-1"


class _AdminClient:
    calls = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.member_scopes = None
        type(self).calls.append(self)

    def list_member_credentials(self):
        return {"credentials": []}

    def create_member_credential(self, member_id, label, scopes):
        self.member_scopes = scopes
        return {"token": "one-time-test-token", "credential": {"member_id": member_id, "scopes": scopes}}

    def revoke_member_credential(self, credential_id):
        return {"credential_id": credential_id, "revoked_at": "now"}

    def close(self):
        self.closed = True


def test_member_management_uses_legacy_admin_token_not_active_member_credential(monkeypatch):
    device_client, _ = _runtime(monkeypatch)
    _AdminClient.calls = []
    monkeypatch.setattr(app_ui, "read_legacy_admin_token", lambda _path: "legacy-admin-test-token")
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _AdminClient)
    test_client = app_ui.app.test_client()

    listed = test_client.get("/api/market/member-credentials")
    issued = test_client.post(
        "/api/market/member-credentials",
        json={"member_id": "new-member", "scopes": ["market_read"]},
    )
    revoked = test_client.post("/api/market/member-credentials/cred-1/revoke")

    assert listed.status_code == issued.status_code == revoked.status_code == 200
    assert issued.json["token"] == "one-time-test-token"
    assert device_client.api_token == "active-member-token"
    assert len(_AdminClient.calls) == 3
    assert all(call.kwargs["api_token"] == "legacy-admin-test-token" for call in _AdminClient.calls)
    assert all(call.kwargs["api_token"] != device_client.api_token for call in _AdminClient.calls)
    assert all(call.kwargs["worker_url"] == device_client.worker_url for call in _AdminClient.calls)
    assert all(call.closed for call in _AdminClient.calls)


def test_member_management_reports_missing_legacy_admin_token_without_falling_back_to_member(monkeypatch):
    device_client, _ = _runtime(monkeypatch)
    monkeypatch.setattr(app_ui, "read_legacy_admin_token", lambda _path: "")
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _AdminClient)

    response = app_ui.app.test_client().get("/api/market/member-credentials")

    assert response.status_code == 503
    assert response.json["error"] == "Thiếu Legacy Admin Token (APP_VIDEO_API_TOKEN) trong Credential Manager, biến môi trường hoặc .env."
    assert device_client.api_token == "active-member-token"


def test_legacy_admin_token_resolution_uses_only_app_video_api_token(monkeypatch):
    monkeypatch.delenv("APP_VIDEO_API_TOKEN", raising=False)
    monkeypatch.setenv("CLOUDFLARE_APP_TOKEN", "member-from-process")
    monkeypatch.setattr(
        cloudflare_client_module,
        "_read_env_file_vars",
        lambda _path: {
            "APP_VIDEO_API_TOKEN": "admin-from-file",
            "CLOUDFLARE_APP_TOKEN": "member-from-file",
        },
    )
    monkeypatch.setattr(
        cloudflare_client_module.windows_credentials,
        "read_cloudflare_credentials",
        lambda: {"worker_url": app_ui.DEFAULT_WORKER_URL, "api_token": "member-from-credential-manager"},
    )
    monkeypatch.setattr(cloudflare_client_module.windows_credentials, "read_legacy_admin_credentials", lambda: None)

    assert read_legacy_admin_token("mocked.env") == "admin-from-file"
    monkeypatch.setenv("APP_VIDEO_API_TOKEN", "admin-from-process")
    assert read_legacy_admin_token("mocked.env") == "admin-from-process"
    monkeypatch.delenv("APP_VIDEO_API_TOKEN", raising=False)
    monkeypatch.setattr(cloudflare_client_module, "_read_env_file_vars", lambda _path: {"CLOUDFLARE_APP_TOKEN": "member-from-file"})
    assert read_legacy_admin_token("mocked.env") == ""


def test_legacy_admin_credential_manager_precedes_env_without_using_member_token(monkeypatch):
    monkeypatch.setenv("APP_VIDEO_API_TOKEN", "admin-from-process")
    monkeypatch.setattr(
        cloudflare_client_module.windows_credentials,
        "read_legacy_admin_credentials",
        lambda: {"worker_url": app_ui.DEFAULT_WORKER_URL, "api_token": "admin-from-credential-manager"},
    )
    monkeypatch.setattr(cloudflare_client_module.windows_credentials, "is_available", lambda: True)

    assert read_legacy_admin_token("mocked.env") == "admin-from-credential-manager"
    status = cloudflare_client_module.legacy_admin_credential_status("mocked.env")
    assert status["source"] == "windows_credential_manager"
    assert status["managed_credential_configured"] is True
    assert "api_token" not in status


def test_local_admin_credential_crud_preserves_existing_token_on_failed_update(monkeypatch):
    _runtime(monkeypatch)
    saved = {"api_token": "existing-admin-token"}
    monkeypatch.delenv("APP_VIDEO_API_TOKEN", raising=False)
    monkeypatch.setattr(cloudflare_client_module, "_read_env_file_vars", lambda _path: {})
    monkeypatch.setattr(app_ui.windows_credentials, "is_available", lambda: True)
    monkeypatch.setattr(
        app_ui.windows_credentials,
        "read_legacy_admin_credentials",
        lambda: {"worker_url": app_ui.DEFAULT_WORKER_URL, "api_token": saved["api_token"]} if saved["api_token"] else None,
    )
    monkeypatch.setattr(app_ui.windows_credentials, "save_legacy_admin_credentials", lambda _url, token: saved.update(api_token=token))
    monkeypatch.setattr(app_ui.windows_credentials, "delete_legacy_admin_credentials", lambda: saved.update(api_token=""))

    class Candidate(_AdminClient):
        def list_member_credentials(self):
            if self.kwargs["api_token"] == "rejected-admin-token":
                raise RuntimeError("list_member_credentials failed HTTP 403")
            return super().list_member_credentials()

    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", Candidate)
    client = app_ui.app.test_client()

    initial = client.get("/api/market/admin-credential")
    assert initial.status_code == 200
    assert initial.json["credential"]["managed_credential_configured"] is True
    assert b"existing-admin-token" not in initial.data

    rejected = client.put("/api/market/admin-credential", json={"api_token": "rejected-admin-token"})
    assert rejected.status_code == 403
    assert saved["api_token"] == "existing-admin-token"
    assert b"rejected-admin-token" not in rejected.data

    updated = client.put("/api/market/admin-credential", json={"api_token": "replacement-admin-token"})
    assert updated.status_code == 200
    assert saved["api_token"] == "replacement-admin-token"
    assert b"replacement-admin-token" not in updated.data

    deleted = client.delete("/api/market/admin-credential")
    assert deleted.status_code == 200
    assert saved["api_token"] == ""
    assert deleted.json["credential"]["configured"] is False


def test_admin_token_input_is_hidden_by_default_and_admin_routes_are_loopback_only():
    source = Path(app_ui.__file__).read_text(encoding="utf-8")
    assert "showCloudflareAdminToken: false" in source
    assert ":type=\"showCloudflareAdminToken ? 'text' : 'password'\"" in source
    assert app_ui.app.test_client().get(
        "/api/market/admin-credential", headers={"Origin": "https://attacker.invalid"}
    ).status_code == 403


def test_member_admin_auth_errors_are_specific_and_never_include_credentials():
    with app_ui.app.app_context():
        unauthorized, unauthorized_status = app_ui._member_admin_error_response(RuntimeError("operation failed: HTTP 401"))
        forbidden, forbidden_status = app_ui._member_admin_error_response(RuntimeError("operation failed: HTTP 403"))

    assert unauthorized_status == 401
    assert "APP_VIDEO_API_TOKEN" in unauthorized.get_json()["error"]
    assert forbidden_status == 403
    assert "APP_VIDEO_API_TOKEN" in forbidden.get_json()["error"]
    assert "operation failed" not in unauthorized.get_json()["error"]
    assert "operation failed" not in forbidden.get_json()["error"]


def test_member_credential_scope_form_resets_to_default_permissions():
    source = open(app_ui.__file__, encoding="utf-8").read()
    assert "cloudflareMemberScopes: ['market_read']," in source
    assert "this.cloudflareMemberScopes = ['market_read'];" in source
    assert "this.cloudflareMemberScopes = ['market_read', 'market_write', 'remote_control', 'reup_read', 'reup_write'];" not in source
    assert "Đồng bộ Market (thiếu remote_control)" in source


class _Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.ok = 200 <= status_code < 400
        self.payload = payload

    def json(self):
        return self.payload


class _SequenceSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)

    def close(self):
        pass


def _connection_client(monkeypatch, market_response):
    monkeypatch.setattr("market_intelligence.cloudflare_client.windows_credentials.read_cloudflare_credentials", lambda: None)
    session = _SequenceSession([
        _Response(200, {"ok": True, "db_ok": True, "drive_ok": True}),
        market_response,
    ])
    client = CloudflareBridgeClient(
        worker_url=app_ui.DEFAULT_WORKER_URL,
        api_token="test-member-token",
        env_path="missing-test.env",
        session=session,
        heartbeat_session=_SequenceSession([]),
    )
    return client, session


def test_check_connection_requires_market_read_and_uses_a_small_read_only_query(monkeypatch):
    client, session = _connection_client(monkeypatch, _Response(200, {"ok": True, "files": []}))
    try:
        result = client.check_connection()
    finally:
        client.close()

    assert result["authenticated"] is True
    assert result["market_read"] is True
    assert result["connected"] is True
    assert [call["url"].rsplit("/", 2)[-2:] for call in session.calls] == [
        ["app", "health"],
        ["market", "files"],
    ]
    assert session.calls[1]["params"] == {"limit": 1, "max_pages": 1}


def test_check_connection_identifies_missing_market_read_scope(monkeypatch):
    client, _ = _connection_client(
        monkeypatch,
        _Response(403, {"ok": False, "required_scope": "market_read"}),
    )
    try:
        result = client.check_connection()
    finally:
        client.close()

    assert result["authenticated"] is True
    assert result["market_read"] is False
    assert result["status"] == "missing_market_read"
    assert result["error"] == "Credential không có quyền đọc Market."


def test_check_connection_rejects_a_revoked_token_before_market_read(monkeypatch):
    monkeypatch.setattr("market_intelligence.cloudflare_client.windows_credentials.read_cloudflare_credentials", lambda: None)
    session = _SequenceSession([_Response(401, {"ok": False, "error": "Unauthorized"})])
    client = CloudflareBridgeClient(
        worker_url=app_ui.DEFAULT_WORKER_URL,
        api_token="revoked-test-token",
        env_path="missing-test.env",
        session=session,
        heartbeat_session=_SequenceSession([]),
    )
    try:
        result = client.check_connection()
    finally:
        client.close()

    assert result["authenticated"] is False
    assert result["market_read"] is False
    assert len(session.calls) == 1


def test_member_credentials_migration_is_additive_and_idempotent():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE market_posts (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
    db.execute("INSERT INTO market_posts VALUES ('existing-post', 'preserve me')")
    migration = (Path(__file__).resolve().parents[1] / "cloudflare-worker" / "migrations" / "0006_app_member_credentials.sql").read_text(encoding="utf-8")

    db.executescript(migration)
    db.executescript(migration)

    assert db.execute("SELECT id, body FROM market_posts").fetchall() == [("existing-post", "preserve me")]
    assert db.execute("SELECT COUNT(*) FROM app_member_credentials").fetchone() == (0,)
    indexes = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"idx_app_member_credentials_member", "idx_app_member_credentials_active_hash"} <= indexes
