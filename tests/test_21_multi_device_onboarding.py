"""Focused checks for local Cloudflare onboarding and member credential UX."""

import app_ui


class _SyncService:
    def __init__(self):
        self.calls = []

    def trigger_async_sync(self, trigger_source):
        self.calls.append(trigger_source)
        return {"started": True}


class _Client:
    def __init__(self):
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
    connection = {"authenticated": True, "connected": True, "health": {"db_ok": True, "drive_ok": True}}
    closed = False

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def check_connection(self):
        return self.connection

    def close(self):
        self.closed = True


def _runtime(monkeypatch):
    client = _Client()
    sync_service = _SyncService()
    monkeypatch.setattr(app_ui, "get_market_runtime", lambda: {"client": client, "sync_service": sync_service})
    return client, sync_service


def test_connect_checks_worker_before_saving_and_starts_market_sync(monkeypatch):
    client, sync = _runtime(monkeypatch)
    _Candidate.connection = {"authenticated": True, "connected": True, "health": {"db_ok": True, "drive_ok": True}}
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _Candidate)

    response = app_ui.app.test_client().post(
        "/api/market/connect",
        json={"worker_url": "https://app-video-scheduler.doctortphat.workers.dev", "api_token": "member-secret"},
    )

    assert response.status_code == 200
    assert client.saved == ("https://app-video-scheduler.doctortphat.workers.dev", "member-secret")
    assert sync.calls == ["cloudflare_onboarding"]
    assert b"member-secret" not in response.data


def test_connect_rejects_untrusted_worker_url_before_contacting_it(monkeypatch):
    client, _ = _runtime(monkeypatch)
    _Candidate.closed = False
    monkeypatch.setattr(app_ui, "CloudflareBridgeClient", _Candidate)

    response = app_ui.app.test_client().post(
        "/api/market/connect",
        json={"worker_url": "https://example.invalid/collect", "api_token": "member-secret"},
    )

    assert response.status_code == 400
    assert client.saved is None
    assert _Candidate.closed is False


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
    assert client.member_scopes == ["market_read"]

    revoked = test_client.post("/api/market/member-credentials/cred-1/revoke")
    assert revoked.status_code == 200
    assert revoked.json["credential_id"] == "cred-1"
