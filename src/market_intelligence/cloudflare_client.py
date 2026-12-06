"""
Authenticated Cloudflare Worker Bridge Client for App_Video.

Communicates exclusively with the Cloudflare Worker (`app-video-scheduler`)
over HTTPS using Bearer token authentication. Never stores Google Service
Account keys locally and never logs raw secrets.
"""

import os
import getpass
import re
import socket
import threading
import time
from typing import Any, Dict, Optional, Tuple
import requests

from . import windows_credentials


DEFAULT_WORKER_URL = "https://app-video-scheduler.doctortphat.workers.dev"
DEFAULT_CLIENT_ID = "app-video-desktop"
DEFAULT_MUSE_WEB_URL = "https://muse.ai/"


class StaleClaimConflictError(RuntimeError):
    """Raised when the Worker rejects completion due to stale claim ownership, attempt, or expired lease (HTTP 409)."""


class MissingAppScopeError(RuntimeError):
    """Raised when the Worker explicitly rejects a request for a missing App_Video scope."""

    def __init__(self, required_scope: str, operation: str):
        self.required_scope = required_scope
        super().__init__(f"{operation} requires the {required_scope} scope")


def mask_secret(value: Optional[str]) -> str:
    """Safely mask secret tokens for UI display or logs."""
    if not value:
        return "<not_configured>"
    s = str(value).strip()
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]}"


def _read_env_file_vars(env_path: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not env_path or not os.path.exists(env_path):
        return out
    try:
        with open(env_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, _, v = s.partition("=")
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _legacy_admin_token_and_source(env_path: Optional[str] = None) -> Tuple[str, str]:
    """Resolve the separate admin credential before the legacy environment fallback."""
    default_env = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        ".env",
    )
    if env_path is None:
        env_path = default_env
    if os.path.abspath(env_path) == os.path.abspath(default_env):
        try:
            import supabase_store
            if supabase_store.is_configured():
                vault_tok = supabase_store.get_vault_item("app_video_api_token", "").strip()
                if vault_tok:
                    return vault_tok, "supabase_vault"
        except Exception:
            pass
    try:
        managed = windows_credentials.read_legacy_admin_credentials() or {}
    except Exception:
        managed = {}
    managed_token = str(managed.get("api_token") or "").strip()
    if managed_token:
        return managed_token, "windows_credential_manager"
    process_token = str(os.environ.get("APP_VIDEO_API_TOKEN") or "").strip()
    if process_token:
        return process_token, "environment"
    env_vars = _read_env_file_vars(env_path)
    file_token = str(env_vars.get("APP_VIDEO_API_TOKEN") or "").strip()
    return (file_token, "env_file") if file_token else ("", "unconfigured")


def read_legacy_admin_token(env_path: Optional[str] = None) -> str:
    """Read the admin token without using member or CLOUDFLARE_APP_TOKEN credentials."""
    return _legacy_admin_token_and_source(env_path)[0]


def legacy_admin_credential_status(env_path: Optional[str] = None) -> Dict[str, Any]:
    """Return configuration state for the UI without exposing the token."""
    token, source = _legacy_admin_token_and_source(env_path)
    return {
        "configured": bool(token),
        "source": source,
        "managed_credential_configured": source == "windows_credential_manager",
        "credential_store_available": windows_credentials.is_available(),
    }


def _default_client_id() -> str:
    """Give each local Windows user/device a stable Worker claim identity."""
    user = re.sub(r"[^A-Za-z0-9_-]+", "-", getpass.getuser()).strip("-") or "user"
    host = re.sub(r"[^A-Za-z0-9_-]+", "-", socket.gethostname()).strip("-") or "device"
    return f"app-video-{user}-{host}"[:64]


class CloudflareBridgeClient:
    """Authenticated HTTP client for App_Video <-> Cloudflare Worker API."""

    def __init__(
        self,
        worker_url: Optional[str] = None,
        api_token: Optional[str] = None,
        client_id: Optional[str] = None,
        env_path: Optional[str] = None,
        timeout_sec: Any = (10.0, 45.0),
        heartbeat_timeout_sec: Any = (5.0, 10.0),
        session: Optional[requests.Session] = None,
        heartbeat_session: Optional[requests.Session] = None,
    ):
        if env_path is None:
            base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            env_path = os.path.join(base_dir, ".env")
        self.env_path = env_path
        self.timeout_sec = timeout_sec
        self.heartbeat_timeout_sec = heartbeat_timeout_sec
        self._session = session or requests.Session()
        self._heartbeat_session = heartbeat_session or requests.Session()
        self._http_lock = threading.RLock()
        self._heartbeat_lock = threading.RLock()
        self._cfg_lock = threading.RLock()
        self._explicit_url = worker_url
        self._explicit_token = api_token
        self._explicit_client_id = client_id
        self._has_explicit_env_path = env_path != os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            ".env",
        )
        self.reload_config()

    def close(self):
        for sess in (getattr(self, "_session", None), getattr(self, "_heartbeat_session", None)):
            if sess is not None:
                try:
                    sess.close()
                except Exception:
                    pass

    def _vault_items_if_default(self) -> Dict[str, str]:
        if getattr(self, "_has_explicit_env_path", False):
            return {}
        try:
            import supabase_store
            if supabase_store.is_configured():
                return supabase_store.get_all_vault_items()
        except Exception:
            pass
        return {}

    def reload_config(self):
        with self._cfg_lock:
            env_vars = _read_env_file_vars(self.env_path)
            vault_vars = self._vault_items_if_default()
            try:
                managed_credentials = windows_credentials.read_cloudflare_credentials() or {}
            except Exception:
                managed_credentials = {}
            self.worker_url = (
                self._explicit_url
                or vault_vars.get("cloudflare_worker_url")
                or managed_credentials.get("worker_url")
                or os.environ.get("CLOUDFLARE_WORKER_URL")
                or env_vars.get("CLOUDFLARE_WORKER_URL")
                or DEFAULT_WORKER_URL
            ).rstrip("/")
            legacy_token = (
                vault_vars.get("app_video_api_token")
                or os.environ.get("CLOUDFLARE_APP_TOKEN")
                or env_vars.get("CLOUDFLARE_APP_TOKEN")
                or os.environ.get("APP_VIDEO_API_TOKEN")
                or env_vars.get("APP_VIDEO_API_TOKEN")
                or ""
            ).strip()
            if self._explicit_token is not None:
                self.api_token = str(self._explicit_token).strip()
                self.api_token_source = "explicit"
            elif vault_vars.get("cloudflare_member_token"):
                self.api_token = str(vault_vars["cloudflare_member_token"]).strip()
                self.api_token_source = "supabase_vault"
            elif managed_credentials.get("api_token"):
                self.api_token = str(managed_credentials["api_token"]).strip()
                self.api_token_source = "windows_credential_manager"
            else:
                self.api_token = legacy_token
                if vault_vars.get("app_video_api_token"):
                    self.api_token_source = "supabase_vault"
                elif os.environ.get("CLOUDFLARE_APP_TOKEN") or os.environ.get("APP_VIDEO_API_TOKEN"):
                    self.api_token_source = "environment"
                elif env_vars.get("CLOUDFLARE_APP_TOKEN") or env_vars.get("APP_VIDEO_API_TOKEN"):
                    self.api_token_source = "env_file"
                else:
                    self.api_token_source = "unconfigured"
            configured_client_id = (
                self._explicit_client_id
                or os.environ.get("CLOUDFLARE_CLIENT_ID")
                or env_vars.get("CLOUDFLARE_CLIENT_ID")
                or ""
            ).strip()
            self.client_id = configured_client_id if configured_client_id and configured_client_id != DEFAULT_CLIENT_ID else _default_client_id()
            raw_muse_url = (
                vault_vars.get("muse_web_url")
                or os.environ.get("MUSE_WEB_URL")
                or env_vars.get("MUSE_WEB_URL")
                or DEFAULT_MUSE_WEB_URL
            ).strip()
            if not raw_muse_url.startswith(("http://", "https://")):
                raw_muse_url = DEFAULT_MUSE_WEB_URL
            self.muse_web_url = raw_muse_url

    def is_configured(self) -> bool:
        with self._cfg_lock:
            return bool(self.worker_url and self.api_token)

    def get_public_config_summary(self) -> Dict[str, Any]:
        with self._cfg_lock:
            return {
                "worker_url": self.worker_url,
                "client_id": self.client_id,
                "token_configured": bool(self.api_token),
                "token_masked": mask_secret(self.api_token),
                "auth_source": getattr(self, "api_token_source", "unconfigured"),
                "managed_credential_configured": getattr(self, "api_token_source", "") == "windows_credential_manager",
                "credential_store_available": windows_credentials.is_available(),
                "muse_web_url": getattr(self, "muse_web_url", DEFAULT_MUSE_WEB_URL),
            }

    def save_device_credentials(self, worker_url: str, api_token: str) -> None:
        saved_cloud = False
        if not getattr(self, "_has_explicit_env_path", False):
            try:
                import supabase_store
                if supabase_store.is_configured():
                    supabase_store.set_vault_item("cloudflare_worker_url", (worker_url or "").strip().rstrip("/"))
                    supabase_store.set_vault_item("cloudflare_member_token", (api_token or "").strip())
                    saved_cloud = True
            except Exception:
                saved_cloud = False
        if not saved_cloud:
            windows_credentials.save_cloudflare_credentials(worker_url, api_token)
        self._explicit_url = None
        self._explicit_token = None
        self.reload_config()

    def remove_device_credentials(self) -> bool:
        removed_cloud = False
        if not getattr(self, "_has_explicit_env_path", False):
            try:
                import supabase_store
                if supabase_store.is_configured():
                    supabase_store.delete_vault_item("cloudflare_member_token")
                    supabase_store.delete_vault_item("cloudflare_worker_url")
                    removed_cloud = True
            except Exception:
                pass
        removed_win = windows_credentials.delete_cloudflare_credentials()
        self.reload_config()
        return bool(removed_cloud or removed_win)

    def _headers(self) -> Dict[str, str]:
        with self._cfg_lock:
            return {
                "Authorization": f"Bearer {self.api_token}",
                "X-App-Client-Id": self.client_id,
                "Accept": "application/json",
                "User-Agent": "AppVideo-BridgeClient/2.4",
            }

    @staticmethod
    def _safe_worker_error(resp: requests.Response, operation: str) -> str:
        try:
            body = resp.json()
            detail = str(body.get("error") or "").strip() if isinstance(body, dict) else ""
        except Exception:
            detail = ""
        suffix = f" ({detail[:200]})" if detail else ""
        return f"{operation} failed: HTTP {resp.status_code}{suffix}"

    @staticmethod
    def _raise_missing_scope(resp: requests.Response, operation: str) -> None:
        if resp.status_code != 403:
            return
        try:
            body = resp.json()
        except Exception:
            return
        required_scope = str(body.get("required_scope") or "").strip() if isinstance(body, dict) else ""
        if required_scope:
            raise MissingAppScopeError(required_scope, operation)

    def _request_with_retry(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        max_attempts: int = 3,
        use_heartbeat_session: bool = False,
        timeout_override: Any = None,
    ) -> requests.Response:
        with self._cfg_lock:
            if not (self.worker_url and self.api_token):
                raise RuntimeError("Missing Cloudflare app credential (unconfigured)")
            url = f"{self.worker_url}{path}"
            headers = {
                "Authorization": f"Bearer {self.api_token}",
                "X-App-Client-Id": self.client_id,
                "Accept": "application/json",
                "User-Agent": "AppVideo-BridgeClient/2.4",
            }

        target_session = self._heartbeat_session if use_heartbeat_session else self._session
        target_lock = self._heartbeat_lock if use_heartbeat_session else self._http_lock
        req_timeout = timeout_override if timeout_override is not None else self.timeout_sec
        last_exc: Optional[Exception] = None

        for attempt in range(1, max_attempts + 1):
            try:
                with target_lock:
                    resp = target_session.request(
                        method=method,
                        url=url,
                        headers=headers,
                        params=params,
                        json=json_body,
                        timeout=req_timeout,
                    )
                if resp.status_code in (502, 503, 504) and attempt < max_attempts:
                    time.sleep(0.4 * attempt)
                    continue
                return resp
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < max_attempts:
                    time.sleep(0.4 * attempt)
                    continue
                raise RuntimeError(f"Network error contacting Cloudflare Worker: {type(exc).__name__}") from exc

        raise RuntimeError(f"Cloudflare request failed: {last_exc}")

    def check_connection(self) -> Dict[str, Any]:
        self.reload_config()
        if not self.is_configured():
            return {
                "configured": False,
                "connected": False,
                "authenticated": False,
                "market_read": False,
                "status": "unconfigured",
                "error": "Thiếu credential Cloudflare trong Windows Credential Manager, .env hoặc biến môi trường; hãy thiết lập kết nối trong App_Video.",
            }
        try:
            resp = self._request_with_retry("GET", "/api/app/health", max_attempts=2)
            if resp.status_code in (401, 403):
                return {
                    "configured": True,
                    "connected": False,
                    "authenticated": False,
                    "market_read": False,
                    "status": "auth_failed",
                    "status_code": resp.status_code,
                    "error": f"Xác thực Bearer token thất bại (HTTP {resp.status_code}).",
                }
            if not resp.ok:
                try:
                    body = resp.json()
                    worker_error = str(body.get("error") or "").strip() if isinstance(body, dict) else ""
                except Exception:
                    worker_error = ""
                return {
                    "configured": True,
                    "connected": False,
                    "authenticated": False,
                    "market_read": False,
                    "status": "error",
                    "status_code": resp.status_code,
                    "error": f"Worker trả về HTTP {resp.status_code}" + (f": {worker_error[:200]}" if worker_error else "."),
                }
            data = resp.json()
            healthy = bool(data.get("ok", True))
        except Exception as exc:
            return {
                "configured": True,
                "connected": False,
                "authenticated": False,
                "status": "unreachable",
                "error": str(exc),
            }

        try:
            market_resp = self._request_with_retry(
                "GET",
                "/api/app/market/files",
                params={"limit": 1, "max_pages": 1},
                max_attempts=1,
            )
        except Exception as exc:
            return {
                "configured": True,
                "connected": False,
                "authenticated": True,
                "market_read": False,
                "status": "market_read_error",
                "status_code": None,
                "health": data,
                "error": f"Không thể kiểm tra quyền đọc Market: {type(exc).__name__}.",
            }

        if market_resp.status_code == 401:
            return {
                "configured": True,
                "connected": False,
                "authenticated": False,
                "market_read": False,
                "status": "auth_failed",
                "status_code": market_resp.status_code,
                "health": data,
                "error": "Xác thực Bearer token thất bại (HTTP 401).",
            }
        if market_resp.status_code == 403:
            try:
                market_error = market_resp.json()
            except Exception:
                market_error = {}
            required_scope = market_error.get("required_scope") if isinstance(market_error, dict) else None
            if required_scope == "market_read":
                return {
                    "configured": True,
                    "connected": False,
                    "authenticated": True,
                    "market_read": False,
                    "status": "missing_market_read",
                    "status_code": market_resp.status_code,
                    "health": data,
                    "error": "Credential không có quyền đọc Market.",
                }

        if not market_resp.ok:
            try:
                market_error = market_resp.json()
                worker_error = str(market_error.get("error") or "").strip() if isinstance(market_error, dict) else ""
            except Exception:
                worker_error = ""
            return {
                "configured": True,
                "connected": False,
                "authenticated": True,
                "market_read": False,
                "status": "market_read_error",
                "status_code": market_resp.status_code,
                "health": data,
                "error": f"Worker không xác nhận được quyền đọc Market (HTTP {market_resp.status_code})" + (f": {worker_error[:200]}" if worker_error else "."),
            }

        try:
            market_data = market_resp.json()
        except Exception:
            market_data = None
        if not isinstance(market_data, dict) or not market_data.get("ok", True):
            return {
                "configured": True,
                "connected": False,
                "authenticated": True,
                "market_read": False,
                "status": "market_read_error",
                "status_code": market_resp.status_code,
                "health": data,
                "error": "Worker không xác nhận được quyền đọc Market.",
            }

        return {
            "configured": True,
            "connected": healthy,
            "authenticated": True,
            "market_read": True,
            "status": "connected" if healthy else "degraded",
            "status_code": market_resp.status_code,
            "health": data,
            "error": None if healthy else "Worker đã xác thực credential và đọc được Market, nhưng D1 hoặc Drive health đang degraded.",
        }

    def create_member_credential(self, member_id: str, label: str = "", scopes: Optional[list] = None) -> Dict[str, Any]:
        resp = self._request_with_retry(
            "POST",
            "/api/app/member-credentials",
            json_body={"member_id": member_id, "label": label, "scopes": scopes},
            max_attempts=1,
        )
        if not resp.ok:
            raise RuntimeError(self._safe_worker_error(resp, "create_member_credential"))
        return resp.json()

    def list_member_credentials(self) -> Dict[str, Any]:
        resp = self._request_with_retry("GET", "/api/app/member-credentials", max_attempts=1)
        if not resp.ok:
            raise RuntimeError(self._safe_worker_error(resp, "list_member_credentials"))
        return resp.json()

    def revoke_member_credential(self, credential_id: str) -> Dict[str, Any]:
        resp = self._request_with_retry(
            "POST",
            f"/api/app/member-credentials/{credential_id}/revoke",
            json_body={},
            max_attempts=1,
        )
        if not resp.ok:
            raise RuntimeError(self._safe_worker_error(resp, "revoke_member_credential"))
        return resp.json()

    def _list_scoped_files(
        self,
        endpoint: str,
        *,
        cursor: Optional[str] = None,
        limit: int = 50,
        page_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"limit": max(1, min(int(limit), 100))}
        if cursor:
            params["cursor"] = cursor
        if page_token:
            params["page_token"] = page_token
        resp = self._request_with_retry("GET", endpoint, params=params)
        if not resp.ok:
            raise RuntimeError(f"{endpoint} failed: HTTP {resp.status_code}")
        data = resp.json()
        if not data.get("ok", True):
            raise RuntimeError(data.get("error", f"Unknown error listing {endpoint}"))
        return data

    def _download_scoped_file(self, endpoint_prefix: str, file_id: str) -> Tuple[bytes, Dict[str, str]]:
        resp = self._request_with_retry("GET", f"{endpoint_prefix}/{file_id}")
        if not resp.ok:
            raise RuntimeError(f"{endpoint_prefix}/{file_id} failed: HTTP {resp.status_code}")
        headers_meta = {
            "file_id": resp.headers.get("X-Drive-File-Id", file_id),
            "file_name": resp.headers.get("X-Drive-File-Name", ""),
            "modified_time": resp.headers.get("X-Drive-Modified-Time", ""),
            "md5_checksum": resp.headers.get("X-Drive-Md5", ""),
        }
        return resp.content, headers_meta

    def list_market_files(
        self,
        cursor: Optional[str] = None,
        limit: int = 50,
        page_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._list_scoped_files("/api/app/market/files", cursor=cursor, limit=limit, page_token=page_token)

    def download_market_file(self, file_id: str) -> Tuple[bytes, Dict[str, str]]:
        return self._download_scoped_file("/api/app/market/files", file_id)

    def list_reup_files(
        self,
        cursor: Optional[str] = None,
        limit: int = 50,
        page_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._list_scoped_files("/api/app/reup/files", cursor=cursor, limit=limit, page_token=page_token)

    def download_reup_file(self, file_id: str) -> Tuple[bytes, Dict[str, str]]:
        return self._download_scoped_file("/api/app/reup/files", file_id)

    def send_heartbeat(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        resp = self._request_with_retry(
            "POST",
            "/api/app/heartbeat",
            json_body=payload,
            max_attempts=1,
            use_heartbeat_session=True,
            timeout_override=self.heartbeat_timeout_sec,
        )
        if not resp.ok:
            self._raise_missing_scope(resp, "heartbeat")
            raise RuntimeError(f"heartbeat failed: HTTP {resp.status_code}")
        return resp.json()

    def claim_next_command(self, lease_seconds: int = 120) -> Optional[Dict[str, Any]]:
        resp = self._request_with_retry(
            "POST",
            "/api/app/commands/claim",
            json_body={"lease_seconds": lease_seconds},
            max_attempts=2,
        )
        if not resp.ok:
            self._raise_missing_scope(resp, "claim_next_command")
            raise RuntimeError(f"claim_next_command failed: HTTP {resp.status_code}")
        data = resp.json()
        return data.get("command")

    def complete_command(
        self,
        command_id: str,
        status: str,
        result: Optional[Dict[str, Any]] = None,
        error_message: Optional[str] = None,
        *,
        claimed_by: Optional[str] = None,
        attempt: Optional[int] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "status": status,
            "result": result or {},
            "error_message": error_message,
        }
        if claimed_by is not None:
            body["claimed_by"] = claimed_by
        if attempt is not None:
            body["attempt"] = int(attempt)
        resp = self._request_with_retry(
            "POST",
            f"/api/app/commands/{command_id}/complete",
            json_body=body,
            max_attempts=3,
        )
        if resp.status_code == 409:
            raise StaleClaimConflictError(f"complete_command rejected as stale claim (HTTP 409): {resp.text[:200]}")
        if not resp.ok:
            self._raise_missing_scope(resp, "complete_command")
            raise RuntimeError(f"complete_command failed: HTTP {resp.status_code}")
        return resp.json()

    def list_crawl_requests(self) -> Dict[str, Any]:
        resp = self._request_with_retry("GET", "/api/app/crawl-requests", max_attempts=2)
        if not resp.ok:
            raise RuntimeError(f"list_crawl_requests failed: HTTP {resp.status_code}")
        return resp.json()

    def create_crawl_request(
        self,
        platform: str,
        keywords: str = "",
        requested_count: int = 50,
        poll_profile: Optional[str] = None,
        dedup_token: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "platform": platform,
            "keywords": keywords,
            "requested_count": max(1, min(int(requested_count or 50), 500)),
            "options": options or {},
        }
        if poll_profile:
            payload["poll_profile"] = poll_profile
        if dedup_token:
            payload["dedup_token"] = dedup_token
        resp = self._request_with_retry(
            "POST",
            "/api/app/crawl-requests",
            json_body=payload,
            max_attempts=2,
        )
        if resp.status_code == 409:
            try:
                err_data = resp.json()
            except Exception:
                err_data = {}
            return {
                "ok": False,
                "status_code": 409,
                "code": err_data.get("code") or "conflict",
                "error": err_data.get("error") or resp.text[:250],
            }
        if not resp.ok:
            try:
                err_data = resp.json()
                err_msg = err_data.get("error") or resp.text[:250]
            except Exception:
                err_msg = resp.text[:250]
            raise RuntimeError(f"create_crawl_request failed: HTTP {resp.status_code} ({err_msg})")
        return resp.json()

    def get_helper_compatibility(self) -> Dict[str, Any]:
        """Query Muse Helper V3.3 compatibility state, degrading without silent V3.2 fallback if Worker lacks endpoint."""
        resp = self._request_with_retry("GET", "/api/app/muse-helper/compatibility", max_attempts=2)
        if resp.status_code in (404, 405, 501):
            return {
                "ok": True,
                "worker_endpoint_missing": True,
                "helper_compatibility": {
                    "helper_name": "muse-ai",
                    "helper_version": None,
                    "v33_compatible": False,
                    "supported_contracts": ["3.2"],
                    "capabilities": [],
                    "default_contract_version": "3.3",
                    "required_skill_version": "1.2",
                    "required_quality_policy_version": "3.3-hot-only-r2-20261128",
                    "worker_endpoint_missing": True,
                    "note": f"Worker chưa deploy endpoint V3.3 (/api/app/muse-helper/compatibility -> HTTP {resp.status_code}); cần nâng cấp Worker/Muse Helper v1.2 (3.3-hot-only-r2-20261128; chỉ hỗ trợ Rollback có chủ đích V3.2, không tự fallback V3.2).",
                },
            }
        if not resp.ok:
            raise RuntimeError(f"get_helper_compatibility failed: HTTP {resp.status_code}")
        return resp.json()

    def set_helper_compatibility(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        resp = self._request_with_retry(
            "POST",
            "/api/app/muse-helper/compatibility",
            json_body=payload or {},
            max_attempts=2,
        )
        if not resp.ok:
            raise RuntimeError(f"set_helper_compatibility failed: HTTP {resp.status_code}")
        return resp.json()

    def pause_crawl_request(self, crawl_id: str, pause_reason: str = "operator_paused") -> Dict[str, Any]:
        resp = self._request_with_retry(
            "POST",
            f"/api/app/crawl-requests/{crawl_id}/pause",
            json_body={"pause_reason": pause_reason},
            max_attempts=2,
        )
        if not resp.ok:
            raise RuntimeError(f"pause_crawl_request failed: HTTP {resp.status_code}")
        return resp.json()

    def resume_crawl_request(self, crawl_id: str, lease_minutes: Optional[int] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if lease_minutes is not None:
            body["lease_minutes"] = int(lease_minutes)
        resp = self._request_with_retry(
            "POST",
            f"/api/app/crawl-requests/{crawl_id}/resume",
            json_body=body,
            max_attempts=2,
        )
        if not resp.ok:
            raise RuntimeError(f"resume_crawl_request failed: HTTP {resp.status_code}")
        return resp.json()

    def cancel_crawl_request(self, crawl_id: str) -> Dict[str, Any]:
        resp = self._request_with_retry(
            "POST",
            f"/api/app/crawl-requests/{crawl_id}/cancel",
            json_body={},
            max_attempts=2,
        )
        if not resp.ok:
            raise RuntimeError(f"cancel_crawl_request failed: HTTP {resp.status_code}")
        return resp.json()

    def get_crawl_request_prompt(self, crawl_id: str) -> Dict[str, Any]:
        resp = self._request_with_retry(
            "GET",
            f"/api/app/crawl-requests/{crawl_id}/prompt",
            max_attempts=2,
        )
        if not resp.ok:
            raise RuntimeError(f"get_crawl_request_prompt failed: HTTP {resp.status_code}")
        return resp.json()

    def set_crawl_schedule(self, poll_profile: str) -> Dict[str, Any]:
        resp = self._request_with_retry(
            "POST",
            "/api/app/crawl-schedule",
            json_body={"poll_profile": poll_profile},
            max_attempts=2,
        )
        if not resp.ok:
            raise RuntimeError(f"set_crawl_schedule failed: HTTP {resp.status_code}")
        return resp.json()

    def check_cross_run_dedup(self, items: list, batch_size: int = 100) -> Dict[str, Any]:
        """
        Check historical post registry on Worker V2/D1 in full lossless batches.
        Fail-closed: raises RuntimeError if registry is unavailable (never treat lookup failure as empty history).
        """
        all_items = list(items or [])
        if not all_items:
            return {"ok": True, "existing": {}, "existing_keys": [], "existing_count": 0, "new_count": 0}
        step = max(1, min(int(batch_size or 100), 250))
        merged_existing: Dict[str, Any] = {}
        merged_keys: list = []
        seen_keys = set()
        for i in range(0, len(all_items), step):
            chunk = all_items[i : i + step]
            resp = self._request_with_retry(
                "POST",
                "/api/app/market/dedup/check",
                json_body={"items": chunk},
                max_attempts=2,
            )
            if not resp.ok:
                raise RuntimeError(f"RegistryUnavailable: check_cross_run_dedup failed HTTP {resp.status_code}")
            data = resp.json()
            if not data.get("ok"):
                raise RuntimeError(f"RegistryUnavailable: {data.get('error') or 'unknown error'}")
            for k, v in (data.get("existing") or {}).items():
                merged_existing[k] = v
            for k in (data.get("existing_keys") or []):
                if k not in seen_keys:
                    seen_keys.add(k)
                    merged_keys.append(k)
        return {
            "ok": True,
            "existing": merged_existing,
            "existing_keys": merged_keys,
            "existing_count": len(merged_keys),
            "new_count": max(0, len(all_items) - len(merged_keys)),
        }

    def record_cross_run_dedup(
        self,
        items: list,
        run_id: Optional[str] = None,
        *,
        request_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        attempt: Optional[int] = None,
        batch_size: int = 100,
    ) -> Dict[str, Any]:
        """Atomically record ingested post keys/snapshots into shared Worker V2 D1 registry without truncating batches."""
        all_items = list(items or [])
        if not all_items:
            return {"ok": True, "new_count": 0, "duplicate_count": 0, "updated_count": 0, "missing_views_count": 0, "total_processed": 0}
        step = max(1, min(int(batch_size or 100), 250))
        totals = {"ok": True, "new_count": 0, "duplicate_count": 0, "updated_count": 0, "missing_views_count": 0, "total_processed": 0}
        for i in range(0, len(all_items), step):
            chunk = all_items[i : i + step]
            body: Dict[str, Any] = {"run_id": run_id, "items": chunk}
            if request_id is not None:
                body["request_id"] = request_id
            if claimed_by is not None:
                body["claimed_by"] = claimed_by
            if attempt is not None:
                body["attempt"] = int(attempt)
            resp = self._request_with_retry(
                "POST",
                "/api/app/market/dedup/record",
                json_body=body,
                max_attempts=2,
            )
            if resp.status_code == 409:
                raise StaleClaimConflictError(f"record_cross_run_dedup rejected (HTTP 409): {resp.text[:200]}")
            if not resp.ok:
                raise RuntimeError(f"RegistryUnavailable: record_cross_run_dedup failed HTTP {resp.status_code}")
            data = resp.json()
            if not data.get("ok"):
                raise RuntimeError(f"RegistryUnavailable: {data.get('error') or 'unknown error'}")
            totals["new_count"] += int(data.get("new_count") or 0)
            totals["duplicate_count"] += int(data.get("duplicate_count") or 0)
            totals["updated_count"] += int(data.get("updated_count") or 0)
            totals["missing_views_count"] += int(data.get("missing_views_count") or 0)
            totals["total_processed"] += int(data.get("total_processed") or len(chunk))
        return totals
